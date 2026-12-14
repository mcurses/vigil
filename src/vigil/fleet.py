"""The fleet strip: a read-only board of every live Claude session on this Mac and every vigil job that is not ok.

Everything normal is grey; colour only on a session that waits for someone, a failing or late job. The board stays
dark when nothing needs anyone (the control-room rule: a board that always has something lit has stopped ranking).
Each session row carries the command that focuses its terminal in meum; vigil only prints it, it never runs meum.
The listing is Claude Code's own (`claude agents --json`, the default profile); vigil reads it the way a run does.
"""

from __future__ import annotations

import datetime as dt
import os
import re

from vigil import agent, state
from vigil.board import failures, fixes_widget, headline
from vigil.press import LIST_KEY

PROFILE = "default"


def sessions(spec: dict | None = None) -> tuple[list[dict], str | None]:
    """(items, problem) from `claude agents --json --all` under the default profile, with the claude the feed's apply
    recorded; ([], why) when there is no usable listing, so the board says so instead of showing an empty fleet as
    quiet."""
    try:
        env = agent.profile_env(PROFILE, dict(os.environ))
    except agent.AgentError as e:
        return [], str(e)
    from vigil.jobfile import recorded_tool

    items, problem = agent.list_sessions(env, claude=recorded_tool(spec, "claude"))
    return items or [], problem


def open_asks(spec: dict | None = None) -> tuple[int | None, str | None]:
    """(count, problem): the open questions put to the person, from `axos asks --json`; (None, why)
    without the axos command or a usable answer. Vigil holds nothing of AXOS. The command is the path the feed's apply
    recorded; a feed recorded before
    that looks it up as before, and status notes it."""
    import json
    import subprocess

    from vigil.jobfile import recorded_tool, resolve_tool

    tools = (spec or {}).get("tools") or {}
    axos = recorded_tool(spec, "axos") if "axos" in tools else resolve_tool("axos")
    if not axos:
        return None, "the axos command was not found when the feed was applied" if "axos" in tools else "no axos command found"
    try:
        res = subprocess.run([axos, "asks", "--json"], capture_output=True, text=True, timeout=20,
                             stdin=subprocess.DEVNULL)
        data = json.loads(res.stdout) if res.returncode == 0 else None
    except (subprocess.SubprocessError, OSError, ValueError):
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("asks"), list):
        return None, "axos asks gave no listing"
    return sum(1 for a in data["asks"] if isinstance(a, dict) and not a.get("answer")), None


def _started(item: dict) -> str | None:
    raw = item.get("startedAt")
    try:
        ms = int(raw)
    except (TypeError, ValueError):
        return None
    return state.iso(dt.datetime.fromtimestamp(ms / 1000, tz=dt.timezone.utc).astimezone())


# what Claude Code writes as a waiting session's waitingFor (2.1.325, read from the binary on 2026-11-16): fixed labels,
# never the command or the question's text. The strip shows only these, so a later version that put a Bash command
# or a question's words there would show nothing on a board instead
WAITING_KINDS = frozenset({"permission prompt", "input needed", "dialog open", "worker request", "sandbox request",
                           "goal proposal"})


NAME_CHARS = 40  # a session's name on the strip: this long at most, plain characters only


def _plain(text: str) -> str:
    """A session's name or folder as the strip sends it to a board: letters, digits, space and `._:/-`, cut to
    NAME_CHARS; a name is free text and a folder's path names clients and people."""
    return re.sub(r"[^A-Za-z0-9 ._:/-]", "", text)[:NAME_CHARS].strip()


def session_rows(items: list[dict]) -> list[dict]:
    """One row per live session (one with a process): waiting first, then working, then idle. Finished or dead
    sessions (listed without a process) are not fleet."""
    rows = []
    for it in items:
        if not isinstance(it, dict) or "pid" not in it:
            continue
        status, st = it.get("status"), it.get("state")
        question = (it.get("waitingFor") or "").strip()
        shown = question if question in WAITING_KINDS else ""  # a label, never free text: it could quote a command
        if status == "waiting" or question or (st == "blocked" and status not in ("busy", "idle")):
            word, dot, rank = "waiting", "waiting", 0
        elif status == "busy" or st == "working":
            word, dot, rank = "working", "muted", 1
        else:
            word, dot, rank = "idle", "muted", 2
        uuid = it.get("sessionId") or ""
        row = {
            "session": _plain(it.get("name") or "") or _plain(it.get("id") or "") or uuid[:8] or "?",
            "folder": _plain(os.path.basename(it["cwd"].rstrip("/"))) or "-" if it.get("cwd") else "-",
            "state": {"state": dot, "text": word},
            "since": _started(it),
            "question": shown,
            "open": f"meum tab focus --claude-id {uuid[:8]}" if uuid else "-",
            "_rank": rank,
        }
        if word == "waiting":
            row["_tone"] = "warn"
        rows.append(row)
    rows.sort(key=lambda r: (r["_rank"], r["since"] or ""))
    for r in rows:
        del r["_rank"]
    return rows


def widgets(data: dict, listing: tuple[list[dict], str | None], now: dt.datetime,
            asks: tuple[int | None, str | None] = (None, None), ctx: dict | None = None) -> dict[str, tuple[str, dict]]:
    """{key: (component, props)} from `vigil status --json` data, the sessions listing and the open asks."""
    items, problem = listing
    n_asks, _asks_problem = asks
    rows = session_rows(items)
    waiting = sum(1 for r in rows if r["state"]["text"] == "waiting")
    working = sum(1 for r in rows if r["state"]["text"] == "working")
    idle = len(rows) - waiting - working
    from vigil.board import OLD_PROJECT, PROJECT

    # the feeds themselves: builtin, so no file; a folder's job of the same name under project vigil is counted
    jobs = [j for j in data["jobs"] if not (j["project"] in (PROJECT, OLD_PROJECT) and j["job"] in ("board-feed", "fleet-feed")
                                            and j.get("file") is None)]
    # as on the board: what he must clear with a command and his own failed jobs wait for him; a failure of a job a
    # role or another person owns, or a late one, is no count of his
    split = failures(jobs, data.get("sync"))
    his = len(split["clear"]) + len(split["yours"])
    others = len(split["others"])
    lit = waiting + his + (n_asks or 0)

    if problem:
        status, st = "no session listing", "waiting" if his else "warn"  # warn stays on the board
        line = f"Claude's listing gave nothing ({problem[:70]}); jobs: {his or 'nothing'} for you"
    elif lit:
        jobs_status, _what = headline(split)
        # only jobs wait: the board's words for what to do; anything else besides: the count
        status = jobs_status if lit == his else f"{lit} need{'s' if lit == 1 else ''} you"
        st = "waiting"  # what waits for the person
        parts = []
        if waiting:
            parts.append(f"{waiting} session{'s' if waiting != 1 else ''} wait{'s' if waiting == 1 else ''} for you")
        if n_asks:
            parts.append(f"{n_asks} question{'s' if n_asks != 1 else ''} for you in AXOS")
        if his:
            parts.append(f"{his} job{'s' if his != 1 else ''} for you")
        line = "; ".join(parts) + f". {working} working, {idle} idle on {data['host']}."
    else:
        status, st = "all quiet", "ok"
        line = f"{len(rows)} session{'s' if len(rows) != 1 else ''} on {data['host']}: {working} working, {idle} idle."
    summary = {"status": status, "state": st, "line": line, "figures": [
        {"label": "sessions waiting", "value": waiting, "tone": "warn" if waiting else "muted"},
        {"label": "questions in AXOS", "value": n_asks if n_asks is not None else "-", "tone": "warn" if n_asks else "muted"},
        {"label": "jobs for you", "value": his, "tone": "warn" if his else "muted"},
        {"label": "others' failing", "value": others, "tone": "muted"},
    ]}
    table = {
        "columns": [
            {"key": "session", "label": "Session"}, {"key": "state", "label": "State", "kind": "state"},
            {"key": "folder", "label": "Folder"}, {"key": "since", "label": "Since", "kind": "ago"},
            {"key": "question", "label": "Waiting for"}, {"key": "open", "label": "Open"},
        ],
        "rows": rows,
        "empty": "no live Claude session on this Mac" if not problem else f"no listing: {problem[:100]}",
    }
    component, props, opts = fixes_widget(jobs, data.get("sync"), ctx, order=30, holds=data.get("holds"), now=now)
    # the board's list, with its buttons
    if props["items"][:1] == [{"title": "nothing needs a look", "state": "ok"}]:
        props = {"items": [{"title": "every job is ok", "state": "muted"}] + props["items"][1:]}
    return {"summary": ("Summary", summary), "sessions": ("Table", table), LIST_KEY: (component, props, opts)}
