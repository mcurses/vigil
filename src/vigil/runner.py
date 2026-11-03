"""The run wrapper: every run of every job goes through run_job.

It takes the job's lock (unless overlap is allowed), writes a log per run, enforces the timeout,
and keeps the heartbeat file current: running while it runs, then the result.
"""

from __future__ import annotations

import fcntl
import os
import signal
import subprocess
import time
from pathlib import Path

from vigil import state

KEEP_LOGS = 50
KILL_GRACE_S = 10

EXIT_TIMEOUT = 124
EXIT_STOPPED = 143


class _Stop(Exception):
    pass


def _prune_logs(logdir: Path, keep: int = KEEP_LOGS) -> None:
    logs = sorted(logdir.glob("*.log"))
    for old in logs[:-keep]:
        try:
            old.unlink()
        except FileNotFoundError:
            pass


def _kill_group(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _terminate(proc: subprocess.Popen) -> None:
    _kill_group(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=KILL_GRACE_S)
    except subprocess.TimeoutExpired:
        _kill_group(proc.pid, signal.SIGKILL)
        proc.wait()


def run_job(spec: dict, trigger: str) -> int:
    project, job = spec["project"], spec["job"]
    if spec["kind"] != "script":
        state.update_heartbeat(project, job, last_error=f"{spec['kind']} jobs are not supported yet")
        return 2
    jdir = state.job_dir(project, job)
    jdir.mkdir(parents=True, exist_ok=True)

    with open(jdir / "lock", "a+") as lock_f:
        if not spec.get("overlap"):
            try:
                fcntl.flock(lock_f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                hb = state.read_heartbeat(project, job)
                state.update_heartbeat(
                    project, job, last_skip=state.iso(state.now()), skips=int(hb.get("skips", 0)) + 1
                )
                return 0
        return _run_locked(spec, trigger, jdir)


def _run_locked(spec: dict, trigger: str, jdir: Path) -> int:
    project, job = spec["project"], spec["job"]
    start = state.now()
    stamp = start.strftime("%Y%m%dT%H%M%S")
    logdir = jdir / "logs"
    logdir.mkdir(exist_ok=True)
    log_path = logdir / f"{stamp}-{trigger}.log"
    n = 1
    while log_path.exists():
        n += 1
        log_path = logdir / f"{stamp}-{trigger}-{n}.log"

    env = dict(os.environ)
    env.update(spec.get("env") or {})
    env["VIGIL_PROJECT"], env["VIGIL_JOB"], env["VIGIL_TRIGGER"] = project, job, trigger
    timeout = spec.get("timeout_s")
    argv = spec["run"]

    with open(log_path, "w") as log:
        log.write(f"# vigil {project}/{job} trigger={trigger} start={state.iso(start)}\n")
        log.write(f"# cwd={spec['cwd']}\n# argv={argv}\n")
        log.flush()
        try:
            proc = subprocess.Popen(
                argv, cwd=spec["cwd"], env=env, stdout=log, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, start_new_session=True,
            )
        except OSError as e:
            log.write(f"# could not start: {e}\n")
            return _finish(project, job, start, log_path, "failed", 127, trigger, error=str(e))

        state.update_heartbeat(
            project, job, state="running", pid=proc.pid, wrapper_pid=os.getpid(),
            current_start=state.iso(start), current_log=str(log_path), current_trigger=trigger,
        )

        def on_signal(signum, _frame):
            raise _Stop(signum)

        old = {s: signal.signal(s, on_signal) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
        result, code, error = "ok", 0, None
        try:
            code = proc.wait(timeout=timeout)
            result = "ok" if code == 0 else "failed"
        except subprocess.TimeoutExpired:
            log.write(f"\n# vigil: timeout after {timeout}s, stopping the process group\n")
            log.flush()
            _terminate(proc)
            result, code = "timeout", EXIT_TIMEOUT
        except _Stop as s:
            log.write(f"\n# vigil: stopped by signal {s.args[0]}\n")
            log.flush()
            _terminate(proc)
            result, code = "stopped", EXIT_STOPPED
        finally:
            for s, h in old.items():
                signal.signal(s, h)
        log.write(f"\n# vigil: result={result} exit={code} duration={(state.now() - start).total_seconds():.1f}s\n")
    _prune_logs(logdir)
    return _finish(project, job, start, log_path, result, code, trigger, error=error)


def _finish(project, job, start, log_path, result, code, trigger, error=None) -> int:
    end = state.now()
    hb = state.read_heartbeat(project, job)
    failures = 0 if result == "ok" else int(hb.get("consecutive_failures", 0)) + 1
    fields = dict(
        state=result,
        pid=None,
        wrapper_pid=None,
        current_start=None,
        current_log=None,
        current_trigger=None,
        last_start=state.iso(start),
        last_end=state.iso(end),
        last_duration_s=round((end - start).total_seconds(), 1),
        last_exit=code,
        last_result=result,
        last_trigger=trigger,
        last_log=str(log_path),
        last_error=error,
        runs=int(hb.get("runs", 0)) + 1,
        consecutive_failures=failures,
    )
    if result == "ok":
        fields["last_ok"] = state.iso(end)
    state.update_heartbeat(project, job, **fields)
    return code


def stop_job(spec: dict) -> str:
    """Stop a running job: signal the wrapper, which stops the process group and records 'stopped'."""
    hb = state.read_heartbeat(spec["project"], spec["job"])
    wpid, pid = hb.get("wrapper_pid"), hb.get("pid")
    if hb.get("state") != "running" or not wpid:
        return "not running"
    if not _alive(wpid):
        if pid and _alive(pid):
            _kill_group(pid, signal.SIGTERM)
            return f"wrapper gone; sent SIGTERM to process group {pid}"
        return "not running (stale heartbeat)"
    os.kill(wpid, signal.SIGTERM)
    for _ in range(int((KILL_GRACE_S + 5) / 0.2)):
        if not _alive(wpid):
            return "stopped"
        time.sleep(0.2)
    return "SIGTERM sent; still stopping"


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
