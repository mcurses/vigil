"""A kept session's sleep and wake, without a process of its own.

Sleep: a kept session with `sleep_after` whose conversation has not grown that long is ended cleanly by its wrapper
(`idle_watch`), which records it asleep in the job's kept.json. The wrapper launchd starts next does not start the
session again by itself: it waits (`wait_asleep`) until a wake request appears or it is stopped.

Wake: the tick (`sync.run_once`) runs each distinct `wake_check` of the sleeping sessions once (`wake_pass`): exit 0
says messages wait, 1 says none, anything else is an error. On 0 the job is woken, by "mail", unless the start gate
refuses it: at least WAKE_PAUSE_S between two such starts, at most WAKE_CAP_PER_DAY in a day, and the profile's usage
under WAKE_MAX_USAGE percent. A person wakes it with `vigil run` ("person"). The check's output is never read: no
message content passes through vigil. Every check, wake and refusal is a line in the job's wake.log.
The waiting wrapper judges the start again when woken, as a fresh fire would (`runner._start_refusal`: the folder's
Claude files and brief, programs, consent, undo, moved folders, a waiting pull); a refused wake sleeps on.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import os
import subprocess
import time

from vigil import state

KEPT_FILE = "kept.json"
WAKE_LOG = "wake.log"
WAKE_CHECK_TIMEOUT_S = 20
WAKE_PAUSE_S = 10 * 60
WAKE_CAP_PER_DAY = 6
WAKE_MAX_USAGE = 90.0  # a kept session takes no max_usage of its own; a wake by mail is gated at this
IDLE_POLL_S = 30.0  # how often a held session's conversation is looked at for its sleep
ASLEEP_POLL_S = 2.0  # how often a sleeping session's wrapper looks for a wake request


def _path(project: str, job: str):
    return state.job_dir(project, job) / KEPT_FILE


@contextlib.contextmanager
def _locked(project: str, job: str):
    jdir = state.ensure_dir(state.job_dir(project, job))
    with state.private_open(jdir / "kept.lock", "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def read(project: str, job: str) -> dict:
    return state.read_json(_path(project, job)) or {}


def _update(project: str, job: str, change) -> dict:
    with _locked(project, job):
        data = read(project, job)
        change(data)
        state.write_json(_path(project, job), data)
        return data


def sleep_after_s(spec: dict) -> int:
    v = (spec.get("agent") or {}).get("sleep_after_s")
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else 0


def asleep_since(project: str, job: str) -> str | None:
    v = read(project, job).get("asleep_since")
    return v if isinstance(v, str) else None


def log_line(project: str, job: str, text: str) -> None:
    """One line in the job's wake.log; a log that cannot be written never stops a check or a wake."""
    try:
        state.ensure_dir(state.job_dir(project, job))
        with state.private_open(state.job_dir(project, job) / WAKE_LOG, "a") as f:
            f.write(f"{state.iso(state.now())} {text}\n")
    except OSError:
        pass


def fall_asleep(project: str, job: str) -> None:
    def change(d):
        d["asleep_since"] = state.iso(state.now())
        d.pop("wake", None)
    _update(project, job, change)
    log_line(project, job, "asleep: no new turn for its sleep_after; the session was ended")


# who may wake a sleeping session: its wake check ("mail"), a person's `vigil run` on a terminal ("person"), and a
# `vigil run` off a terminal that the gate let through ("session"), which starts it as a fire does
WAKERS = ("mail", "person", "session")


def request_wake(project: str, job: str, by: str) -> bool:
    """Ask the sleeping session's wrapper to start it; False when it does not sleep."""
    woke = []

    def change(d):
        if d.get("asleep_since"):
            d["wake"] = {"by": by, "at": state.iso(state.now())}
            if by == "mail":
                d["wakes"] = _recent(d.get("wakes"), state.now()) + [state.iso(state.now())]
            woke.append(True)
    _update(project, job, change)
    if woke:
        log_line(project, job, f"woken by {by}")
    return bool(woke)


def take_wake(project: str, job: str) -> str | None:
    """Who asked to wake it ("mail", "person"), and it no longer sleeps; None when nobody asked."""
    taken = []

    def change(d):
        w = d.get("wake")
        if isinstance(w, dict) and w.get("by") in WAKERS:
            taken.append(w["by"])
            d.pop("wake", None)
            d.pop("asleep_since", None)
    _update(project, job, change)
    return taken[0] if taken else None


def refuse_wake(project: str, job: str, since: str, by: str, why: str) -> None:
    """A wake the start's judges refused (`runner._start_refusal`): the session sleeps on, asleep since it was, and the
    reason is in its wake.log and its heartbeat, which `vigil status` reads."""
    why = why[:600]

    def change(d):
        d["asleep_since"] = since
        d.pop("wake", None)
        d["wake_refused"] = {"by": by, "at": state.iso(state.now()), "why": why}
    _update(project, job, change)
    log_line(project, job, f"woken by {by}, not started: {why}; it sleeps on")
    state.update_heartbeat(project, job, wake_refused=why)


def wake_now(project: str, job: str) -> None:
    """A person's start while no wrapper waits: it no longer sleeps."""
    def change(d):
        d.pop("wake", None)
        d.pop("asleep_since", None)
    _update(project, job, change)


def _recent(wakes, now: dt.datetime) -> list[str]:
    out = []
    for w in wakes if isinstance(wakes, list) else []:
        try:
            t = state.parse_iso(w)
        except (TypeError, ValueError):
            continue
        if t and (now - t).total_seconds() < 86400:
            out.append(w)
    return out


def idle_watch(spec: dict, session_uuid: str, life_start: float):
    """A function the holder asks every quarter second: True once the session's conversation has not grown for its
    sleep_after (its transcript's last change, or the life's start when later). Looked at every IDLE_POLL_S."""
    from vigil import claudefiles

    limit = sleep_after_s(spec)
    if not limit:
        return lambda: False
    account = (spec.get("agent") or {}).get("account", "default")
    last = [0.0]

    def sleepy() -> bool:
        now = time.time()
        if now - last[0] < min(IDLE_POLL_S, limit):
            return False
        last[0] = now
        try:
            changed = claudefiles.transcript_path(account, spec["cwd"], session_uuid).stat().st_mtime
        except OSError:
            changed = 0.0
        return now - max(changed, life_start) >= limit
    return sleepy


def wait_asleep(spec: dict, trigger: str, stop_flag: list, log, proc_start) -> str | None:
    """Before a kept session's life: who starts it. Not asleep: "person" for a typed `vigil run`, else "keepalive".
    Asleep: a typed run wakes it ("person"); a scheduled start waits, without starting it, for a wake request (its
    "mail" or "person") and returns None when a stop came first."""
    project, job = spec["project"], spec["job"]
    since = asleep_since(project, job)
    if not since:
        return "person" if trigger == "manual" else "keepalive"
    if trigger == "manual":
        wake_now(project, job)
        log_line(project, job, "woken by person")
        log.write("# vigil: woken by a person's `vigil run`\n")
        return "person"
    state.update_heartbeat(project, job, state="running", pid=None, pid_start=None, wrapper_pid=os.getpid(),
                           wrapper_start=proc_start(os.getpid()), agent_state="asleep", since=since)
    log.write(f"# vigil: asleep since {since}; waits for its wake check or `vigil run {project}/{job}`\n")
    log.flush()
    next_look = 0.0
    while not stop_flag:
        if time.monotonic() >= next_look:
            by = take_wake(project, job)
            if by:
                log.write(f"# vigil: woken by {by}\n")
                log.flush()
                return by
            next_look = time.monotonic() + ASLEEP_POLL_S
        time.sleep(min(0.25, ASLEEP_POLL_S))
    return None


# --- the tick's pass --------------------------------------------------------------------------------------------------

def _usage(spec: dict) -> tuple[bool, str]:
    """The profile's usage gate at WAKE_MAX_USAGE, as a run's."""
    from vigil import agent, claudefiles
    from vigil.runner import _session_env

    account = spec["agent"].get("account", "default")
    env = agent.profile_env(account, _session_env())
    return agent.usage_gate(account, WAKE_MAX_USAGE, env,
                            model=spec["agent"].get("model") or claudefiles.profile_model(account)[0])


def gate(spec: dict, now: dt.datetime | None = None) -> str | None:
    """Why a wake by mail may not start the session now, or None."""
    now = now or state.now()
    wakes = _recent(read(spec["project"], spec["job"]).get("wakes"), now)
    if wakes:
        last = state.parse_iso(wakes[-1])
        if last and (now - last).total_seconds() < WAKE_PAUSE_S:
            return f"its last wake was {int((now - last).total_seconds() // 60)} min ago (a pause of {WAKE_PAUSE_S // 60} min)"
    if len(wakes) >= WAKE_CAP_PER_DAY:
        return f"{len(wakes)} wakes in the last day (at most {WAKE_CAP_PER_DAY})"
    go, why = _usage(spec)
    return None if go else why


def _check(argv: list[str], cwd: str, env: dict) -> int:
    """The wake check's exit code; 124 on a timeout, 127 when it cannot start. Its output is never read."""
    from vigil.runner import KILL_GRACE_S, _terminate

    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return 127
    try:
        return proc.wait(timeout=WAKE_CHECK_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        _terminate(proc)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=KILL_GRACE_S)
        return 124


def sleeping(specs: list[dict] | None = None) -> list[dict]:
    """The installed kept sessions with a wake check that sleep now; what holds one is `wake_pass`'s to say."""
    from vigil import agent

    out = []
    for spec in state.installed_specs() if specs is None else specs:
        if agent.kept(spec) and spec.get("wake_check") and asleep_since(spec["project"], spec["job"]):
            out.append(spec)
    return out


def off_terminal_allow(spec: dict) -> str | None:
    """Why an on-call job added off a terminal may not run its wake check: its program was never allowed on a terminal,
    or changed since; None when allowed, or when the job's yes was given on a terminal (or before vigil recorded how)."""
    from vigil import gate, oncall

    if not oncall.is_oncall(spec):
        return None
    verdict = gate.check("wake", spec=spec, tty=False)  # a fire or the tick: never a person
    return None if verdict else verdict.why


def refusal(spec: dict) -> str | None:
    """Why the tick may not run this session's wake check now, or None: every reason a run of the job is refused
    before it starts (`runner.installed_prestart_refusal`: a spec.json vigil did not write, `vigil undo`, moved folders, a pull
    that waits, a changed program, vigil's interpreter, consent), the kept session's own yes as its start asks it
    (`gate.check("kept")`), the folder's files as its start would judge them (`agent.drift_verdict`), and a
    script of the check that apply did not record (installed by a vigil that recorded only the root's files: an
    on-call job's check lies in the person's folder). For an on-call job whose yes was given off a terminal (by an
    older `vigil oncall add --yes`): the program the check starts is one a person allowed on a terminal and its file
    is unchanged since (`config.wake_allow_verdict`), checked again before every run."""
    from vigil.jobfile import program_shas
    from vigil.runner import installed_prestart_refusal

    from vigil import gate

    refused, _ = installed_prestart_refusal(spec)  # first: a spec vigil did not write is judged by nothing it says
    if refused:
        return refused["error"]
    kept = gate.check("kept", spec=spec, tty=False)  # its start would ask the same: no yes, no wake command
    if not kept:
        return f"no yes is recorded for this kept session; `vigil apply` in {spec['root']} on a terminal asks for it"
    off = off_terminal_allow(spec)
    if off:
        return off
    from vigil import agent

    verdict = agent.drift_verdict(spec) or {}
    if verdict.get("refused"):  # the session's start would refuse the folder's files as they are now
        return "; ".join(verdict.get("drift", []) + verdict.get("why", [])) + \
            f": the apply gate has not seen this; run `vigil apply` in {spec['root']}"
    recorded = spec.get("programs") or {}
    missing = [f for f in program_shas(None, None, spec.get("cwd") or spec["root"], spec["root"], spec["wake_check"])
               if f not in recorded]
    if missing:
        from vigil.sync import how_to_record

        return (f"its wake check runs {', '.join(missing)}, which apply did not record; vigil does not run it until "
                f"it is recorded: {how_to_record(spec['root'])}")
    return None


def wake_pass(now: dt.datetime | None = None) -> list[str]:
    """The tick's look at the sleeping sessions: each distinct wake check runs once, and each session whose check
    found mail is woken when the gate lets it. A check runs only where a run of its job would start (`refusal`).
    Returns one line per job that was checked."""
    from vigil.runner import _run_env

    now = now or state.now()
    results: dict = {}
    lines = []
    for spec in sleeping():
        project, job = spec["project"], spec["job"]
        held = refusal(spec)  # only what apply saw runs, and only where a run would: the same refusals
        if held:
            log_line(project, job, f"wake check not run: {held}")
            lines.append(f"{project}/{job}: wake check held: {held}")
            continue
        key = (tuple(spec["wake_check"]), spec["cwd"])
        if key not in results:
            results[key] = _check(list(spec["wake_check"]), spec["cwd"], _run_env(spec, "wake"))
        code = results[key]
        name = f"{project}/{job}"
        if code == 1:
            log_line(project, job, "wake check: no mail")
            lines.append(f"{name}: no mail")
            continue
        if code != 0:
            what = ("timed out" if code == 124 else "could not start" if code == 127 else f"exited {code}")
            log_line(project, job, f"wake check failed: {what}")
            lines.append(f"{name}: wake check {what}")
            continue
        why = gate(spec, now)
        if why:
            log_line(project, job, f"wake check: mail waits; not woken: {why}")
            lines.append(f"{name}: mail waits, not woken: {why}")
            continue
        request_wake(project, job, "mail")
        lines.append(f"{name}: woken by mail")
    return lines
