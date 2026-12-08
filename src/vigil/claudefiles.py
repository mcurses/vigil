"""Claude Code's private files, read in one place: none of them is a public interface.

What vigil reads besides Claude's CLI, checked against Claude Code 2.1.332:
- the profile's config (<profile>/.claude.json, the default profile's beside ~/.claude): `projects[folder]
  .hasTrustDialogAccepted`, whether the profile trusted a folder;
- `plugins/installed_plugins.json` in the profile: {"plugins": {"axos@axos": ...}}, whether AXOS is there;
- the profile's `settings.json`: the `model` it names;
- the session listing (`claude agents --json --all`): an array of sessions with id, state, status and sessionId;
- the session's transcript (`projects/<folder slug>/<uuid>.jsonl`): records of type user, assistant and system.

Each reader returns its value and, when the file is there but not of the shape expected, a note "Claude's files
changed shape: <which file>" that `vigil status` shows. A reader that cannot tell says so (None), never the harsher answer: a trust key it cannot find reads as
"cannot tell", never as untrusted.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

SHAPE = "Claude's files changed shape: "


def shape_note(which: str) -> str:
    return SHAPE + which


def profile_dir(account: str) -> Path:
    from vigil import config

    home = Path(os.environ.get("CLAUDE_PROFILE_HOME") or config._account_home())
    return home / ".claude" if account == "default" else home / f".claude-{account}"


def config_json(account: str) -> Path:
    """The profile's .claude.json: the default profile keeps it next to ~/.claude, a named one inside its directory."""
    d = profile_dir(account)
    return d.parent / ".claude.json" if account == "default" else d / ".claude.json"


_json_read: dict[str, tuple[tuple[int, int], object]] = {}  # path -> ((mtime_ns, size), parsed); status asks per folder


def _read_json(path: Path):
    """The parsed file; FileNotFoundError when it is not there, ValueError when it is not JSON. Read again only when
    the file changed: a profile's .claude.json is large, and status asks it once per folder of every agent job."""
    st = path.stat()
    key = (st.st_mtime_ns, st.st_size)
    hit = _json_read.get(str(path))
    if hit and hit[0] == key:
        return hit[1]
    data = json.loads(path.read_text())
    _json_read[str(path)] = (key, data)
    return data


TRUST_KEY = "hasTrustDialogAccepted"


def trust(account: str, cwd: str) -> tuple[bool | None, str | None]:
    """(whether the profile accepted the trust prompt for this folder, note). None when it cannot be told: the file is
    missing or unreadable, or holds no projects; with a note when the file is there but not of the shape expected (the
    folder's entry without the key, or no entry anywhere that carries it). False only for a folder that has no entry
    while the others carry the key: Claude never opened it under this profile."""
    path = config_json(account)
    try:
        data = _read_json(path)
    except OSError:
        return None, None
    except ValueError:
        return None, shape_note(f"{path.name} of profile {account}")
    projects = data.get("projects") if isinstance(data, dict) else None
    if projects is None:
        return None, None  # a profile that never opened a folder
    note = shape_note(f"{path.name} of profile {account} (trust)")
    if not isinstance(projects, dict):
        return None, note
    entry = projects.get(os.path.realpath(cwd)) or projects.get(cwd)
    if entry is None:
        if projects and not any(isinstance(v, dict) and TRUST_KEY in v for v in projects.values()):
            return None, note
        return False, None
    if not isinstance(entry, dict) or not isinstance(entry.get(TRUST_KEY), bool):
        return None, note
    return entry[TRUST_KEY], None


def axos_installed(account: str) -> tuple[bool, str | None]:
    """(whether the profile has the AXOS plugin, note). A file of another shape is searched for the plugin's name as
    text, as before, and noted."""
    path = profile_dir(account) / "plugins" / "installed_plugins.json"
    try:
        text = path.read_text()
    except OSError:
        return False, None
    try:
        plugins = json.loads(text).get("plugins")
    except (ValueError, AttributeError):
        plugins = None
    if isinstance(plugins, dict):
        return "axos@axos" in plugins, None  # listed is installed, as the text search had it
    return '"axos@axos"' in text, shape_note(f"{path.name} of profile {account}")


def profile_model(account: str) -> tuple[str | None, str | None]:
    """(the model the profile's own settings.json names, note). None without the file or the key."""
    path = profile_dir(account) / "settings.json"
    try:
        data = json.loads(path.read_text())
    except OSError:
        return None, None
    except ValueError:
        return None, shape_note(f"{path.name} of profile {account}")
    if not isinstance(data, dict):
        return None, shape_note(f"{path.name} of profile {account}")
    m = data.get("model")
    if m is None:
        return None, None
    if not isinstance(m, str):
        return None, shape_note(f"{path.name} of profile {account} (model)")
    return m or None, None


# the session listing ---------------------------------------------------------------------------------------------

LISTING = "`claude agents --json`"


def parse_listing(text: str) -> list | None:
    """The JSON array in `claude agents --json` output, or None. A notice line before the array (an update hint,
    say) must not turn a good listing into none: the last line that starts with '[' is tried too."""
    try:
        items = json.loads(text)  # empty output is no listing, not "no sessions": a profile without sessions prints []
        if isinstance(items, list):
            return items
    except json.JSONDecodeError:
        pass
    for line in reversed((text or "").splitlines()):
        if line.lstrip().startswith("["):
            try:
                items = json.loads(line)
            except json.JSONDecodeError:
                return None
            return items if isinstance(items, list) else None
    return None


def listing_note(items: list) -> str | None:
    """A note when a listing holds sessions vigil cannot follow: an entry that is no object or has no id."""
    if any(not isinstance(i, dict) or not i.get("id") for i in items):
        return shape_note(f"{LISTING} (a session without an id)")
    return None


def unfollowable(item: dict) -> str | None:
    """A note for a listed session that has neither state nor status: the run cannot be followed."""
    if "state" not in item and "status" not in item:
        return shape_note(f"{LISTING} (a session without state or status; keys: {', '.join(sorted(item))[:200]})")
    return None


# transcripts ------------------------------------------------------------------------------------------------------

def transcript_path(account: str, cwd: str, session_uuid: str) -> Path:
    """Where the session's transcript is. Claude keeps it under the folder the session works in, so a session that
    entered a git worktree (EnterWorktree) writes under that worktree's slug, not the job's cwd: the uuid is unique,
    so look for it across the profile's project folders, and fall back to the cwd's path."""
    slug = re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(cwd))
    projects = profile_dir(account) / "projects"
    expected = projects / slug / f"{session_uuid}.jsonl"
    if expected.is_file():
        return expected
    found = sorted(projects.glob(f"*/{session_uuid}.jsonl")) if projects.is_dir() else []
    return found[0] if found else expected


def _records(path: Path):
    """Each JSON object in a transcript; OSError when it cannot be opened."""
    with open(path) as fh:
        for line in fh:
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(e, dict):
                yield e


def transcript_note(path: Path) -> str | None:
    """A note when a transcript is there and not empty but vigil finds none of the records it reads: no user or
    assistant record (the turn's end and the last reply are read from them), or assistant records without usage
    figures (the tokens)."""
    try:
        if path.stat().st_size == 0:
            return None
        types, usage = set(), False
        for e in _records(path):
            types.add(e.get("type"))
            if e.get("type") == "assistant" and isinstance((e.get("message") or {}).get("usage"), dict):
                usage = True
    except OSError:
        return None
    if not types & {"user", "assistant"}:
        return shape_note("a session transcript (no user or assistant records)")
    if "assistant" in types and not usage:
        return shape_note("a session transcript (no usage figures)")
    return None


def last_reply(path: Path, limit: int = 4000) -> str | None:
    """The session's last assistant text, for the run log."""
    text = None
    try:
        for e in _records(path):
            if e.get("type") != "assistant":
                continue
            parts = (e.get("message") or {}).get("content") or []
            if isinstance(parts, str):
                parts = [{"type": "text", "text": parts}]
            got = "\n".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("type") == "text").strip()
            if got:
                text = got
    except OSError:
        return None
    return text[-limit:] if text else None


_TASK_ID = re.compile(r"<task-id>([^<]+)</task-id>")


def turn_state(path: Path) -> tuple[bool, set[str]]:
    """(the turn is over, the background tasks still open), read from the transcript. A turn is over when its last
    message is followed by Claude's turn_duration record and nothing was queued for it since. A background task opens
    with a Bash command moved to the background (backgroundTaskId) or a subagent launched async (agentId), and closes
    with its task-notification. A session that ended its turn to wait for its own task is waiting, not quiet."""
    over, opened, closed = False, set(), set()
    try:
        records = list(_records(path))
    except OSError:
        return False, set()
    for e in records:
        t = e.get("type")
        if t in ("user", "assistant"):
            over = False
            r = e.get("toolUseResult")
            if isinstance(r, dict):
                if r.get("backgroundTaskId"):
                    opened.add(str(r["backgroundTaskId"]))
                if r.get("status") == "async_launched" and r.get("agentId"):
                    opened.add(str(r["agentId"]))
        elif t == "system" and e.get("subtype") == "turn_duration":
            over = True
        elif t == "queue-operation":
            if e.get("operation") == "enqueue":
                over = False  # something waits to be handed to the session: a new turn is coming
            note = e.get("content")
        elif t == "attachment":
            note = (e.get("attachment") or {}).get("prompt")
        else:
            continue
        if t in ("queue-operation", "attachment") and isinstance(note, str) and note.startswith("<task-notification>"):
            m = _TASK_ID.search(note)
            if m:
                closed.add(m.group(1).strip())
    return over, opened - closed


_DENIED_RE = re.compile(r"Permission to use (\S+?) has been denied")


def denied_tools(path: Path) -> set[str]:
    """The tools a session was refused, from the denials Claude writes into its transcript's tool results."""
    try:
        return set(_DENIED_RE.findall(path.read_text(errors="replace")))
    except OSError:
        return set()


SLEPT = "went to sleep mid-response"  # the Mac slept; Claude Code then leaves the session idle, which lists as blocked
# the connection failures Claude Code names in the error reply it writes itself (marked isApiErrorMessage in the
# transcript); the run's reason carries only the canonical word, never the reply's text
_NO_API_WORDS = ("ENOTFOUND", "ECONNREFUSED", "ECONNRESET", "ETIMEDOUT", "EAI_AGAIN", "ENETUNREACH", "EHOSTUNREACH",
                 "ENETDOWN", "Can't reach the API", "Connection error", "Unable to connect", SLEPT)


def api_unreachable(path: Path) -> str | None:
    """The connection failure the session's last assistant entry reports, when Claude Code itself wrote that entry as an
    API error (isApiErrorMessage); None otherwise. A reply the model wrote never counts, whatever it says. Returns one
    of _NO_API_WORDS, so no text of the session reaches the run's reason."""
    last = None
    try:
        for e in _records(path):
            if e.get("type") == "assistant":
                last = e
    except OSError:
        return None
    if not last or last.get("isApiErrorMessage") is not True:
        return None
    msg = last.get("message")
    parts = msg.get("content") if isinstance(msg, dict) else None
    if isinstance(parts, str):
        parts = [{"type": "text", "text": parts}]
    text = "\n".join(p.get("text", "") for p in parts or [] if isinstance(p, dict) and p.get("type") == "text")
    first = text.split("\n", 1)[0].lower()
    return next((w for w in _NO_API_WORDS if w.lower() in first), None)  # the error code first, when it names one


TOKEN_KEYS = {
    "input": "input_tokens",
    "output": "output_tokens",
    "cache_read": "cache_read_input_tokens",
    "cache_write": "cache_creation_input_tokens",
}


def empty_tokens() -> dict:
    return {k: 0 for k in TOKEN_KEYS}


def transcript_tokens(main: Path) -> dict:
    """{"total": tokens, "by_model": {model: tokens}, "messages": n} over the transcript and its subagents."""
    files = [main]
    sub = main.with_suffix("") / "subagents"
    if sub.is_dir():
        files += sorted(sub.glob("*.jsonl"))
    last: dict[str, tuple[str, dict]] = {}  # message id -> (model, usage); a streamed message repeats, the last counts
    anon = 0
    for f in files:
        try:
            records = list(_records(f))
        except OSError:
            continue
        for e in records:
            if e.get("type") != "assistant":
                continue
            m = e.get("message") or {}
            usage = m.get("usage") if isinstance(m, dict) else None
            if not isinstance(usage, dict):
                continue
            key = m.get("id")
            if not key:
                anon += 1
                key = f"{f.name}:{anon}"
            last[f"{f.name}:{key}"] = (m.get("model") or "unknown", usage)
    total, by_model = empty_tokens(), {}
    for model, usage in last.values():
        bm = by_model.setdefault(model, empty_tokens())
        for k, src in TOKEN_KEYS.items():
            v = usage.get(src) or 0
            if isinstance(v, (int, float)):
                total[k] += int(v)
                bm[k] += int(v)
    return {"total": total, "by_model": by_model, "messages": len(last)}


def profile_notes(account: str, folders: list[str]) -> list[str]:
    """The notes of the profile's files for one agent job, read now: trust for each folder, the plugin list and the
    settings. What `vigil status` shows beside the notes the job's last run recorded."""
    notes = [trust(account, f)[1] for f in folders if f]
    notes += [axos_installed(account)[1], profile_model(account)[1]]
    return list(dict.fromkeys(n for n in notes if n))
