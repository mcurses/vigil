"""`vigil protect`: Claude Code's managed-settings drop-in with native deny rules that keep sessions from editing
vigil's config (and, on request, Claude's own settings) with their edit tools. The file is root's (one sudo call), so a session cannot
lift it. Bash patterns stop only the obvious direct writes."""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

from vigil import config

DROPIN = "vigil.json"


class ProtectError(RuntimeError):
    pass


def managed_dir() -> Path | None:
    """Claude Code's managed-settings folder. $VIGIL_MANAGED_DIR names it in a test sandbox only, where no sudo runs
    for real: elsewhere the caller's environment would choose where a root-written file goes."""
    env = os.environ.get("VIGIL_MANAGED_DIR") if config.sandboxed() else None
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
    """/usr/bin/sudo; a stand-in only in a test sandbox, so a variable of the caller's never hands out root."""
    stand_in = os.environ.get("VIGIL_SUDO") if config.sandboxed() else None
    return shlex.split(stand_in) if stand_in else ["/usr/bin/sudo"]


def claude_folders() -> list[Path]:
    """Every Claude config folder vigil knows of: ~/.claude, plus the folder of each profile an installed job's
    session runs under (an agent job's account). A folder no job
    names is not known to vigil, so it is not in this list."""
    from vigil import claudefiles, jobfile, state

    accounts = {"default"}
    for spec in state.installed_specs():
        accounts.add(jobfile.acting(spec)[1] or "default")
    out: list[Path] = []
    for account in sorted(accounts, key=lambda a: (a != "default", a)):
        d = claudefiles.profile_dir(account)
        if d not in out:
            out.append(d)
    return out


def deny_rules(claude_settings: bool = False) -> list[str]:
    """The one list: edit-tool rules (absolute paths, `//` is Claude Code's root-anchored form) for vigil's config and
    the managed folder, then the Bash patterns for the obvious direct writes (a redirect, tee, sed -i) to the same
    places, matched on the path's tail so `~/` and absolute forms both hit. With claude_settings, the settings.json
    and settings.local.json of every Claude config folder vigil knows of are in it too."""
    home = config._account_home()
    managed = managed_dir()
    paths = [f"{home}/.config/vigil/**"]
    tails = ["/.config/vigil"]
    if claude_settings:
        for d in claude_folders():
            for name in ("settings.json", "settings.local.json"):
                paths.append(f"{d}/{name}")
                tails.append(f"/{d.name}/{name}")
    paths.append(f"{managed}/**")
    tails.append(str(managed))
    rules = [f"{tool}(/{p})" for p in paths for tool in ("Edit", "Write")]
    for t in tails:
        rules += [f"Bash(*>*{t}*)", f"Bash(*tee *{t}*)", f"Bash(*sed -i*{t}*)"]
    return rules


def render(claude_settings: bool = False) -> str:
    return json.dumps({"permissions": {"deny": deny_rules(claude_settings)}}, indent=2) + "\n"


def sha(text: str | bytes) -> str:
    return hashlib.sha256(text.encode() if isinstance(text, str) else text).hexdigest()


def state() -> str | None:
    """unprotected / protected (vigil's config) / protected_claude (and Claude settings) / changed, from the file
    against both variants' render now; None when no folder is known."""
    if managed_dir() is None:
        return None
    t = target()
    try:
        data = t.read_bytes()
    except FileNotFoundError:
        return "unprotected"
    except OSError:
        return "changed"
    if not _root_owned(t):  # a file or folder the account owns is one a session could rewrite
        return "changed"
    if data == render().encode():
        return "protected"
    return "protected_claude" if data == render(True).encode() else "changed"


def _owner_uid(path: Path) -> int | None:
    """The uid owning path, None when it cannot be read. A test patches this where it cannot chown."""
    try:
        return path.stat().st_uid
    except OSError:
        return None


def _root_owned(t: Path) -> bool:
    return all(_owner_uid(p) == 0 for p in (t, t.parent, t.parent.parent))


def status_line() -> str | None:
    st = state()
    if st == "protected_claude":
        n = len(claude_folders())
        return f"protected: vigil's config and Claude settings of {n} folder{'s' if n != 1 else ''}"
    return {"protected": "protected: vigil's config", "unprotected": "not protected (vigil protect)",
            "changed": "changed since vigil wrote it (vigil protect)", None: None}[st]


ROOT_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


def _run_sudo(script: str, args: list[str], stdin: bytes | None = None) -> None:
    """Runs script as root: /bin/sh, and a fixed PATH set before the script's first word, so install, cat, chmod, mv
    and rm are the system's, whatever PATH the caller's environment or sudo's settings hand on."""
    res = subprocess.run([*_sudo(), "/bin/sh", "-c", f"PATH={ROOT_PATH}; export PATH; {script}", "vigil-protect", *args],
                         input=stdin)
    if res.returncode != 0:
        raise ProtectError(f"sudo failed (exit {res.returncode}); nothing was changed that vigil can vouch for")


def _confirm(question: str, ask) -> bool:
    return (ask or input)(f"\n{question} [y/N] ").strip().lower() in ("y", "yes")


def _terminal_only() -> None:
    from vigil import gate

    if not gate.check("protect"):
        raise ProtectError("vigil protect changes root's files: " + config.NOT_A_TERMINAL
                           + " (`vigil protect --print` shows what it would write)")


CLAUDE_QUESTION = ("a session that edits these files can give itself a hook or a permission mode; with this, your own "
                   "sessions can no longer add a permission or hook for you either: you edit those files yourself.")


def _folder_words(folders: list[Path]) -> str:
    return "\n".join(f"  {d}/settings.json, {d}/settings.local.json" for d in folders)


def print_plan(claude_settings: bool = False, both: bool = False) -> list[str]:
    """The plan for one variant; with both, the two variants and the Claude folders the second one covers."""
    if not both:
        return [f"target: {target()}", render(claude_settings).rstrip("\n")]
    folders = claude_folders()
    return [f"target: {target()}", "",
            "vigil protect: vigil's config alone (Edit/Write on ~/.config/vigil/** and the managed folder, Bash patterns for both)",
            render().rstrip("\n"), "",
            f"vigil protect --claude-settings: the same plus the Claude settings of {len(folders)} config "
            f"folder{'s' if len(folders) != 1 else ''} vigil knows of (~/.claude and each profile an installed job names):",
            _folder_words(folders),
            render(True).rstrip("\n"), "",
            "A Claude config folder vigil does not know of (one no installed job names) is not covered.",
            f"The second variant's question: {CLAUDE_QUESTION}"]


def install(ask=None, claude_settings: bool = False) -> list[str]:
    _terminal_only()
    t, text = target(), render(claude_settings)
    what = "vigil's config" + (" and the Claude settings of the folders below" if claude_settings else "")
    lines = [*print_plan(claude_settings), ""]
    if claude_settings:
        folders = claude_folders()
        lines += [f"Covers {len(folders)} Claude config folder{'s' if len(folders) != 1 else ''}:", _folder_words(folders),
                  "A config folder vigil does not know of (one no installed job names) is not covered.", "",
                  CLAUDE_QUESTION, ""]
    lines.append(f"This writes {t} as root (one sudo call). Claude Code then refuses edits to {what} in every session; "
                 "undo with `vigil protect off`.")
    print("\n".join(lines))
    if not _confirm("write it?", ask):
        return ["nothing written"]
    if not isinstance(json.loads(text), dict):  # a malformed managed file stops Claude Code from starting
        raise ProtectError("the generated file is not a JSON object; nothing written")
    _run_sudo('install -d -m 755 "$1" && cat > "$2.new" && chmod 644 "$2.new" && mv "$2.new" "$2"',
              [str(t.parent), str(t)], stdin=text.encode())
    try:
        back = t.read_bytes()
    except OSError as e:
        raise ProtectError(f"wrote {t} but cannot read it back: {e}") from None
    if sha(back) != sha(text):
        raise ProtectError(f"{t} differs from what vigil wrote (sha {sha(back)[:12]}, expected {sha(text)[:12]}): "
                           "run `vigil protect off` now")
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
