"""Machine-local settings, outside any repo: $VIGIL_CONFIG, else ~/.config/vigil/config.toml.

    usage_command       = ["~/bin/usage-reader", "--show"]   # refreshes <profile>/usage/last-usage.json
    trusted_roots       = ["~/code/sandbox"]                 # folders whose agent jobs may run unattended (auto, bypassPermissions)
    code_root           = "~/code"                           # the person's code folder: the tick reports a new repository with a job file there
    board_ask_to        = "role:<owner>/vigil/maintainer"    # who answers questions typed on vigil's boards (connect's default)

`vigil setup` and `vigil trust` write trusted_roots and code_root, one line each, and leave every other line as it is.

Everything here is optional; without the file vigil reads no usage and refuses auto, bypassPermissions and dontAsk
everywhere.
"""

from __future__ import annotations

import os
import re
import shlex
import tomllib
from pathlib import Path

_KNOWN = {"usage_command", "trusted_roots", "bypass_roots", "code_root", "board_ask_to"}
_RETIRED = {"bypass_roots": "renamed in 0.6.0: consent for auto and bypassPermissions goes by folder, list it in trusted_roots"}
UNATTENDED_MODES = ("auto", "bypassPermissions", "dontAsk")  # the modes that act as the user without a person


class ConfigError(ValueError):
    pass


def path() -> Path:
    env = os.environ.get("VIGIL_CONFIG")
    if env:
        return Path(env).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / "vigil" / "config.toml"


def load() -> dict:
    """The config. A file others may read (one written by hand) is made the owner's alone as it is read: it names every
    consented folder (the security critic's third run, 2026-11-17, finding 6)."""
    p = path()
    try:
        with open(p, "rb") as f:
            if os.fstat(f.fileno()).st_mode & 0o077:
                try:
                    os.fchmod(f.fileno(), 0o600)
                except OSError:
                    pass  # not the owner's file: read as before
            text = f.read().decode()
    except FileNotFoundError:
        return {}
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{p}: {e}") from None
    unknown = set(data) - _KNOWN
    if unknown:
        raise ConfigError(f"{p}: unknown settings: {', '.join(sorted(unknown))}")
    return data


def board_ask_to() -> str | None:
    """The AXOS address that answers questions typed on vigil's boards (and that vinea tells of a stale headline),
    when `--ask-to` names none; unset: the boards take no questions."""
    v = load().get("board_ask_to")
    if v is None or v == "":
        return None
    if not isinstance(v, str) or len(v) > 200 or any(c.isspace() or ord(c) < 32 for c in v):
        raise ConfigError(f"{path()}: board_ask_to must be one address such as role:<owner>/vigil/maintainer")
    return v


def usage_command() -> list[str] | None:
    env = os.environ.get("VIGIL_USAGE_COMMAND")
    if env is not None:
        return shlex.split(env) or None
    cmd = load().get("usage_command")
    if not cmd:
        return None
    argv = shlex.split(cmd) if isinstance(cmd, str) else [str(a) for a in cmd]
    return [os.path.expanduser(argv[0]), *argv[1:]] if argv else None


def retired_settings() -> list[str]:
    """Settings in the file that vigil no longer reads, each with what replaces it; apply and diff say so."""
    return [f"{k} is retired and ignored; delete the line ({why})" for k, why in _RETIRED.items() if k in load()]


def _real(p) -> str:
    return os.path.realpath(os.path.expanduser(str(p)))


# Claude Code runs a `!` command without a terminal on stdin: the person typed it, but vigil cannot ask there (the
# owner's go, 2026-11-18)
NOT_A_TERMINAL = "a `!` command in Claude Code is not a terminal: run it in a terminal tab"

_provisional: list[str] = []  # folders consented in this process only, while `vigil trust` applies before it writes


def consented(folder) -> bool:
    """Whether this machine lets agent jobs of the repo at folder, or working in folder, run unattended (auto or
    bypassPermissions): a job file is a repo commit, and a commit must not become actions as the user without a
    person unless the user said so here. Consent goes by the folder, which the machine knows, not by the name a repo
    gives itself."""
    want = _real(folder)
    return want in _provisional or any(_real(p) == want for p in load().get("trusted_roots") or [])


class provisional:
    """Consent for one folder inside this process only: `vigil trust` applies the file under it and writes the
    folder into trusted_roots afterwards, so a failed apply consents nothing (the security critic, 2026-11-08)."""

    def __init__(self, folder):
        self.real = _real(folder)

    def __enter__(self):
        _provisional.append(self.real)
        return self

    def __exit__(self, *exc):
        _provisional.remove(self.real)
        return False


def code_root() -> Path | None:
    v = load().get("code_root")
    return Path(os.path.expanduser(str(v))).resolve() if v else None


def trusted() -> list[str]:
    return [str(p) for p in load().get("trusted_roots") or []]


def short(folder) -> str:
    """A folder as the config writes it: under the home folder as ~/…, so the file reads the same on any Mac."""
    real = _real(folder)
    home = os.path.expanduser("~")
    return "~" + real[len(home):] if real.startswith(home + "/") else real


def short_paths(text: str) -> str:
    """Every path under the home folder in a sentence as ~/…: a board item names folders without the account's name
    (the security critic's third run, 2026-11-17, finding 5)."""
    home = os.path.expanduser("~")
    return text.replace(home + "/", "~/") if home not in ("", "/") else text


_TRUSTED_LINE = re.compile(r"^(trusted_roots\s*=\s*)\[[^\]\n]*\](\s*#.*)?$", re.M)
_CODE_ROOT_LINE = re.compile(r"^(code_root\s*=\s*).*$", re.M)


def add_trusted(folder) -> str:
    """Put a folder into trusted_roots, editing that one line of the config (the person's other lines and comments
    stay). The list must be on one line; one that is not is left for the person's editor."""
    load()  # a config that does not parse is not edited blind
    if consented(folder):
        return f"{short(folder)} is already in trusted_roots"
    p = path()
    text = p.read_text() if p.exists() else ""
    entry = short(folder)
    roots = trusted() + [entry]
    line = "trusted_roots = [" + ", ".join(_toml_str(r) for r in roots) + "]"
    if re.search(r"^trusted_roots\s*=", text, re.M):
        if not _TRUSTED_LINE.search(text):
            raise ConfigError(f"{p}: trusted_roots spans more than one line; add {entry!r} to it by hand")
        text = _TRUSTED_LINE.sub(lambda m: line + (m.group(2) or ""), text, count=1)
    else:
        text = text.rstrip("\n") + ("\n" if text.strip() else "") + line + "\n"
    _write(p, text)
    return f"{entry} added to trusted_roots in {p}"


def set_code_root(folder) -> str:
    load()
    p = path()
    text = p.read_text() if p.exists() else ""
    entry = short(folder)
    line = "code_root = " + _toml_str(entry)
    if _CODE_ROOT_LINE.search(text):
        if (code_root() or "") == Path(_real(folder)):
            return f"code_root is {entry} in {p}"
        text = _CODE_ROOT_LINE.sub(lambda m: line, text, count=1)
    else:
        text = text.rstrip("\n") + ("\n" if text.strip() else "") + line + "\n"
    _write(p, text)
    return f"code_root = {entry} in {p}"


def _toml_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _write(p: Path, text: str) -> None:
    from vigil.state import private_open

    p.parent.mkdir(parents=True, exist_ok=True)
    tomllib.loads(text)  # never leave a file vigil cannot read back
    with private_open(p, "w") as f:  # the consent list: the owner's to read, like the rest of vigil's files
        f.write(text)
    os.chmod(p, 0o600)  # a file that existed before keeps its mode otherwise
