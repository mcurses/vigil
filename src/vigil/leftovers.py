"""Processes a script job's runs started that still run after their run ended, or that left the running run's process
group: a look-back for `vigil status`. Read only: nothing here signals a process.

How vigil knows: every process a script run starts inherits the run's marker (runner._run_env): VIGIL_PROJECT and
VIGIL_JOB name the job, VIGIL_RUN names the run. One `ps -E` lists the environment of every process of this user;
a process whose marker names an installed script job, and that is not in the group of the job's current run, is a
leftover. A leftover's command comes from a second ps without -E, for the leftovers alone, so no other variable of a
process (a token, say) is ever read into what status shows.

Limits, said where they are shown: a process that cleared or replaced its environment carries no marker; macOS hides
the environment of its own programs (/bin/sh, zsh, bash, sleep) from ps, so such a leftover is seen only through a
child that is not one of them; an agent job's session carries no marker (runner._session_env); on Linux vigil does
not look (not known)."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
from pathlib import Path

from vigil import backend, config, state

PS_ENV = "VIGIL_PS"  # a test sandbox's stand-in for ps (config.sandboxed()), as jobfile.TOOL_ENV for started tools
CHECK_GRACE_S = 120  # runner.PRECHECK_TIMEOUT_S: a precheck or wake check has ended by then
COMMAND_KEPT = 300

_MARK = re.compile(r"(?:^|\s)(VIGIL_PROJECT|VIGIL_JOB|VIGIL_RUN)=(\S*)")
_ANY_ENV = re.compile(r"\s(?:PATH|HOME|USER|TMPDIR|SHELL)=")

NOT_KNOWN_ENV = ("not known: ps shows no process's environment on this Mac, and the environment carries the marker "
                 "vigil finds them by")
NOT_KNOWN_PLATFORM = "not known: vigil looks for them on macOS only"
NOT_KNOWN_PS = "not known: ps could not be run"


def _ps_path() -> str:
    return (os.environ.get(PS_ENV) if config.sandboxed() else None) or backend.system_tool("ps")


def _ps(args: list[str]) -> str | None:
    env = {k: v for k, v in os.environ.items() if not (k == "LANG" or k.startswith("LC_"))}
    env["LC_ALL"] = "C"
    try:
        res = subprocess.run([_ps_path(), *args], capture_output=True, text=True, errors="replace", timeout=20, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return res.stdout if res.returncode == 0 or res.stdout else None


def etime_s(text: str) -> int | None:
    """ps's elapsed time, [[dd-]hh:]mm:ss, in seconds."""
    days, _, rest = text.rpartition("-")
    parts = rest.split(":")
    try:
        nums = [int(p) for p in parts]
        d = int(days) if days else 0
    except ValueError:
        return None
    if not 2 <= len(nums) <= 3:
        return None
    h, m, s = ([0] + nums)[-3:]
    return ((d * 24 + h) * 60 + m) * 60 + s


def _marked(out: str) -> tuple[list[dict], bool]:
    """The processes carrying a job marker, and whether ps showed any environment at all (ours, or a marker)."""
    procs, seen_env, me = [], False, os.getpid()
    for line in out.splitlines():
        cols = line.split(None, 4)
        if len(cols) < 5:
            continue
        try:
            pid, ppid, pgid = int(cols[0]), int(cols[1]), int(cols[2])
        except ValueError:
            continue
        age = etime_s(cols[3])
        rest = cols[4]
        if pid == me and _ANY_ENV.search(rest):
            seen_env = True
        marks: dict[str, str] = {}
        for k, v in _MARK.findall(rest):  # the environment follows the arguments: the last of a name is the variable
            marks[k] = v
        if "VIGIL_PROJECT" not in marks or "VIGIL_JOB" not in marks or pid == me or age is None:
            continue
        seen_env = True
        run = marks.get("VIGIL_RUN") or ""
        prefix = f"{marks['VIGIL_PROJECT']}/{marks['VIGIL_JOB']}/"
        procs.append({"pid": pid, "ppid": ppid, "pgid": pgid, "age_s": age, "project": marks["VIGIL_PROJECT"],
                      "job": marks["VIGIL_JOB"], "run": run[len(prefix):] if run.startswith(prefix) else None})
    return procs, seen_env


def _commands(pids: list[int]) -> dict[int, str]:
    """The command lines of these pids, without their environment."""
    if not pids:
        return {}
    out = _ps(["-ww", "-o", "pid=,command=", "-p", ",".join(str(p) for p in pids)]) or ""
    found = {}
    for line in out.splitlines():
        cols = line.strip().split(None, 1)
        if cols and cols[0].isdigit():
            found[int(cols[0])] = (cols[1] if len(cols) > 1 else "")[:COMMAND_KEPT]
    return found


def _runs(project: str, job: str) -> list[dict]:
    path = state.job_dir(project, job) / "runs.jsonl"
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(r, dict) and state.parse_iso(r.get("start")):
            out.append(r)
    return out


SPARED = "started after its run ended (e.g. inside a server the run started); listed, not ended"
SLACK_S = 2  # ps gives start times to the second; a run's record to the second


def after_run_end(started: dt.datetime, end: dt.datetime | None) -> bool:
    """A process that started after its run ended is not the run's to end: it started inside something the run left
    running (a server, a daemon). Without a recorded end it is not known to be."""
    return bool(end and started > end + dt.timedelta(seconds=SLACK_S))


def _run_end(p: dict, started: dt.datetime, hb: dict, runs: list[dict]) -> dt.datetime | None:
    """When the run that started this process ended: by its id (the log's name), else the run whose time holds the
    process's start (a process from before the marker named the run). None when no record says."""
    if p["run"]:
        if hb.get("last_log") and Path(hb["last_log"]).stem == p["run"]:
            return state.parse_iso(hb.get("last_end"))
        for r in reversed(runs):
            if r.get("log") and Path(r["log"]).stem == p["run"]:
                return state.parse_iso(r.get("end"))
        return None
    for r in reversed(runs):
        s, e = state.parse_iso(r.get("start")), state.parse_iso(r.get("end"))
        if s and e and s - dt.timedelta(seconds=2) <= started <= e:
            return e
    return None


def run_start(run: str | None, hb: dict, runs: list[dict]) -> dt.datetime | None:
    """When the run a process's marker names started, from vigil's own records: the running run (the heartbeat's
    run_id), a run record whose log has that name, or the last run the heartbeat names. A marker without a run (a
    process from before VIGIL_RUN existed, or a precheck's) gets the job's earliest recorded run. None: no record says,
    and the process is not counted as the job's (stopping.owned)."""
    if run:
        if hb.get("run_id") == run and state.parse_iso(hb.get("current_start")):
            return state.parse_iso(hb["current_start"])
        for r in reversed(runs):
            if r.get("log") and Path(r["log"]).stem == run:
                return state.parse_iso(r.get("start"))
        if hb.get("last_log") and Path(hb["last_log"]).stem == run:
            return state.parse_iso(hb.get("last_start"))
        return None
    starts = [state.parse_iso(r.get("start")) for r in runs]
    starts += [state.parse_iso(hb.get(k)) for k in ("last_start", "current_start")]
    starts = [s for s in starts if s]
    return min(starts) if starts else None


def read() -> tuple[list[dict], str | None]:
    """One `ps -E` of this user's processes: the ones carrying a job marker (any job's), and None; or [] and the words
    why vigil cannot know them."""
    if backend.name() != "launchd":
        return [], NOT_KNOWN_PLATFORM
    out = _ps(["-E", "-ww", "-U", str(os.getuid()), "-o", "pid=,ppid=,pgid=,etime=,command="])
    if out is None:
        return [], NOT_KNOWN_PS
    procs, seen_env = _marked(out)
    if not seen_env:
        return [], NOT_KNOWN_ENV
    return procs, None


def find(jobs: list[dict], now: dt.datetime, seen: tuple[list[dict], str | None] | None = None) -> dict:
    """{"known": bool, "why": words when not known, "jobs": {(project, job): [leftover, ...]}} for the script jobs
    among these status rows. One ps for every job (or `seen`, a `read()` the caller made), and one more for the
    leftovers' commands when there are any."""
    procs, why = seen if seen is not None else read()
    if why:
        return {"known": False, "why": why, "jobs": {}}
    rows = {(j["project"], j["job"]): j for j in jobs if j.get("kind") == "script"}
    found: dict[tuple[str, str], list[dict]] = {key: [] for key in rows}
    hbs: dict[tuple[str, str], dict] = {}
    runs: dict[tuple[str, str], list[dict]] = {}
    for p in procs:
        key = (p["project"], p["job"])
        row = rows.get(key)
        if row is None:
            continue
        hb = hbs.setdefault(key, state.read_heartbeat(*key))
        started = now - dt.timedelta(seconds=p["age_s"])
        running = row.get("state") == "running" and row.get("running_pid")
        current = state.parse_iso(row.get("current_start")) if running else None
        if running and p["run"] and hb.get("run_id"):
            in_current = p["run"] == hb["run_id"]
        else:
            in_current = bool(current and started >= current - dt.timedelta(seconds=2))
        item = {"pid": p["pid"], "pgid": p["pgid"], "ppid": p["ppid"], "age_s": p["age_s"],
                "started": state.iso(started), "run": p["run"], "run_end": None}
        if in_current:
            if p["pgid"] == row["running_pid"]:
                continue  # the current run's own process
            item["why"], item["words"] = "left_group", "left job's group"
        else:
            last_end = state.parse_iso(hb.get("last_end"))
            if not p["run"] and not running and last_end and started > last_end:
                if p["age_s"] < CHECK_GRACE_S:
                    continue  # a precheck or wake check that may still be checking
                item["why"], item["words"] = "check", "outlived the check that started it (a precheck or wake check)"
            else:
                end = _run_end(p, started, hb, runs.setdefault(key, _runs(*key)))
                item["why"] = "outlived"
                item["run_end"] = state.iso(end)
                item["words"] = (f"outlived its run (run ended {end.astimezone().strftime('%H:%M')})" if end
                                 else "outlived its run")
                if after_run_end(started, end):
                    item["spared"], item["words"] = True, SPARED
        found[key].append(item)
    commands = _commands([i["pid"] for items in found.values() for i in items])
    for key, items in found.items():  # a pid gone between the two calls is gone
        found[key] = sorted(({**i, "command": commands[i["pid"]]} for i in items if i["pid"] in commands),
                            key=lambda i: -i["age_s"])
    return {"known": True, "why": None, "jobs": found}


def earlier(items: list[dict] | None) -> list[dict]:
    """The leftovers from earlier runs (or checks), not the current run's: what plain `vigil status` names."""
    return [i for i in items or [] if i.get("why") != "left_group"]
