"""The boards' "Needs a look" list, each job on it fixable from the board: what happened, whose fix it is, the exact
command where the fix needs a terminal, and up to three buttons (Run now, Tell <owner>, Open in terminal).

A press is a vinea event; the feed that wrote the list reads the events on its next run and acts. Each press
is held to these conditions, each kept here:

1. A press acts only when its payload names vigil's writer as the widget's owner, operator is true, and rev is the
   revision this feed last wrote. Anything else is not acted on.
2. The item id is only a key into what this feed recorded when it wrote the list: the job, folder, owner and command
   come from vigil's own records (spec, status), never from text on the board or in the event.
3. Each press acts once (a cursor, saved before the act). A press older than MAX_AGE_S when read is not carried out
   and its item says so: a feed that was down runs none of the presses it missed.
4. Run now starts only a job that waits for no yes: one held, refused, changed since apply or waiting for a trust
   gets no run, and its item says it needs the terminal. The run itself refuses what apply did not record, as always.
5. Open in terminal opens a tab on this Mac (meum is local) running `vigil apply`; it never types the answer. The
   press does not say which device it came from beyond the device login's name, so the button says it opens on the Mac.

What vigil keeps: presses.json beside the feed's state (the cursor, the revision and the item keys of its last
write, and the last press per item for an hour). Nothing else.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys

from vigil import config, backend, state
from vigil.status import folder_arg as _q
from vigil.schedule import long_lived

LIST_KEY = "fixes"     # the List widget on both boards; the Status lists before it were "attention" and "jobs"
OLD_KEYS = {"board": "attention", "fleet": "jobs"}
MAX_AGE_S = 600        # a press read later than this is not carried out
RESULT_KEEP_S = 3600   # how long an item shows what its last press did
DETAIL_MAX = 400       # vinea refuses a List item's detail over 400 characters (its schema still says 4000)
RUN_GAP_S = 600        # no board Run now for a job within its schedule interval or this, whichever is shorter
MOST_PER_RUN = 10      # presses acted on in one feed run; the rest are said to be too many
LABELS = {"run": "Run now", "tell": "Tell", "open": "Open in terminal"}


# ---- the items ---------------------------------------------------------------------------------------------------

def item_id(kind: str, key: str) -> str:
    """An opaque key for an item, fixed for a job or folder: vinea's pattern, and nothing a press could steer."""
    return kind + hashlib.sha256(key.encode()).hexdigest()[:16]


def _cut(text: str, n: int = DETAIL_MAX) -> str:
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _detail(what: str, whose: str) -> str:
    """What happened, then whose fix it is: the second part is never cut away by a long reason."""
    tail = f". {whose}."
    return _cut(what, DETAIL_MAX - len(tail)) + tail


def _profile_prefix(spec: dict) -> str:
    from vigil.agent import profile_dir

    account = ((spec.get("agent") or {}).get("account")) or "default"
    return "" if account == "default" else f"CLAUDE_CONFIG_DIR={_q(str(profile_dir(account)))} "


def _untrusted(spec: dict | None) -> list[str]:
    """The folders of an agent job that its Claude profile has not trusted (cwd and added folders), from Claude's own
    record; [] when it cannot tell, so nobody is sent to a prompt on a guess."""
    if not spec or spec.get("kind") != "agent":
        return []
    from vigil.claudefiles import trust

    account = (spec.get("agent") or {}).get("account") or "default"
    folders = [spec.get("cwd") or spec.get("root"), *((spec.get("agent") or {}).get("add_dirs") or [])]
    return [f for f in dict.fromkeys(folders) if f and trust(account, f)[0] is False]


def waits(j: dict, spec: dict | None) -> tuple[str, list[dict], bool] | None:
    """(why, steps, apply) when the job waits for the person's yes on a terminal, else None. `apply`: the yes is a
    `vigil apply` in the job's folder (the only case Open in terminal is offered for). All from vigil's records: the
    status row's state, drift and needs, the spec's folders; never from an error's text."""
    from vigil.board import _needs

    folder = j.get("root") or ""
    own = bool(folder) and not j.get("file")  # vigil's own jobs: an apply in any folder records them
    apply_step = [{"text": "Approve what changed: vigil names it and asks, you answer on the terminal",
                   "command": "vigil apply" if own or not folder else f"cd {_q(folder)} && vigil apply"}]
    if j["state"] in ("unloaded", "unreadable"):
        return "launchd does not have it as applied", apply_step, not own
    needs = _needs(j)
    if needs == "trust":  # vigil trust applies too: it comes before a drift's apply
        return "its folder lost your consent", [{"text": "Consent to the folder's jobs again", "command": f"vigil trust {_q(folder)}"}], False
    if j.get("drift") or j.get("next_refused"):
        return "it changed since your vigil apply", apply_step, not own
    if needs == "apply":
        return "a run was refused until your vigil apply", apply_step, not own
    if needs == "python":
        return "vigil's interpreter changed", [{"text": "Record the interpreter once", "command": "vigil python install"}], False
    if needs == "login":
        return "its Claude profile is not logged in", [{"text": "Log the profile in with /login, then quit",
                                                        "command": _profile_prefix(spec or {}) + "claude"}], False
    if needs == "grant":
        return "macOS has not granted it access", [{"text": "Allow the program `vigil status -v` names in System Settings, Privacy & Security"}], False
    if j["state"] == "failing":
        folders = _untrusted(spec)
        if folders:
            return (f"Claude has not trusted {', '.join(config.short(f) for f in folders)}",
                    [{"text": f"Open Claude once in {config.short(f)}, accept the trust prompt, then quit",
                      "command": f"cd {_q(f)} && {_profile_prefix(spec or {})}claude"} for f in folders], False)
    return None


def _whose(j: dict, me: str | None) -> str:
    from vigil.board import mine

    owner = (j.get("owner") or "").strip()
    if mine(j, me):
        return "Yours to fix"
    return f"Its owner {owner} fixes it" if owner else "Its owner fixes it"


AXOS_PREFIXES = ("role:", "human:", "session:")


def axos_address(owner: str) -> bool:
    """A job's owner is free text; only an AXOS address (a role:, human: or session: with a name after it) can be told."""
    return any(owner.startswith(p) and len(owner) > len(p) for p in AXOS_PREFIXES)


def _tell_label(owner: str) -> str:
    return _cut("Tell " + owner.split(":", 1)[1].split("/")[-1], 40)


def _result_line(r: dict, row: dict | None) -> str:
    """What the item's last press did, with a run's outcome once it ended (from the job's own status)."""
    text = r["text"]
    since = state.parse_iso(r.get("run_from"))
    if since and row:
        cur, last = state.parse_iso(row.get("current_start")), state.parse_iso(row.get("last_start"))
        if row["state"] == "running" and cur and cur >= since:
            text = f"running since {_hhmm(row['current_start'])}"
        elif last and last >= since and row.get("last_result"):
            text = f"ran {_hhmm(row['last_start'])}: {row['last_result']}" + (
                f" (exit {row['last_exit']})" if row.get("last_exit") is not None else "")
    return _cut(f"{_hhmm(r['at'])}: {text}", 120)


def fix_items(jobs: list[dict], sync: dict | None, ctx: dict | None = None, me: str | None = None) -> tuple[list[dict], dict]:
    """(List items, refs): one item per job or folder that needs a look, with what happened and whose fix it is, the
    command where the fix needs a terminal, and the buttons this feed can carry out. refs maps each item id to what
    it names in vigil's records ({"job": [project, job]} or {"folder": root}) and the buttons it offered: the press
    is read against these, never against the board.

    ctx: {"tools": {"axos": path, "meum": path}} (the feed's recorded commands; a button whose command is not
    recorded is not offered), {"results": {id: {...}}} (the last press per item), {"specs": {(project, job): spec}}."""
    from vigil.board import _STATE, _trouble, mine

    ctx = ctx or {}
    tools, results, specs = ctx.get("tools") or {}, ctx.get("results") or {}, ctx.get("specs")
    items, refs, stopped = [], {}, 0
    for j in jobs:
        trouble = _trouble(j)
        if not trouble and not j.get("drift") and not j.get("stopped"):  # stopped: a consent wait before its refusal
            continue
        name = f"{j['project']}/{j['job']}"
        spec = specs.get((j["project"], j["job"])) if specs is not None else state.read_spec(j["project"], j["job"])
        drift = j.get("drift") and config.short_paths(f"drift: {j['drift']}")
        what = j["stopped"] if j.get("stopped") else "; ".join(
            t for t in (trouble and _cut(trouble, DETAIL_MAX // 2) if drift else trouble, drift) if t)  # the item says it all
        wait = waits(j, spec)
        buttons: list[dict] = []
        steps: list[dict] = []
        if wait:
            why, steps, apply_here = wait
            whose = f"Yours, on the terminal: {why}. No run from the board until then"
            if apply_here and tools.get("meum") and j.get("root"):
                buttons.append({"id": "open", "label": LABELS["open"], "guests": False,
                                "confirm": _cut(f"Opens a tab on the Mac running vigil apply in {config.short(j['root'])}", 120)})
        else:
            whose = _whose(j, me)
            if j["state"] == "held":
                whose += "; held for usage, it runs when the profile's usage allows. No run from the board"
            keepalive = long_lived(j.get("schedule"))
            if j["state"] in ("failing", "late", "down") and not keepalive and spec and not spec.get("builtin"):
                buttons.append({"id": "run", "label": LABELS["run"], "guests": False})
            owner = (j.get("owner") or "").strip()
            if (j["state"] in ("failing", "refused", "down") and axos_address(owner) and not mine(j, me)
                    and tools.get("axos")):
                buttons.append({"id": "tell", "label": _tell_label(owner), "guests": False,
                                "confirm": _cut(f"vigil sends {owner} the failure over AXOS, in vigil's words", 120)})
        dot = _STATE.get(j["state"], ("warn", ""))[0] if trouble else "warn"
        item = {"title": name, "state": "warn" if j.get("drift") and dot != "bad" else dot,
                "detail": _detail(what, whose)}
        if steps:
            item["steps"] = steps
        iid = item_id("j", f"{j.get('root') or ''}|{name}")
        item["id"] = iid
        if buttons:
            item["actions"] = buttons
        if iid in results:
            item["meta"] = [{"label": "Pressed", "value": _result_line(results[iid], j)}]
        refs[iid] = {"job": [j["project"], j["job"]], "buttons": [b["id"] for b in buttons]}
        items.append(item)
        if j.get("stopped"):
            items.insert(stopped, items.pop())  # a stopped job leads the list
            stopped += 1
    if sync and sync.get("on"):
        for f in (sync.get("report") or {}).get("folders") or []:
            st, root = f.get("state"), f.get("root") or ""
            if st not in ("conflict", "held", "unloadable", "failed", "no longer consented", "new"):
                continue
            item = {"title": config.short(root), "state": "info" if st == "new" else "warn",
                    "detail": _cut(config.short_paths(f"{st}: {f.get('detail') or ''}"))}
            if st in ("held", "conflict") and root:
                iid = item_id("f", root)
                item["detail"] = _detail(config.short_paths(f"{st}: {f.get('detail') or ''}"),
                                         "Yours, on the terminal: the tick waits for your vigil apply")
                item["steps"] = [{"text": "Approve what changed: vigil names it and asks, you answer on the terminal",
                                  "command": f"cd {_q(root)} && vigil apply"}]
                item["id"] = iid
                buttons = []
                if tools.get("meum"):
                    buttons.append({"id": "open", "label": LABELS["open"], "guests": False,
                                    "confirm": _cut(f"Opens a tab on the Mac running vigil apply in {config.short(root)}", 120)})
                    item["actions"] = buttons
                if iid in results:
                    item["meta"] = [{"label": "Pressed", "value": _result_line(results[iid], None)}]
                refs[iid] = {"folder": root, "buttons": [b["id"] for b in buttons]}
            elif st == "new":
                item["detail"] = _detail(config.short_paths(f"{st}: {f.get('detail') or ''}"),
                                         f"Yours: consent with vigil trust {_q(root)} on a terminal")
                item["steps"] = [{"text": "Consent to the folder's jobs", "command": f"vigil trust {_q(root)}"}]
            items.append(item)
    return items, refs


# ---- the presses -------------------------------------------------------------------------------------------------

def path(kind: str):
    from vigil.board import KINDS, PROJECT

    return state.job_dir(PROJECT, KINDS[kind]["job"]) / "presses.json"


def load(kind: str) -> dict:
    try:
        d = json.loads(path(kind).read_text())
    except (OSError, ValueError):
        d = {}
    if not isinstance(d, dict):
        d = {}
    d.setdefault("cursor", None)
    d.setdefault("written", {})
    d.setdefault("results", {})
    d.setdefault("retired", [])
    d.pop("runs", None)  # kept here before the spacing moved into the job's heartbeat; an old file's map is ignored
    return d


def save(kind: str, d: dict) -> None:
    now = state.now()
    d["results"] = {k: r for k, r in d["results"].items()
                    if (t := state.parse_iso(r.get("at"))) and (now - t).total_seconds() < RESULT_KEEP_S}
    p = path(kind)
    state.ensure_dir(p.parent)
    with state.private_open(p, "w") as f:
        f.write(json.dumps(d) + "\n")


def _same_list(read, pushed) -> bool:
    """True when the list vinea holds is exactly what vigil pushed: the whole props, every item and every button,
    after one JSON round trip on both sides (keys whose value is null are dropped on both). Nothing vinea adds on
    read is allowed: `vinea get --json` of a vigil board (2026-11-27) returns the list's props as pushed, items with
    exactly the keys vigil wrote, so a link, folded text, tags, a hide-until date or a changed button tone from
    another writer makes the list differ."""
    def bare(v):
        if isinstance(v, dict):
            return {k: bare(x) for k, x in v.items() if x is not None}
        if isinstance(v, list):
            return [bare(x) for x in v]
        return v

    try:
        return isinstance(read, dict) and bare(json.loads(json.dumps(read))) == bare(json.loads(json.dumps(pushed)))
    except (TypeError, ValueError):
        return False


def record_write(kind: str, board_id: str, pushed: dict, refs: dict, spec: dict | None) -> None:
    """After the list's push: the revision and the writer as vinea records them, read back as data (`vinea get
    --json`). Recorded only when the list vinea holds says what vigil just pushed, exactly
    (`_same_list`); if it differs, it was written again since, by anyone, so nothing is recorded and no press acts until the next clean
    write. The refs are the item keys of that write."""
    from vigil.board import _vinea

    rev = owner = None
    try:
        b = json.loads(_vinea(["get", board_id, "--json"], spec=spec))
        w = next((w for w in b.get("widgets") or [] if isinstance(w, dict) and w.get("key") == LIST_KEY), None)
        if w and isinstance(w.get("rev"), int) and isinstance(w.get("owner"), str) and w["owner"]:
            if _same_list(w.get("props"), pushed):
                rev, owner = w["rev"], w["owner"]
            else:
                print("vigil: the list changed between the push and the read-back; no press will act on it", file=sys.stderr)
    except (RuntimeError, ValueError, AttributeError) as e:
        print(f"vigil: could not read the list's writer back: {e}", file=sys.stderr)
    d = load(kind)
    d["written"] = {"rev": rev, "owner": owner, "refs": refs} if owner else {}
    save(kind, d)


def _events(board_id: str, since: int | None, spec: dict | None) -> tuple[list[dict], int | None]:
    from vigil.board import _vinea

    args = ["events", "--board", board_id] + (["--since", str(since)] if since is not None else [])
    data = json.loads(_vinea(args, spec=spec))
    rows = data.get("events") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise RuntimeError("vinea events gave no list")
    last = data.get("last_seq")
    return [e for e in rows if isinstance(e, dict) and isinstance(e.get("seq"), int)], last if isinstance(last, int) else None


def handle(kind: str, board_id: str, spec: dict | None, data: dict, now: dt.datetime | None = None) -> list[str]:
    """Read the presses on this feed's list since the cursor and act on each that passes; returns one line per press
    acted on or refused, for the feed's log. The first run only sets the cursor: nothing from before is acted on."""
    now = now or state.now()
    d = load(kind)
    lines: list[str] = []
    if d["cursor"] is None:
        _rows, last = _events(board_id, None, spec)
        d["cursor"] = max([last or 0, *(e["seq"] for e in _rows)])
        save(kind, d)
        return lines
    acted = 0
    for _page in range(10):
        rows, _last = _events(board_id, d["cursor"], spec)
        rows = sorted(e for e in ((e["seq"], e) for e in rows) if e[0] > d["cursor"])
        if not rows:
            break
        for seq, e in rows:
            d["cursor"] = seq
            save(kind, d)  # before the act: a press acts once, even if the act or this run dies
            verdict = _judge(e, d["written"], board_id, now)
            if verdict is None:
                continue
            iid, ref, button, refusal = verdict
            if refusal is None and acted >= MOST_PER_RUN:
                refusal = "not carried out: too many presses at once; press again"
            if refusal is None:
                acted += 1
                text, run_from = act(ref, button, spec, data, seq, _device(e))
            else:
                text, run_from = refusal, None
            d["results"][iid] = {"text": text, "at": state.iso(now), **({"run_from": run_from} if run_from else {})}
            save(kind, d)
            lines.append(f"press {seq} on {iid}: {text}")
        if len(rows) < 100:
            break
    return lines


def _device(e: dict) -> str:
    actor = e.get("actor") if isinstance(e.get("actor"), str) else ""
    return re.sub(r"[^A-Za-z0-9._-]", "", actor.removeprefix("device:"))[:40] or "a device"


def _judge(e: dict, written: dict, board_id: str, now: dt.datetime) -> tuple[str, dict, str, str | None] | None:
    """(item id, ref, button, refusal or None) for a press on this feed's list by vigil's writer; None for anything
    else (another widget or board, another writer's widget, no item vigil wrote), which is not acted on or shown."""
    if e.get("kind") != "press" or e.get("widget") != LIST_KEY or e.get("board") != board_id:
        return None
    p = e.get("payload")
    if not isinstance(p, dict) or not written.get("owner"):
        return None  # nothing recorded: no clean write of the list was read back, so no press acts
    # The revision check below proves the list was not rewritten, by anyone, since vigil wrote it. It does not prove
    # that the reader saw this content (vinea stamps the revision when it takes the press). The press's `owner` is
    # not compared: it is the name of the vinea login every local session shares, so it could not tell vigil's list
    # from another session's; the revision carries that.
    iid = p.get("item")
    ref = (written.get("refs") or {}).get(iid) if isinstance(iid, str) else None
    if not ref:
        return None  # condition 2: the id is a key into what vigil wrote; anything else names nothing
    button = p.get("button")
    if p.get("operator") is not True:
        return iid, ref, "", "not carried out: pressed by a login vigil does not act for"
    if not isinstance(p.get("rev"), int) or p.get("rev") != written.get("rev"):
        return iid, ref, "", "not carried out: the list changed before the press was read; press again"
    at = state.parse_iso(e.get("at")) if isinstance(e.get("at"), str) else None
    if not at or (at - now).total_seconds() > 60:
        return iid, ref, "", "not carried out: the press has no time this Mac's clock can place"
    if (now - at).total_seconds() > MAX_AGE_S:
        late = int((now - at).total_seconds() // 60)
        return iid, ref, "", f"not carried out: the press was read {late} min later (at most {MAX_AGE_S // 60} min)"
    if button not in (ref.get("buttons") or []):
        return iid, ref, "", "not carried out: that button was not on the item"
    return iid, ref, button, None


def act(ref: dict, button: str, spec: dict | None, data: dict, seq: int, device: str) -> tuple[str, str | None]:
    """Carry out one press that passed: the job, folder, owner and command from vigil's records as they are now.
    Returns (what happened, the run's start bound for Run now). The spacing rule reads the job's own heartbeat
    (`last_board_run`), so a press on either board counts."""
    from vigil.jobfile import recorded_tool

    rows = {(j["project"], j["job"]): j for j in data.get("jobs") or []}
    if "folder" in ref:
        root = ref["folder"]
        folders = [f for f in ((data.get("sync") or {}).get("report") or {}).get("folders") or []
                   if f.get("root") == root and f.get("state") in ("held", "conflict")]
        if button != "open" or not folders:
            return "not carried out: the folder no longer waits for an apply", None
        return _open(root, recorded_tool(spec, "meum"), device), None
    project, job = ref["job"]
    job_spec, row = state.read_spec(project, job), rows.get((project, job))
    if not job_spec or not row:
        return "not carried out: the job is no longer installed", None
    wait = waits(row, job_spec)
    if button == "run":
        if wait:
            return f"not carried out: needs the terminal ({wait[0]})", None
        if row["state"] in ("running", "held") or job_spec.get("builtin") or long_lived(job_spec.get("schedule")):
            return f"not carried out: the job is {row['state']}", None
        now = state.now()
        gap = min(((job_spec.get("schedule") or {}).get("every_s") or RUN_GAP_S), RUN_GAP_S)
        last = state.parse_iso(state.read_heartbeat(project, job).get("last_board_run"))
        if last and last > now:
            last = None  # a time in the future is no time: it would block the button for good; it is overwritten below
        if last and (now - last).total_seconds() < gap:
            return (f"not carried out: a board run started {int((now - last).total_seconds() // 60)} min ago "
                    f"(one per {max(gap // 60, 1)} min at most)"), None
        launcher = backend.launcher_path(project, job)
        if not launcher.is_file():
            return "not carried out: the job has no launcher; the terminal's vigil apply writes it", None
        # as a fire runs it (the job's own launcher, so its own interpreter), not as a run typed at a terminal: a press
        # is no person at a terminal (runner, `typed`). The trigger travels in the environment: the command line stays
        # the launcher's, which is what `vigil stop` recognises. The environment is a fire's, not the feed's.
        state.update_heartbeat(project, job, last_board_run=state.iso(now))  # before the launch: the run may write too
        _spawn([str(launcher)], str(state.state_root()), backend.fire_env("board"))
        return f"run started (pressed on {device})", state.iso(now)
    if button == "tell":
        owner = (job_spec.get("owner") or "").strip()
        from vigil.board import mine

        if not axos_address(owner) or mine(row) or row["state"] not in ("failing", "refused", "down"):
            return "not carried out: nothing to tell its owner now", None
        return _tell(owner, row, job_spec, recorded_tool(spec, "axos"), seq, device), None
    if button == "open":
        if not wait or not wait[2] or not job_spec.get("root"):
            return "not carried out: the job no longer waits for an apply", None
        return _open(job_spec["root"], recorded_tool(spec, "meum"), device), None
    return "not carried out: unknown button", None


def _spawn(argv: list[str], cwd: str, env: dict | None = None) -> None:
    """Start a run apart from the feed (its own session, no terminal): the feed does not wait for it."""
    subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def _call(argv: list[str], cwd: str | None, timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)


def _why(res: subprocess.CompletedProcess) -> str:
    lines = (res.stderr or res.stdout or "").strip().splitlines()
    return _cut(lines[-1] if lines else f"exit {res.returncode}", 70)


RESULT_WORDS = ("ok", "failed", "timeout", "stopped", "skipped")


def _what(row: dict) -> str:
    """The job's state in vigil's own words. The heartbeat is writable by the job, so only a known result word and an
    integer exit code are put in; anything else would read as vigil's text above the quoted block."""
    if row.get("state") == "down":
        return "keepalive job is not running"
    if row.get("wrapper_crashed") and isinstance(row.get("reason"), str):
        return row["reason"]  # a run that never ended: the last finished run's result is not the reason
    result, code = row.get("last_result"), row.get("last_exit")
    return (f"last run {result if result in RESULT_WORDS else '?'}"
            + (f" (exit {code})" if type(code) is int and code else ""))


def _stamp(v, now: dt.datetime | None = None) -> dt.datetime | None:
    """A heartbeat time the job may have written: one that does not parse, has no zone or lies after now counts as none,
    so a bad value neither stops the feed nor holds notes back."""
    try:
        t = state.parse_iso(v) if isinstance(v, str) else None
    except ValueError:
        return None
    if t is None or t.tzinfo is None or (now and t > now):
        return None
    return t


def _quoted_error(row: dict) -> str:
    """The job's last error output, cut to 600 characters and quoted under a line that says it is the job's text. Only Tell
    quotes it, because a person chose to send it; the automatic note names `vigil logs` instead, since error output can
    hold a secret and nobody looks at that note before it leaves."""
    if not row.get("last_error"):
        return ""
    return ("The job's own last error output follows, quoted; it is the job's text, not vigil's words:\n"
            + "".join(f"> {ln}\n" for ln in config.short_paths(row["last_error"])[:600].splitlines() or [""]))


def _tell(owner: str, row: dict, job_spec: dict, axos: str | None, seq: int, device: str = "a device") -> str:
    """Hand the job's state to its owner role on AXOS. The message says a person pressed Tell on the board and vigil
    only carries it, so the sender name "vigil" is not read as a session's own judgement."""
    if not axos:
        return "not carried out: the feed has no recorded axos command; `vigil apply` in any folder records it"
    name = f"{row['project']}/{row['job']}"
    from vigil.jobfile import this_host

    from vigil.consent import plain_text

    what = _what(row)
    body = (f"A person pressed Tell for {name} on {this_host()}'s vigil board (pressed on {device}); vigil carries "
            "the press to the job's owner and judges nothing itself.\n"
            f"{name}: {what}, at {plain_text(row.get('last_end') or '?', 40)}.\n"
            + _quoted_error(row)
            + f"Details: vigil status -v; vigil logs {name}.\n")
    argv = [axos, "send", "--name", "vigil", "--to", owner, "--summary", _cut(f"Tell pressed on the vigil board: {name} {what}", 120),
            "--body", body, "--dedupe", f"vigil-press-{seq}", "--json"]
    cwd = job_spec.get("root") if job_spec.get("root") and os.path.isdir(job_spec["root"]) else None
    try:
        res = _call(argv, cwd, 30)
    except (OSError, subprocess.SubprocessError) as e:
        return f"could not tell {owner}: {_cut(str(e), 70)}"
    if res.returncode != 0:
        return f"could not tell {owner}: {_why(res)}"
    try:
        mid = json.loads(res.stdout).get("id")
    except (ValueError, AttributeError):
        mid = None
    return f"told {owner}" + (f" (message {mid})" if isinstance(mid, int) else "")


def _open(root: str, meum: str | None, device: str) -> str:
    if not meum:
        return "not carried out: the feed has no recorded meum command; `vigil apply` in any folder records it"
    if not os.path.isdir(root):
        return f"not carried out: {config.short(root)} is not a folder now"
    try:  # the command only: vigil apply asks, and the person answers in the tab
        res = _call([meum, "tab", "new", "--cwd", root, "--command", "vigil apply"], None, 15)
    except (OSError, subprocess.SubprocessError) as e:
        return f"could not open a tab: {_cut(str(e), 70)}"
    if res.returncode != 0:
        return f"could not open a tab: {_why(res)}"
    return f"opened a tab on the Mac running vigil apply in {config.short(root)}; answer it there (pressed on {device})"


def retire_old(kind: str, board_id: str, spec: dict | None) -> None:
    """Remove the Status list this List replaced, once (the definition's next connect prunes it too)."""
    from vigil.board import _vinea

    d = load(kind)
    old = OLD_KEYS[kind]
    if old in d["retired"]:
        return
    try:
        _vinea(["rm", board_id, old], spec=spec)
    except RuntimeError as e:
        if "no widget" not in str(e):
            print(f"vigil: could not remove the old list {old}: {e}", file=sys.stderr)
            return
    d["retired"].append(old)
    save(kind, d)


def _hhmm(iso: str | None) -> str:
    t = state.parse_iso(iso)
    return t.astimezone().strftime("%H:%M") if t else "?"


# ---- telling the owner on its own ------------------------------------------------------------------------------

FAIL_TOLD_S = 1800  # a failure this long, seen by the feed, is told
NOTE_GAP = dt.timedelta(hours=24)  # one note per job in this time
RETRY_GAP = dt.timedelta(hours=1)  # a send that failed is tried again after this


def _when(t: dt.datetime) -> str:
    return t.astimezone().strftime("%a %d %b %H:%M")


def tell_owners(kind: str, data: dict, now: dt.datetime, feed_spec: dict | None) -> list[str]:
    """The owner of a job that keeps failing hears of it from vigil, once a day at most. Only the jobs board's feed
    sends: the fleet feed carries the same list, so two feeds would tell every owner twice.

    Time failing is counted in feed runs (heartbeat `fail_seen`), not by the clock: a feed runs only while the Mac is
    awake, so a sleeping laptop never counts as time failing. `failing_since` is the start of the current spell (the
    first feed that saw the job failing, or after an ok run), `told_at` the last note; a note waits until told_at + 24 h,
    whatever spells come and go in between. Returns one line per note sent or held back, for the feed's output."""
    if kind != "board":
        return []
    from vigil.board import mine
    from vigil.jobfile import recorded_tool, this_host

    on = config.tell_owner_on_failure()
    axos, lines = recorded_tool(feed_spec, "axos"), []
    every_s = ((feed_spec or {}).get("schedule") or {}).get("every_s") or 300
    for j in data.get("jobs") or []:
        if "project" not in j or "job" not in j or j.get("unreadable"):
            continue
        project, job, name = j["project"], j["job"], f"{j['project']}/{j['job']}"
        hb = state.read_heartbeat(project, job)
        if j.get("state") not in ("failing", "failed", "refused", "down"):  # late is no failure; an ok job ends the spell
            if hb.get("failing_since") or hb.get("fail_seen"):
                state.update_heartbeat(project, job, failing_since=None, fail_seen=0)
            continue
        since, told, ok = (_stamp(hb.get(k), now) for k in ("failing_since", "told_at", "last_ok"))
        once = j["state"] == "failed"  # a one-off that ran once and failed: it stays so for good, so one note, ever
        if once and told:
            continue
        if since is None or (ok and ok > since):  # a new spell: no failing_since yet, or an ok run came since
            since, seen = now, 1
            if told and now < told + NOTE_GAP:
                lines.append(f"vigil: {name} fails again; its owner was told at {_when(told)}, the next note waits "
                             f"until {_when(told + NOTE_GAP)}")
        else:
            seen = (hb["fail_seen"] if type(hb.get("fail_seen")) is int and hb["fail_seen"] > 0 else 0) + 1
        state.update_heartbeat(project, job, failing_since=state.iso(since), fail_seen=seen)
        spec = state.read_spec(project, job)
        owner = (j.get("owner") or "").strip()
        if (not on or not spec or not axos or not axos_address(owner)
                or mine(j, None) or (j["state"] == "down" and not long_lived(j.get("schedule")))):
            continue
        every = (spec.get("schedule") or {}).get("every_s")
        if j.get("next_refused") or once:  # a drift refusal waits for the person, a one-off has no next run: told at once
            ripe = True
        elif every and every <= FAIL_TOLD_S:
            ripe = int(j.get("consecutive_failures") or 0) >= 2
        else:
            ripe = seen * every_s >= FAIL_TOLD_S
        tried = _stamp(hb.get("tell_failed_at"), now)
        if not ripe or (told and now < told + NOTE_GAP) or (tried and now < tried + RETRY_GAP):
            continue
        lines.append(_auto_note(owner, j, spec, axos, now, since, this_host()))
        if lines[-1].startswith("told "):
            state.update_heartbeat(project, job, told_at=state.iso(now), tell_failed_at=None)
        else:  # a refused address stays refused: try again in an hour, not at every feed
            state.update_heartbeat(project, job, tell_failed_at=state.iso(now))
    return lines


def _auto_note(owner: str, j: dict, spec: dict, axos: str, now: dt.datetime, since: dt.datetime, host: str) -> str:
    from vigil.runner import CAUSES

    name = f"{j['project']}/{j['job']}"
    what, once = _what(j), j.get("state") == "failed"
    cause = j.get("cause") if j.get("cause") in CAUSES.values() else None  # vigil's fixed words only, never the job's
    # status.stopped_item without its command: a note that leaves the Mac names no consent command, only where the yes waits
    stopped = j.get("stopped") and j["stopped"].split(". Run:")[0] + "."
    body = (f"This is vigil's automatic report from {host}'s board; no person sent it, and vigil judges nothing itself.\n"
            + (f"{stopped}\n" if stopped else f"Job: {name} on {host}: {what}.\n")
            + (f"Why, in vigil's words: {cause}.\n" if cause and not stopped else "")
            + (f"It waits for the person's yes on a terminal on {host}; `vigil status` there names the command.\n"
               if j.get("next_refused") else "")
            + f"The job's output stays on {host}: vigil logs {name}\n"
            + ("" if stopped or once else f"Failing since {_when(since)}.\n")
            + ("It is a one-off: it ran once, failed and does not run again; vigil sends no further note about it.\n"
               if once else f"The next note about this job can come {_when(now + NOTE_GAP)} at the earliest.\n"))
    summary = (f"vigil: {stopped[:-1].replace(' is stopped', ' is STOPPED', 1)}" if stopped
               else f"vigil: {name} ran once and failed ({what})" + (f": {cause}" if cause else "") if once
               else f"vigil: {name} keeps failing ({what})" + (f": {cause}" if cause else ""))
    argv = [axos, "send", "--name", "vigil", "--to", owner, "--summary", _cut(summary, 120),
            "--body", body, "--dedupe", f"vigil-auto-{name}-{state.iso(now)[:13]}", "--json"]
    cwd = spec.get("root") if spec.get("root") and os.path.isdir(spec["root"]) else None
    try:
        res = _call(argv, cwd, 30)
    except (OSError, subprocess.SubprocessError) as e:
        return f"could not tell {owner} about {name}: {_cut(str(e), 70)}"
    if res.returncode != 0:
        return f"could not tell {owner} about {name}: {_why(res)}"
    if once:
        return f"told {owner} that {name} ran once and failed; no further note about it"
    return f"told {owner} that {name} keeps failing; the next note waits until {_when(now + NOTE_GAP)}"
