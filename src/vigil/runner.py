"""The run wrapper: every run of every job goes through run_job.

It takes the job's lock, writes a log per run, enforces the timeout,
and keeps the heartbeat file current: running while it runs, then the result.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from vigil import claudefiles, config, cost, holds, interp, state
from vigil.jobfile import RESERVED_PROJECT, acting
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
    # a script run that failed after starting in a dark wake (backend.dark_wake): recorded as skipped, not failed
    "asleep": "the Mac was in a background wake (asleep) when it started; it runs again at its next interval",
    "asleep_slot": "the Mac was in a background wake (asleep) when it started; it runs again at its next slot",
}
ASLEEP = ("asleep", "asleep_slot")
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
    """The folders (root, cwd) of a job acting in an unattended mode (an agent job's) that this Mac has not consented to; [] otherwise. Its runs are refused until the person's `vigil trust`:
    a wait for his yes, not a failure of the job."""
    if acting(spec)[0] not in config.UNATTENDED_MODES:
        return []
    return [f for f in dict.fromkeys((spec.get("root"), spec.get("cwd"))) if f and not config.consented(f)]


def run_job(spec: dict, trigger: str) -> int:
    return _run_job(spec, trigger)


def installed_refusal(spec: dict) -> str | None:
    """Why a spec read from the state folder does not run, start or restart: it is not the one vigil wrote, by the
    config folder's record (`config.spec_unrecorded`); with the command that writes it again. None when it is."""
    why = config.spec_unrecorded(spec)
    if not why:
        return None
    fix = ("`vigil sync on`, `vigil board connect` or `vigil fleet connect` writes it again" if spec.get("builtin")
           else f"`vigil apply` in {spec.get('root')} writes it again from the job file")
    return f"{why}: vigil does not run it; {fix}"


def run_installed(spec: dict, trigger: str) -> int:
    """A fire of the spec read from the state folder: refused when it is not the one vigil wrote (`installed_refusal`),
    so a session that rewrote spec.json (its command, its programs' or brief's hashes, its folder) starts nothing;
    else `run_job`. `vigil run` asks the same before its gate."""
    why = installed_refusal(spec)
    if why:
        return _refuse(spec, trigger, why, needs="apply", hold="held_change")
    return run_job(spec, trigger)


def installed_prestart_refusal(spec: dict) -> tuple[dict | None, dict]:
    """`_prestart_refusal` for a spec the tick's wake pass reads from the state folder (`wake.refusal`): first the
    record check a fire asks (`installed_refusal`), then the one list."""
    unrecorded = installed_refusal(spec)
    if unrecorded:  # a spec.json vigil did not write runs no wake check
        return {"error": unrecorded, "needs": "apply", "hold": "held_change"}, spec
    return _prestart_refusal(spec)


def _prestart_refusal(spec: dict) -> tuple[dict | None, dict]:
    """The one list of what a run is refused for before it starts, asked by `_run_job`: a spec this vigil cannot
    read, `vigil undo`, moved folders, the folder hold (an undo hold or a pull that waits), programs that changed
    since apply, vigil's interpreter, and consent for an unattended mode. Every way into a run asks the record check
    before it (`run_installed`, `vigil run`, the wake pass's `installed_prestart_refusal`).

    (the keywords of `_refuse` as a dict, or None to go on; the spec with its programs resolved and recorded)."""
    project, job = spec["project"], spec["job"]
    unreadable = spec_unreadable(spec)
    if unreadable:
        return {"error": unreadable, "needs": "apply", "detail": _shape_detail(spec), "hold": "held_change"}, spec
    from vigil.apply import undone_reason
    from vigil.jobfile import changed_programs, moved_folders, resolve_program

    undone = undone_reason(spec)
    if undone:  # `vigil undo`: nothing runs it until the person's terminal apply
        return {"error": f"{undone}; `vigil apply` in {spec.get('root')} on a terminal lifts it",
                "needs": "apply", "hold": "held_change"}, spec
    from vigil import config as _config

    stop = None if spec.get("builtin") else _config.stopped(f"{project}/{job}")
    if stop:  # `vigil stop`: nothing runs it until `vigil start` or the person's terminal apply
        from vigil.apply import start_words, stopped_words

        return {"error": f"{stopped_words(stop, f'{project}/{job}')}; {start_words(stop, f'{project}/{job}')} loads "
                         "it again", "needs": "apply", "hold": "held_change"}, spec
    moved = moved_folders(spec)
    if moved:
        return {"error": moved, "needs": "apply", "hold": "held_change"}, spec
    if spec.get("root") and not spec.get("builtin"):
        from vigil.sync import folder_hold

        # the tick's own judge (one reflog read): `vigil undo <folder>` holds every job of it, and a pulled helper the
        # script sources is code no sha covers
        try:
            pulled = folder_hold(spec["root"])
        except config.ConfigError as e:  # unreadable: pulls cannot be judged, so the fire is refused like a pull
            pulled = f"the config cannot be read, so whether a pull waits cannot be judged: {str(e)[:200]}"
        if pulled:
            return {"error": pulled, "needs": "apply", "hold": "held_change"}, spec
    # a spec from before 0.7.13 may still hold a bare name: looked up on the job PATH here, as before, so no job that
    # ran stops; a spec written since holds the path apply resolved, and apply refuses a name it cannot find
    spec = {**spec, **{k: resolve_program(spec[k]) for k in ("run", "precheck") if spec.get(k)}}
    if spec.get("protected") and spec.get("programs") is None:
        # an older vigil's recording without the script's hash: taken once from the commit, or the run refuses
        from vigil.sync import record_from_commit

        ok, line = record_from_commit(spec)
        if not ok:
            return {"error": line, "hold": "held_change"}, spec
        print(f"vigil: {line}", file=sys.stderr)
        spec = {**spec, "programs": (state.read_spec(project, job) or {}).get("programs")}
    changed = changed_programs(spec)
    if changed:  # only what apply saw runs, for every job
        return {"error": changed, "hold": "program"}, spec
    bad = interp.tree_changed(sys.executable)
    if bad:
        return {"error": bad, "needs": "python", "hold": "held_change"}, spec
    try:
        folders = unconsented(spec)
    except config.ConfigError:  # unreadable: the agent run reads it again and records a failed run, not a crash
        folders = []
    if folders:  # consent was given at apply and withdrawn since, or never asked for (an older install)
        return {"error": f"no consent for {acting(spec)[0]}: {', '.join(folders)} not in "
                         f"trusted_roots of {config.consent_path()}; list it there, then `vigil apply` in {spec['root']}",
                "needs": "trust", "hold": "consent"}, spec
    return None, spec


def _run_job(spec: dict, trigger: str) -> int:
    project, job = spec["project"], spec["job"]
    refusal, spec = _prestart_refusal(spec)
    if refusal:
        return _refuse(spec, trigger, **refusal)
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

    with private_open(jdir / "lock", "a+") as lock_f:
        try:  # a run that finds the previous one still going is skipped, always
            fcntl.flock(lock_f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            hb = state.read_heartbeat(project, job)
            state.update_heartbeat(project, job, skips=_int_or_zero(hb.get("skips")) + 1)
            return 0
        _reap_orphan(spec)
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
    from vigil import backend

    env = {k: v for k, v in os.environ.items() if not (k == "LANG" or k == "TZ" or k.startswith("LC_"))}
    env["LC_ALL"] = "C"
    try:
        res = subprocess.run([backend.system_tool("ps"), "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10, env=env)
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
        what = _stop_kept_leftover(spec, hb) if _kept(spec) else _stop_agent_leftovers(spec, hb)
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


def _run_env(spec: dict, trigger: str, run: str | None = None) -> dict:
    """A script's environment: the caller's, with the job's marker. VIGIL_PROJECT and VIGIL_JOB name the job, and
    VIGIL_RUN (a run, not a precheck or wake check) names the run as <project>/<job>/<its log's name>. Every process
    the run starts inherits them, also one that leaves the run's process group, so `vigil status -v` can name a
    process an earlier run left running (leftovers.py)."""
    env = dict(os.environ)
    env.pop("VIGIL_RUN", None)  # a check started from inside another run is not that run
    env["VIGIL_PROJECT"], env["VIGIL_JOB"], env["VIGIL_TRIGGER"] = spec["project"], spec["job"], trigger
    if run:
        env["VIGIL_RUN"] = f"{spec['project']}/{spec['job']}/{run}"
    return env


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


def _asleep_cause(spec: dict) -> str:
    """The CAUSES key of a run skipped in a background wake: an interval job runs again at its next interval, a
    calendar job at its next slot (vigil does not catch a missed slot up). A one-off is never skipped so: it has no
    next slot."""
    return "asleep" if (spec.get("schedule") or {}).get("every_s") is not None else "asleep_slot"


def _run_locked(spec: dict, trigger: str, jdir: Path) -> int:
    from vigil import backend

    project, job = spec["project"], spec["job"]
    # read before anything starts: launchd fires interval jobs in a dark wake, often before the network is up
    asleep = backend.dark_wake()
    start = state.now()
    log_path = _new_log(jdir, start, trigger)
    logdir = log_path.parent
    env = _run_env(spec, trigger, run=log_path.stem)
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
            current_start=state.iso(start), run_id=log_path.stem,
        )

        stopping: list[int] = []

        def on_signal(signum, _frame):
            # once: a second signal while the group is being ended (launchd repeats its SIGTERM) must not escape the
            # handler below and lose the run's record
            if not stopping:
                stopping.append(signum)
                raise _Stop(signum)

        old = {s: signal.signal(s, on_signal) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
        result, code, error = "ok", 0, None
        try:
            code = proc.wait(timeout=timeout)
            result = "ok" if code == 0 else "failed"
        except subprocess.TimeoutExpired:
            stopping.append(0)  # already ending it: a signal now changes nothing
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
    extra = {"kind": "script"}
    once = bool((spec.get("schedule") or {}).get("once_at"))  # no next slot: its failure stays a failure
    if asleep and result in ("failed", "timeout") and needs is None and not once:
        # started in a background wake and failed: no failure of the job's, so a skip that leaves the failure count and
        # the late rule's clock where they were (a job that never gets a run done still turns late)
        cause = _asleep_cause(spec)
        with private_open(log_path, "a") as log:
            log.write(f"# vigil: {CAUSES[cause]}; recorded as skipped, not as {result}\n")
        extra["cause"], extra["failed_exit"] = cause, code  # the exit stays in the run record and the log
        result, code, error = "skipped", 0, CAUSES[cause]
    return _finish(project, job, start, log_path, result, code, trigger, error=error, extra=extra,
                   healthy_after_s=healthy_life_s(spec), needs=needs)


def _refused(error: str, needs: str | None, hold: str | None) -> Exception:
    """A start refused before the session starts, as the AgentError the run records, with its holds.CAUSES key."""
    from vigil import agent

    e = agent.AgentError(error, needs=needs)
    e.hold = hold
    return e


def _judge_files(spec: dict, typed: bool, log, extra: dict) -> tuple[dict, dict]:
    """The judgment of an agent session's brief and the folder's Claude files as they are at the moment it starts
    (`agent.drift_verdict`), for every start: a fire's, and a kept session's after it waited (its wake from sleep,
    its back-off). Records a committed change the verdict lets go on, writes the drift lines, and raises the refusal
    (`_refused`) for drift the gate has not seen. Returns (the spec as recorded, the spec the session starts with:
    without the folder's local settings when they changed since apply)."""
    from vigil import agent

    verdict = (agent.drift_verdict(spec, typed=typed)  # status shows a scheduled run's
               or {"drift": [], "tolerated": None, "refused": False})
    drift, tolerated, refused = verdict["drift"], verdict["tolerated"], verdict["refused"]
    project, job = spec["project"], spec["job"]
    if verdict.get("record") and not refused:
        # a commit clears it: what the tick would record quietly for the folder is recorded here, once the verdict
        # lets the run go on (a refused run leaves the recording as it was)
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
    if refused:
        raise _refused("; ".join(drift + verdict.get("why", [])) + f": the apply gate has not seen this; run "
                       f"`vigil apply` in {spec['root']}", "apply", _drift_hold(drift))
    if tolerated:
        # only a local settings file, or (in auto) skills or commands that pass the strict rule: nothing in
        # them runs a command, so the run goes ahead, without the local file, and says so
        extra["unapproved"] = agent.describe_tolerated(tolerated, spec["root"], spec)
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
        log.write(f"# vigil: left out {agent.local_left_out_words(spec)}; approve them with `vigil apply` in "
                  f"{spec['root']}\n")
        run_spec = dict(spec, agent=dict(spec["agent"], setting_sources="user,project"))
    return spec, run_spec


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

    def stop_started() -> None:
        """Stop the session this run started, once; when Claude does not stop it, the next run tries again."""
        if not info.get("claude_id") or "session_id" in extra:
            return
        extra["session_id"] = info["claude_id"]
        try:
            stopped, said = agent.stop_session(info["claude_id"], env, spec)
        except Exception as e:  # an error here must neither lose the record nor clear the flag
            stopped, said = 1, f"unexpected {type(e).__name__}: {e}"
        if stopped == 0:
            log.write(f"# session {info['claude_id']} stopped; its conversation stays: claude attach {info['claude_id']}\n")
        else:
            log.write(f"# vigil: could not stop session {info['claude_id']}: {said or 'exit ' + str(stopped)}; "
                      "the next run tries again\n")
            extra["session_unstopped"] = True
    extra: dict = {"kind": "agent", "profile": account, "model": spec["agent"].get("model")}
    result, code, error, needs, hold = "failed", 1, None, None, None
    with private_open(log_path, "w") as log:
        log.write(f"# vigil {project}/{job} (agent) trigger={trigger} start={state.iso(start)}\n# cwd={spec['cwd']}\n")
        run_spec = spec
        try:
            spec, run_spec = _judge_files(spec, trigger == "manual", log, extra)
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
            if agent.kept(spec):  # one interactive session held for `vigil attach` (holder.py)
                result, code, error = _hold_kept(spec, run_spec, env, log, trigger, start, stop_flag, extra)
            else:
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
                stop_started()
                if info.get("session_uuid"):
                    tpath = claudefiles.transcript_path(info["profile"], spec["cwd"], info["session_uuid"])
                    state.update_heartbeat(project, job, transcript=str(tpath))  # the session may have moved (worktree)
                    extra["session_uuid"] = info["session_uuid"]
                    if run_spec is not spec and result != "ok":  # the changed local file was left out of this run
                        blocked = bool(error and error.startswith("blocked on a prompt"))
                        rules = agent.local_allows(spec["cwd"], claudefiles.denied_tools(tpath), blocked)
                        if rules:
                            # a rule may hold a credential or line breaks and the reason reaches the board and Tell: count them
                            note = (f"it may have needed the folder's unapproved local settings, which allow {len(rules)} "
                                    f"rule{'s' if len(rules) != 1 else ''}; `vigil apply` in {spec['root']} shows and approves them")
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
            hold = getattr(e, "hold", None) or hold  # a refusal of `_judge_files` or a kept session's re-judgment
            hold = hold if needs in ("apply", "trust") else None  # only the refusals set above wait for a person
            log.write(f"# vigil: {error}\n")
            result, code = "failed", 1
            stop_started()
        except Exception as e:  # backstop: no later step may lose the run's record
            error = " ".join(f"unexpected {type(e).__name__}: {e}".split())[:300]
            log.write(f"# vigil: {error}\n")
            result, code = "failed", 1
            stop_started()  # a session started before the error must not run on unstopped
        finally:
            for s, h in old.items():
                signal.signal(s, h)
        log.write(f"\n# vigil: result={result} exit={code} duration={(state.now() - start).total_seconds():.1f}s"
                  + (f"; {extra['unapproved']}" if extra.get("unapproved") else "") + "\n")
    _prune_logs(log_path.parent)
    if result == "failed" and "cause" not in extra:
        extra["cause"] = cause_of(error)
    return _finish(project, job, start, log_path, result, code, trigger, error=error, extra=extra, needs=needs,
                   hold=hold if result == "failed" else None, healthy_after_s=healthy_life_s(spec))


# a kept session that failed to start, or started and left nothing in its conversation, this many times in a row waits
# KEPT_BACKOFF_S after the last such start before it starts again; a start that worked never counts
KEPT_START_CAP = 5
KEPT_BACKOFF_S = 30 * 60
KEPT_FILE = "kept.json"


def kept_session_uuid(project: str, job: str, create: bool = False) -> str | None:
    """The id of the one conversation a kept session resumes, chosen by vigil at its first start and kept in the job's
    state; a value that is not a uuid (edited by hand) is never passed to claude."""
    import uuid

    path = state.job_dir(project, job) / KEPT_FILE
    sid = (state.read_json(path) or {}).get("session_uuid")
    try:
        sid = str(uuid.UUID(sid)) if isinstance(sid, str) else None
    except ValueError:
        sid = None
    if sid is None and create:
        sid = str(uuid.uuid4())
        # its sleep and wake (wake.py) share the file: kept as they are
        state.write_json(path, {**(state.read_json(path) or {}), "session_uuid": sid, "created": state.iso(state.now())})
    return sid


def _kept_backoff(spec: dict, trigger: str, stop_flag: list, waited: list | None = None) -> bool:
    """After KEPT_START_CAP failed or empty starts in a row, wait until KEPT_BACKOFF_S has passed since the last one;
    False when a stop came while waiting. A manual `vigil run` does not wait. `waited` gets True when it waited."""
    project, job = spec["project"], spec["job"]
    hb = state.read_heartbeat(project, job)
    last = state.parse_iso(hb.get("last_end"))
    if trigger == "manual" or _int_or_zero(hb.get("consecutive_failures")) < KEPT_START_CAP or last is None:
        return True
    until = last + dt.timedelta(seconds=KEPT_BACKOFF_S)
    if state.now() >= until:
        return True
    if waited is not None:
        waited.append(True)
    state.update_heartbeat(project, job, state="running", pid=None, pid_start=None, wrapper_pid=os.getpid(),
                           wrapper_start=_proc_start(os.getpid()), agent_state="kept-waiting")
    while state.now() < until:
        if stop_flag:
            return False
        time.sleep(min(1.0, max(0.0, (until - state.now()).total_seconds())))
    return not stop_flag


def _kept_changed(wait: tuple[str, str]) -> str:
    """" as it is now (what changed)" when a kept yes was given for the session as it was before a change, else ""."""
    why = wait[1]
    if wait[0] == "session" and why.startswith("its yes covered another session ("):
        return " as it is now (" + why[len("its yes covered another session ("):].split("): a kept session", 1)[0] + ")"
    return ""


def _start_refusal(spec: dict, typed: bool, log, extra: dict) -> tuple[dict, dict]:
    """A kept session that waited (asleep until its wake, or in its back-off) is judged again before it starts, by
    the same judges a fresh fire asks: `_prestart_refusal` (spec, undo, moved folders, the folder hold, programs,
    vigil's interpreter, consent), its kept yes, and the folder's files (`_judge_files`). Raises the refusal; returns
    (the spec as recorded, the spec the session starts with)."""
    from vigil import gate

    refusal, spec = _prestart_refusal(spec)  # the spec its fire checked against the record store (`run_installed`)
    if refusal:
        raise _refused(refusal["error"], refusal.get("needs"), refusal.get("hold"))
    if not (verdict := gate.check("kept", spec=spec, tty=False)):
        wait = (verdict.what, verdict.why)
        raise _refused(f"no yes is recorded for this kept session{_kept_changed(wait)}; `vigil apply` in "
                       f"{spec['root']} on a terminal asks for it", "apply", "held_change")
    return _judge_files(spec, typed, log, extra)


def _hold_kept(spec: dict, run_spec: dict, env: dict, log, trigger: str, start, stop_flag: list,
               extra: dict) -> tuple[str, int, str | None]:
    """One life of a kept session: resume its conversation (or start it, the first time), hold it on a terminal until
    it exits or the wrapper is stopped, and say how it went from data only: its exit code and whether its transcript
    grew. A start that failed (a non-zero exit) or was empty (the transcript did not grow) counts toward the start cap.
    `spec` as recorded, `run_spec` as judged when the wrapper started; a session that waited before its start is
    judged again (`_start_refusal`), and a wake the judges refuse leaves it asleep."""
    from vigil import agent, holder

    project, job = spec["project"], spec["job"]
    account = spec["agent"].get("account", "default")
    problem = agent.check_profile(account)
    if problem:
        raise agent.AgentError(problem, needs="login" if "never logged in" in problem else None)
    from vigil import gate

    if not (verdict := gate.check("kept", spec=spec, tty=False)):  # only its own yes record starts it, never a fire
        wait = (verdict.what, verdict.why)
        raise agent.AgentError(f"no yes is recorded for this kept session{_kept_changed(wait)}; `vigil apply` in "
                               f"{spec['root']} on a terminal asks for it", needs="apply")
    from vigil import wake

    while True:
        since = wake.asleep_since(project, job)
        waited = [True] if since and trigger != "manual" else []  # a scheduled start of a sleeping session waits
        started_by = wake.wait_asleep(spec, trigger, stop_flag, log, _proc_start)  # a sleeping session waits for its wake
        if started_by is None:
            log.write(f"# vigil: stopped by signal {stop_flag[0]} while asleep\n")
            return "stopped", EXIT_STOPPED, None
        extra["started_by"] = started_by
        if not _kept_backoff(spec, trigger, stop_flag, waited):
            return "stopped", EXIT_STOPPED, None
        if not waited:
            break  # no wait: the judgment of the wrapper's start holds
        # what changed while it waited is judged now, as a fresh fire would judge it
        try:
            spec, run_spec = _start_refusal(spec, trigger == "manual" or started_by == "person", log, extra)
            break
        except agent.AgentError as e:
            if not since or started_by not in ("mail", "person", "session"):
                raise
            wake.refuse_wake(project, job, since, started_by, str(e))
            log.write(f"# vigil: woken by {started_by}, not started: {e}; it sleeps on\n")
            log.flush()
    spec = run_spec  # the session starts with what the judgment let through (its local settings left out or not)
    sid = kept_session_uuid(project, job, create=True)
    tpath = claudefiles.transcript_path(account, spec["cwd"], sid)
    resume = tpath.is_file()
    before = tpath.stat().st_size if resume else 0
    prompt = None
    if not resume:
        axos, note = claudefiles.axos_installed(account)
        if note:
            log.write(f"# vigil: {note}\n")
        prompt = agent.build_prompt(spec, trigger, axos, kept=True)
        log.write("# prompt:\n" + "".join(f"#   {line}\n" for line in prompt.splitlines()))
    argv = agent.kept_argv(spec, sid, resume, prompt)
    env = dict(env)
    env.setdefault("TERM", "xterm-256color")  # launchd gives none, and the session draws a full screen
    log.write(f"# profile={account} session {sid} {'resumed' if resume else 'started'}"
              + ("; Remote Control on" if spec["agent"].get("remote") else "")
              + f"; join it with: {agent.attach_command(spec)}\n")
    log.flush()

    def on_start(pid: int) -> None:
        state.update_heartbeat(project, job, state="running", pid=pid, pid_start=_proc_start(pid),
                               wrapper_pid=os.getpid(), wrapper_start=_proc_start(os.getpid()),
                               current_start=state.iso(start), session_id=None, session_uuid=sid,
                               transcript=str(tpath), profile=account, role=spec["agent"].get("role"),
                               agent_state="kept", since=state.iso(state.now()), started_by=started_by,
                               wake_refused=None)

    sock = holder.socket_path(project, job)
    with contextlib.suppress(OSError):  # a job folder an older vigil made readable: the socket's folder is 0700
        if sock.parent.stat().st_uid == os.getuid():
            sock.parent.chmod(0o700)
    sleepy, slept = wake.idle_watch(spec, sid, time.time()), []

    def should_stop() -> bool:
        if stop_flag:
            return True
        if sleepy():  # no new turn for its sleep_after: ended cleanly, and it sleeps until a wake
            slept.append(True)
            return True
        return False

    try:
        code = holder.serve(argv, spec["cwd"], env, sock, should_stop, on_start, log)
    except (holder.HolderError, OSError) as e:
        raise agent.AgentError(f"the kept session could not be held: {e}") from None
    extra["session_uuid"] = sid
    now_path = claudefiles.transcript_path(account, spec["cwd"], sid)  # it may have moved into a worktree
    grew = now_path.is_file() and now_path.stat().st_size > (before if now_path == tpath else 0)
    log.write(f"# session {sid} exited {code}" + ("" if grew else "; its conversation did not grow") + "\n")
    if slept and not stop_flag:
        wake.fall_asleep(project, job)
        log.write(f"# vigil: no new turn for {wake.sleep_after_s(spec)}s: the session was ended and sleeps until its "
                  f"wake check finds mail or `vigil run {project}/{job}`\n")
        return "ok", 0, None
    if stop_flag:
        log.write(f"# vigil: stopped by signal {stop_flag[0]}\n")
        return "stopped", EXIT_STOPPED, None
    if code != 0:
        return "failed", code, f"the kept session exited {code}"
    if not grew:
        return "failed", 1, "the kept session ended with nothing new in its conversation (an empty start)"
    return "ok", 0, None


KEEPALIVE_HEALTHY_FLOOR_S = 60

# the two feed jobs write no run record for an ok run, only for one that did not end ok; their heartbeat is written as for every job
QUIET_OK = frozenset({(RESERVED_PROJECT, "board-feed"), (RESERVED_PROJECT, "fleet-feed")})


def healthy_life_s(spec: dict) -> float | None:
    """For a keepalive job: how long a run must have lived to count as healthy, its restart delay but at least a
    minute (launchd's default delay is 10 s, too short to tell a life from a crash loop). None for any other job."""
    if not (spec.get("schedule") or {}).get("keepalive"):
        return None
    return max(float(spec.get("restart_delay_s") or 0), KEEPALIVE_HEALTHY_FLOOR_S)


def _kept(spec: dict) -> bool:
    from vigil import agent

    return agent.kept(spec)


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
        run_id=None,
        last_start=state.iso(start),
        last_end=state.iso(end),
        last_duration_s=round((end - start).total_seconds(), 1),
        last_exit=code,
        last_result=result,
        last_trigger=trigger,
        last_log=str(log_path),
        last_error=error,
        last_needs=known_needs(needs) if result == "failed" else None,
        last_cause=known_cause((extra or {}).get("cause")) if result in ("failed", "skipped") else None,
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
    # the late rule's clock (status): the end of every fire but a run skipped in a background wake, which keeps the one
    # before it (None when there was none), so a job whose every run lands in a background wake still turns late
    fields["last_fire_end"] = (hb.get("last_fire_end", hb.get("last_end")) if extra.get("cause") in ASLEEP
                               else state.iso(end))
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
    """Stop a running job: signal the wrapper, which stops the run's process group and records 'stopped'. A
    long-lived job is also taken out of launchd, which would otherwise start it again within its restart delay, and
    recorded stopped (`config.record_stopped`: by the person, by the gate's terminal answer, or by a session): the tick
    never reloads it, and `vigil start` or a terminal `vigil apply` brings it back. vigil's own jobs are not recorded:
    `vigil sync on`, `vigil board connect` or `vigil fleet connect` brings them back."""
    if long_lived(spec["schedule"]):
        from vigil import backend, config, gate

        name = f"{spec['project']}/{spec['job']}"
        rec = None if spec.get("builtin") else config.record_stopped(
            name, spec.get("root"), "person" if gate.at_terminal() else "session")
        gone = backend.unload(spec["label"])
        back = f"stopped until `vigil start {name}`" if rec else "`vigil apply` brings it back"
        return _stop_wrapper(spec) + (f"; taken out of {backend.name()}, which would restart it; {back}"
                                      if gone else f"; {backend.name()} still holds it and will restart it")
    return _stop_wrapper(spec)


def restart_job(spec: dict) -> str:
    """`vigil restart`: end the run's own process tree (the wrapper and its process group, no marker sweep) and leave
    the job installed and loaded, so launchd starts it again within its restart delay, as the installed spec says."""
    return _stop_wrapper(spec) + "; launchd starts it again within its restart delay"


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


def _stop_kept_leftover(spec: dict, hb: dict) -> str | None:
    """A kept session's holder died (kill -9): its `claude` loses its terminal and normally ends with it, but one that
    did not is stopped here. Only the recorded pid, and only while it is that process, leads its own group, has the dead
    holder or launchd as its parent, and its command line names this job's conversation id. None: nothing recorded."""
    from vigil import backend

    pid, wpid = hb.get("pid"), hb.get("wrapper_pid")
    sid = kept_session_uuid(spec["project"], spec["job"])
    if not pid or not sid:
        return None
    if not _same_process(pid, hb.get("pid_start")) or not _leads_group(pid):
        return "its kept session had ended with it"
    try:
        res = subprocess.run([backend.system_tool("ps"), "-ww", "-o", "ppid=,command=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return f"could not check its kept session's process {pid}"
    ppid, _, cmd = res.stdout.strip().partition(" ")
    words = cmd.split()
    if not ppid.isdigit() or int(ppid) not in (1, wpid) or not any(
            a in ("--session-id", "--resume") and b == sid for a, b in zip(words, words[1:])):
        return f"left process {pid} alone: it is not this job's kept session"
    _kill_group(pid, signal.SIGTERM)
    for _ in range(int(KILL_GRACE_S / 0.2)):
        if not _alive(pid):
            break
        time.sleep(0.2)
    else:
        _kill_group(pid, signal.SIGKILL)
    return f"stopped its kept session's process {pid}"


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
            what = _stop_kept_leftover(spec, hb) if _kept(spec) else _stop_agent_leftovers(spec, hb)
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
    is the job's `run` as apply recorded it (a script started through its #! line
    shows its interpreter first)."""
    from vigil import backend
    from vigil.jobfile import resolve_program

    if not _same_process(pid, start):
        return False
    try:
        res = subprocess.run([backend.system_tool("ps"), "-ww", "-o", "ppid=,command=", "-p", str(pid)], capture_output=True, text=True,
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
    return _runs_command(words, resolve_program(spec.get("run") or []))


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
