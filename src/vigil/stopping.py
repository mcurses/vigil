"""Ending the processes a job's runs started, at `vigil stop <job>` and when an apply or the tick removes the job.

What counts as the job's process (`owned`): one that carries the job's marker (VIGIL_PROJECT and VIGIL_JOB, read by
leftovers.read from one `ps -E`), runs as this user (its effective uid), and started no earlier than the run its
marker names (VIGIL_RUN, looked up in vigil's run records; a process without one gets the job's earliest recorded run,
leftovers.run_start), and, when that run has ended, no later than its end. A process whose run no record names is not
the job's. One that started after its run ended carries the marker only because it started inside something the run
left running (a server's later children): it is `spared`, listed and never ended. Its identity is its pid with the start
time ps reports (lstart): every signal goes to a pid whose start time was read again just before, and still matches.

Ending (`end`): SIGTERM to each, then, after GRACE_S, SIGKILL to each that still runs with the same pid and start
time. Never by name or pattern. One line per pid in the job's log. A job with leaves_running = true has its processes
listed, never ended. Nothing else ends them: not apply replacing the job, not launchd restarting a keepalive.

The marker is for listing and ending only. It is in each process's own environment, which anything running as this
user can set, so no consent, trust or record decision may read it (tests: MarkerReadersTests).

Limits: macOS hides the environment of its own programs (sh, zsh, bash, sleep), so such a process is not seen unless
it is in the run's process group, which the run's own stop ends as before; an agent job's session carries no marker."""

from __future__ import annotations

import datetime as dt
import os
import signal
import subprocess
import time

from vigil import config, leftovers, state

KILL_ENV = "VIGIL_KILL"  # a test sandbox's stand-in for kill(1), as leftovers.PS_ENV for ps; refused outside one
GRACE_S = 10  # runner.KILL_GRACE_S: the time a run's own stop gives its process group
SLACK_S = leftovers.SLACK_S
LOG_COMMAND = 120
HIDDEN = "processes that hide their environment (macOS's own programs, such as sh, zsh, bash and sleep) are not seen"
LEAVES = "leaves_running = true"


def _identities(pids: list[int]) -> dict[int, dict] | None:
    """pid -> {uid, lstart, started, command} for those of these pids that run now, without their environment. None
    when ps could not be run."""
    if not pids:
        return {}
    out = leftovers._ps(["-ww", "-o", "pid=,uid=,lstart=,command=", "-p", ",".join(str(p) for p in pids)])
    if out is None:
        return None
    found = {}
    for line in out.splitlines():
        cols = line.split(None, 7)
        if len(cols) < 7 or not cols[0].isdigit() or not cols[1].isdigit():
            continue
        lstart = " ".join(cols[2:7])
        try:
            started = dt.datetime.strptime(lstart, "%a %b %d %H:%M:%S %Y").astimezone()
        except ValueError:
            continue
        found[int(cols[0])] = {"uid": int(cols[1]), "lstart": lstart, "started": started,
                               "command": (cols[7] if len(cols) > 7 else "")[:leftovers.COMMAND_KEPT]}
    return found


def owned(keys: list[tuple[str, str]], now: dt.datetime | None = None,
          seen: tuple[list[dict], str | None] | None = None) -> dict:
    """{"known": bool, "why": words when not known, "jobs": {(project, job): {"own": pid or None, "procs": [...]}}}.
    procs: the job's processes as the module docstring defines them, each {pid, pgid, run, lstart, started, command},
    oldest first; spared: the marked ones that started after their run ended, same shape, never ended; own: the running run's own script process (the heartbeat's pid, while it is that process), which
    the run's stop ends, in procs when it carries the marker. One ps -E for all (or `seen`, a leftovers.read()), and one
    ps for the start times of the marked ones."""
    from vigil import runner

    now = now or state.now()
    procs, why = seen if seen is not None else leftovers.read()
    jobs: dict[tuple[str, str], dict] = {}
    for key in keys:
        hb = state.read_heartbeat(*key)
        pid = hb.get("pid")
        own = pid if (hb.get("state") == "running" and isinstance(pid, int)
                      and runner._same_process(pid, hb.get("pid_start"))) else None
        jobs[key] = {"own": own, "procs": [], "spared": [], "hb": hb}
    if why:
        for j in jobs.values():
            j.pop("hb")
        return {"known": False, "why": why, "jobs": jobs}
    mine = [p for p in procs if (p["project"], p["job"]) in jobs]
    ids = _identities([p["pid"] for p in mine])
    if ids is None:
        for j in jobs.values():
            j.pop("hb")
        return {"known": False, "why": leftovers.NOT_KNOWN_PS, "jobs": jobs}
    runs: dict[tuple[str, str], list[dict]] = {}
    for p in mine:
        key = (p["project"], p["job"])
        ident = ids.get(p["pid"])
        if ident is None or ident["uid"] != os.getuid():
            continue  # gone since, or not running as this user
        if abs((ident["started"] - (now - dt.timedelta(seconds=p["age_s"]))).total_seconds()) > SLACK_S + 1:
            continue  # the pid is another process than the one whose environment was read
        start = leftovers.run_start(p["run"], jobs[key]["hb"], runs.setdefault(key, leftovers._runs(*key)))
        if start is None or ident["started"] < start - dt.timedelta(seconds=SLACK_S):
            continue  # no record names its run, or it is older than that run
        hb = jobs[key]["hb"]
        item = {"pid": p["pid"], "pgid": p["pgid"], "run": p["run"], "lstart": ident["lstart"],
                "started": state.iso(ident["started"]), "command": ident["command"]}
        current = hb.get("state") == "running" and p["run"] and p["run"] == hb.get("run_id")
        end = None if current else leftovers._run_end(p, ident["started"], hb, runs[key])
        if leftovers.after_run_end(ident["started"], end):
            jobs[key]["spared"].append(dict(item, why=leftovers.SPARED))
        else:
            jobs[key]["procs"].append(item)
    for j in jobs.values():
        j.pop("hb")
        for k in ("procs", "spared"):
            j[k].sort(key=lambda i: (i["started"], i["pid"]))
    return {"known": True, "why": None, "jobs": jobs}


def count(found: dict) -> int:
    """A job's live processes vigil can see: its run's own, and every process that is the job's by its marker."""
    pids = {p["pid"] for p in found["procs"]}
    return len(pids | ({found["own"]} if found["own"] else set()))


def others(found: dict) -> list[dict]:
    """The job's processes other than its running run's own: the ones its run's stop alone does not reach for sure."""
    return [p for p in found["procs"] if p["pid"] != found["own"]]


def _n(n: int) -> str:
    return f"{n} process{'es' if n != 1 else ''}"


def ends_words(found: dict, leaves: bool = False) -> str | None:
    """What a stop ends, before it does: "ends 13 processes: 1 its run's own, 12 started by it", when there is more than
    the job's own process. None otherwise."""
    rest, spared = len(others(found)), len(found.get("spared") or [])
    if not rest and not spared:
        return None
    if not rest:
        return f"ends no process beyond its run's own{_spared_words(spared)}"
    if leaves:
        return f"{_n(rest)} its runs started keep running ({LEAVES}): `vigil status -v` lists them"
    if found["own"]:
        return f"ends {_n(rest + 1)}: 1 its run's own, {rest} started by it" + _spared_words(spared)
    return f"ends {_n(rest)} its runs started" + _spared_words(spared)


def _spared_words(spared: int) -> str:
    return f"; spared {spared} that started after their run ended (listed, not ended)" if spared else ""


def _signal(pid: int, sig: signal.Signals) -> str | None:
    """Send one signal to one pid; None when sent, else why not. In a test sandbox, VIGIL_KILL names a stand-in
    (called as `<it> -TERM <pid>`); set outside a sandbox, nothing is sent at all."""
    fake = os.environ.get(KILL_ENV)
    if fake:
        if not config.sandboxed():
            return f"not sent: {KILL_ENV} is set outside a test sandbox"
        res = subprocess.run([fake, f"-{sig.name[3:]}", str(pid)], capture_output=True, text=True, timeout=20)
        return None if res.returncode == 0 else (res.stderr.strip() or f"exit {res.returncode}")
    try:
        os.kill(pid, sig)
    except ProcessLookupError:
        return "gone"
    except PermissionError:
        return "not permitted"
    return None


def _same(procs: list[dict]) -> list[dict] | None:
    """Those of these processes that run now with the pid and start time that were read; None when ps could not say."""
    ids = _identities([p["pid"] for p in procs])
    if ids is None:
        return None
    return [p for p in procs if p["pid"] in ids and ids[p["pid"]]["lstart"] == p["lstart"]
            and ids[p["pid"]]["uid"] == os.getuid()]


def end(procs: list[dict]) -> list[dict]:
    """SIGTERM to each of these processes that still is the process read, and SIGKILL after GRACE_S to each that still
    is. Returns each with its `result` ("gone", "term", "kill" or "error") and `outcome` in words."""
    out = {p["pid"]: dict(p) for p in procs}

    def put(p: dict, result: str, outcome: str) -> None:
        out[p["pid"]].update(result=result, outcome=outcome)

    termed = []
    now = _same(procs)
    if now is None:
        for p in procs:
            put(p, "error", "not signalled: ps could not be run to check it is still the process read")
        return [out[p["pid"]] for p in procs]
    alive = {p["pid"] for p in now}
    for p in procs:
        if p["pid"] not in alive:
            put(p, "gone", "ended before vigil signalled it")
        elif err := _signal(p["pid"], signal.SIGTERM):
            put(p, "error", f"SIGTERM {err}")
        else:
            termed.append(p)
    left, deadline = termed, time.monotonic() + GRACE_S
    while left and time.monotonic() < deadline:
        time.sleep(min(0.25, max(0.0, deadline - time.monotonic())))
        left = _same(left)
        if left is None:
            break
    last = _same(left) if left else []
    if last is None:
        for p in termed:
            put(p, "error", "SIGTERM; no SIGKILL: ps could not be run to check it is still the process read")
        return [out[p["pid"]] for p in procs]
    still = {p["pid"] for p in last}
    for p in termed:
        if p["pid"] not in still:
            put(p, "term", "SIGTERM: ended")
        elif err := _signal(p["pid"], signal.SIGKILL):
            put(p, "error", f"SIGTERM, still running after {GRACE_S:g} s; SIGKILL {err}")
        else:
            put(p, "kill", f"SIGTERM, still running after {GRACE_S:g} s: SIGKILL")
    return [out[p["pid"]] for p in procs]


def _short(command: str) -> str:
    return command if len(command) <= LOG_COMMAND else command[:LOG_COMMAND - 3] + "..."


def log_line(p: dict) -> str:
    cmd = _short(p["command"])
    return f"pid {p['pid']}, started {p['started']}, {cmd}: {p['outcome']}"


def write_log(project: str, job: str, why: str, lines: list[str]) -> str | None:
    """The job's log of a stop or removal: a log file of its own in the job's logs folder, as a run's."""
    from vigil.runner import _new_log

    try:
        now = state.now()
        path = _new_log(state.ensure_dir(state.job_dir(project, job)), now, "stop")
        with state.private_open(path, "w") as f:
            f.write(f"# vigil {project}/{job} {why} at {state.iso(now)}\n" + "".join(f"# vigil: {line}\n" for line in lines))
        return str(path)
    except OSError:
        return None


def finish(spec: dict, found: dict, why: str, before: list[str] | None = None) -> str | None:
    """End the job's processes the run's stop has not (or list them, with leaves_running), and write one line per pid
    to its log, after the lines said before. Returns what was done in words, None when there was nothing."""
    procs, spared = found["procs"], found.get("spared") or []
    spared_lines = [f"pid {p['pid']}, started {p['started']}, {_short(p['command'])}: {p['why']}" for p in spared]
    if not procs:
        if not spared:
            return None
        write_log(spec["project"], spec["job"], why, [*(before or []), *spared_lines])
        return f"spared {_n(len(spared))} that started after their run ended (listed, not ended)"
    if spec.get("leaves_running"):
        done = [dict(p, outcome=f"left running ({LEAVES})") for p in procs]
        said = f"{_n(len(procs))} left running ({LEAVES})"
    else:
        done = end(procs)
        failed = sum(p["result"] == "error" for p in done)
        killed = sum(p["result"] == "kill" for p in done)
        said = f"ended {_n(len(done) - failed)} vigil found by its marker" + (f" ({killed} needed SIGKILL)" if killed else "")
        if failed:
            said += f"; {failed} not known to have ended (the job's log says why)"
    if spared:
        said += f"; spared {len(spared)} that started after their run ended (listed, not ended)"
    write_log(spec["project"], spec["job"], why, [*(before or []), *(log_line(p) for p in done), *spared_lines])
    return said


def outside(found: dict) -> list[dict]:
    """The job's marked processes outside its running run's own process tree (the run's process group): what a plain
    stop or a removal leaves, and names; only `vigil stop --with-leftovers` ends them."""
    own = found.get("own")
    return [p for p in others(found) if not own or p.get("pgid") != own]


def left_words(name: str, procs: list[dict], removed: bool = False) -> str | None:
    """What a stop or removal left running, in one line: how many, the oldest, and the command that ends them."""
    if not procs:
        return None
    oldest = min(procs, key=lambda p: (p["started"], p["pid"]))
    how = ("the job's log lists them by pid" if removed else
           f"`vigil stop {name} --with-leftovers` on a terminal ends them")
    return (f"left {_n(len(procs))} its runs started outside the run's own tree running (oldest pid {oldest['pid']}, "
            f"started {oldest['started']}, {_short(oldest['command'])}); {how}")


def before_words(spec: dict, found: dict, person: bool) -> str:
    """The one line a stop says before it acts: what it does to the job, and how many processes there are."""
    from vigil import backend, runner

    name = f"{spec['project']}/{spec['job']}"
    n = count(found)
    if runner.long_lived(spec["schedule"]):
        line = (f"takes {name} out of {backend.name()} until `vigil start {name}`; {_n(n)}, its run's own tree is "
                "ended")
        if not person:
            line += f"; to restart it onto new code instead, `vigil restart {name}` leaves it installed"
        return line
    return f"ends {name}'s run; {_n(n)}, its run's own tree is ended"


def stop(spec: dict, tell=None, with_leftovers: bool = False, person: bool = False) -> str:
    """`vigil stop <job>`: one line first, to `tell`, of what it does; then the run's own stop (runner.stop_job: the
    wrapper and its process group; a long-lived job also out of launchd and recorded stopped). Processes the job's runs
    started outside that tree are named, not ended; `with_leftovers` (on a terminal only, the gate) ends them too."""
    from vigil import runner

    key = (spec["project"], spec["job"])
    name = f"{spec['project']}/{spec['job']}"
    seen = owned([key])
    found = seen["jobs"][key]
    if tell:
        tell(before_words(spec, found, person))
    first = ends_words(found, bool(spec.get("leaves_running"))) if with_leftovers else None
    if first and tell:
        tell(first)
        if not spec.get("leaves_running"):
            tell(HIDDEN)
    said = runner.stop_job(spec)
    if with_leftovers:
        more = finish(spec, found, "vigil stop", [first, HIDDEN] if first else [])
    else:
        left = _same(outside(found)) or []
        more = left_words(name, left)
        if more:
            write_log(spec["project"], spec["job"], "vigil stop", [more, *(f"pid {p['pid']}, started {p['started']}, "
                                                                          f"{_short(p['command'])}: left running"
                                                                          for p in left)])
    if not seen["known"] and seen["why"] != leftovers.NOT_KNOWN_PLATFORM:
        more = f"the processes its runs started are {seen['why']}"
    return said + (f"; {more}" if more else "")


SESSION_STOP_ACTION = "stop"  # the applied record's action of a session's stop: a look-back row, no change applied


def look_back(spec: dict) -> None:
    """One row in the tick's applied record for a stop a session made off a terminal, so `vigil status` and the board
    name it once in their look-back (`sync.unseen`): the job, by a session, and when. It is no change the tick applied:
    the look-back's count and the undo's "last change" leave it out."""
    from vigil import sync

    at = state.now()
    root = spec.get("root") or spec.get("cwd") or "vigil"
    sync._append_applied([{"at": state.iso(at), "folder": root, "job": f"{spec['project']}/{spec['job']}",
                           "action": SESSION_STOP_ACTION, "changed": {}, "commit": None,
                           "arrived": "vigil stop off a terminal", "reflog": [], "consent": "a session's stop",
                           "unusual": [f"stopped by a session at {at.strftime('%a %H:%M')}, off a terminal "
                                       "(`vigil stop`)"]}])


def remove(spec: dict, found: dict) -> str | None:
    """A job an apply or the tick removed: the processes its runs started are named, never ended (a removal ends the
    run's own tree only, as launchd's unload does); the job's log lists them by pid."""
    procs = _same(others(found)) or []
    name = f"{spec['project']}/{spec['job']}"
    said = left_words(name, procs, removed=True)
    if said:
        write_log(spec["project"], spec["job"], "removed", [said, *(f"pid {p['pid']}, started {p['started']}, "
                                                                    f"{_short(p['command'])}: left running" for p in procs)])
    return said
