"""The run wrapper: every run of every job goes through run_job.

It takes the job's lock, writes a log per run, enforces the timeout,
and keeps the heartbeat file current: running while it runs, then the result.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from vigil import claudefiles, config, cost, holds, interp, state
from vigil.jobfile import RESERVED_PROJECT, acting, fill_wakes
from vigil.schedule import long_lived
from vigil.state import private_open

KEEP_LOGS = 50
KILL_GRACE_S = 10

EXIT_TIMEOUT = 124
EXIT_STOPPED = 143


class _Stop(Exception):
    pass


class _Skip(Exception):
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


def _leads_group(pid: int) -> bool:
    """Does this pid still lead its own process group? The wrapper starts every script in a new session, so a reused
    pid of an unrelated process (one that is not a group leader) is left alone."""
    try:
        return os.getpgid(pid) == pid
    except ProcessLookupError:
        return False


def _terminate(proc: subprocess.Popen) -> None:
    _kill_group(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=KILL_GRACE_S)
    except subprocess.TimeoutExpired:
        _kill_group(proc.pid, signal.SIGKILL)
        proc.wait()


ONCE_EARLY_S = 60


# every key the wrapper reads from a spec; a spec that lacks one is not readable (`spec_unreadable`)
SPEC_KEYS = ("project", "job", "label", "kind", "schedule", "host", "owner", "why", "root", "run", "cwd",
             "timeout_s", "run_at_load", "restart_delay_s", "agent", "precheck")

# The shape of an installed spec.json, written into it at apply as `spec_shape`. The wrapper runs every shape from SPEC_SHAPE_MIN to SPEC_SHAPE, so an
# ordinary upgrade of vigil never stops the jobs until a terminal `vigil apply`.
# - Raise SPEC_SHAPE only when a field of the spec changes meaning or type (a rename counts). A field added with a
#   default that an older spec can do without is no new shape.
# - Raise SPEC_SHAPE_MIN only when this vigil can no longer run the older shape.
# - A spec with no spec_shape (written before 0.7.27) is SPEC_SHAPE_MIN when it holds every key in SPEC_KEYS.
# - Release-note rule: the version that raises either number says so in its release note (docs/releases/).
# History: 1 = every spec up to and including 0.7.27.
SPEC_SHAPE = 1
SPEC_SHAPE_MIN = 1


def spec_unreadable(spec: dict) -> str | None:
    """None when this vigil can run the spec; else the one sentence the run refuses with and status and the board
    show: "recorded by another vigil: run `vigil apply` in <root>". The one test of a spec's shape: the wrapper,
    status and apply's re-record all ask it."""
    shape = spec.get("spec_shape", SPEC_SHAPE_MIN)
    readable = (isinstance(shape, int) and not isinstance(shape, bool) and SPEC_SHAPE_MIN <= shape <= SPEC_SHAPE
                and all(k in spec for k in SPEC_KEYS))
    if readable:
        return None
    where = "any folder" if spec.get("builtin") else spec.get("root") or "its folder"
    return f"recorded by another vigil: run `vigil apply` in {where}"


def _shape_detail(spec: dict) -> str:
    """What `spec_unreadable` saw, for the run's log only: the shape and the keys a spec lacks."""
    missing = [k for k in SPEC_KEYS if k not in spec]
    return (f"spec_shape {spec.get('spec_shape', '(none)')!r}, this vigil reads {SPEC_SHAPE_MIN}..{SPEC_SHAPE}"
            + (f"; no {', '.join(missing)}" if missing else ""))


# what only the person clears a refused run with; recorded as the heartbeat's last_needs where vigil refuses, so the
# board's headline never reads it from an error or a job's output
NEEDS = ("apply", "trust", "python", "login", "grant")


def known_needs(value) -> str | None:
    """value when it is one of NEEDS, else None: read typed on write and on read, as a heartbeat is a file anyone
    writing the state folder can change, and an odd value (a list, an unknown word) must not count or raise."""
    return value if isinstance(value, str) and value in NEEDS else None


# why a run failed, in vigil's fixed words: recorded as the heartbeat's last_cause (a key, read typed like last_needs),
# so the note that leaves the Mac carries one of these sentences and never the job's own text
CAUSES = {
    "sleep": "the Mac went to sleep during the run",
    "bg": "claude --bg did not return within 120 s",
    "blocked": "the session sat on a prompt nobody answers in an unattended run",
    "stalled": "the session went quiet while listed as working",
    "api": "the session could not reach the API",
    "gone": "the background session disappeared from `claude agents`",
    "never": "the session never started",
    "watcher": "its watcher command kept failing",
}
# the start of the error vigil itself raised or returned (agent.start, agent.wait) -> its cause
_CAUSE_OF = (("the Mac went to sleep", "sleep"), ("claude --bg did not return", "bg"), ("blocked on a prompt", "blocked"),
             ("stalled", "stalled"), ("the session could not reach the API", "api"),
             ("the background session disappeared", "gone"), ("never started", "never"))


def known_cause(value) -> str | None:
    """value when it is a key of CAUSES, else None (a heartbeat is a file anyone writing the state folder can change)."""
    return value if isinstance(value, str) and value in CAUSES else None


def cause_of(error: str | None) -> str | None:
    """The CAUSES key of an error vigil wrote itself, None for any other text."""
    return next((k for start, k in _CAUSE_OF if error and error.startswith(start)), None)


def unconsented(spec: dict) -> list[str]:
    """The folders (root, cwd) of a job acting in an unattended mode (an agent job's, or the session a script job
    wakes) that this Mac has not consented to; [] otherwise. Its runs are refused until the person's `vigil trust`:
    a wait for his yes, not a failure of the job."""
    if acting(spec)[0] not in config.UNATTENDED_MODES:
        return []
    return [f for f in dict.fromkeys((spec.get("root"), spec.get("cwd"))) if f and not config.consented(f)]


def run_job(spec: dict, trigger: str) -> int:
    code = _run_job(spec, trigger)
    if code == 2 and trigger != "manual" and (spec.get("schedule") or {}).get("when") == "precheck":
        # a refused watch loop: launchd keeps it alive and would start it again within ten seconds; it waits a
        # minute first (the refusal is recorded once, `_refuse`)
        _pause(WATCH_REFUSED_WAIT_S)
    return code


def _run_job(spec: dict, trigger: str) -> int:
    project, job = spec["project"], spec["job"]
    unreadable = spec_unreadable(spec)
    if unreadable:
        return _refuse(spec, trigger, unreadable, needs="apply", detail=_shape_detail(spec), hold="held_change")
    from vigil.apply import undone_reason
    from vigil.jobfile import changed_programs, moved_folders, resolve_program

    undone = undone_reason(spec)
    if undone:  # `vigil undo`: nothing runs it until the person's terminal apply
        return _refuse(spec, trigger, f"{undone}; `vigil apply` in {spec.get('root')} on a terminal lifts it",
                       needs="apply", hold="held_change")
    moved = moved_folders(spec)
    if moved:
        return _refuse(spec, trigger, moved, needs="apply", hold="held_change")
    if spec.get("root") and not spec.get("builtin"):
        from vigil.sync import folder_hold

        # the tick's own judge (one reflog read): `vigil undo <folder>` holds every job of it, and a pulled helper the
        # script sources is code no sha covers
        try:
            pulled = folder_hold(spec["root"])
        except config.ConfigError as e:  # unreadable: pulls cannot be judged, so the fire is refused like a pull
            pulled = f"the config cannot be read, so whether a pull waits cannot be judged: {str(e)[:200]}"
        if pulled:
            return _refuse(spec, trigger, pulled, needs="apply", hold="held_change")
    # a spec from before 0.7.13 may still hold a bare name: looked up on the job PATH here, as before, so no job that
    # ran stops; a spec written since holds the path apply resolved, and apply refuses a name it cannot find
    spec = {**spec, **{k: resolve_program(spec[k]) for k in ("run", "precheck") if spec.get(k)}}
    if spec.get("protected") and spec.get("programs") is None:
        # an older vigil's recording without the script's hash: taken once from the commit, or the run refuses
        from vigil.sync import record_from_commit

        ok, line = record_from_commit(spec)
        if not ok:
            return _refuse(spec, trigger, line, hold="held_change")
        print(f"vigil: {line}", file=sys.stderr)
        spec = {**spec, "programs": (state.read_spec(project, job) or {}).get("programs")}
    changed = changed_programs(spec)
    if changed:  # only what apply saw runs, for every job
        return _refuse(spec, trigger, changed, hold="program")
    bad = interp.tree_changed(sys.executable)
    if bad:
        return _refuse(spec, trigger, bad, needs="python", hold="held_change")
    try:
        folders = unconsented(spec)
    except config.ConfigError:  # unreadable: the agent run reads it again and records a failed run, not a crash
        folders = []
    if folders:  # consent was given at apply and withdrawn since, or never asked for (an older install)
        return _refuse(spec, trigger, f"no consent for {acting(spec)[0]}: {', '.join(folders)} not in "
                       f"trusted_roots of {config.consent_path()}; list it there, then `vigil apply` in {spec['root']}",
                       needs="trust", hold="consent")
    if spec["kind"] not in ("script", "agent"):
        state.update_heartbeat(project, job, last_error=f"unknown job kind {spec['kind']!r}")
        return 2
    once_at = state.parse_iso(spec["schedule"].get("once_at"))
    if once_at and trigger != "manual":
        # a one-off's agent also runs at load (apply, login): before its time that is not its run
        if (once_at - state.now()).total_seconds() > ONCE_EARLY_S:
            print(f"vigil: {project}/{job} is due {spec['schedule']['once_at']}; not yet", file=sys.stderr)
            return 0
        if (state.read_spec(project, job) or {}).get("done_at"):
            print(f"vigil: {project}/{job} already ran once; not again", file=sys.stderr)
            return 0
    jdir = state.job_dir(project, job)
    state.ensure_dir(jdir)
    # the session a script wakes: its mode and profile as apply recorded them, put into run and precheck now
    spec = {**spec, **{k: fill_wakes(spec[k], spec) for k in ("run", "precheck") if spec.get(k)}}
    watch = spec["schedule"].get("when") == "precheck"

    with private_open(jdir / "lock", "a+") as lock_f:
        try:  # a run that finds the previous one still going is skipped, always
            fcntl.flock(lock_f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            hb = state.read_heartbeat(project, job)
            state.update_heartbeat(project, job, skips=_int_or_zero(hb.get("skips")) + 1)
            if watch and trigger == "manual":
                print(f"vigil: {project}/{job} is watching: its loop runs it when its precheck says so; "
                      "not run by hand alongside", file=sys.stderr)
            return 0
        _reap_orphan(spec)
        if watch and trigger != "manual":
            return _watch_locked(spec, trigger, jdir)
        code = None
        if spec.get("precheck") and trigger != "manual":
            code = _precheck(spec, trigger, jdir)
        if code is None:
            code = _run_agent_locked(spec, trigger, jdir) if spec["kind"] == "agent" else _run_locked(spec, trigger, jdir)
    if once_at:
        _complete_once(spec)
    return code


def _drift_hold(drift: list[str]) -> str:
    """The holds.CAUSES key of an agent run refused over drift since apply: only the brief changed, a change of the
    folder's Claude files (with or without the brief), or none named (the tick's own reason for holding): a held change."""
    if not drift:
        return "held_change"
    return "brief" if all(d.startswith("brief ") for d in drift) else "folder_files"


def _refuse(spec: dict, trigger: str, error: str, needs: str | None = None, detail: str | None = None,
            hold: str | None = None) -> int:
    """A run that does not start: a log that says why, and a failed result with the reason.

    Not while a wrapper of this job is alive: the refusal comes before the job's lock, and its "failed" would
    overwrite the live run's heartbeat and clear its wrapper pid. It writes nothing then
    and says the job is already running.

    Launchd keeps firing a job that waits for the person's apply, and the same refusal every five minutes would fill
    the logs and the run history with one row each: a refusal for the reason the previous run was refused for only
    stamps `refused_last_at`. The first one of the spell is the record, and any other result clears the marker.

    `hold`: the key of holds.CAUSES when the refusal waits for a person; it opens the episode in the job's holds.jsonl
    or counts one more refused run (also for the deduplicated ones), see holds.py."""
    project, job = spec["project"], spec["job"]
    hb = state.read_heartbeat(project, job)
    if live_wrapper(hb):
        print(f"vigil: {project}/{job} is already running; not refused over it ({error})", file=sys.stderr)
        return 0
    if hb.get("last_result") == "failed" and hb.get("refused_error") == error:
        state.update_heartbeat(project, job, refused_last_at=state.iso(state.now()))
        if hold:
            holds.refused(project, job, hold, error)
        return 2
    jdir = state.ensure_dir(state.job_dir(project, job))
    start = state.now()
    log_path = _new_log(jdir, start, trigger)
    with private_open(log_path, "w") as log:
        log.write(f"# vigil {project}/{job} trigger={trigger} start={state.iso(start)}\n# vigil: {error}\n"
                  + (f"# vigil: {detail}\n" if detail else ""))
    return _finish(project, job, start, log_path, "failed", 2, trigger, error=error, needs=needs,
                   refused=True, hold=hold)


def _complete_once(spec: dict) -> None:
    """A one-off has had its run: record it as done, then take its agent out of launchd and delete the plist.

    The record comes first: when launchd started this run, the bootout ends this very process (SIGTERM, ignored here
    so the log line still gets written), and the state must already say done by then."""
    from vigil import backend

    project, job = spec["project"], spec["job"]
    state.mark_done(project, job)
    print(f"vigil: {project}/{job} ran once; unloading it", file=sys.stderr)
    sys.stderr.flush()
    old = signal.signal(signal.SIGTERM, signal.SIG_IGN)
    try:
        if backend.unload(spec["label"]):
            for path in (*backend.unit_paths(spec["label"]), backend.launcher_path(project, job)):
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
        else:
            print(f"vigil: {project}/{job}: launchd still holds it; its files are kept", file=sys.stderr)
    finally:
        signal.signal(signal.SIGTERM, old)


def _proc_start(pid: int) -> str | None:
    """When the process started, as ps reports it: with the pid it identifies the process, so a pid that another
    process got after the recorded one died is never signalled or reported as this job's. ps writes it in the caller's
    locale and time zone, so it runs in one fixed environment (the C locale, the system zone), the one launchd gives the
    wrapper that records it: a shell with another LANG or TZ would read every running job as gone otherwise."""
    env = {k: v for k, v in os.environ.items() if not (k == "LANG" or k == "TZ" or k.startswith("LC_"))}
    env["LC_ALL"] = "C"
    try:
        res = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return res.stdout.strip() or None


def live_wrapper(hb: dict) -> int | None:
    """The pid of a wrapper this heartbeat records as running and that is still that process; never this one."""
    wpid = hb.get("wrapper_pid")
    if hb.get("state") == "running" and wpid and wpid != os.getpid() and _same_process(wpid, hb.get("wrapper_start")):
        return wpid
    return None


def _same_process(pid: int | None, start: str | None) -> bool:
    """Alive, and the process whose start was recorded. A heartbeat without a start time (one an older vigil wrote,
    or one edited by hand) is never this job's process: a reused pid would be signalled otherwise."""
    if not pid or not start or not _alive(pid):
        return False
    return _proc_start(pid) == start


def _reap_orphan(spec: dict) -> None:
    """A previous wrapper died (kill -9, crash) but its script still runs: stop it before starting another.

    Only the pid this job's heartbeat recorded is touched, and only while `_ours` says it is this job's script: the
    recorded process, still leading its own group, orphaned from the wrapper that started it, and running this job's
    `run`. A heartbeat's pid and start time alone can be forged; a reused pid is left alone.
    """
    hb = state.read_heartbeat(spec["project"], spec["job"])
    pid, wpid = hb.get("pid"), hb.get("wrapper_pid")
    if spec["kind"] == "agent" and hb.get("session_unstopped") and hb.get("state") != "running":
        what = _stop_agent_leftovers(spec, hb)  # the last run could not stop its session: try again
        if what and what.startswith(("stopped", "left")):
            state.update_heartbeat(spec["project"], spec["job"], session_unstopped=False)
        return
    if hb.get("state") != "running":
        return
    if wpid and wpid != os.getpid() and _same_process(wpid, hb.get("wrapper_start")):
        return  # that wrapper is alive; the lock would have told, but be safe
    if spec["kind"] == "agent":
        what = _stop_agent_leftovers(spec, hb)
        if what:
            state.update_heartbeat(spec["project"], spec["job"], state="failed", pid=None, wrapper_pid=None,
                                   last_error=f"wrapper had died; {what}")
        return
    if not pid or not _ours(pid, hb.get("pid_start"), spec, child_of=wpid):
        return  # gone, or the pid belongs to something else by now
    _kill_group(pid, signal.SIGTERM)
    for _ in range(int(KILL_GRACE_S / 0.2)):
        if not _alive(pid):
            break
        time.sleep(0.2)
    else:
        _kill_group(pid, signal.SIGKILL)
    state.update_heartbeat(spec["project"], spec["job"], state="failed", pid=None, wrapper_pid=None,
                           last_error=f"wrapper had died; stopped its leftover process {pid}")


PRECHECK_TIMEOUT_S = 120
NEVER_RAN = "1970-01-01T00:00:00+00:00"


def _precheck_env(spec: dict, trigger: str) -> dict:
    hb = state.read_heartbeat(spec["project"], spec["job"])
    env = _run_env(spec, trigger)
    # never ran: the epoch, so a "changed since" check (git log --since=...) sees everything and lets the first run
    # through; an empty value would make `git log --since=""` list nothing and skip the job forever
    env["VIGIL_LAST_RAN"] = hb.get("last_ran") or NEVER_RAN
    env["VIGIL_FIRST_RUN"] = "" if hb.get("last_ran") else "1"
    return env


def _precheck(spec: dict, trigger: str, jdir: Path) -> int | None:
    """Run the job's precheck. None: go ahead with the run. A number: the run was skipped (recorded), exit code."""
    env = _precheck_env(spec, trigger)
    try:
        # its own process group, so a timeout kills what the shell started too, not the shell alone (a hung `curl &` would outlive every tick)
        proc = subprocess.Popen(spec["precheck"], cwd=spec["cwd"], env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    except OSError as e:
        code, out = 127, f"precheck could not start: {e}"
    else:
        try:
            stdout, stderr = proc.communicate(timeout=PRECHECK_TIMEOUT_S)
            code, out = proc.returncode, (stdout + stderr).strip()
        except subprocess.TimeoutExpired:
            _terminate(proc)
            try:
                stdout, stderr = proc.communicate(timeout=KILL_GRACE_S)
            except subprocess.TimeoutExpired:  # a child that left the group still holds the pipe: keep nothing
                stdout, stderr = "", ""
            code = 124
            out = ((stdout or "") + (stderr or "") + f"\nprecheck timed out after {PRECHECK_TIMEOUT_S}s").strip()
    if code == 0:
        return None
    start = state.now()
    log_path = _new_log(jdir, start, trigger)
    with private_open(log_path, "w") as log:
        log.write(f"# vigil {spec['project']}/{spec['job']} trigger={trigger} start={state.iso(start)}\n")
        log.write(f"# precheck {spec['precheck']} exited {code}: run skipped\n")
        if out:
            log.write(out[-4000:] + "\n")
    _prune_logs(log_path.parent)
    reason = f"precheck exited {code}"  # its output stays in the run log: a line of it may hold a token, and this goes to boards
    return _finish(spec["project"], spec["job"], start, log_path, "skipped", 0, trigger, error=reason,
                   extra={"kind": spec["kind"], "precheck_exit": code})


def _new_log(jdir: Path, start, trigger: str) -> Path:
    stamp = start.strftime("%Y%m%dT%H%M%S")
    logdir = jdir / "logs"
    logdir.mkdir(mode=0o700, exist_ok=True)
    log_path = logdir / f"{stamp}-{trigger}.log"
    n = 1
    while log_path.exists():
        n += 1
        log_path = logdir / f"{stamp}-{trigger}-{n}.log"
    return log_path


def _run_env(spec: dict, trigger: str) -> dict:
    env = dict(os.environ)
    env["VIGIL_PROJECT"], env["VIGIL_JOB"], env["VIGIL_TRIGGER"] = spec["project"], spec["job"], trigger
    return env


# a watched trigger (when = "precheck"): the backoff after a failed watcher, doubling from 10 s to 10 min; the failures
# in a row after which the job shows as failing; how long a usage hold waits before it reads the usage again; how
# long the loop sleeps at most at a time (time.sleep does not count the Mac's sleep, so a wait for midnight re-reads
# the clock); and how long a refused loop waits before it ends, so launchd does not restart it every ten seconds
WATCH_BACKOFF_S = 10
WATCH_BACKOFF_MAX_S = 600
WATCH_FAILING_AFTER = 5
WATCH_HELD_RETRY_S = 300
WATCH_TICK_S = 60
WATCH_REFUSED_WAIT_S = 60
WATCH_ERROR_MAX = 160


def _pause(seconds: float) -> None:
    """The watch loop's one sleep: a stop signal raises _Stop out of it."""
    time.sleep(max(0.0, seconds))


def watch_backoff_s(failures: int) -> float:
    return min(WATCH_BACKOFF_S * 2 ** max(0, failures - 1), WATCH_BACKOFF_MAX_S)


def _printable_line(text: str) -> str | None:
    """The last non-empty line of a watcher's stderr, clipped and with any control character as '?': it is shown in
    the local status and never leaves the Mac."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return None
    line = "".join(c if c.isprintable() else "?" for c in lines[-1])
    return line if len(line) <= WATCH_ERROR_MAX else line[:WATCH_ERROR_MAX - 1] + "…"


def _next_midnight(now: dt.datetime) -> dt.datetime:
    day = now.date() + dt.timedelta(days=1)
    return dt.datetime.combine(day, dt.time(0, 0), tzinfo=now.tzinfo).astimezone()


def _watch_refusal(spec: dict) -> tuple[str, str | None] | None:
    """What a running loop checks before each round, as run_job does before it starts: the programs apply recorded,
    vigil's interpreter, and consent for an unattended wake. (error, needs), or None to go on."""
    from vigil.jobfile import changed_programs

    changed = changed_programs(spec)
    if changed:
        return changed, None
    bad = interp.tree_changed(sys.executable)
    if bad:
        return bad, "python"
    try:
        folders = unconsented(spec)
    except config.ConfigError:
        folders = []
    if folders:
        return (f"no consent for {acting(spec)[0]}: {', '.join(folders)} not in trusted_roots of "
                f"{config.consent_path()}; list it there, then `vigil apply` in {spec['root']}"), "trust"
    return None


def _watch_once(spec: dict, trigger: str, jdir: Path) -> tuple[int, str | None]:
    """Run the watcher (the precheck) once, without a time limit: it may wait for hours. (exit code, its last stderr
    line). Its output goes to watch.out and watch.err in the job's folder, rewritten each round."""
    env = _precheck_env(spec, trigger)
    with private_open(jdir / "watch.out", "w") as out, private_open(jdir / "watch.err", "w") as err:
        try:
            proc = subprocess.Popen(spec["precheck"], cwd=spec["cwd"], env=env, stdin=subprocess.DEVNULL,
                                    stdout=out, stderr=err, start_new_session=True)
        except OSError as e:
            return 127, _printable_line(f"could not start: {e}")
        state.update_heartbeat(spec["project"], spec["job"], pid=proc.pid, pid_start=_proc_start(proc.pid))
        try:
            code = proc.wait()
        except _Stop:
            _terminate(proc)
            raise
    try:
        with open(jdir / "watch.err", "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 8192))
            tail = f.read().decode(errors="replace")
    except OSError:
        tail = ""
    return code, _printable_line(tail)


def _watch_locked(spec: dict, trigger: str, jdir: Path) -> int:
    """A watched trigger's wrapper, alive for as long as launchd keeps it (KeepAlive): run the watcher; on exit 0 run
    `run`, then start the watcher again. A watcher that exits non-zero is started again after a pause that doubles
    from 10 s to 10 min, and after five failures in a row the job shows as failing. min_pause keeps the next round
    from starting sooner after a run began, max_per_day caps the runs of a local day (the loop waits for midnight),
    and the usage gate of wakes.max_usage holds a run until the profile's usage is under it.

    The heartbeat says `running` throughout, with `watch` naming the phase: watching, pause, backoff, capped, held,
    run. A watcher's stderr line is kept in `watch_error` for the local status only; the run record and last_error
    carry vigil's own words."""
    project, job = spec["project"], spec["job"]
    sched = spec["schedule"]
    from vigil.schedule import WATCH_MAX_PER_DAY, WATCH_MIN_PAUSE_S

    min_pause = float(sched.get("min_pause_s") or WATCH_MIN_PAUSE_S)
    cap = int(sched.get("max_per_day") or WATCH_MAX_PER_DAY)
    me = {"wrapper_pid": os.getpid(), "wrapper_start": _proc_start(os.getpid())}
    since = state.iso(state.now())

    def mark(**kw) -> None:
        state.update_heartbeat(project, job, state="running", current_start=since, **me, **kw)

    def on_signal(signum, _frame):
        raise _Stop(signum)

    old = {s: signal.signal(s, on_signal) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
    failures, failing_recorded = 0, False
    try:
        mark(pid=None, pid_start=None, watch="watching", watch_failures=0, watch_error=None)
        while True:
            refusal = _watch_refusal(spec)
            if refusal:  # the loop ends; run_job waits a minute before launchd starts it again
                last = state.read_heartbeat(project, job).get("last_result")
                state.update_heartbeat(project, job, state=last or "failed", pid=None, pid_start=None,
                                       wrapper_pid=None, wrapper_start=None, current_start=None, watch=None)
                return _refuse(spec, trigger, refusal[0], needs=refusal[1],
                               hold=holds.NEEDS_CAUSE.get(refusal[1] or "", "program" if refusal[1] is None else "held_change"))
            hb = state.read_heartbeat(project, job)
            now = state.now()
            today = now.date().isoformat()
            starts = _int_or_zero(hb.get("watch_starts")) if hb.get("watch_day") == today else 0
            if starts >= cap:
                mark(pid=None, pid_start=None, watch="capped", watch_day=today, watch_starts=starts)
                _pause(min(WATCH_TICK_S, (_next_midnight(now) - now).total_seconds() + 1))
                continue
            try:  # the loop's own record of its last start: a watcher failure or a stop is no run
                last = state.parse_iso(hb.get("watch_last_start"))
            except (TypeError, ValueError):
                last = None
            wait = (last + dt.timedelta(seconds=min_pause) - now).total_seconds() if last else 0
            if wait > 0:
                mark(pid=None, pid_start=None, watch="pause", watch_day=today, watch_starts=starts)
                _pause(min(WATCH_TICK_S, wait))
                continue
            mark(watch="watching", watch_day=today, watch_starts=starts)
            code, line = _watch_once(spec, trigger, jdir)
            if code != 0:
                failures += 1
                mark(pid=None, pid_start=None, watch="backoff", watch_failures=failures,
                     watch_error=line or f"exited {code}")
                if failures >= WATCH_FAILING_AFTER and not failing_recorded:
                    _watch_failed(spec, trigger, jdir, code, failures, line)
                    failing_recorded = True
                    mark(watch="backoff")
                _pause(watch_backoff_s(failures))
                continue
            failures, failing_recorded = 0, False
            mark(pid=None, pid_start=None, watch_failures=0, watch_error=None)
            if not _watch_gate(spec, trigger, jdir, mark):
                continue
            mark(watch="run", watch_day=today, watch_starts=starts + 1, watch_last_start=state.iso(state.now()))
            _run_locked(spec, trigger, jdir)  # it puts back these handlers when it ends
            if state.read_heartbeat(project, job).get("last_result") == "stopped":
                state.update_heartbeat(project, job, watch=None)
                return EXIT_STOPPED
            mark(watch="watching")
    except _Stop as s:
        start = state.now()
        log_path = _new_log(jdir, start, trigger)
        with private_open(log_path, "w") as log:
            log.write(f"# vigil {project}/{job} trigger={trigger} start={state.iso(start)}\n"
                      f"# vigil: the watch loop was stopped by signal {s.args[0]}\n")
        _finish(project, job, start, log_path, "stopped", EXIT_STOPPED, trigger, extra={"kind": "script"})
        state.update_heartbeat(project, job, watch=None)
        return EXIT_STOPPED
    finally:
        for s, h in old.items():
            signal.signal(s, h)


def _watch_failed(spec: dict, trigger: str, jdir: Path, code: int, failures: int, line: str | None) -> None:
    """The fifth watcher failure in a row: one failed run record in vigil's words (cause "watcher"); the watcher's
    own line goes to the run log and to watch_error, never to last_error, which boards and notes read."""
    start = state.now()
    log_path = _new_log(jdir, start, trigger)
    with private_open(log_path, "w") as log:
        log.write(f"# vigil {spec['project']}/{spec['job']} trigger={trigger} start={state.iso(start)}\n"
                  f"# precheck {spec['precheck']} exited {code}, {failures} failures in a row\n"
                  + (f"{line}\n" if line else ""))
    _prune_logs(log_path.parent)
    _finish(spec["project"], spec["job"], start, log_path, "failed", code, trigger,
            error=f"the watcher command failed {failures} times in a row (exit {code})",
            extra={"kind": "script", "cause": "watcher", "precheck_exit": code})


def _watch_gate(spec: dict, trigger: str, jdir: Path, mark) -> bool:
    """wakes.max_usage: True when the run may start now. While the profile's usage is over the limit the loop holds
    the run (the watcher already said there is work) and reads the usage again every five minutes; the first hold of a
    spell is recorded as a held run, as an agent job's is."""
    from vigil import agent

    wakes = spec.get("wakes") if isinstance(spec.get("wakes"), dict) else {}
    limit = wakes.get("max_usage")
    if limit is None:
        return True
    _mode, account = acting(spec)
    recorded = False
    while True:
        try:
            env = agent.profile_env(account, _session_env())
            go, why = agent.usage_gate(account, float(limit), env, model=claudefiles.profile_model(account)[0])
        except agent.AgentError as e:
            go, why = True, f"usage unknown for profile {account} ({e}); ran anyway"
        if go:
            return True
        if not recorded:
            start = state.now()
            log_path = _new_log(jdir, start, trigger)
            with private_open(log_path, "w") as log:
                log.write(f"# vigil {spec['project']}/{spec['job']} trigger={trigger} start={state.iso(start)}\n"
                          f"# usage: {why}\n")
            _finish(spec["project"], spec["job"], start, log_path, "skipped", 0, trigger, error=why,
                    extra={"kind": "script", "held": True})
            recorded = True
        mark(pid=None, pid_start=None, watch="held")
        _pause(WATCH_HELD_RETRY_S)


def _session_env() -> dict:
    """The environment for `claude --bg`. Nothing of the job goes in: Claude Code (2.1.318) hands a background session
    the environment of its per-profile daemon, which the first `claude --bg` of the profile started and every later
    session shares, so a job's variables would never reach its own session and would leak into everyone else's.
    The session learns its job from the prompt instead.

    And nothing of the caller goes in either: a manual `vigil run` that happens to start the profile's daemon would
    otherwise hand that shell's tokens and settings to every later session of the profile. An allowlist, the same
    for a manual and a scheduled run.

    PYTHONDONTWRITEBYTECODE: a Python helper a skill runs writes no __pycache__ into the skill's folder, which would
    otherwise drift from what apply recorded after the first run (it reaches a profile's daemon this call starts)."""
    from vigil import backend

    env = {k: v for k, v in os.environ.items() if k in backend.ENV_KEEP}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _run_locked(spec: dict, trigger: str, jdir: Path) -> int:
    project, job = spec["project"], spec["job"]
    start = state.now()
    log_path = _new_log(jdir, start, trigger)
    logdir = log_path.parent
    env = _run_env(spec, trigger)
    timeout = spec.get("timeout_s")
    argv = spec["run"]

    with private_open(log_path, "w") as log:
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
            return _finish(project, job, start, log_path, "failed", 127, trigger, error=str(e), extra={"kind": "script"})

        state.update_heartbeat(
            project, job, state="running", pid=proc.pid, pid_start=_proc_start(proc.pid),
            wrapper_pid=os.getpid(), wrapper_start=_proc_start(os.getpid()),
            current_start=state.iso(start),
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
    needs = None
    if result == "failed" and error is None:
        from vigil.interp import blocked_hint

        try:
            error = blocked_hint(log_path.read_text(errors="replace")[-20000:], spec)
        except OSError:
            pass
        # read from the job's own output, so the board counts it only for the person's own jobs (board.failures)
        needs = "grant" if error else None
    return _finish(project, job, start, log_path, result, code, trigger, error=error, extra={"kind": "script"},
                   healthy_after_s=healthy_life_s(spec), needs=needs)


def _run_agent_locked(spec: dict, trigger: str, jdir: Path) -> int:
    from vigil import agent

    project, job = spec["project"], spec["job"]
    start = state.now()
    log_path = _new_log(jdir, start, trigger)
    account = spec["agent"].get("account", "default")
    env = agent.profile_env(account, _session_env())
    timeout = spec.get("timeout_s") or agent.DEFAULT_TIMEOUT_S
    stop_flag: list[int] = []

    def on_signal(signum, _frame):
        stop_flag.append(signum)

    old = {s: signal.signal(s, on_signal) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
    info: dict = {}
    extra: dict = {"kind": "agent", "profile": account, "model": spec["agent"].get("model")}
    result, code, error, needs, hold = "failed", 1, None, None, None
    with private_open(log_path, "w") as log:
        log.write(f"# vigil {project}/{job} (agent) trigger={trigger} start={state.iso(start)}\n# cwd={spec['cwd']}\n")
        verdict = (agent.drift_verdict(spec, typed=trigger == "manual")  # status shows a scheduled run's
                   or {"drift": [], "tolerated": None, "refused": False})
        drift, tolerated, refused = verdict["drift"], verdict["tolerated"], verdict["refused"]
        if verdict.get("record") and not refused:
            # a commit clears it: what the tick would record quietly for the folder is recorded here, once the verdict
            # lets the run go on (a refused run
            # leaves the recording as it was)
            before, new_agent, names = verdict["record"]
            line = agent.store_committed_recording(before, new_agent, names)
            spec = dict(spec, agent=new_agent)
            if line:
                log.write(f"# vigil: {line}\n")
                print(f"vigil: {project}/{job}: {line}", file=sys.stderr)
        for line in drift:
            log.write(f"# {line}; " + ("the run is refused" if refused else "the run goes ahead" if tolerated
                                       else "the session reads the files as they are now")
                      + f"; run `vigil apply` in {spec['root']}\n")
        run_spec = spec
        try:
            if refused:
                hold = _drift_hold(drift)
                raise agent.AgentError("; ".join(drift + verdict.get("why", [])) + f": the apply gate has not seen this; run `vigil apply` in {spec['root']}",
                                       needs="apply")
            if tolerated:
                # only a local settings file, or (in auto) skills or commands that pass the strict rule: nothing in
                # them runs a command, so the run goes ahead, without the local file, and says so
                extra["unapproved"] = agent.describe_tolerated(tolerated, spec["root"])
                log.write(f"# vigil: {extra['unapproved']}\n")
                if tolerated["leave_out_local"]:
                    run_spec = dict(spec, agent=dict(spec["agent"], setting_sources="user,project"))
            if not tolerated and drift and (note := agent.claude_local_note(spec)):
                # an attended mode reads the changed files no commit holds and says so
                extra["unapproved"] = note
                log.write(f"# vigil: {note}\n")
            if run_spec is spec and agent.local_left_out(spec):
                # an attended mode too: neither an allow rule nor an env block of an unapproved local settings file
                # reaches a session
                log.write(f"# vigil: left out the folder's local Claude settings (.claude/settings.local.json changed "
                          f"since apply); approve them with `vigil apply` in {spec['root']}\n")
                run_spec = dict(spec, agent=dict(spec["agent"], setting_sources="user,project"))
            limit = spec["agent"].get("max_usage")
            if limit is not None:  # the one usage reading of a run: the gate's; tokens are what a run cost
                go, why = agent.usage_gate(account, float(limit), env, model=spec["agent"].get("model") or claudefiles.profile_model(account)[0])
                log.write(f"# usage: {why}\n")
                if not go:
                    result, code = "skipped", 0
                    extra["held"] = True  # due, but held back by the profile's usage: not "nothing to do"
                    raise _Skip(why)
            if unconsented(spec):  # an unreadable config raises here, inside the run that records it
                hold = "consent"
                raise agent.AgentError("consent was withdrawn as the run started", needs="trust")
            info = agent.start(run_spec, env, log, trigger)
            log.write(f"# session {info['claude_id']} started; watch with: claude attach {info['claude_id']}\n")
            log.flush()
            state.update_heartbeat(
                project, job, state="running", pid=None, pid_start=None,
                wrapper_pid=os.getpid(), wrapper_start=_proc_start(os.getpid()),
                current_start=state.iso(start),
                session_id=info["claude_id"], session_uuid=None, transcript=None,
                profile=info["profile"], role=info.get("role"), agent_state="starting",
            )
            extra["role"] = info.get("role")  # the role the session was asked to claim; AXOS says who claimed what
            result, code, error = agent.wait(spec, info, env, timeout, log, lambda: bool(stop_flag))
            extra["work_s"] = info.get("work_s")  # start to the first done; None when the session never got there
            extra["turns"] = info.get("turns", 0)
            if result == "timeout":
                log.write(f"# vigil: timeout after {timeout}s, stopping the session\n")
            elif result == "stopped":
                log.write(f"# vigil: stopped by signal {stop_flag[0]}, stopping the session\n")
            if error and error.startswith("blocked on a prompt"):
                log.write("# vigil: the session sits on a prompt nobody can answer here, stopping it\n")
            elif error and error.startswith("stalled"):
                log.write("# vigil: the session has gone quiet while listed as working, stopping it\n")
            elif error and error.startswith("the session could not reach the API"):
                log.write("# vigil: the session's last reply is an API connection error and it has gone quiet, "
                          "stopping it\n")
            stopped, said = agent.stop_session(info["claude_id"], env, spec)
            if stopped == 0:
                log.write(f"# session {info['claude_id']} stopped; its conversation stays: claude attach {info['claude_id']}\n")
            else:
                log.write(f"# vigil: could not stop session {info['claude_id']}: {said or 'exit ' + str(stopped)}; "
                          "the next run tries again\n")
                extra["session_unstopped"] = True
            extra["session_id"] = info["claude_id"]
            if info.get("session_uuid"):
                tpath = claudefiles.transcript_path(info["profile"], spec["cwd"], info["session_uuid"])
                state.update_heartbeat(project, job, transcript=str(tpath))  # the session may have moved (worktree)
                extra["session_uuid"] = info["session_uuid"]
                if run_spec is not spec and result != "ok":  # the changed local file was left out of this run
                    blocked = bool(error and error.startswith("blocked on a prompt"))
                    rules = agent.local_allows(spec["cwd"], claudefiles.denied_tools(tpath), blocked)
                    if rules:
                        note = (f"it may have needed the folder's unapproved local settings, which allow "
                                f"{', '.join(rules[:5])}; `vigil apply` in {spec['root']} approves them")
                        error = f"{error}; {note}" if error else note
                        needs = "apply"
                        log.write(f"# vigil: {note}\n")
                if result == "failed" and claudefiles.api_unreachable(tpath) == claudefiles.SLEPT:
                    # the Mac slept mid-reply: Claude Code's own API error entry, matched only; the run may have
                    # ended on what followed (a prompt it lists as blocked), but this is why
                    error, extra["cause"] = CAUSES["sleep"], "sleep"
                    log.write(f"# vigil: {error}\n")
                reply = claudefiles.last_reply(tpath)
                if reply:
                    log.write("# last reply:\n" + "".join(f"#   {l}\n" for l in reply.splitlines()))
                shape = claudefiles.transcript_note(tpath)
                if shape:
                    extra["claude_shape"] = shape
                    log.write(f"# vigil: {shape}\n")
                counted = claudefiles.transcript_tokens(tpath)
                if counted["messages"] and sum(counted["total"].values()) > 0:
                    extra["tokens"] = counted
                    t = counted["total"]
                    log.write(f"# tokens: input {t['input']}, output {t['output']}, cache read {t['cache_read']}, "
                              f"cache write {t['cache_write']} ({counted['messages']} messages)\n")
                else:
                    # a session that ran has cost something: a count of zero is not a count but a missing or
                    # reshaped transcript, and is recorded as unknown, never as free
                    extra["tokens"] = None
                    extra["tokens_error"] = (f"transcript not found: {tpath}" if not tpath.is_file()
                                             else f"no usage figures in {counted['messages']} messages of {tpath}"
                                             if counted["messages"] else f"no token counts in {tpath}")
                    log.write(f"# tokens: unknown ({extra['tokens_error']})\n")
        except _Skip as e:
            error = str(e)
        except (agent.AgentError, config.ConfigError) as e:
            error, needs = str(e), getattr(e, "needs", None)
            hold = hold if needs in ("apply", "trust") else None  # only the refusals set above wait for a person
            log.write(f"# vigil: {error}\n")
            result, code = "failed", 1
        finally:
            for s, h in old.items():
                signal.signal(s, h)
        log.write(f"\n# vigil: result={result} exit={code} duration={(state.now() - start).total_seconds():.1f}s"
                  + (f"; {extra['unapproved']}" if extra.get("unapproved") else "") + "\n")
    _prune_logs(log_path.parent)
    if result == "failed" and "cause" not in extra:
        extra["cause"] = cause_of(error)
    return _finish(project, job, start, log_path, result, code, trigger, error=error, extra=extra, needs=needs,
                   hold=hold if result == "failed" else None)


KEEPALIVE_HEALTHY_FLOOR_S = 60

# the two feed jobs write no run record for an ok run, only for one that did not end ok; their heartbeat is written as for every job
QUIET_OK = frozenset({(RESERVED_PROJECT, "board-feed"), (RESERVED_PROJECT, "fleet-feed")})


def healthy_life_s(spec: dict) -> float | None:
    """For a keepalive job: how long a run must have lived to count as healthy, its restart delay but at least a
    minute (launchd's default delay is 10 s, too short to tell a life from a crash loop). None for any other job."""
    if not (spec.get("schedule") or {}).get("keepalive"):
        return None
    return max(float(spec.get("restart_delay_s") or 0), KEEPALIVE_HEALTHY_FLOOR_S)


def _int_or_zero(value) -> int:
    """A counter from a heartbeat; one that is not an int (edited by hand) counts from zero."""
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _finish(project, job, start, log_path, result, code, trigger, error=None, extra=None,
            healthy_after_s: float | None = None, needs: str | None = None, refused: bool = False, hold: str | None = None) -> int:
    end = state.now()
    hb = state.read_heartbeat(project, job)
    streak = _int_or_zero(hb.get("consecutive_failures"))
    if healthy_after_s is not None and (end - start).total_seconds() >= healthy_after_s:
        # a keepalive run never ends ok: one that lived past its restart delay was healthy, and the failures before
        # it are history (two bridges once showed 3 and 4 while running fine for days)
        streak = 0
    if result == "ok":
        failures = 0
    elif result in ("skipped", "stopped"):
        failures = streak  # a stop is a decision, not a failure
    else:
        failures = streak + 1
    fields = dict(
        state=result,
        pid=None,
        pid_start=None,
        wrapper_pid=None,
        wrapper_start=None,
        current_start=None,
        last_start=state.iso(start),
        last_end=state.iso(end),
        last_duration_s=round((end - start).total_seconds(), 1),
        last_exit=code,
        last_result=result,
        last_trigger=trigger,
        last_log=str(log_path),
        last_error=error,
        last_needs=known_needs(needs) if result == "failed" else None,
        last_cause=known_cause((extra or {}).get("cause")) if result == "failed" else None,
        runs=_int_or_zero(hb.get("runs")) + 1,
        consecutive_failures=failures,
        refused_error=error if refused else None,  # `_refuse` compares the next refusal with it
        refused_last_at=None,
    )
    if result == "ok":
        fields["last_ok"] = state.iso(end)
    if result != "skipped":
        fields["last_ran"] = state.iso(start)
    extra = extra or {}
    fields["last_held"] = bool(extra.get("held"))
    if "tokens" in extra:
        fields["last_tokens_error"] = extra.get("tokens_error")
    if extra.get("kind") == "agent":  # a transcript of a shape vigil does not read, from this run; None when read
        fields["last_claude_shape"] = extra.get("claude_shape")
        fields["session_unstopped"] = bool(extra.get("session_unstopped"))  # the next run asks Claude to stop it again
    if extra.get("kind") == "agent":  # every agent run sets both, a refused one to None: TOOK is never the run before's
        fields["last_work_s"] = extra.get("work_s")
        fields["last_turns"] = extra.get("turns")
    state.update_heartbeat(project, job, **fields)
    if hold:  # a run that waits for a person: the episode opens, or counts one more
        holds.refused(project, job, hold, error)
    else:  # any other run ends the job's open hold
        holds.ran(project, job)
    if result == "ok" and (project, job) in QUIET_OK:
        return code  # the heartbeat says ok; a record per five minutes was two thirds of all records
    cost.append_run(project, job, {
        "project": project, "job": job, "trigger": trigger,
        "start": state.iso(start), "end": state.iso(end), "duration_s": fields["last_duration_s"],
        "result": result, "exit": code, "error": error, "log": str(log_path), **extra,
    })
    return code


def stop_job(spec: dict) -> str:
    """Stop a running job: signal the wrapper, which stops the process group and records 'stopped'. A keepalive
    job is also taken out of launchd first, which would otherwise start it again within its restart delay; `vigil
    apply` loads it again."""
    if long_lived(spec["schedule"]):
        from vigil import backend

        gone = backend.unload(spec["label"])
        return _stop_wrapper(spec) + ("; taken out of launchd, which would restart it: `vigil apply` brings it back"
                                      if gone else "; launchd still holds it and will restart it")
    return _stop_wrapper(spec)


def _stop_agent_leftovers(spec: dict, hb: dict) -> str | None:
    """A dead agent wrapper leaves its Claude session running until something stops it: stop the session this job's
    heartbeat recorded, under the job's profile. Returns what was done, or None when there was nothing recorded.

    A heartbeat's session id alone can be forged, so it is stopped only when the profile's listing shows that id alive
    (working, or still holding a process) as this job's own: kind background and the name vigil gave it at start
    ("vigil <project>/<job>"). Its folder does not count: a session that moved into a worktree is still this job's,
    and a person's interactive session in the job's folder never is. Any other id is left alone. A listing that cannot
    be read says nothing, so nothing is stopped and the caller keeps its retry."""
    from vigil import agent

    session = hb.get("session_id")
    if not session:
        return None
    try:
        env = agent.profile_env(spec["agent"].get("account", "default"), _session_env())
        items, problem = agent.list_sessions(env, None, agent.claude_bin(spec))  # not one folder: it may have moved
        if items is None:
            return f"could not check its session {session}: {problem}"
        item = next((i for i in items if isinstance(i, dict) and i.get("id") == session), None)
        if item is None and problem:
            return f"could not check its session {session}: {problem}"
        mine = item is not None and item.get("kind") == "background" and \
            item.get("name") == f"vigil {spec['project']}/{spec['job']}"
        if not mine or not (item.get("state") == "working" or "pid" in item):
            return f"left its session {session} alone: the listing shows no such session of this job working"
        status, said = agent.stop_session(session, env, spec)
        return (f"stopped its session {session}" if status == 0
                else f"could not stop its session {session}: {said or 'exit ' + str(status)}")
    except (agent.AgentError, OSError, subprocess.SubprocessError) as e:
        return f"could not stop its session {session}: {e}"


def _stop_wrapper(spec: dict) -> str:
    hb = state.read_heartbeat(spec["project"], spec["job"])
    wpid, pid = hb.get("wrapper_pid"), hb.get("pid")
    if hb.get("state") != "running" or not wpid:
        return "not running"
    if not hb.get("wrapper_start") and _alive(wpid):
        return (f"not stopped: the heartbeat records no start time for pid {wpid} (an older vigil wrote it), so the pid "
                "may be another process by now; remove the stale heartbeat in "
                f"{state.job_dir(spec['project'], spec['job'])} by hand")
    if not _same_process(wpid, hb.get("wrapper_start")):
        if spec["kind"] == "agent":
            what = _stop_agent_leftovers(spec, hb)
            if what:
                state.update_heartbeat(spec["project"], spec["job"], state="failed", pid=None, wrapper_pid=None,
                                       last_error=f"wrapper had died; {what}")
                return f"wrapper gone; {what}"
            return "not running (stale heartbeat)"
        if not pid or not _same_process(pid, hb.get("pid_start")):
            return "not running (stale heartbeat)"
        if not _ours(pid, hb.get("pid_start"), spec, child_of=wpid):
            return (f"not stopped: pid {pid} is not this job's script (not the recorded process, not orphaned from its "
                    "wrapper, or its command line is not the job's run); the heartbeat in "
                    f"{state.job_dir(spec['project'], spec['job'])} is not to be trusted")
        _kill_group(pid, signal.SIGTERM)
        return f"wrapper gone; sent SIGTERM to process group {pid}"
    if not _ours(wpid, hb.get("wrapper_start"), spec):
        return (f"not stopped: pid {wpid} is not this job's launcher or `vigil run` (its command line says otherwise); "
                f"the heartbeat in {state.job_dir(spec['project'], spec['job'])} is not to be trusted")
    os.kill(wpid, signal.SIGTERM)
    for _ in range(int((KILL_GRACE_S + 5) / 0.2)):
        if not _alive(wpid):
            return "stopped"
        time.sleep(0.2)
    return "SIGTERM sent; still stopping"


def _ours(pid: int, start: str | None, spec: dict, child_of: int | None = None) -> bool:
    """Is this pid this job's process, to be signalled? One check for the wrapper and for the script it started (a heartbeat's pid and
    start time alone can be forged). Always: alive, and the process whose start was recorded.

    The wrapper (`child_of` None): its command line is this job's launcher, `vigil _run <project> <job>`, or `vigil run`
    naming the job. The script (`child_of` the recorded wrapper pid): it leads its own process group (the wrapper starts
    it in a new session), its parent is that wrapper or, the wrapper having died, launchd (pid 1), and its command line
    is the job's `run` as apply recorded it, or a watched trigger's precheck (a script started through its #! line
    shows its interpreter first)."""
    from vigil import backend
    from vigil.jobfile import resolve_program

    if not _same_process(pid, start):
        return False
    try:
        res = subprocess.run(["ps", "-ww", "-o", "ppid=,command=", "-p", str(pid)], capture_output=True, text=True,
                             timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    ppid, _, cmd = res.stdout.strip().partition(" ")
    cmd = cmd.strip()
    words = cmd.split()
    p, j = spec["project"], spec["job"]
    if child_of is None:
        # an interpreter, its flags, then the first script argument: exactly this job's launcher, or vigil (its console
        # script, or `-m vigil`) given `_run <project> <job>` or `run <job>`; a process that only names the launcher
        # somewhere (an editor, `tail -f`) is not the wrapper
        rest = words[1:]
        while rest and rest[0].startswith("-") and rest[0] != "-m":
            rest = rest[1:]
        if not words or not rest or not _an_interpreter(words[0], backend.launcher_path(p, j)):
            return False
        if rest[0] == str(backend.launcher_path(p, j)):
            return True
        if rest[:2] == ["-m", "vigil"] or os.path.basename(rest[0]) == "vigil":
            args = rest[2:] if rest[0] == "-m" else rest[1:]
            return args in (["_run", p, j], ["run", f"{p}/{j}"], ["run", j])
        return False
    if not _leads_group(pid) or not ppid.isdigit() or int(ppid) not in (1, child_of):
        return False
    # a watched trigger's recorded pid may be its watcher (the precheck) as well: the same checks reap or stop it
    keys = ("run", "precheck") if spec["schedule"].get("when") == "precheck" else ("run",)
    return any(_runs_command(words, resolve_program(fill_wakes(spec.get(k), spec) or [])) for k in keys)


def _runs_command(words: list[str], cmd: list[str]) -> bool:
    """Is a process's command line (its words) this recorded command, started directly or through its #! line?"""
    from vigil.jobfile import _family

    if not cmd:
        return False
    names = {os.path.basename(cmd[0]), os.path.basename(os.path.realpath(cmd[0]))}
    family = {_family(n) for n in names} - {None, "other"}

    def program(w: str) -> bool:
        return (w in (cmd[0], os.path.realpath(cmd[0])) or os.path.basename(w) in names
                or (_family(os.path.basename(w)) in family))

    tail = " ".join(cmd[1:])
    return any(program(w) and " ".join(words[i + 1:]) == tail for i, w in enumerate(words))


def _an_interpreter(program: str, launcher: Path) -> bool:
    """A process's first word is a Python vigil's launchers start with: the launcher's own #! interpreter, one of vigil's
    interpreter copies, or a Python by its real path's file name."""
    from vigil import interp
    from vigil.jobfile import _family

    try:
        with open(launcher, "rb") as f:
            first = f.readline(4096).decode(errors="replace")
        shebang = first[2:].split()[0] if first.startswith("#!") and first[2:].split() else None
    except OSError:
        shebang = None
    return (program == shebang or interp.kind_of(program) is not None
            or _family(os.path.basename(os.path.realpath(program))) == "python")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (TypeError, OverflowError, ValueError):  # a heartbeat's pid of another type or size is no process
        return False
    return True
