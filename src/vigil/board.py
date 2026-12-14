"""vigil's own board in vinea: this Mac's jobs, what needs a look, and what the runs cost.

`vigil board connect` applies the definition shipped here (board.json) to a board of this Mac through the vinea
command and installs one vigil job, this-mac/board-feed, that pushes the data every few minutes, also through the vinea
command. vinea's address and token stay in vinea's own configuration: vigil never reads or holds them, it only runs
`vinea`. Without the vinea command there is no board, and nothing else changes.
"""

from __future__ import annotations

import datetime as dt
import getpass
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from vigil import config, cost, backend, state, status as statusmod
from vigil.jobfile import RESERVED_PROJECT, Job, this_host
from vigil.press import LIST_KEY
from vigil.runner import ASLEEP
from vigil.schedule import Schedule, format_duration

PROJECT, JOB = RESERVED_PROJECT, "board-feed"  # this-mac: a project no repo may take (jobfile refuses the name)
OLD_PROJECT = "vigil"  # where the feeds lived before 0.6.0
DEFINITION = Path(__file__).with_name("board.json")
DEFAULT_EVERY_S = 300

# the boards vigil feeds: its jobs board, and the fleet strip (fleet.py); each is one builtin job of project vigil
KINDS = {
    "board": {"job": JOB, "definition": DEFINITION, "suffix": "vigil", "every_s": DEFAULT_EVERY_S,
              "what": "this Mac's vigil board"},
    "fleet": {"job": "fleet-feed", "definition": Path(__file__).with_name("fleet.json"), "suffix": "fleet",
              "every_s": 300, "what": "this Mac's fleet strip (live Claude sessions and jobs that are not ok)"},
}


def kind_of_job(job: str) -> str | None:
    return next((k for k, v in KINDS.items() if v["job"] == job), None)
VINEA_TIMEOUT_S = 60

_STATE = {  # vigil state -> vinea state dot and the word on the chip
    "ok": ("ok", "ok"), "running": ("running", "running"), "waiting": ("waiting", "waiting"),
    "late": ("warn", "late"), "held": ("warn", "held"), "failing": ("bad", "failing"), "refused": ("warn", "refused"), "down": ("bad", "down"),
    "unloaded": ("muted", "unloaded"), "stopped": ("muted", "stopped"), "skipped": ("info", statusmod.SHOWN["skipped"]),
    "done": ("muted", "done"), "failed": ("bad", "failed"), "unknown": ("warn", "unknown"), "unreadable": ("warn", "unreadable"),
}
_TONE = {"late": "warn", "held": "warn", "refused": "warn", "failing": "bad", "failed": "bad", "down": "bad", "unreadable": "warn"}


def default_board_id(kind: str = "board") -> str:
    """<user>/<host>/vigil (or /fleet): a board of this machine, not of a repo."""
    return f"{getpass.getuser()}/{this_host()}/{KINDS[kind]['suffix']}"


def vinea_bin(spec: dict | None = None) -> str:
    """The vinea command: for a feed's run, the path its apply recorded; otherwise, and for a feed recorded before
    0.7.15, jobfile.resolve_tool's (the job PATH; never the caller's PATH)."""
    from vigil.jobfile import recorded_tool, resolve_tool

    found = recorded_tool(spec, "vinea") or resolve_tool("vinea")
    if not found:
        raise RuntimeError("the vinea command is not on the job PATH: install vinea and set it up (vinea --help), then retry")
    return found


def _vinea(args: list[str], stdin: str = "", spec: dict | None = None) -> str:
    try:
        res = subprocess.run([vinea_bin(spec), *args], input=stdin, capture_output=True, text=True,
                             timeout=VINEA_TIMEOUT_S, env=dict(os.environ))
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"vinea {args[0]} did not answer within {VINEA_TIMEOUT_S} s") from None
    if res.returncode != 0:
        why = (res.stderr or res.stdout).strip().splitlines()
        raise RuntimeError(f"vinea {args[0]} failed: {why[-1] if why else f'exit {res.returncode}'}")
    return res.stdout


def split_board_id(board_id: str) -> tuple[str, str]:
    parts = board_id.split("/")
    if len(parts) != 3 or not all(parts):
        raise RuntimeError(f"a board id is <owner>/<project>/<board>, got {board_id!r}")
    return "/".join(parts[:2]), parts[2]


def render_definition(board_id: str, every_s: int, ask_to: str | None = None, kind: str = "board") -> dict:
    """The shipped definition with this Mac's project and board, and a ttl of twice the feed interval plus a minute:
    a stale widget then means the feed really stopped. With an ask_to (an AXOS role or session) the board takes typed
    questions, which vinea sends to that address, and gets an Answers tab for the replies."""
    d = json.loads(KINDS[kind]["definition"].read_text())
    d["project"], d["board"] = split_board_id(board_id)
    for w in d["widgets"]:
        w["ttl_s"] = 2 * every_s + 60
    if ask_to:
        d["ask_to"] = ask_to
        d["sections"].append({"id": "answers", "title": "Answers"})
    return d


def definition_path(kind: str = "board") -> Path:
    """The rendered definition, kept beside the feed job's state."""
    return state.job_dir(PROJECT, KINDS[kind]["job"]) / "board.json"


def feed_job(board_id: str, every_s: int | None, kind: str = "board") -> Job:
    """The feed as a Job, so its spec comes from the one builder every job uses and apply can check it like any
    other (launcher, plist, settings); builtin says it has no job file and is not removed when none lists it. Without
    `every_s` it runs at the default and is marked so, and an upgrade moves it with the default."""
    root, default = str(state.state_root()), every_s is None
    every_s = every_s or KINDS[kind]["every_s"]
    return Job(
        project=PROJECT, name=KINDS[kind]["job"], kind="script", schedule=Schedule.from_dict({"every_s": every_s}),
        host=[this_host()], owner="vigil", why=f"feeds {KINDS[kind]['what']} {board_id} in vinea", root=root,
        # -P: the working directory (the state root) is not on the import path, so nothing planted there runs
        run=[sys.executable, "-P", "-m", "vigil", kind, "feed", "--board", board_id], cwd=root,
        timeout=120, run_at_load=True, restart_delay=10,
        builtin=True, board=board_id, default_every=default, every_set=not default, priority="standard",
        # axos and meum for the list's Tell and Open in terminal buttons (press.py): offered only when recorded here
        tools=("vinea", "claude", "axos", "meum") if kind == "fleet" else ("vinea", "axos", "meum"),
    )


def feed_spec(board_id: str, every_s: int | None, kind: str = "board") -> dict:
    return feed_job(board_id, every_s, kind).to_spec()


def connect(board_id: str, every_s: int | None = None, ask_to: str | None = None, kind: str = "board") -> list[str]:
    from vigil import apply as applymod

    spec = feed_spec(board_id, every_s, kind)
    every_s = spec["schedule"]["every_s"]
    ask_to = ask_to or config.board_ask_to()  # the config's address, for both boards, when --ask-to names none
    vinea_bin()
    d = render_definition(board_id, every_s, ask_to, kind)
    path = definition_path(kind)
    state.ensure_dir(path.parent)
    with state.private_open(path, "w") as f:  # it names the board and the address questions go to
        f.write(json.dumps(d, indent=2) + "\n")
    out = _vinea(["apply", str(path)])
    lines = [l for l in out.strip().splitlines() if l]
    old = state.read_spec(OLD_PROJECT, KINDS[kind]["job"])
    if old and old.get("builtin"):  # the feed from before 0.6.0, under the project name vigil: retired here
        if _remove(old):
            lines.append(f"retired {OLD_PROJECT}/{KINDS[kind]['job']}: the feeds now live under {PROJECT}")
        else:
            lines.append(f"{OLD_PROJECT}/{KINDS[kind]['job']}: launchd still holds it; its files are kept")
    here = state.read_spec(PROJECT, KINDS[kind]["job"])
    if here and not here.get("builtin"):
        raise RuntimeError(f"{PROJECT}/{KINDS[kind]['job']} is installed from {here.get('root')} and is not vigil's feed; "
                           "remove it first")
    applymod.install(spec)
    lines.append(f"installed {PROJECT}/{KINDS[kind]['job']}: every {format_duration(every_s)}, feeds {board_id}")
    if ask_to:
        lines.append(f"questions typed on the board go to {ask_to}, which answers on the board's Answers tab")
    return lines


def _remove(spec: dict) -> bool:
    """Take a feed out: its launch agent, launcher, spec, and the definition rendered beside it (which names the board
    and the address questions go to; one left by a feed from before 0.6.0 may be readable by others)."""
    if not backend.unload(spec["label"]):
        return False  # launchd still holds it: the files stay, so it can be found and removed again
    for path in (*backend.unit_paths(spec["label"]), backend.launcher_path(spec["project"], spec["job"]),
                 state.job_dir(spec["project"], spec["job"]) / "board.json"):
        if path.exists():
            path.unlink()
    state.remove_spec(spec["project"], spec["job"])
    return True


def disconnect(kind: str = "board") -> str:
    spec = connected(kind)
    if not spec:
        return "not connected"
    if not _remove(spec):
        return f"{spec['project']}/{spec['job']}: launchd still holds it; its files are kept"
    return f"removed {spec['project']}/{spec['job']}; the board {spec.get('board', '')} stays in vinea until deleted there".replace("  ", " ")


def connected(kind: str = "board") -> dict | None:
    """The installed feed, under this-mac or the name from before 0.6.0; only a builtin spec counts, as in connect, so
    a repo's job of the same name under project vigil is never taken for the feed."""
    for project in (PROJECT, OLD_PROJECT):
        spec = state.read_spec(project, KINDS[kind]["job"])
        # only as vigil wrote it (the record store): apply runs the axos a connected feed names
        if spec and spec.get("builtin") and config.spec_unrecorded(spec) is None:
            return spec
    return None


# ---- the feed --------------------------------------------------------------------------------------------------

def widgets(data: dict, runs: list[dict], now: dt.datetime, week_limit: int | None = None,
            ctx: dict | None = None) -> dict[str, tuple[str, dict]]:
    """{key: (component, props)} from `vigil status --json` data and the run records of the last 7 days; week_limit
    is the most entries the week grid takes; ctx is what the "Needs a look" list's buttons need (press.fix_items)."""
    jobs = data["jobs"]
    by_state: dict[str, int] = {}
    for j in jobs:
        if j["project"] == PROJECT and j["job"] == JOB and j["state"] == "running":
            continue  # the feed itself, running to write this
        by_state[j["state"]] = by_state.get(j["state"], 0) + 1
    running = by_state.get("running", 0)
    split = failures(jobs, data.get("sync"))
    for_you, others = len(split["clear"]) + len(split["yours"]), len(split["others"])

    # one state for whatever waits for him, `waiting`; nothing waiting is ok, a quiet headline: the headline speaks only when the person has something to do
    status, what = headline(split)
    if for_you:
        st, line = "waiting", "; ".join(what)
    else:
        status, st = ("nothing needs you" if jobs else "nothing installed"), "ok"
        nxt = min((j for j in jobs if j["next_run"]), key=lambda j: j["next_run"], default=None)
        line = f"{len(jobs)} jobs on {data['host']}"
        if nxt:
            line += f"; next {nxt['project']}/{nxt['job']} {_in(nxt['next_run'], now)}"
    summary = {"status": status, "state": st, "line": line, "figures": [
        {"label": "jobs", "value": len(jobs)},
        {"label": "for you", "value": for_you, "tone": "warn" if for_you else "muted"},
        {"label": "others' failing", "value": others, "tone": "muted"},
        {"label": "running", "value": running, "tone": "info" if running else "muted"},
    ]}

    fixes = fixes_widget(jobs, data.get("sync"), ctx, order=20, holds=data.get("holds"), now=now)

    rows = []
    for j in jobs:
        dot, word = _state_of(j)
        row = {
            "project": j["project"], "job": j["job"], "state": {"state": dot, "text": word},
            "schedule": j["schedule_text"],
            "last": j["current_start"] if j["state"] == "running" else j["last_end"],
            "result": _result(j), "took": _took(j) or "-", "next": j["next_run"], "owner": j["owner"],
        }
        if j["state"] in _TONE:
            row["_tone"] = _TONE[j["state"]]
        rows.append(row)
    table = {
        "columns": [
            {"key": "job", "label": "Job"}, {"key": "state", "label": "State", "kind": "state"},
            {"key": "schedule", "label": "Schedule"}, {"key": "last", "label": "Last run", "kind": "ago"},
            {"key": "result", "label": "Result"}, {"key": "took", "label": "Took"},
            {"key": "next", "label": "Next", "kind": "ago"}, {"key": "owner", "label": "Owner"},
        ],
        "rows": rows, "group": "project", "empty": "no jobs installed on this Mac: vigil apply in a project",
    }

    days = [(now - dt.timedelta(days=i)).date() for i in range(6, -1, -1)]
    nothing = statusmod.SHOWN["skipped"]  # a held fire is no run: not counted
    per_day = {d: {"ok": 0, "failed": 0, nothing: 0} for d in days}
    for r in runs:
        start = state.parse_iso(r.get("start"))
        if not start:
            continue
        bucket = per_day.get(start.astimezone(now.tzinfo).date())
        if bucket is None:
            continue
        res = r.get("result")
        if res == "skipped" and r.get("held"):
            continue
        bucket[nothing if res == "skipped" else "ok" if res == "ok" else "failed"] += 1
    chart = {
        "kind": "stacked-bar", "x": [d.strftime("%a %-d") for d in days],
        "series": [{"name": n, "data": [per_day[d][n] for d in days]} for n in ("ok", "failed", nothing)],
    }

    summ = cost.summarize(runs, now - dt.timedelta(days=7), now)
    t = summ["total"]["tokens"]
    total = sum(t.values())
    unknown = summ["total"].get("tokens_unknown", 0)
    tokens = {"label": "tokens, 7 days", "value": cost.fmt_tokens(total) + ("+?" if unknown else ""),
              "sub": (f"output {cost.fmt_tokens(t['output'])}, cache read {cost.fmt_tokens(t['cache_read'])}, "
                      f"{summ['total']['runs']} runs" + (f", {unknown} uncounted" if unknown else ""))}
    made: dict[str, tuple] = {"summary": ("Summary", summary), LIST_KEY: fixes}
    made["week"] = week_card(jobs, runs, now, week_limit)  # the week grid above the cards
    made.update(job_cards(jobs, now))
    # the table stays as the fallback view, folded at the bottom of the Jobs tab
    made["jobs"] = ("Table", table, {"title": "All jobs as a table", "section": "jobs", "size": "full", "order": 1000,
                                     "details": True,
                                     "why": "the fallback view: every job in one table, when the cards above are not enough"})
    made.update({"runs": ("Chart", chart), "tokens": ("Metric", tokens)})
    return made


def job_cards(jobs: list[dict], now: dt.datetime) -> dict[str, tuple]:
    """One small card per job on the Jobs tab, four to a row, ordered by project so a project's cards sit together
    (cards, not rows). The label names project and job, the value is the state, the
    line below gives last and next run, and a warn or bad card says why. Keys are `card_key`, so the feed can retire
    the card of a job that is gone."""
    made = {}
    ordered = sorted(jobs, key=lambda j: (j["project"] == PROJECT, j["project"], j["job"]))
    for i, j in enumerate(ordered):
        made[card_key(j)] = ("Metric", _card(j, now), {
            "section": "jobs", "size": "s", "order": 10 * (i + 1),
            "why": (f"{j['project']}/{j['job']}: its state, last and next run" + (f"; {j['why']}" if j.get("why") else ""))[:200],  # a flag: no schema cuts it
        })
    return made


def card_key(j: dict) -> str:
    """A job's card key: `job-` and a short sha of its folder, then the job's name. A project's name and a job's may
    both hold `-`, so `job-<project>-<job>` let two projects write one card;
    the folder holds one project, and the sha has a fixed length. A card under the old key is retired on the next
    feed (`_retire_cards`), so none shows twice."""
    where = j.get("root") or f"project:{j['project']}"
    return f"job-{hashlib.sha256(where.encode()).hexdigest()[:10]}-{j['job']}"


def _card(j: dict, now: dt.datetime) -> dict:
    dot, word = _state_of(j)
    tone = {"ok": "muted", "running": "info", "waiting": "muted", "warn": "warn", "bad": "bad", "muted": "muted",
            "info": "info"}.get(dot, "muted")
    parts = []
    if j["state"] == "running":
        parts.append(f"since {_hhmm(j['current_start'])}")
    elif j["last_end"]:
        last = f"last {_hhmm(j['last_end'])} " + (statusmod.shown_result(j["last_result"], j["state"] == "held", statusmod.asleep(j))
                                                   if j["last_result"] else "-")
        if j["last_result"] and j["last_exit"]:
            last += f" ({j['last_exit']})"
        took = _took(j)
        if took and j["last_result"] != "skipped":
            last += f", {took}"
        parts.append(last)
    if j["next_run"]:
        parts.append(f"next {_hhmm(j['next_run'])}")
    parts.append(j["schedule_text"])  # None on a job whose spec or heartbeat could not be read
    card = {"label": f"{j['project']} / {j['job']}", "value": word, "tone": tone, "sub": " · ".join(filter(None, parts))}
    trouble = _trouble(j)
    if trouble:
        card["reason"] = trouble
    elif j["state"] == "skipped" and j.get("last_error"):
        card["reason"] = config.short_paths(j["last_error"])
    return card


def _state_of(j: dict) -> tuple[str, str]:
    """vinea's dot and the word for a job's state; the feed itself, running to write this, shows its last result."""
    st_name = j["state"]
    if j["project"] == PROJECT and j["job"] in (JOB, KINDS["fleet"]["job"]) and st_name == "running":
        st_name = "ok" if j.get("last_result") in ("ok", None) else "failing"
    if statusmod.asleep(j):  # failed in a background wake: skipped, not "nothing to do"
        return _STATE["skipped"][0], "skipped"
    return _STATE.get(st_name, ("info", st_name))


def _result(j: dict) -> str:
    return ((statusmod.shown_result(j["last_result"], j["state"] == "held", statusmod.asleep(j)) if j["last_result"] else "-")
            + (f" ({j['last_exit']})" if j["last_result"] and j["last_exit"] else "")
            + (f": {j['last_error'][:60]}" if j["last_result"] == "skipped" and j.get("last_error") else ""))


def _took(j: dict) -> str | None:
    secs = j["last_work_s"] if j.get("last_work_s") is not None else j["last_duration_s"]
    return format_duration(secs) if secs is not None else None


# what the person does for each kind vigil records at refusal time (runner.NEEDS, the job's `needs`)
_NEEDS_WORDS = {"apply": "your vigil apply", "trust": "your vigil trust", "python": "vigil python install",
                "login": "a profile login", "grant": "a macOS grant"}


def mine(j: dict, me: str | None = None) -> bool:
    """A job of the person this Mac's board is for: owner human:<login name>, or no owner."""
    owner = (j.get("owner") or "").strip()
    return not owner or owner == f"human:{me or getpass.getuser()}"


def failures(jobs: list[dict], sync: dict | None = None, me: str | None = None) -> dict[str, list[dict]]:
    """What the headline counts, split by who can act: the headline speaks only when the person has something to do.

    "clear": a run refused with a reason only the person clears (the `needs` field vigil records where it refuses:
    apply, trust, python, login; a macOS grant only for his own jobs, since it is read from the job's output),
    whoever owns the job; a job whose next run is refused for a drift since apply, or that launchd does not have (both
    clear with his `vigil apply`); a keepalive of his that is down; a folder the tick holds for his terminal (held or
    a local conflict). "yours": his own jobs whose last run failed or timed out, which retry on schedule, and his one-offs that ran once and failed. "others":
    failures of jobs a role or another person owns, whose maintainers hear of them. A late or held-by-usage job, a
    change a commit clears, and an older vigil's note (a launcher, a recording) are no count here; the attention list
    and the table keep every one."""
    out: dict[str, list[dict]] = {"clear": [], "yours": [], "others": []}
    for j in jobs:
        needs = _needs(j) if j["state"] == "failing" else None
        if needs == "grant" and not mine(j, me):
            needs = None  # read from the job's own output: the grant counts for the person's own jobs only
        if (needs or j.get("next_refused") or j["state"] == "unloaded"
                or (j["state"] == "down" and mine(j, me))):
            out["clear"].append(j)
        elif j["state"] in ("failing", "failed", "down"):  # failed: a one-off that ran once and failed
            out["yours" if mine(j, me) else "others"].append(j)
    if sync and sync.get("on"):
        for f in (sync.get("report") or {}).get("folders") or []:
            if f.get("state") in ("held", "conflict"):
                out["clear"].append({"project": "sync", "job": f.get("root"), "state": f["state"]})
    out["roots"] = sorted({j["root"] for j in jobs if j.get("root")})  # the folders `vigil apply --all` reaches
    return out


def _needs(j: dict) -> str | None:
    """The job's `needs` when its last run failed, or its next one is refused, and it is one of the known kinds;
    anything else (a list, an unknown word, from a heartbeat someone edited) counts as none and never raises."""
    v = j.get("needs") if j.get("last_result") == "failed" or j.get("next_refused") else None
    return v if isinstance(v, str) and v in _NEEDS_WORDS else None


def _action(j: dict) -> str:
    """What the person does to clear a job or folder of failures()["clear"], in a few words; from the fields vigil sets,
    never from an error's or a job's text."""
    if j["state"] == "down":
        return "keepalive down"
    return _NEEDS_WORDS.get(_needs(j), "your vigil apply")  # a drift that refuses, a job launchd lacks, a held folder


def headline(split: dict[str, list[dict]]) -> tuple[str, list[str]]:
    """The status words for what waits for the person (what he must do, in a few words: "1 needs your vigil apply",
    "2 of yours failed last run") and one short part per job or folder for the line; ("", []) when nothing waits."""
    clear, yours = split["clear"], split["yours"]
    def part(j: dict) -> str:
        name = f"{j['project']}/{j['job']}" if j["project"] != "sync" else f"{config.short(j['job'])} ({j['state']})"
        act = _action(j)
        return f"{name}: {act}" if act == "keepalive down" else f"{name} needs {act}"

    folders = apply_folders(split)
    if len(folders) > 1:  # one command clears them all: the words name it, not each folder (the per-job detail does)
        many = all_folders_words(len(folders))
        rest = [j for j in clear if _apply_key(j) not in folders]
        what = [many] + [part(j) for j in rest] + [f"{j['project']}/{j['job']} failed last run" for j in yours]
        status = many if not rest else f"{len(clear)} need{'s' if len(clear) == 1 else ''} you"
        return status, what
    what = [part(j) for j in clear]
    what += [f"{j['project']}/{j['job']} failed last run" for j in yours]
    if clear:
        kinds = {_action(j) for j in clear}
        n = len(clear)
        if kinds == {"keepalive down"}:
            status = f"{n} keepalive{'s' if n != 1 else ''} down"
        else:
            status = f"{n} need{'s' if n == 1 else ''} " + (kinds.pop() if len(kinds) == 1 else "you")
    elif yours:
        status = f"{len(yours)} of yours failed last run"
    else:
        status = ""
    return status, what


def all_folders_words(n: int) -> str:
    return f"{n} folders need your approval: run `vigil apply --all`"


OWN_JOBS = "vigil's own jobs"  # the builtin jobs (the feeds, the tick): an apply in any folder records them


def _apply_key(j: dict) -> str | None:
    """The folder whose `vigil apply` clears an item of failures()["clear"]; None when something else clears it."""
    if _action(j) != "your vigil apply":
        return None
    if j["project"] == "sync":
        return j["job"]  # a folder the tick holds
    if j.get("root") and not j.get("file"):
        return OWN_JOBS
    return j.get("root")


def apply_folders(split: dict[str, list[dict]]) -> list[str]:
    """The distinct folders whose `vigil apply` the person's cleared items wait for: those `vigil apply --all` reaches
    (a folder with an installed job, from the jobs' own roots; a folder the tick holds without one stays named)."""
    roots = set(split.get("roots") or ()) | {j.get("root") for j in split["clear"] if j["project"] != "sync"}
    keys = {_apply_key(j) for j in split["clear"]}
    return sorted(k for k in keys if k and (k == OWN_JOBS or k in roots))


def _trouble(j: dict) -> str | None:
    """Why a job needs a look, in one line, a path under the home folder as ~/…; None when it does not."""
    if j["state"] not in ("late", "held", "failing", "failed", "refused", "down", "unloaded", "unreadable"):
        return None
    return config.short_paths({"late": f"late since {_hhmm(j['late_since'])}, {j['schedule_text']}",
            "held": "due, but the profile's usage was over the job's limit: " + (j.get("last_error") or "")[:100],
            "failing": f"last run {j['last_result'] or '?'}" + (f" (exit {j['last_exit']})" if j["last_exit"] else "")
                       + (f": {j['last_error']}" if j.get("last_error") else ""),
            "failed": f"ran once and failed, it does not run again: last run {j['last_result'] or '?'}"
                      + (f" (exit {j['last_exit']})" if j["last_exit"] else "")
                      + (f": {j['last_error']}" if j.get("last_error") else ""),
            "refused": j.get("stopped") or "its next run is refused until your vigil apply",
            "down": "keepalive job is not running",
            "unloaded": "spec installed, launchd does not have it: run vigil apply",
            "unreadable": j.get("error") or "its spec or heartbeat could not be read"}[j["state"]])


FREQUENT_S = 6 * 3600  # a job scheduled more often than this is one line on the week, not a block per run
FREQUENT_RUNS = 6      # as is a job that ran more often than this on one day, whatever its schedule (or its old name)
BLOCK_MIN_S = 10 * 60  # the shortest block the week draws: a one-second run is still a thing that happened


def week_card(jobs: list[dict], runs: list[dict], now: dt.datetime, limit: int | None = None) -> tuple:
    """The Jobs tab's "This week": this Mac's runs as a calendar week, Monday to Sunday. Blocks are only what a person would look at: runs still to come at their time with the job's last
    duration, the run in progress, runs that happened as long as they took (a run by hand says so), and every run
    that failed, timed out or was skipped. A frequent job (scheduled more often than every six hours, or more than
    six runs on one day by the records, which also catches a job under an old name) and an always-on job are one
    line on top with the week's counts; their ok runs are not drawn, their exceptions are. limit is the most entries the board
    takes (read from the component's schema at the push): the lines, the plan and the exceptions come first, then ok
    runs newest first, so a busy day never hides the week."""
    monday = now.date() - dt.timedelta(days=now.weekday())
    week_start = dt.datetime.combine(monday, dt.time(0, 0), tzinfo=now.tzinfo)
    week_end = week_start + dt.timedelta(days=7)
    this_week = []
    per_day: dict[tuple[str, str], dict[str, int]] = {}
    for r in runs:
        start = state.parse_iso(r.get("start"))
        if not start or start < week_start:
            continue
        this_week.append((start, r))
        day = per_day.setdefault((r["project"], r["job"]), {})
        day[start.date().isoformat()] = day.get(start.date().isoformat(), 0) + 1
    frequent = {k for k, days in per_day.items() if max(days.values()) > FREQUENT_RUNS}
    lines, coming, past = [], [], []
    counted = set()
    for j in jobs:
        if j["state"] == "unreadable" or not j.get("schedule"):
            continue
        key = (j["project"], j["job"])
        name = f"{j['project']}/{j['job']}"
        sched = Schedule.from_dict(j["schedule"])
        bad = j["state"] in ("failing", "down")
        if sched.keepalive:
            frequent.add(key)
            counted.add(key)
            if j["state"] == "running" and j.get("current_start"):
                what = f"up since {_hhmm(j['current_start'])}"
            else:
                what = "down" + (f" since {_hhmm(j['last_end'])}" if j.get("last_end") else "")
            lines.append(_line(monday, f"{name} · {what}", "always on", "bad" if bad else "muted"))
            continue
        if (sched.every is not None and sched.every < FREQUENT_S) or key in frequent:
            frequent.add(key)
            counted.add(key)
            lines.append(_line(monday, f"{name} · {_counts(key, this_week)}", sched.describe(), "bad" if bad else "muted"))
        if j["state"] == "running" and j.get("current_start"):
            coming.append({"title": name, "start": j["current_start"], "end": state.iso(now), "tone": "info", "tag": "running"})
        if not j.get("next_run") or key in frequent:
            continue  # unloaded, done, or never applied: nothing to come; a frequent job's plan is its line
        last_start, applied = state.parse_iso(j.get("last_start")), state.parse_iso(j.get("applied_at")) or now
        expect = max(float(j.get("last_duration_s") or 0), BLOCK_MIN_S)
        cursor, fires = now, 0
        while fires < 50:
            t = sched.next_run(cursor, last_start, applied)
            if t is None or t >= week_end:
                break
            coming.append({"title": name, "start": state.iso(t), "end": state.iso(t + dt.timedelta(seconds=expect)),
                           "tag": j.get("kind") or ""})
            cursor, fires = t, fires + 1
    for key in frequent - counted:  # runs under a name that is no job now (renamed, removed): still one line
        lines.append(_line(monday, f"{key[0]}/{key[1]} · {_counts(key, this_week)}", "no job now", "muted"))
    exceptions = []
    for start, r in this_week:
        key = (r["project"], r["job"])
        res = r.get("result") or "?"
        if res == "ok" and key in frequent:
            continue
        end = state.parse_iso(r.get("end")) or start + dt.timedelta(seconds=float(r.get("duration_s") or 0))
        end = max(end, start + dt.timedelta(seconds=BLOCK_MIN_S))
        tone = {"ok": "ok", "failed": "bad", "timeout": "bad", "skipped": "muted", "stopped": "warn"}.get(res, "warn")
        tag = statusmod.shown_result(res, r.get("held"), r.get("cause") in ASLEEP) + (f" ({r['exit']})" if res == "failed" and r.get("exit") else "") + (", by hand" if r.get("trigger") == "manual" else "")
        entry = {"title": f"{key[0]}/{key[1]}", "start": state.iso(start), "end": state.iso(end), "tone": tone, "tag": tag}
        (past if res == "ok" else exceptions).append(entry)
    past.sort(key=lambda e: e["start"], reverse=True)
    entries = (lines + coming + exceptions + past)[:limit]
    entries.sort(key=lambda e: e["start"])
    props = {"start": monday.isoformat(), "entries": entries}
    opts = {"title": "This week", "section": "jobs", "size": "full", "order": 0,
            "why": "when each job ran and runs this week: runs to come, runs as long as they took, every failed or "
                   "skipped run; frequent and always-on jobs as one line on top with the week's counts"}
    return "Week", props, opts


def _line(monday: dt.date, title: str, tag: str, tone: str) -> dict:
    return {"title": title, "start": monday.isoformat(), "end": (monday + dt.timedelta(days=6)).isoformat(),
            "tag": tag, "tone": tone}


def _counts(key: tuple[str, str], this_week: list) -> str:
    """'1308 ok, 3 failed, 1 timeout' for one job's runs of the week; 'no runs' when there were none."""
    n: dict[str, int] = {}
    for _, r in this_week:
        if (r["project"], r["job"]) == key:
            res = r.get("result") or "?"
            n[res] = n.get(res, 0) + 1
    if not n:
        return "no runs this week"
    order = ("ok", "failed", "timeout", "skipped", "stopped")
    return ", ".join(f"{n[k]} {statusmod.shown_result(k)}" for k in order if k in n) + "".join(f", {v} {k}" for k, v in n.items() if k not in order)


def fixes_widget(jobs: list[dict], sync: dict | None, ctx: dict | None, order: int, holds: dict | None = None,
                 now: dt.datetime | None = None) -> tuple[str, dict, dict]:
    """The "Needs a look" List of both boards: an item per job or folder that needs a look, with whose fix it is,
    the command where it needs a terminal, and the buttons the feed carries out (press.py). Its layout goes with the
    push, as a board connected before the list had buttons has a Status list in its place; refs (the item keys) stay with vigil."""
    from vigil.press import _cut, fix_items

    from vigil import holds as holdsmod

    items, refs = fix_items(jobs, sync, ctx)
    rebuilt = config.rebuilt()  # shown until a person's `vigil status` has said it
    if rebuilt:
        items = [{"title": "Record store rebuilt", "state": "warn" if rebuilt["held"] else "info",
                  "detail": _cut(config.rebuilt_words(rebuilt))}] + items
    items = items or [{"title": "nothing needs a look", "state": "ok"}]
    line = holdsmod.words(holds, now)  # the history of holds as one item; none when nothing waited
    if line:
        items = items + [{"title": "Waited for you", "state": "warn" if (holds or {}).get("open") else "info",
                          "detail": line.removeprefix("waited for you: ")}]
    from vigil import sync as syncmod

    unusual = syncmod.board_line(now)  # the look-back: one line while unusual changes are unseen, none on a quiet day
    if unusual:
        items = items + [{"title": "Applied by itself, worth a look", "state": "info", "detail": unusual}]
    return ("List", {"items": items},
            {"title": "Needs a look", "section": "now", "size": "full", "order": order, "refs": refs,
             "why": "what needs a look, whose fix it is, and the button or command that fixes it"})


def feed(board_id: str, kind: str = "board") -> list[str]:
    from vigil import press
    from vigil.jobfile import recorded_tool

    now = state.now()
    data = statusmod.collect()
    spec = connected(kind)
    down = None  # the server's address once it did not answer: the rest of this run's pushes would only wait it out
    try:  # the shipped definition, when this vigil's differs from the one applied at connect
        line = _refresh_definition(board_id, kind, spec)
        if line:
            print(line)
    except (RuntimeError, ValueError, OSError) as e:
        print(f"vigil: board definition not applied: {e}", file=sys.stderr)
    try:  # the presses on the list since the last run, each acted on once or refused on its item (press.py)
        lines = press.handle(kind, board_id, spec, data, now)
        for line in lines:
            print(line)
        if lines:
            data = statusmod.collect()  # what a press changed shows at once
    except (RuntimeError, ValueError, OSError) as e:
        print(f"vigil: presses not read: {e}", file=sys.stderr)
        down = down or _unreachable(e)
    try:  # the owner of a job that keeps failing hears of it, from this feed only (press.tell_owners)
        for line in press.tell_owners(kind, data, now, spec):
            print(line)
    except (RuntimeError, ValueError, OSError) as e:  # ConfigError is a ValueError
        print(f"vigil: owners not told: {e}", file=sys.stderr)
    ctx = {"tools": {t: recorded_tool(spec, t) for t in ("axos", "meum")}, "results": press.load(kind)["results"]}
    if kind == "fleet":
        from vigil import fleet

        made = fleet.widgets(data, fleet.sessions(spec), now, fleet.open_asks(spec), ctx)
    else:
        runs = cost.read_runs(now - dt.timedelta(days=7))
        made = widgets(data, runs, now, _max_items(_props_schema("Week", spec), "entries"), ctx)
    every_s = (spec or {}).get("schedule", {}).get("every_s") or KINDS[kind]["every_s"]
    out, failed, schemas = [], [], {}
    for key, (component, props, *rest) in made.items():
        if down:
            continue
        args = ["push", board_id, key, "--type", component]
        if rest:  # a widget the definition does not list, or one whose place the feed sets: layout on the push
            args += _push_flags(rest[0], ttl_s=2 * every_s + 60)
        if component not in schemas:
            schemas[component] = _props_schema(component, spec)
        try:  # one widget vinea refuses must not keep the others off the board
            pushed = fit(props, schemas[component])
            _vinea(args, stdin=json.dumps(pushed), spec=spec)
        except RuntimeError as e:
            down = _unreachable(e)
            if not down:
                failed.append(f"{key}: {e}")
            continue
        out.append(key)
        if key == press.LIST_KEY:  # the revision a press must carry, and the item keys it may name
            press.record_write(kind, board_id, pushed, rest[0].get("refs") or {}, spec)
            press.retire_old(kind, board_id, spec)
    if kind == "board":
        _retire_cards(board_id, [k for k in made if k.startswith("job-")], spec)
    if down:
        left = len(made) - len(out)
        raise RuntimeError(f"{down} unreachable; {left} widget{'s' * (left != 1)} not pushed")
    if failed:
        raise RuntimeError(f"{len(failed)} of {len(made)} widgets not pushed: " + "; ".join(failed))
    return out


def _refresh_definition(board_id: str, kind: str, spec: dict | None) -> str | None:
    """Render the shipped definition again with connect's inputs (the installed every_s, the ask_to the definition on
    disk holds, else the config's) and apply it when it differs from the one on disk. None when nothing changed or
    when there is no definition on disk (the board was not connected by this vigil)."""
    from vigil import __version__

    path = definition_path(kind)
    if not path.is_file():
        return None
    try:
        old = json.loads(path.read_text())
    except ValueError:
        old = None
    every_s = (spec or {}).get("schedule", {}).get("every_s") or KINDS[kind]["every_s"]
    ask_to = (old.get("ask_to") if isinstance(old, dict) else None) or config.board_ask_to()
    d = render_definition(board_id, every_s, ask_to, kind)
    if d == old:
        return None
    with state.private_open(path, "w") as f:
        f.write(json.dumps(d, indent=2) + "\n")
    _vinea(["apply", str(path)], spec=spec)
    return f"board definition updated from vigil {__version__}"


def _unreachable(e: Exception) -> str | None:
    """The server's address when vinea's error says it could not be reached ("vinea push failed: https://x unreachable:
    Unable to connect"); None for any other error, which concerns one widget only."""
    m = re.search(r"(\S+) unreachable\b", str(e))
    return m.group(1) if m else None


def _props_schema(component: str, spec: dict | None = None) -> dict:
    """The props schema vinea enforces for a component, from `vinea components <name>`; {} when it cannot be read
    (the push then goes as made, and vinea's answer says what it refused)."""
    try:
        schema = json.loads(_vinea(["components", component], spec=spec)).get("props_schema")
    except (RuntimeError, ValueError, AttributeError):
        return {}
    return schema if isinstance(schema, dict) else {}


def _max_items(schema: dict, key: str) -> int | None:
    """maxItems of the list property key in a props schema; None when it names none."""
    n = ((schema.get("properties") or {}).get(key) or {}).get("maxItems")
    return n if isinstance(n, int) and n >= 0 else None


def _u16(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2  # a JSON Schema maxLength checked in JavaScript counts UTF-16 units


def _branch(schema: dict, value) -> dict:
    """The branch of an anyOf/oneOf that fits the value's JSON type (a string or a number, say); the schema itself
    without one."""
    kind = ("string" if isinstance(value, str) else "array" if isinstance(value, list)
            else "object" if isinstance(value, dict) else None)
    for b in (schema.get("anyOf") or schema.get("oneOf") or []):
        if isinstance(b, dict) and b.get("type") == kind:
            return b
    return schema


def fit(value, schema):
    """value cut to the limits of schema, a component's JSON schema read at the push: a string longer than maxLength ends in an
    ellipsis, a list keeps its first maxItems entries, objects and lists are walked. One field too long never fails a
    push; the limits come from the board itself, so a changed limit needs no change here."""
    if not isinstance(schema, dict):
        return value
    schema = _branch(schema, value)
    if isinstance(value, str):
        n = schema.get("maxLength")
        if not isinstance(n, int) or _u16(value) <= n:
            return value
        value = value[:n]
        while value and _u16(value) > n - 1:
            value = value[:-1]
        return value.rstrip() + "…" if n > 0 else ""
    if isinstance(value, list):
        n = schema.get("maxItems")
        return [fit(v, schema.get("items")) for v in (value[:n] if isinstance(n, int) else value)]
    if isinstance(value, dict):
        props, extra = schema.get("properties") or {}, schema.get("additionalProperties")
        return {k: fit(v, props.get(k, extra)) for k, v in value.items()}
    return value


def _push_flags(opts: dict, ttl_s: int) -> list[str]:
    flags = []
    for name in ("title", "section", "size", "order", "why"):
        if name in opts:
            flags += [f"--{name}", str(opts[name])]
    if opts.get("details"):
        flags.append("--details")
    if "section" in opts:  # not in the definition: the ttl the definition's widgets have
        flags += ["--ttl", str(ttl_s)]
    return flags


def _retire_cards(board_id: str, keys: list[str], spec: dict | None = None) -> None:
    """Remove the cards of jobs that are gone (and the per-project lists of 0.6.3): the keys pushed last time are
    kept beside the feed's state; a removal that fails (already gone) is reported, not fatal."""
    path = state.job_dir(PROJECT, JOB) / "lists.json"
    try:
        before = json.loads(path.read_text()) if path.exists() else []
    except (OSError, ValueError):
        before = []
    for key in before:
        if key not in keys:
            try:
                _vinea(["rm", board_id, key], spec=spec)
            except RuntimeError as e:
                print(f"could not remove {key}: {e}", file=sys.stderr)
    if before != keys:
        state.ensure_dir(path.parent)
        with state.private_open(path, "w") as f:
            f.write(json.dumps(keys) + "\n")


def _in(iso: str, now: dt.datetime) -> str:
    t = state.parse_iso(iso)
    secs = (t - now).total_seconds() if t else 0
    return f"in {format_duration(secs)}" if secs > 0 else "now"


def _hhmm(iso: str | None) -> str:
    t = state.parse_iso(iso)
    return t.strftime("%a %H:%M") if t else "?"
