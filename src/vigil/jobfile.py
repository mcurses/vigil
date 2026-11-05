"""The per-project job file (vigil/jobs.toml) and the resolved job spec vigil installs."""

from __future__ import annotations

import hashlib
import os
import re
import socket
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from vigil import config
from vigil.schedule import Schedule, ScheduleError, parse_duration

JOB_FILE = Path("vigil") / "jobs.toml"

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_SHELLISH = re.compile(r"\$\(|\||&&|;|\$[A-Za-z_{]")
_KNOWN_FIELDS = {
    "kind", "run", "shell", "cwd", "every", "at", "calendar", "keepalive", "once", "host", "owner", "why",
    "timeout", "grace", "env", "overlap", "run_at_load", "restart_delay", "precheck",
    # agent jobs
    "brief", "prompt", "profile", "account", "model", "permission", "role", "channel", "when_done", "max_usage", "linger", "bell",
}
_AGENT_FIELDS = ("brief", "prompt", "profile", "account", "model", "permission", "role", "channel", "when_done", "max_usage",
                 "linger", "bell")
_PERMISSION_MODES = {"acceptEdits", "plan", "auto", "manual", "bypassPermissions", "dontAsk"}


class JobFileError(ValueError):
    pass


@dataclass
class Job:
    project: str
    name: str
    kind: str
    schedule: Schedule
    host: list[str]
    owner: str
    why: str
    root: str
    run: list[str] | None = None
    shell: bool = False
    cwd: str | None = None
    timeout: int | None = None
    grace: int | None = None
    env: dict[str, str] = field(default_factory=dict)
    overlap: bool = False
    run_at_load: bool = False
    restart_delay: int = 10
    agent: dict = field(default_factory=dict)
    precheck: list[str] | None = None
    warnings: list[str] = field(default_factory=list)
    builtin: bool = False  # installed by a vigil command (the board feed), not from a job file
    board: str | None = None  # the board a builtin feed job feeds

    @property
    def label(self) -> str:
        return f"vigil.{self.project}.{self.name}"

    @property
    def key(self) -> str:
        return f"{self.project}/{self.name}"

    def effective_grace(self) -> int:
        return self.grace if self.grace is not None else self.schedule.default_grace(self.timeout)

    def to_spec(self) -> dict:
        """What the run wrapper needs, stored in the state directory at apply time."""
        return {
            "project": self.project,
            "job": self.name,
            "label": self.label,
            "kind": self.kind,
            "schedule": self.schedule.to_dict(),
            "host": self.host,
            "owner": self.owner,
            "why": self.why,
            "root": self.root,
            "run": self.run,
            "shell": self.shell,
            "cwd": self.cwd or self.root,
            "timeout_s": self.timeout,
            "grace_s": self.effective_grace(),
            "env": self.env,
            "overlap": self.overlap,
            "run_at_load": self.run_at_load,
            "restart_delay_s": self.restart_delay,
            "agent": self.agent,
            "precheck": self.precheck,
            **({"builtin": True, "board": self.board} if self.builtin else {}),
        }


@dataclass
class Project:
    name: str
    root: Path
    file: Path
    jobs: list[Job]


def find_job_file(start: Path | None = None) -> Path:
    here = (start or Path.cwd()).resolve()
    for d in [here, *here.parents]:
        cand = d / JOB_FILE
        if cand.is_file():
            return cand
    raise JobFileError(f"no {JOB_FILE} found in {here} or any parent directory (`vigil init` writes one to start from)")


def _sanitize(name: str) -> str:
    s = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")
    return s or "project"


def this_host() -> str:
    return socket.gethostname().split(".")[0].lower()


def host_matches(hosts: list[str]) -> bool:
    plat = "mac" if sys.platform == "darwin" else ("linux" if sys.platform.startswith("linux") else sys.platform)
    me = this_host()
    for h in hosts:
        h = h.lower()
        if h in ("any", "*", plat, me):
            return True
    return False


def load(path: Path) -> Project:
    path = path.resolve()
    try:
        data = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise JobFileError(f"{path}: {e}") from None
    # the file lives at <root>/vigil/jobs.toml; a file elsewhere treats its own directory as root
    root = path.parent.parent if path.parent.name == "vigil" else path.parent
    project = data.get("project")
    if project is not None and not isinstance(project, str):
        raise JobFileError(f"{path}: 'project' must be a string")
    project_name = _sanitize(project or root.name)
    unknown_top = set(data) - {"project", "job"}
    if unknown_top:
        raise JobFileError(f"{path}: unknown top-level keys: {', '.join(sorted(unknown_top))}; jobs go in [job.<name>] "
                           "tables, and the top level takes only project (`vigil init --print` shows an example)")
    jobs_raw = data.get("job", {})
    if not isinstance(jobs_raw, dict):
        raise JobFileError(f"{path}: jobs go in [job.<name>] tables")
    errors: list[str] = []
    jobs: list[Job] = []
    for name, raw in jobs_raw.items():
        try:
            jobs.append(_parse_job(project_name, name, raw, root))
        except (JobFileError, ScheduleError) as e:
            errors.append(f"job {name}: {e}")
    if errors:
        raise JobFileError(f"{path}:\n  " + "\n  ".join(errors))
    return Project(name=project_name, root=root, file=path, jobs=jobs)


def _parse_job(project: str, name: str, raw: dict, root: Path) -> Job:
    if not _NAME_RE.match(name):
        raise JobFileError("name may hold lowercase letters, digits, '-' and '_' only (the file system does not "
                           "tell Feed from feed, launchd does)")
    if not isinstance(raw, dict):
        raise JobFileError("must be a table")
    unknown = set(raw) - _KNOWN_FIELDS
    if unknown:
        raise JobFileError(f"unknown fields: {', '.join(sorted(unknown))}; the fields are "
                           + ", ".join(sorted(_KNOWN_FIELDS - {"account"})) + " (a cron-like schedule is `calendar`)")
    for k in ("owner", "why", "model", "role", "brief", "profile", "account"):
        if isinstance(raw.get(k), str) and _CONTROL.search(raw[k]):
            raise JobFileError(f"{k} must be one line without control characters: the apply line and the prompt show it as is")
    missing = [k for k in ("kind", "host", "owner", "why") if not raw.get(k)]
    if missing:
        raise JobFileError(f"missing required fields: {', '.join(missing)}")
    kind = raw["kind"]
    if kind not in ("script", "agent"):
        raise JobFileError(f"kind must be 'script' or 'agent', got {kind!r}")
    schedule = Schedule.from_job(raw)
    host = raw["host"] if isinstance(raw["host"], list) else [raw["host"]]
    if not all(isinstance(h, str) and h for h in host):
        raise JobFileError("host must be a string or a list of strings")

    run = None
    warnings: list[str] = []
    shell = bool(raw.get("shell", False))
    if kind == "script":
        if "run" not in raw:
            raise JobFileError("script jobs need 'run'")
        run = _parse_run(raw["run"], shell, root, raw.get("cwd"))
        if not shell and os.path.isabs(run[0]) and not os.path.exists(run[0]):
            warnings.append(f"{run[0]} does not exist (yet?)")
    cwd = raw.get("cwd")
    if cwd is not None:
        cwd = str((root / os.path.expanduser(cwd)).resolve())

    env = raw.get("env", {})
    if not isinstance(env, dict) or not all(isinstance(v, str) for v in env.values()):
        raise JobFileError("env must be a table of strings")
    reserved = [k for k in env if _env_reserved(str(k))]
    if reserved:
        raise JobFileError(f"env may not set {', '.join(sorted(reserved))}: these choose the profile, the program "
                           "or where Claude sends its token, and belong to the machine, not to a repo")
    secretish = sorted(k for k, v in env.items() if _looks_secret(str(k)) or _looks_credential(v))
    if secretish:
        warnings.append(f"env {', '.join(secretish)} looks like a secret, and a value under env is a commit in the job "
                        "file; env is for settings, let the command read its secret from the keychain or a private file")

    timeout = parse_duration(raw["timeout"]) if "timeout" in raw else None
    if schedule.keepalive and timeout:
        raise JobFileError("a keepalive job runs until stopped; it takes no timeout")
    precheck = None
    if "precheck" in raw:
        if schedule.keepalive:
            raise JobFileError("a keepalive job takes no precheck")
        precheck = _parse_run(raw["precheck"], shell, root, raw.get("cwd"))
        if not shell and isinstance(raw["precheck"], str) and _SHELLISH.search(raw["precheck"]):
            raise JobFileError("precheck looks like a shell command ($(...), a pipe, &&, ; or $VAR) but the job has "
                               "no shell = true: without a shell it would be one literal argument, and "
                               "`test -n \"$(...)\"` would always pass")
    if kind == "agent" and shell and precheck is None:
        raise JobFileError("agent jobs take shell only for a precheck")
    agent = _parse_agent(raw, root, schedule, cwd) if kind == "agent" else {}
    if kind == "script":
        stray = [k for k in _AGENT_FIELDS if k in raw]
        if stray:
            raise JobFileError(f"only agent jobs take {', '.join(stray)}")
    return Job(
        project=project,
        name=name,
        kind=kind,
        schedule=schedule,
        host=host,
        owner=str(raw["owner"]),
        why=str(raw["why"]),
        root=str(root),
        run=run,
        shell=shell,
        cwd=cwd,
        timeout=timeout,
        grace=parse_duration(raw["grace"]) if "grace" in raw else None,
        env=dict(env),
        overlap=bool(raw.get("overlap", False)),
        run_at_load=bool(raw.get("run_at_load", False)),
        restart_delay=parse_duration(raw["restart_delay"]) if "restart_delay" in raw else 10,
        agent=agent,
        precheck=precheck,
        warnings=warnings,
    )


_RESERVED_ENV = {"HOME", "PATH", "USER", "LOGNAME", "SHELL", "TMPDIR", "CLAUDE_CONFIG_DIR", "NODE_OPTIONS",
                 "VIGIL_STATE_DIR", "VIGIL_CONFIG", "VIGIL_CLAUDE", "VIGIL_LAUNCHCTL", "VIGIL_USAGE_COMMAND"}
_RESERVED_ENV_PREFIXES = ("ANTHROPIC_", "CLAUDE_", "DYLD_", "LD_", "VIGIL_")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_SECRET_WORDS = {"TOKEN", "SECRET", "PASSWORD", "PASSWD", "KEY", "APIKEY", "CREDENTIAL", "CREDENTIALS"}


_CREDENTIAL_PREFIXES = ("ghp_", "github_pat_", "gho_", "sk-", "xox", "AKIA", "glpat-", "-----BEGIN")
_RANDOMISH = re.compile(r"^[A-Za-z0-9_+/=-]{32,}$")


def _looks_credential(value: str) -> bool:
    """A value shaped like a token: a known prefix, or 32+ characters of nothing but letters, digits and base64 marks."""
    return value.startswith(_CREDENTIAL_PREFIXES) or bool(_RANDOMISH.match(value))


def _looks_secret(key: str) -> bool:
    """An env key named like a secret (GITHUB_TOKEN, API_KEY, DB_PASSWORD): worth a warning, since its value is a commit."""
    return bool(_SECRET_WORDS & set(key.upper().split("_")))


def _env_reserved(key: str) -> bool:
    """Keys a job file may not set: they pick which profile, program or endpoint a run uses (a committed line could
    send the profile's token elsewhere or run a repo-shipped binary as the user)."""
    return key.upper() in _RESERVED_ENV or key.upper().startswith(_RESERVED_ENV_PREFIXES)


def _parse_run(value, shell: bool, root: Path, cwd: str | None) -> list[str]:
    """'run' is a string or a list. With shell = true the string goes to /bin/sh -c as is.

    Otherwise a string is split like a shell would, and a first word that names a file relative to
    the job's directory becomes an absolute path, so `run = "bin/feed.py --once"` works.
    """
    import shlex

    if shell:
        if not isinstance(value, str):
            raise JobFileError("with shell = true, run must be a string")
        return ["/bin/sh", "-c", value]
    if isinstance(value, str):
        argv = shlex.split(value)
    elif isinstance(value, list) and all(isinstance(a, str) for a in value):
        argv = list(value)
    else:
        raise JobFileError("run must be a string or a list of strings")
    if not argv:
        raise JobFileError("run is empty")
    base = (root / os.path.expanduser(cwd)).resolve() if cwd else root
    first = os.path.expanduser(argv[0])
    if "/" in first and not os.path.isabs(first):
        argv[0] = str((base / first).resolve())
    else:
        argv[0] = first
    return argv


def folder_settings(folder: Path) -> dict | None:
    """What the folder's own committed Claude Code settings add to a session there: `.claude/settings.json` applies
    once the folder is trusted, and its allow rules and hooks widen what the job's permission mode lets through.
    vigil only reads and reports it (never enforces): the count of allow rules and hooks, and the file's sha, so the
    apply line shows them and a change to the file shows as a settings change. None when there is no such file."""
    import hashlib
    import json

    path = folder / ".claude" / "settings.json"
    try:
        data = path.read_bytes()
    except OSError:
        return None
    out: dict = {"sha": hashlib.sha256(data).hexdigest()[:12]}
    try:
        cfg = json.loads(data)
        perms = cfg.get("permissions") or {}
        out["allow"] = len(perms.get("allow") or [])
        hooks = cfg.get("hooks") or {}
        out["hooks"] = sum(len(m.get("hooks") or []) if isinstance(m, dict) else 1
                           for event in hooks.values() if isinstance(event, list) for m in event)
        if perms.get("defaultMode"):
            out["default_mode"] = str(perms["defaultMode"])
        also = [k for k in ("env", "apiKeyHelper", "additionalDirectories", "enableAllProjectMcpServers",
                            "enabledMcpjsonServers", "forceLoginMethod", "sandbox") if cfg.get(k)]
        if perms.get("additionalDirectories"):
            also.append("permissions.additionalDirectories")
        if also:
            out["also"] = also
    except (ValueError, AttributeError, TypeError):
        out["unreadable"] = True
    return out


def brief_digest(path: Path) -> tuple[str, int]:
    """A short sha256 of the brief file and its line count, as the apply line shows them."""
    data = path.read_bytes()
    return hashlib.sha256(data).hexdigest()[:12], data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def _parse_agent(raw: dict, root: Path, schedule: Schedule, cwd: str | None = None) -> dict:
    if "run" in raw:
        raise JobFileError("agent jobs take a brief or a prompt, not run")
    if not raw.get("brief") and not raw.get("prompt"):
        raise JobFileError("agent jobs need a brief (a file in the repo) or a prompt")
    if schedule.keepalive:
        raise JobFileError("agent jobs cannot be keepalive yet")
    if "profile" in raw and "account" in raw:
        raise JobFileError("profile and account are the same field; keep one")
    account = raw.get("profile", raw.get("account", "default"))  # `account` is the older name
    if not isinstance(account, str) or not re.fullmatch(r"[A-Za-z0-9._-]+", account) or account in (".", ".."):
        raise JobFileError(f"profile must be a profile name ('default' or the name in ~/.claude-<name>), got {account!r}")
    if account == "most-headroom":
        raise JobFileError("profile = 'most-headroom' is not supported yet; name a fixed profile")
    agent: dict = {"account": account}
    if raw.get("brief"):
        brief = str(raw["brief"])
        if os.path.isabs(brief) or ".." in Path(brief).parts:
            raise JobFileError("brief must be a path inside the repository")
        if not (root / brief).is_file():
            raise JobFileError(f"brief {brief} does not exist in {root}")
        real, top = (root / brief).resolve(), root.resolve()
        if real != top and not str(real).startswith(str(top) + os.sep):
            raise JobFileError(f"brief {brief} resolves to {real}, outside the repository: a brief is a file of the repo")
        agent["brief"] = brief
        # recorded at apply, so a commit that changes the brief shows at the next diff and apply, and a run or
        # status can say "brief changed since apply"
        agent["brief_sha"], agent["brief_lines"] = brief_digest(root / brief)
    if raw.get("prompt"):
        agent["prompt"] = str(raw["prompt"])
    folder = folder_settings(Path(cwd) if cwd else root)
    if folder:
        agent["folder_settings"] = folder  # shown on the apply line; a change to the file is a settings change
    for k in ("model", "role"):
        if raw.get(k):
            agent[k] = str(raw[k])
    if agent.get("model", "").startswith("-"):
        raise JobFileError("model must be a model name; it may not start with a dash")
    if raw.get("permission"):
        if raw["permission"] not in _PERMISSION_MODES:
            raise JobFileError(f"permission must be one of {', '.join(sorted(_PERMISSION_MODES))}")
        if raw["permission"] == "bypassPermissions":
            # the session acts in cwd, so consent must name that folder too, not only the repo that asks
            unconsented = [str(f) for f in dict.fromkeys((root, Path(cwd) if cwd else root)) if not config.bypass_allowed(f)]
            if unconsented:
                raise JobFileError(
                    'permission = "bypassPermissions" is refused: a job file is a repo commit, and it must not act as '
                    f"you without a prompt. To allow it, list {', '.join(repr(f) for f in unconsented)} in bypass_roots "
                    f"in {config.path()} (the repo and, when it differs, the folder the session works in)"
                )
        agent["permission"] = raw["permission"]
    else:
        raise JobFileError("agent jobs say permission explicitly: one of "
                           f"{', '.join(sorted(_PERMISSION_MODES))} (acceptEdits is the usual one)")
    if "channel" in raw and not isinstance(raw["channel"], bool):
        raise JobFileError("channel must be true or false")
    # off unless asked: the AXOS plugin as a channel does not wake a background session (docs), bell does; stored
    # either way so that a change of the default shows on the apply line
    agent["channel"] = bool(raw.get("channel", False))
    when_done = raw.get("when_done", "stop")
    if when_done not in ("stop", "keep"):
        raise JobFileError("when_done must be 'stop' or 'keep'")
    agent["when_done"] = when_done
    if "bell" in raw:
        if not isinstance(raw["bell"], bool):
            raise JobFileError("bell must be true or false")
        agent["bell"] = raw["bell"]
    if "linger" in raw:
        lv = raw["linger"]
        agent["linger_s"] = 0 if lv in (0, "0", "0s") else parse_duration(lv)
    if "max_usage" in raw:
        mu = raw["max_usage"]
        if isinstance(mu, bool) or not isinstance(mu, (int, float)) or not 0 < mu <= 100:
            raise JobFileError("max_usage is a percentage between 1 and 100")
        agent["max_usage"] = mu
    return agent
