"""Machine-local settings, outside any repo: $VIGIL_CONFIG, else ~/.config/vigil/config.toml.

    usage_command       = ["~/bin/usage-reader", "--show"]   # refreshes <profile>/usage/last-usage.json
    no_channel_profiles = ["*team*"]                         # profiles (fnmatch) whose agent jobs get no AXOS channel
    bypass_projects     = ["sandbox"]                        # projects whose agent jobs may say bypassPermissions

Everything here is optional; without the file vigil reads no usage, gives every agent job the channel, and refuses
bypassPermissions everywhere.
"""

from __future__ import annotations

import fnmatch
import os
import shlex
import tomllib
from pathlib import Path

_KNOWN = {"usage_command", "no_channel_profiles", "bypass_projects"}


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


def bypass_allowed(project: str) -> bool:
    """Whether this machine lets the project's agent jobs run with bypassPermissions: a job file is a repo commit,
    and a commit must not become actions as the user without a prompt unless the user said so here, by name."""
    return project in [str(p) for p in load().get("bypass_projects") or []]
