"""Machine-local settings, outside any repo: $VIGIL_CONFIG, else ~/.config/vigil/config.toml.

    usage_command       = ["~/bin/usage-reader", "--show"]   # refreshes <profile>/usage/last-usage.json
    no_channel_profiles = ["*team*"]                         # profiles (fnmatch) whose agent jobs get no AXOS channel
    bypass_roots        = ["~/code/sandbox"]                 # repos whose agent jobs may say bypassPermissions

Everything here is optional; without the file vigil reads no usage, gives every agent job the channel, and refuses
bypassPermissions everywhere.
"""

from __future__ import annotations

import fnmatch
import os
import shlex
import tomllib
from pathlib import Path

_KNOWN = {"usage_command", "no_channel_profiles", "bypass_roots", "bypass_projects"}
_RETIRED = {"bypass_projects": "it is no longer read: consent goes by the repo's folder, list it in bypass_roots"}


class ConfigError(ValueError):
    pass


def path() -> Path:
    env = os.environ.get("VIGIL_CONFIG")
    if env:
        return Path(env).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / "vigil" / "config.toml"


def load() -> dict:
    p = path()
    try:
        data = tomllib.loads(p.read_text())
    except FileNotFoundError:
        return {}
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{p}: {e}") from None
    unknown = set(data) - _KNOWN
    if unknown:
        raise ConfigError(f"{p}: unknown settings: {', '.join(sorted(unknown))}")
    return data


def usage_command() -> list[str] | None:
    env = os.environ.get("VIGIL_USAGE_COMMAND")
    if env is not None:
        return shlex.split(env) or None
    cmd = load().get("usage_command")
    if not cmd:
        return None
    argv = shlex.split(cmd) if isinstance(cmd, str) else [str(a) for a in cmd]
    return [os.path.expanduser(argv[0]), *argv[1:]] if argv else None


def channel_allowed(profile: str) -> bool:
    patterns = load().get("no_channel_profiles") or []
    return not any(fnmatch.fnmatch(profile, pat) for pat in patterns)


def retired_settings() -> list[str]:
    """Settings in the file that vigil no longer reads, each with what replaces it; apply and diff say so."""
    return [f"{k}: {why}" for k, why in _RETIRED.items() if k in load()]


def _real(p) -> str:
    return os.path.realpath(os.path.expanduser(str(p)))


def bypass_allowed(root) -> bool:
    """Whether this machine lets the agent jobs of the repo at root run with bypassPermissions: a job file is a
    repo commit, and a commit must not become actions as the user without a prompt unless the user said so here.
    Consent goes by the folder, which the machine knows, not by the name a repo gives itself."""
    want = _real(root)
    return any(_real(p) == want for p in load().get("bypass_roots") or [])
