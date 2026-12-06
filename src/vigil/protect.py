"""`vigil protect`: Claude Code's managed-settings drop-in with native deny rules that keep sessions from editing
vigil's config and Claude's own settings with their edit tools. The file is root's (one sudo call), so a session cannot
lift it. Bash patterns stop only the obvious direct writes."""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

from vigil import config

DROPIN = "vigil.json"


class ProtectError(RuntimeError):
    pass


def managed_dir() -> Path | None:
    """Claude Code's managed-settings folder. $VIGIL_MANAGED_DIR names it in a test, where no sudo runs for real."""
    env = os.environ.get("VIGIL_MANAGED_DIR")
    if env:
        return Path(env)
    if sys.platform == "darwin":
        return Path("/Library/Application Support/ClaudeCode")
    if sys.platform.startswith("linux"):
        return Path("/etc/claude-code")
    return None


def target() -> Path:
    d = managed_dir()
    if d is None:
        raise ProtectError("Claude Code's managed settings folder on this platform is not known")
    return d / "managed-settings.d" / DROPIN


def _sudo() -> list[str]:
    """`sudo`; a stand-in only together with a managed folder of a test's own, so one variable never hands out root."""
    stand_in = os.environ.get("VIGIL_SUDO")
    return shlex.split(stand_in) if stand_in and os.environ.get("VIGIL_MANAGED_DIR") else ["sudo"]


def deny_rules() -> list[str]:
    """The one list: edit-tool rules (absolute paths, `//` is Claude Code's root-anchored form) for vigil's config,
    the person's Claude settings and the managed folder, then the Bash patterns for the obvious direct writes
    (a redirect, tee, sed -i) to the same places, matched on the path's tail so `~/` and absolute forms both hit."""
    home = config._account_home()
    managed = managed_dir()
    paths = [f"{home}/.config/vigil/**", f"{home}/.claude/settings.json", f"{home}/.claude/settings.local.json",
             f"{managed}/**"]
    rules = [f"{tool}(/{p})" for p in paths for tool in ("Edit", "Write")]
    tails = ["/.config/vigil", "/.claude/settings.json", "/.claude/settings.local.json", str(managed)]
    for t in tails:
        rules += [f"Bash(*>*{t}*)", f"Bash(*tee *{t}*)", f"Bash(*sed -i*{t}*)"]
    return rules


def render() -> str:
    return json.dumps({"permissions": {"deny": deny_rules()}}, indent=2) + "\n"


def sha(text: str | bytes) -> str:
    return hashlib.sha256(text.encode() if isinstance(text, str) else text).hexdigest()


def state() -> str | None:
    """protected / unprotected / changed, from the file against what render() yields now; None when no folder is known."""
    if managed_dir() is None:
        return None
    t = target()
    try:
        data = t.read_bytes()
    except FileNotFoundError:
        return "unprotected"
    except OSError:
        return "changed"
    return "protected" if data == render().encode() else "changed"


def status_line() -> str | None:
    return {"protected": "protected: vigil's config and Claude's settings are denied to sessions' edit tools",
            "unprotected": "not protected (vigil protect)",
            "changed": "changed since vigil wrote it (vigil protect)", None: None}[state()]


def _run_sudo(script: str, args: list[str]) -> None:
    res = subprocess.run([*_sudo(), "sh", "-c", script, "vigil-protect", *args])
    if res.returncode != 0:
        raise ProtectError(f"sudo failed (exit {res.returncode}); nothing was changed that vigil can vouch for")


def _confirm(question: str, ask) -> bool:
    return (ask or input)(f"\n{question} [y/N] ").strip().lower() in ("y", "yes")


def _terminal_only() -> None:
    if not config.person_at_terminal():
        raise ProtectError("vigil protect changes root's files: " + config.NOT_A_TERMINAL
                           + " (`vigil protect --print` shows what it would write)")


def print_plan() -> list[str]:
    return [f"target: {target()}", render().rstrip("\n")]


def install(ask=None) -> list[str]:
    _terminal_only()
    t, text = target(), render()
    lines = [*print_plan(), "", f"This writes {t} as root (one sudo call). Claude Code then refuses the edits above in "
            "every session; undo with `vigil protect off`."]
    print("\n".join(lines))
    if not _confirm("write it?", ask):
        return ["nothing written"]
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / DROPIN
        src.write_text(text)
        if not isinstance(json.loads(src.read_text()), dict):  # a malformed managed file stops Claude Code from starting
            raise ProtectError("the generated file is not a JSON object; nothing written")
        _run_sudo('install -d -m 755 "$1" && install -m 644 "$2" "$3"', [str(t.parent), str(src), str(t)])
    try:
        back = t.read_bytes()
    except OSError as e:
        raise ProtectError(f"wrote {t} but cannot read it back: {e}") from None
    if sha(back) != sha(text):
        raise ProtectError(f"{t} differs from what vigil wrote (sha {sha(back)[:12]}, expected {sha(text)[:12]})")
    return [f"written and read back: {t} (sha {sha(back)[:12]}, mode 644, root's)"]


def remove(ask=None) -> list[str]:
    _terminal_only()
    t = target()
    if not t.exists():
        return [f"nothing to remove: {t} does not exist"]
    print(f"This removes {t} as root (one sudo call).")
    if not _confirm("remove it?", ask):
        return ["nothing removed"]
    _run_sudo('rm -f "$1"', [str(t)])
    if t.exists():
        raise ProtectError(f"{t} is still there")
    return [f"removed {t}"]
