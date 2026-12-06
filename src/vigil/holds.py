"""The history of holds: the times a job stood still waiting for a person.

One append-only file per job, `holds.jsonl` in the job's state folder, written with `state.private_open`:

    {"start": <iso>, "cause": <key of CAUSES>, "detail": <the refusal, cut>}          an episode opens
    {"end": <iso>, "ended_by": <key of ENDED_BY>, "runs": <int>}                       it closes

A folder hold of the sync tick (a folder held or in conflict whole in sync.json) is the same pair in the tick's own
folder with a `"folder"` key on both lines. A job the tick holds by itself while it applies the folder's other jobs
(`held_jobs` in sync.json) is the same pair in that job's own file with `"by": "tick"` on both lines. An episode is
open from its start line until an end line with the same key.

Where an episode opens and closes:
- It opens, or counts one more refused run, wherever a run is refused for a hold: `runner._refuse` (also for the
  deduplicated repeats), `runner._finish` for a run that failed on a hold (drift, consent withdrawn at the start), and
  the sync tick's pass for each folder that is held or in conflict. `vigil undo` opens one (held_change) without a run.
- It closes at `runner._finish` for the first run that is not refused for a hold (ended_by "trust" when its cause was
  consent, "cleared" otherwise), and at `apply.execute` for a job it records (ended_by "apply" at a terminal, "tick"
  by the tick, "trust" by `vigil trust`), so a daily job's wait ends when the person applies, not a day later.
- A folder hold closes at `apply.execute` for its folder, or when the tick's pass sees the folder neither held nor in
  conflict ("tick" when it applied it itself, else "cleared").
- A job's tick hold opens at the tick's pass that holds the job alone, and closes at `apply.execute` for the job or
  at a pass that no longer holds it ("tick" when that pass applied the job, else "cleared"). A run of the job's
  installed version does not close it: the held change is still waiting.

Refused runs per episode are counted in the job's heartbeat (`hold_runs`, by folder key) and written into the end line.
Nothing here changes what a run does.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from vigil import state

CAUSES = {
    "program": "the program it runs changed since apply",
    "brief": "its brief changed since apply",
    "folder_files": "the folder's Claude files changed since apply",
    "consent": "no consent for the folder it acts in",
    "held_change": "a change that only the person's apply records",
}
ENDED_BY = ("apply", "tick", "trust", "cleared")
# the refusals of `_refuse` and the watch loop carry `needs`; the one that names a cause by itself is trust. Every other
# refusal says its key where it is raised (runner), and a refusal that names none is a held change.
NEEDS_CAUSE = {"trust": "consent"}
DETAIL_MAX = 300
TICK = "tick"  # the key of a job's hold the tick's pass keeps (`jobs_pass`), beside the job's own runs' key ""


def path(project: str, job: str):
    return state.job_dir(project, job) / "holds.jsonl"


def _lines(project: str, job: str) -> list[dict]:
    try:
        text = path(project, job).read_text()
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def _key(rec: dict) -> str:
    if rec.get("by") == TICK:
        return TICK
    f = rec.get("folder")
    return f if isinstance(f, str) else ""


def _episodes(lines: list[dict]) -> list[dict]:
    """[{"key", "cause", "detail", "start", "end", "ended_by", "runs"}] in the order they opened; end is None while
    open."""
    out, opened = [], {}
    for rec in lines:
        if "start" in rec:
            ep = {"key": _key(rec), "cause": rec.get("cause") if rec.get("cause") in CAUSES else "held_change",
                  "detail": rec.get("detail") or "", "start": rec["start"], "end": None, "ended_by": None, "runs": None}
            opened[ep["key"]] = ep
            out.append(ep)
        elif "end" in rec and _key(rec) in opened:
            ep = opened.pop(_key(rec))
            ep["end"], ep["ended_by"] = rec["end"], rec.get("ended_by")
            ep["runs"] = rec.get("runs") if isinstance(rec.get("runs"), int) else None
    return out


def _open(project: str, job: str, key: str) -> dict | None:
    return next((e for e in _episodes(_lines(project, job)) if e["key"] == key and e["end"] is None), None)


def _append(project: str, job: str, rec: dict, key: str) -> None:
    if key:
        rec = {**rec, **({"by": TICK} if key == TICK else {"folder": key})}
    state.ensure_dir(state.job_dir(project, job))
    with state.private_open(path(project, job), "a") as f:
        f.write(json.dumps(rec, sort_keys=True) + "\n")


def _count(project: str, job: str, key: str, bump: bool) -> int:
    """The refused runs of the open episode `key` (a heartbeat field, by folder key); `bump` adds one. Not an int,
    or edited by hand, counts from zero."""
    hb = state.read_heartbeat(project, job)
    runs = hb.get("hold_runs") if isinstance(hb.get("hold_runs"), dict) else {}
    n = runs.get(key)
    n = n if isinstance(n, int) and not isinstance(n, bool) else 0
    if bump:
        state.update_heartbeat(project, job, hold_runs={**runs, key: n + 1})
        return n + 1
    return n


def _forget(project: str, job: str, key: str) -> None:
    runs = state.read_heartbeat(project, job).get("hold_runs")
    if isinstance(runs, dict) and key in runs:
        state.update_heartbeat(project, job, hold_runs={k: v for k, v in runs.items() if k != key})


def refused(project: str, job: str, cause: str, detail: str | None = None, folder: str | None = None,
            run: bool = True) -> None:
    """A run (or a tick pass over `folder`) that waits for a person: opens the episode if none is open, and counts
    this refused run; a tick pass is no run, so a folder's hold counts none, and neither does `vigil undo` (`run`
    False), which opens the episode itself. Another cause than the open episode's closes it as cleared and opens a new one."""
    cause = cause if cause in CAUSES else "held_change"
    key = folder or ""
    open_ = _open(project, job, key)
    if open_ and open_["cause"] != cause:
        close(project, job, "cleared", folder)
        open_ = None
    if open_ is None:
        _forget(project, job, key)
        _append(project, job, {"start": state.iso(state.now()), "cause": cause,
                               "detail": " ".join((detail or "").split())[:DETAIL_MAX]}, key)
    if folder is None and run:
        _count(project, job, key, bump=True)


def close(project: str, job: str, ended_by: str, folder: str | None = None) -> bool:
    """Closes the open episode of the job (or of `folder`), if there is one; True when it closed one."""
    key = folder or ""
    if not path(project, job).exists() or _open(project, job, key) is None:
        return False
    _append(project, job, {"end": state.iso(state.now()), "ended_by": ended_by if ended_by in ENDED_BY else "cleared",
                           "runs": _count(project, job, key, bump=False)}, key)
    _forget(project, job, key)
    return True


def close_folder(root: str, ended_by: str) -> bool:
    """Closes the sync tick's open hold of this folder (the tick's own state folder), by the name the tick reports it."""
    from vigil.jobfile import RESERVED_PROJECT

    return close(RESERVED_PROJECT, "sync", ended_by, str(Path(root).resolve()))


def ran(project: str, job: str) -> None:
    """A run that is not refused for a hold: the job's open episode, if any, is over. By trust when it waited for
    consent, else the cause went away by itself."""
    if not path(project, job).exists():
        return
    open_ = _open(project, job, "")
    if open_:
        close(project, job, "trust" if open_["cause"] == "consent" else "cleared")


def folders_pass(project: str, job: str, folders: list[dict]) -> None:
    """The tick's pass: a folder whose state is held or conflict is a hold (no refused runs: a pass is no run); an open folder
    hold of a folder that is neither closes."""
    now_held = {f["root"]: f for f in folders
                if f.get("root") and f.get("state") in ("held", "conflict") and not f.get("held_jobs")}  # whole folders
    for root, f in now_held.items():
        refused(project, job, "held_change", f.get("detail"), folder=root)
    if not path(project, job).exists():
        return
    for ep in _episodes(_lines(project, job)):
        if ep["key"] and ep["end"] is None and ep["key"] not in now_held:
            entry = next((f for f in folders if f.get("root") == ep["key"]), None)
            close(project, job, "tick" if entry and entry.get("state") == "applied" else "cleared", ep["key"])


def jobs_pass(held: dict, jobs, applied) -> None:
    """The tick's pass over one folder that it applied around the jobs it holds alone: each of `held` ((project, job)
    to the hold in words) opens its tick hold (no refused run: a pass is no run); every other job of the folder (`jobs`)
    closes an open one, "tick" when the pass applied it (`applied`), else "cleared"; so does a job of the folder's
    project that left the file before vigil ever recorded it (no change of the plan names it)."""
    for (project, job), detail in held.items():
        refused(project, job, "held_change", detail, folder=TICK)
    others = set(jobs)
    root = state.state_root()
    for project in {p for p, _ in set(jobs) | set(held)}:
        if (root / project).is_dir():
            others |= {(project, f.parent.name) for f in (root / project).glob("*/holds.jsonl")}
    for project, job in others - set(held):
        close(project, job, "tick" if (project, job) in applied else "cleared", TICK)


def _t(iso) -> dt.datetime | None:
    try:
        d = state.parse_iso(iso)
    except (TypeError, ValueError):
        return None
    return d if d is not None and d.tzinfo is not None else None


def summary(days: int = 7, now: dt.datetime | None = None) -> dict:
    """The holds of this Mac: {"days", "open": [...], "count", "wait_s", "runs", "by_cause": {cause: {...}}}.

    open: every episode open now, {"project", "job", "folder", "cause", "since", "detail", "runs"}, oldest first.
    The figures over `days` count each episode that was open at any time in the window: its wait is the part of it
    inside the window, its runs the refused runs of the whole episode (an open one: counted so far)."""
    now = now or state.now()
    cutoff = now - dt.timedelta(days=days)
    out: dict = {"days": days, "open": [], "count": 0, "wait_s": 0, "runs": 0, "by_cause": {}}
    root = state.state_root()
    files = sorted(root.glob("*/*/holds.jsonl")) if root.is_dir() else []
    for f in files:
        project, job = f.parent.parent.name, f.parent.name
        for ep in _episodes(_lines(project, job)):
            start = _t(ep["start"])
            if start is None:
                continue
            end = _t(ep["end"]) if ep["end"] else None
            if ep["end"] and end is None:
                continue
            runs = ep["runs"] if end else _count(project, job, ep["key"], bump=False)
            runs = runs or 0
            if end is None:
                out["open"].append({"project": project, "job": job, "folder": ep["key"] if ep["key"] not in ("", TICK) else None,
                                    "cause": ep["cause"],
                                    "since": ep["start"], "detail": ep["detail"], "runs": runs})
            if (end or now) < cutoff:
                continue
            wait = max(0.0, ((end or now) - max(start, cutoff)).total_seconds())
            c = out["by_cause"].setdefault(ep["cause"], {"count": 0, "wait_s": 0, "runs": 0})
            for tgt in (out, c):
                tgt["count"] += 1
                tgt["wait_s"] += round(wait)
                tgt["runs"] += runs
    out["open"].sort(key=lambda o: o["since"])
    return out


def _dur(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 90 * 60:
        return f"{max(1, round(s / 60))}m"
    if s < 48 * 3600:
        return f"{round(s / 3600)}h"
    return f"{round(s / 86400)}d"


SAID = {"program": "a changed script", "brief": "a changed brief", "folder_files": "changed Claude files",
        "consent": "consent", "held_change": "a held change"}


def words(s: dict | None, now: dt.datetime | None = None) -> str | None:
    """The one line for `vigil status` and the board: "waited for you: 2 holds open (longest 5d, consent); 7 days: 4
    holds, 31h, 212 refused runs". None when nothing waits and nothing waited."""
    if not s or not (s.get("open") or s.get("count")):
        return None
    now = now or state.now()
    parts = []
    if s["open"]:
        longest = min(s["open"], key=lambda o: o["since"])
        since = _t(longest["since"]) or now
        parts.append(f"{len(s['open'])} hold{'s' if len(s['open']) != 1 else ''} open "
                     f"(longest {_dur((now - since).total_seconds())}, {SAID.get(longest['cause'], longest['cause'])})")
    if s["count"]:
        runs = f", {s['runs']} refused run{'s' if s['runs'] != 1 else ''}" if s["runs"] else ""
        parts.append(f"{s['days']} days: {s['count']} hold{'s' if s['count'] != 1 else ''}, {_dur(s['wait_s'])}{runs}")
    return "waited for you: " + "; ".join(parts)
