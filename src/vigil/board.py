"""vigil's own board in vinea: this Mac's jobs, what needs a look, and what the runs cost.

`vigil board connect` applies the definition shipped here (board.json) to a board of this Mac through the vinea
command and installs one vigil job, vigil/board-feed, that pushes the data every few minutes, also through the vinea
command. vinea's address and token stay in vinea's own configuration: vigil never reads or holds them, it only runs
`vinea`. Without the vinea command there is no board, and nothing else changes.
"""

from __future__ import annotations

import datetime as dt
import getpass
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from vigil import cost, launchd, state, status as statusmod
from vigil.jobfile import RESERVED_PROJECT, Job, this_host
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
              "every_s": 60, "what": "this Mac's fleet strip (live Claude sessions and jobs that are not ok)"},
}


def kind_of_job(job: str) -> str | None:
    return next((k for k, v in KINDS.items() if v["job"] == job), None)
VINEA_TIMEOUT_S = 60

_STATE = {  # vigil state -> vinea state dot and the word on the chip
    "ok": ("ok", "ok"), "running": ("running", "running"), "waiting": ("waiting", "waiting"),
    "late": ("warn", "late"), "held": ("warn", "held"), "failing": ("bad", "failing"), "down": ("bad", "down"),
    "unloaded": ("muted", "unloaded"), "stopped": ("muted", "stopped"), "skipped": ("info", "skipped"),
    "done": ("muted", "done"), "unknown": ("warn", "unknown"), "unreadable": ("warn", "unreadable"),
}
_TONE = {"late": "warn", "held": "warn", "failing": "bad", "down": "bad", "unreadable": "warn"}


def default_board_id(kind: str = "board") -> str:
    """<user>/<host>/vigil (or /fleet): a board of this machine, not of a repo (the owner's naming, 2026-11-04)."""
    return f"{getpass.getuser()}/{this_host()}/{KINDS[kind]['suffix']}"


def vinea_bin() -> str:
    found = os.environ.get("VIGIL_VINEA") or shutil.which("vinea")
    if not found:
        raise RuntimeError("the vinea command is not on PATH: install vinea and set it up (vinea --help), then retry")
    return found


def _vinea(args: list[str], stdin: str = "") -> str:
    try:
        res = subprocess.run([vinea_bin(), *args], input=stdin, capture_output=True, text=True,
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


def feed_job(board_id: str, every_s: int, kind: str = "board") -> Job:
    """The feed as a Job, so its spec comes from the one builder every job uses and apply can check it like any
    other (launcher, plist, settings); builtin says it has no job file and is not removed when none lists it."""
    root = str(state.state_root())
    return Job(
        project=PROJECT, name=KINDS[kind]["job"], kind="script", schedule=Schedule.from_dict({"every_s": every_s}),
        host=[this_host()], owner="vigil", why=f"feeds {KINDS[kind]['what']} {board_id} in vinea", root=root,
        # -P: the working directory (the state root) is not on the import path, so nothing planted there runs
        run=[sys.executable, "-P", "-m", "vigil", kind, "feed", "--board", board_id], shell=False, cwd=root,
        timeout=120, grace=120 + max(60, every_s // 10), run_at_load=True, restart_delay=10,
        builtin=True, board=board_id,
    )


def feed_spec(board_id: str, every_s: int, kind: str = "board") -> dict:
    return feed_job(board_id, every_s, kind).to_spec()


def connect(board_id: str, every_s: int | None = None, ask_to: str | None = None, kind: str = "board") -> list[str]:
    from vigil import apply as applymod

    every_s = every_s or KINDS[kind]["every_s"]
    vinea_bin()
    d = render_definition(board_id, every_s, ask_to, kind)
    path = definition_path(kind)
    state.ensure_dir(path.parent)
    with state.private_open(path, "w") as f:  # it names the board and the address questions go to
        f.write(json.dumps(d, indent=2) + "\n")
    out = _vinea(["apply", str(path)])
    lines = [l for l in out.strip().splitlines() if l]
    spec = feed_spec(board_id, every_s, kind)
    old = state.read_spec(OLD_PROJECT, KINDS[kind]["job"])
    if old and old.get("builtin"):  # the feed from before 0.6.0, under the project name vigil: retired here
        _remove(old)
        lines.append(f"retired {OLD_PROJECT}/{KINDS[kind]['job']}: the feeds now live under {PROJECT}")
    here = state.read_spec(PROJECT, KINDS[kind]["job"])
    if here and not here.get("builtin"):
        raise RuntimeError(f"{PROJECT}/{KINDS[kind]['job']} is installed from {here.get('root')} and is not vigil's feed; "
                           "remove it first")
    applymod.install(spec)
    lines.append(f"installed {PROJECT}/{KINDS[kind]['job']}: every {format_duration(every_s)}, feeds {board_id}")
    if ask_to:
        lines.append(f"questions typed on the board go to {ask_to}, which answers on the board's Answers tab")
    return lines


def _remove(spec: dict) -> None:
    launchd.unload(spec["label"])
    for path in (launchd.plist_path(spec["label"]), launchd.launcher_path(spec["project"], spec["job"])):
        if path.exists():
            path.unlink()
    state.remove_spec(spec["project"], spec["job"])


def disconnect(kind: str = "board") -> str:
    job = KINDS[kind]["job"]
    spec = state.read_spec(PROJECT, job) or state.read_spec(OLD_PROJECT, job)
    if not spec:
        return "not connected"
    _remove(spec)
    return f"removed {spec['project']}/{job}; the board {spec.get('board', '')} stays in vinea until deleted there".replace("  ", " ")


def connected(kind: str = "board") -> dict | None:
    return state.read_spec(PROJECT, KINDS[kind]["job"]) or state.read_spec(OLD_PROJECT, KINDS[kind]["job"])


# ---- the feed --------------------------------------------------------------------------------------------------

def widgets(data: dict, runs: list[dict], now: dt.datetime) -> dict[str, tuple[str, dict]]:
    """{key: (component, props)} from `vigil status --json` data and the run records of the last 7 days."""
    jobs = data["jobs"]
    by_state: dict[str, int] = {}
    for j in jobs:
        if j["project"] == PROJECT and j["job"] == JOB and j["state"] == "running":
            continue  # the feed itself, running to write this
        by_state[j["state"]] = by_state.get(j["state"], 0) + 1
    late = by_state.get("late", 0) + by_state.get("held", 0)  # held: due, but usage was over the limit
    failing = by_state.get("failing", 0) + by_state.get("down", 0)
    running = by_state.get("running", 0)

    if not jobs:
        status, st = "nothing installed", "muted"
    elif failing:
        status, st = f"{failing} failing", "bad"
    elif late:
        status, st = f"{late} late", "warn"
    elif running:
        status, st = f"{running} running", "running"
    else:
        status, st = "all ok", "ok"
    nxt = min((j for j in jobs if j["next_run"]), key=lambda j: j["next_run"], default=None)
    line = f"{len(jobs)} jobs on {data['host']}"
    if nxt:
        line += f"; next {nxt['project']}/{nxt['job']} {_in(nxt['next_run'], now)}"
    summary = {"status": status, "state": st, "line": line[:120], "figures": [
        {"label": "jobs", "value": len(jobs)},
        {"label": "late or held", "value": late, "tone": "warn" if late else "muted"},
        {"label": "failing", "value": failing, "tone": "bad" if failing else "muted"},
        {"label": "running", "value": running, "tone": "info" if running else "muted"},
    ]}

    items = attention_items(jobs, data.get("sync"))
    if not items:
        items.append({"label": "nothing needs a look", "state": "ok"})
    attention = {"items": items[:200]}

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
        "rows": rows[:500], "group": "project", "empty": "no jobs installed on this Mac: vigil apply in a project",
    }

    days = [(now - dt.timedelta(days=i)).date() for i in range(6, -1, -1)]
    per_day = {d: {"ok": 0, "failed": 0, "skipped": 0} for d in days}
    for r in runs:
        start = state.parse_iso(r.get("start"))
        if not start:
            continue
        bucket = per_day.get(start.astimezone(now.tzinfo).date())
        if bucket is None:
            continue
        res = r.get("result")
        bucket["skipped" if res == "skipped" else "ok" if res == "ok" else "failed"] += 1
    chart = {
        "kind": "stacked-bar", "x": [d.strftime("%a %-d") for d in days],
        "series": [{"name": n, "data": [per_day[d][n] for d in days]} for n in ("ok", "failed", "skipped")],
    }

    summ = cost.summarize(runs, now - dt.timedelta(days=7), now)
    t = summ["total"]["tokens"]
    total = sum(t.values())
    unknown = summ["total"].get("tokens_unknown", 0)
    tokens = {"label": "tokens, 7 days", "value": cost.fmt_tokens(total) + ("+?" if unknown else ""),
              "sub": (f"output {cost.fmt_tokens(t['output'])}, cache read {cost.fmt_tokens(t['cache_read'])}, "
                      f"{summ['total']['runs']} runs" + (f", {unknown} uncounted" if unknown else ""))[:120]}
    from vigil.agent import window_name

    by_prof = summ["usage_delta_by_profile"]
    # every 7-day window, general and per model: the one that binds the runs is whichever is highest
    weekly = sorted(((v, p, w) for p, ws in by_prof.items() for w, v in ws.items()
                     if w.startswith("seven_day") and v is not None), reverse=True)
    if weekly:
        worst, prof, window = weekly[0]
        usage = {"label": f"{window_name(window)} window used by jobs", "value": f"{worst:g}", "unit": "%",
                 "sub": ", ".join(f"{window_name(w)} on {p} {v:g}%" for v, p, w in weekly[:3])[:120],
                 "meter": {"value": min(worst, 100), "max": 100, "tone": "bad" if worst > 50 else "warn" if worst > 25 else "ok"}}
    else:
        usage = {"label": "weekly allowance used by jobs", "value": "-", "sub": "no usage readings from agent runs yet",
                 "tone": "muted"}
    made: dict[str, tuple] = {"summary": ("Summary", summary), "attention": ("Status", attention)}
    made.update(project_lists(jobs, now))
    # the table stays as the fallback view, folded at the bottom of the Jobs tab (the reader's word, 2026-11-07)
    made["jobs"] = ("Table", table, {"title": "All jobs as a table", "section": "jobs", "size": "full", "order": 1000,
                                     "details": True,
                                     "why": "the fallback view: every job in one table, when the cards above are not enough"})
    made.update({"runs": ("Chart", chart), "tokens": ("Metric", tokens), "usage": ("Metric", usage)})
    return made


def project_lists(jobs: list[dict], now: dt.datetime) -> dict[str, tuple]:
    """One List per project on the Jobs tab, a card per job: its state, what it is for, last and next run. The feeds'
    own project (this-mac) comes last. Keys are jobs-<project>, so the feed can retire the list of a project that is
    gone."""
    by_project: dict[str, list[dict]] = {}
    for j in jobs:
        by_project.setdefault(j["project"], []).append(j)
    made = {}
    for i, project in enumerate(sorted(by_project, key=lambda p: (p == PROJECT, p))):
        items = [_card(j, now) for j in by_project[project]]
        made[f"jobs-{project}"] = ("List", {"items": items[:200]}, {
            "title": project, "section": "jobs", "size": "full", "order": 10 * (i + 1),
            "why": f"the jobs of {project}: what each is for, its state, last and next run",
        })
    return made


def _card(j: dict, now: dt.datetime) -> dict:
    """A job as a List item: the dot says the state, the detail opens with what is wrong (if anything) and then
    what the job is for; the meta lines give schedule, last run, next run and owner."""
    dot, word = _state_of(j)
    lines = []
    trouble = _trouble(j)
    if trouble:
        lines.append(f"**{word}**: {trouble}")
    elif j["state"] == "running":
        lines.append(f"**running** since {_hhmm(j['current_start'])}")
    elif word != "ok":  # skipped, stopped, done, waiting…: the reason, when the last run left one
        lines.append(f"**{word}**" + (f": {j['last_error'][:300]}" if j.get("last_error") else ""))
    if j.get("why"):
        lines.append(j["why"])
    meta = [{"label": "schedule", "value": j["schedule_text"][:120]}]
    if j["last_end"]:
        last = f"{_hhmm(j['last_end'])}, {j['last_result'] or '-'}"
        if j["last_result"] and j["last_exit"]:
            last += f" (exit {j['last_exit']})"
        took = _took(j)
        if took and j["last_result"] != "skipped":
            last += f", took {took}"
        meta.append({"label": "last run", "value": last[:120]})
    if j["next_run"]:
        meta.append({"label": "next", "value": f"{_hhmm(j['next_run'])}, {_in(j['next_run'], now)}"})
    meta.append({"label": "owner", "value": (j["owner"] or "-")[:120]})
    return {"title": j["job"][:200], "state": dot, "detail": "\n\n".join(lines)[:4000], "meta": meta}


def _state_of(j: dict) -> tuple[str, str]:
    """vinea's dot and the word for a job's state; the feed itself, running to write this, shows its last result."""
    st_name = j["state"]
    if j["project"] == PROJECT and j["job"] in (JOB, KINDS["fleet"]["job"]) and st_name == "running":
        st_name = "ok" if j.get("last_result") in ("ok", None) else "failing"
    return _STATE.get(st_name, ("info", st_name))


def _result(j: dict) -> str:
    return ((j["last_result"] or "-") + (f" ({j['last_exit']})" if j["last_result"] and j["last_exit"] else "")
            + (f": {j['last_error'][:60]}" if j["last_result"] == "skipped" and j.get("last_error") else ""))


def _took(j: dict) -> str | None:
    secs = j["last_work_s"] if j.get("last_work_s") is not None else j["last_duration_s"]
    return format_duration(secs) if secs is not None else None


def _trouble(j: dict) -> str | None:
    """Why a job needs a look, in one line; None when it does not."""
    if j["state"] not in ("late", "held", "failing", "down", "unloaded", "unreadable"):
        return None
    return {"late": f"late since {_hhmm(j['late_since'])}, {j['schedule_text']}",
            "held": "due, but the profile's usage was over the job's limit: " + (j.get("last_error") or "")[:100],
            "failing": f"last run {j['last_result'] or '?'}" + (f" (exit {j['last_exit']})" if j["last_exit"] else "")
                       + (f": {j['last_error']}" if j.get("last_error") else ""),
            "down": "keepalive job is not running",
            "unloaded": "spec installed, launchd does not have it: run vigil apply",
            "unreadable": j.get("error") or "spec.json cannot be read"}[j["state"]]


def attention_items(jobs: list[dict], sync: dict | None = None) -> list[dict]:
    """The jobs that need a look, as Status items: late, failing, down, unloaded, unreadable; then the folders the
    tick could not apply (a conflict, a file that does not load)."""
    items = []
    for j in jobs:
        trouble = _trouble(j)
        if trouble:
            items.append({"label": f"{j['project']}/{j['job']}", "state": _STATE[j["state"]][0], "detail": trouble[:160]})
    if sync and sync.get("on"):
        from vigil.sync import attention

        items += attention(sync.get("report"))
    return items


def feed(board_id: str, kind: str = "board") -> list[str]:
    now = state.now()
    data = statusmod.collect()
    if kind == "fleet":
        from vigil import fleet

        made = fleet.widgets(data, fleet.sessions(), now, fleet.open_asks())
    else:
        runs = cost.read_runs(now - dt.timedelta(days=7))
        made = widgets(data, runs, now)
    spec = connected(kind)
    every_s = (spec or {}).get("schedule", {}).get("every_s") or KINDS[kind]["every_s"]
    out = []
    for key, (component, props, *rest) in made.items():
        args = ["push", board_id, key, "--type", component]
        if rest:  # a widget the definition does not list, or one whose place the feed sets: layout on the push
            args += _push_flags(rest[0], ttl_s=2 * every_s + 60)
        _vinea(args, stdin=json.dumps(props))
        out.append(key)
    if kind == "board":
        _retire_lists(board_id, [k for k in made if k.startswith("jobs-")])
    return out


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


def _retire_lists(board_id: str, keys: list[str]) -> None:
    """Remove the per-project lists of projects that are gone: the keys pushed last time are kept beside the feed's
    state; a removal that fails (already gone) is reported, not fatal."""
    path = state.job_dir(PROJECT, JOB) / "lists.json"
    try:
        before = json.loads(path.read_text()) if path.exists() else []
    except (OSError, ValueError):
        before = []
    for key in before:
        if key not in keys:
            try:
                _vinea(["rm", board_id, key])
            except RuntimeError as e:
                print(f"could not remove {key}: {e}", file=sys.stderr)
    if before != keys:
        state.ensure_dir(path.parent)
        path.write_text(json.dumps(keys) + "\n")


def _in(iso: str, now: dt.datetime) -> str:
    t = state.parse_iso(iso)
    secs = (t - now).total_seconds() if t else 0
    return f"in {format_duration(secs)}" if secs > 0 else "now"


def _hhmm(iso: str | None) -> str:
    t = state.parse_iso(iso)
    return t.strftime("%a %H:%M") if t else "?"
