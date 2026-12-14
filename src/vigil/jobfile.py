"""The per-project job file (vigil/jobs.toml) and the resolved job spec vigil installs."""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import socket
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from vigil import config
from vigil.schedule import Schedule, ScheduleError, parse_duration
from vigil.termlook import visible

JOB_FILE = Path("vigil") / "jobs.toml"
RESERVED_PROJECT = "this-mac"  # the builtin feeds' project: a name no repo may take, so nothing can collide with them
# vigil's own folders beside the projects' in its state directory (interp.home()): a project of that name would share it
INTERNAL_FOLDERS = {"python"}

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_SHELLISH = re.compile(r"\$\(|\||&&|;|\$[A-Za-z_{]")
_KNOWN_FIELDS = {
    "kind", "run", "cwd", "every", "at", "calendar", "keepalive", "once", "host", "owner", "why",
    "timeout", "run_at_load", "restart_delay", "precheck", "protected", "own_identity", "priority",
    "leaves_running",
    # agent jobs
    "brief", "profile", "model", "permission", "role", "max_usage", "linger", "remote",
    # kept sessions: development channels it loads, when it sleeps, and the check that wakes it
    "channels", "sleep_after", "wake_check",
}
_AGENT_FIELDS = ("brief", "profile", "model", "permission", "role", "max_usage", "linger", "remote", "channels",
                 "sleep_after", "wake_check")
# a development channel as Claude Code names one (server:name, plugin:name@market): one word, never an option
_CHANNEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9:@/._-]{0,199}")
# retired fields: no job used them, and they carried most of the security risk; a file that names one is refused with the reason, so
# it can be brought back with a use
# Kept on purpose: an old job file gets a refusal that says what to write instead, rather than a bare "unknown field" and a
# search; the rows cost less than that search. Not dead code.
_WATCH_RETIRED = ("no job used it, and the watch loop kept needing security fixes; use a keepalive script that exits "
                  "when there is work")
_RETIRED_FIELDS = {
    "account": ("0.6.0", "say profile; it is the same field"),
    "env": ("0.6.0", "a value there was a commit in the repo; a script reads its settings itself, and a session learns "
                     "its job from its brief"),
    "channel": ("0.6.0", "the AXOS channel never comes up in a background session"),
    "when_done": ("0.6.0", "a session is stopped when its turn is done; linger keeps it open for a while"),
    "overlap": ("0.6.0", "a run that finds the previous one still going is skipped, always"),
    "grace": ("0.6.0", "late is the timeout plus the interval, always"),
    "shell": ("0.7.4", "write the command as a list, or run a script file"),
    "prompt": ("0.7.4", "a job's instructions live in a brief file in the repository, committed and gated like the job"),
    "bell": ("0.7.4", "no job used it"),
    "when": ("0.7.52", _WATCH_RETIRED),
    "min_pause": ("0.7.52", _WATCH_RETIRED),
    "max_per_day": ("0.7.52", _WATCH_RETIRED),
    "wakes": ("0.7.52", _WATCH_RETIRED),
    "tell_on_failure": ("0.7.40", "no job used it; turn the note off for every job with tell_owner_on_failure = false "
                                  "in vigil's config"),
}
PRIORITIES = ("background", "standard")  # launchd ProcessType Background (default) or Standard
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
    cwd: str | None = None
    timeout: int | None = None
    run_at_load: bool = False
    restart_delay: int = 10
    agent: dict = field(default_factory=dict)
    precheck: list[str] | None = None
    wake_check: list[str] | None = None  # a kept session's: exit 0 wakes it while it sleeps (wake.py)
    protected: bool = False  # reads macOS-protected data: runs on vigil's granted interpreter (interp.py)
    own_identity: bool = False  # a script job's own app bundle, org.vigil.jobs.<project>.<job> (interp.py)
    priority: str = "background"  # launchd's ProcessType: "background" (throttled, the default) or "standard"
    leaves_running: bool = False  # a script job's: `vigil stop` and its removal list its runs' processes, never end them
    warnings: list[str] = field(default_factory=list)
    builtin: bool = False  # installed by a vigil command (the board feed), not from a job file
    board: str | None = None  # the board a builtin feed job feeds
    default_every: bool = False  # a builtin installed without --every: its interval follows vigil's default on upgrade
    every_set: bool = False  # a feed installed with --every: its interval is the person's, not a default that moves
    tools: tuple[str, ...] = ()  # the commands a builtin's run starts by name (vinea, claude), resolved at apply

    @property
    def label(self) -> str:
        return f"vigil.{self.project}.{self.name}"

    @property
    def key(self) -> str:
        return f"{self.project}/{self.name}"

    def _agent_spec(self) -> dict:
        """The agent table as the spec stores it. A session whose cwd is another folder gets the job's own root as an
        additional working directory (add_dirs): its brief, settings and reports live there, and a session that must
        ask about every read and write in its own repo is half a job. Only the root; a change
        to it is a settings change the gate sees. Claude Code loads skills and commands from a folder named that way,
        so its Claude files are recorded, counted, drift-checked and gated exactly like the cwd's (`dir_settings`)."""
        if self.kind != "agent" or not self.cwd or self.cwd == self.root:
            return self.agent
        added = self.root
        from vigil import oncall

        if oncall.is_root(self.root) and self.agent.get("brief"):
            # an on-call job's root is vigil's own folder of every on-call job: the session gets its brief's folder only
            added = str(Path(self.root) / Path(self.agent["brief"]).parent)
        return dict(self.agent, add_dirs=[added], dir_settings={added: folder_settings(Path(added)) or {"tree": None}})

    def to_spec(self) -> dict:
        """What the run wrapper needs, stored in the state directory at apply time."""
        agent = self._agent_spec()
        cwd = self.cwd or self.root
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
            "run": resolve_program(self.run),
            "cwd": cwd,
            # each folder the run works in, by its real path at apply: a run refuses when a link has moved one since
            "real_dirs": {d: os.path.realpath(d) for d in [cwd, *(agent or {}).get("add_dirs", [])]},
            "timeout_s": self.timeout,
            "run_at_load": self.run_at_load,
            "restart_delay_s": self.restart_delay,
            "agent": agent,
            "precheck": resolve_program(self.precheck),
            **({"wake_check": resolve_program(self.wake_check)} if self.wake_check else {}),
            # the files the run and precheck start from inside the job's root, each with its sha at apply: the tick gates them by the commit, a protected run refuses
            # a changed one, status shows it for the others
            "programs": program_shas(self.run, self.precheck, cwd, self.root, self.wake_check),
            "protected": self.protected,
            # only when set: a spec recorded without the key is no change
            **({"own_identity": True} if self.own_identity else {}),
            # only when not the default: a spec recorded without the key is background, so no existing job shows a change
            **({"priority": self.priority} if self.priority != "background" else {}),
            # only when set, as own_identity: a spec recorded without the key ends its runs' processes at a stop
            **({"leaves_running": True} if self.leaves_running else {}),
            # the commands vigil itself starts for this job, by the path found at apply like run[0]: no lookup on a PATH at each fire
            **({"tools": {t: resolve_tool(t) for t in tools}} if (tools := self.tools or (("claude",) if self.kind == "agent" else ())) else {}),
            **({"builtin": True, "board": self.board} if self.builtin else {}),
            **({"default_every": True} if self.builtin and self.default_every else {}),
            **({"every_set": True} if self.builtin and self.every_set else {}),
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
        if (d / ".git").exists():
            break  # the repository's top: a folder above it belongs to another project, or to none
    raise JobFileError(f"no {JOB_FILE} found in {here} or a parent directory up to the repository's top "
                       "(`vigil init` writes one to start from)")


def _sanitize(name: str) -> str:
    s = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")
    return s or "project"


def is_job_ref(project: str, job: str) -> bool:
    """Both halves of a typed project/job are names a job file can produce: no path, so `vigil run ../x/y` cannot read
    a spec.json outside the state directory."""
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9-]*", project) and _NAME_RE.match(job))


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


def name_of(path: Path, data: dict) -> str:
    """The project's name as load() makes it from the file's `project` (or its folder's name), with load()'s checks:
    the one name the trust question shows too, so a job file cannot write that question's lines (a newline or a
    terminal escape in `project`)."""
    # the file lives at <root>/vigil/jobs.toml; a file elsewhere treats its own directory as root
    root = path.parent.parent if path.parent.name == "vigil" else path.parent
    project = data.get("project")
    if project is not None and not isinstance(project, str):
        raise JobFileError(f"{path}: 'project' must be a string")
    if project and _CONTROL.search(project):
        raise JobFileError(f"{path}: 'project' must be one line without control characters: the trust question shows it")
    name = _sanitize(project or root.name)
    if name == RESERVED_PROJECT:
        raise JobFileError(f"project {name!r} is reserved for vigil's own feed jobs; name the project")
    if name in INTERNAL_FOLDERS:
        raise JobFileError(f"project {name!r} is reserved: vigil keeps its own {name}/ folder (its "
                           "interpreters) where a project's jobs would live; name the project otherwise")
    from vigil import oncall

    if name == oncall.PROJECT and not oncall.is_root(root):
        raise JobFileError(f"project {name!r} is reserved for the jobs `vigil oncall add` keeps; name the project")
    return name


def load(path: Path, text: str | None = None) -> Project:
    """The job file at `path`; `text`: its contents as a caller already read them, so what it showed is what loads."""
    path = path.resolve()
    try:
        data = tomllib.loads(path.read_text() if text is None else text)
    except tomllib.TOMLDecodeError as e:
        raise JobFileError(f"{path}: {e}") from None
    root = path.parent.parent if path.parent.name == "vigil" else path.parent
    project_name = name_of(path, data)
    unknown_top = set(data) - {"project", "job"}
    if unknown_top:
        raise JobFileError(f"{path}: unknown top-level keys: {visible(', '.join(sorted(unknown_top)), one_line=True)}; "
                           "jobs go in [job.<name>] "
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
            errors.append(f"job {visible(name, one_line=True)}: {visible(e, one_line=True)}")
    if errors:
        raise JobFileError(f"{path}:\n  " + "\n  ".join(errors))
    return Project(name=project_name, root=root, file=path, jobs=jobs)


WHY_MAX = 300


def _string(raw: dict, k: str) -> str | None:
    """raw[k] when it is a string, None when absent; any other type is refused, so a list or table cannot skip the
    checks a string meets, or reach the prompt as its repr."""
    v = raw.get(k)
    if v is None or isinstance(v, str):
        return v
    raise JobFileError(f"{k} must be a string")


def _flag(raw: dict, k: str, default: bool = False) -> bool:
    """raw[k] when it is a TOML boolean, `default` when absent: `protected = "false"` is refused, not read as true."""
    v = raw.get(k, default)
    if isinstance(v, bool):
        return v
    raise JobFileError(f"{k} must be true or false")


def _parse_job(project: str, name: str, raw: dict, root: Path) -> Job:
    if not _NAME_RE.match(name):
        raise JobFileError("name may hold lowercase letters, digits, '-' and '_' only (the file system does not "
                           "tell Feed from feed, launchd does)")
    if not isinstance(raw, dict):
        raise JobFileError("must be a table")
    retired = [k for k in raw if k in _RETIRED_FIELDS]
    if retired:
        raise JobFileError("; ".join(f"{k} was retired in vigil {_RETIRED_FIELDS[k][0]}: {_RETIRED_FIELDS[k][1]}"
                                     for k in retired))
    unknown = set(raw) - _KNOWN_FIELDS
    if unknown:
        raise JobFileError(f"unknown fields: {visible(', '.join(sorted(unknown)), one_line=True)}; the fields are "
                           + ", ".join(sorted(_KNOWN_FIELDS)) + " (a cron-like schedule is `calendar`)")
    for k in ("kind", "cwd", "permission"):
        _string(raw, k)
    for k in ("protected", "run_at_load", "keepalive", "own_identity", "leaves_running"):
        _flag(raw, k)
    for k in ("owner", "why", "model", "role", "brief", "profile", "cwd"):
        v = _string(raw, k)
        if v is not None and _CONTROL.search(v):
            raise JobFileError(f"{k} must be one line without control characters: the apply line and the prompt show it as is")
        if k == "why" and v is not None and len(v) > WHY_MAX:
            # the prompt carries it whole, the trust question cuts its line at 300
            raise JobFileError(f"why is longer than {WHY_MAX} characters: say it shorter; the trust question shows it whole")
    for k in ("every", "at", "calendar"):
        # shown in the trust question and on the apply line: one line, like the names
        v = raw.get(k)
        if any(isinstance(x, str) and _CONTROL.search(x) for x in (v if isinstance(v, list) else [v])):
            raise JobFileError(f"{k} must be one line without control characters")
    for k in ("owner", "role", "profile", "model"):
        # names, not prose: a role or an owner is placed inside vigil's own sentence in the prompt, so a quote or a
        # sentence in it would speak in vigil's voice
        v = raw.get(k)
        if isinstance(v, str) and not _NAME.fullmatch(v):
            raise JobFileError(f"{k} must be a name of 1 to 80 letters, digits and : / _ . @ -, got {v[:80]!r}")
    for k in ("owner", "why"):
        hit = next((f for f in FRAMING if f in (raw.get(k) or "")), None)
        if hit:
            raise JobFileError(f"{k} contains vigil's own framing line ({hit!r}): the session must be able to tell vigil's "
                               "words from the job's, so a job file may not repeat them")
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
    if kind == "script":
        if "run" not in raw:
            raise JobFileError("script jobs need 'run'")
        run = _parse_run(raw["run"], root, raw.get("cwd"))
        if os.path.isabs(run[0]) and not os.path.exists(run[0]):
            warnings.append(f"{run[0]} does not exist (yet?)")
    cwd = raw.get("cwd")
    if cwd is not None:
        cwd = str((root / config.expand(cwd)).resolve())

    timeout = parse_duration(raw["timeout"]) if "timeout" in raw else None
    if schedule.keepalive and timeout:
        raise JobFileError("a keepalive job runs until stopped; it takes no timeout")
    precheck = None
    if "precheck" in raw:
        if schedule.keepalive:
            raise JobFileError("a keepalive job takes no precheck")
        precheck = _parse_run(raw["precheck"], root, raw.get("cwd"))
        if isinstance(raw["precheck"], str) and _SHELLISH.search(raw["precheck"]):
            raise JobFileError("precheck looks like a shell command ($(...), a pipe, &&, ; or $VAR), and vigil runs "
                               "no shell: it would be one literal argument, and `test -n \"$(...)\"` would always "
                               "pass; put the check in a script file and name that")
    wake_check = None
    if "wake_check" in raw:
        if not (kind == "agent" and schedule.keepalive):
            raise JobFileError("wake_check is for a kept session (an agent job with keepalive = true): it wakes the "
                               "session while it sleeps")
        wake_check = _parse_run(raw["wake_check"], root, raw.get("cwd"))
        if isinstance(raw["wake_check"], str) and _SHELLISH.search(raw["wake_check"]):
            raise JobFileError("wake_check looks like a shell command ($(...), a pipe, &&, ; or $VAR), and vigil runs "
                               "no shell: put the check in a script file and name that")
    agent = _parse_agent(raw, root, schedule, cwd) if kind == "agent" else {}
    protected = _flag(raw, "protected")
    if protected and kind == "agent":
        raise JobFileError("protected = true is refused for an agent job: vigil never starts a Claude session "
                           "on the granted interpreter; give the protected read to a script job")
    if protected:
        for key, argv in (("run", run), ("precheck", precheck)):
            why = protected_shape(argv, cwd or str(root), root)
            if why:
                raise JobFileError(f"{key}: a protected job runs one recorded file ({why})")
    own_identity = _flag(raw, "own_identity")
    if own_identity and kind != "script":
        raise JobFileError("own_identity = true is for a script job: an agent job's session runs as vigil jobs")
    if own_identity and protected:
        raise JobFileError("own_identity = true and protected = true together: a protected job runs on vigil's granted "
                           "interpreter, which is its identity; keep one")
    if own_identity and "_" in name:
        raise JobFileError("own_identity = true needs a job name without '_': it becomes the app's identifier "
                           f"org.vigil.jobs.{project}.<job>, which takes letters, digits, '-' and '.' only")
    leaves_running = _flag(raw, "leaves_running")
    if leaves_running and kind != "script":
        raise JobFileError("leaves_running = true is for a script job: the processes it keeps are found by the marker "
                           "a script run gives them, and an agent job's session carries none")
    priority = _string(raw, "priority") if "priority" in raw else "background"
    if priority not in PRIORITIES:
        raise JobFileError(f"priority must be one of {', '.join(repr(p) for p in PRIORITIES)}, not {priority!r}")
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
        cwd=cwd,
        timeout=timeout,
        run_at_load=_flag(raw, "run_at_load"),
        restart_delay=parse_duration(raw["restart_delay"]) if "restart_delay" in raw else 10,
        agent=agent,
        precheck=precheck,
        wake_check=wake_check,
        protected=protected,
        own_identity=own_identity,
        priority=priority,
        leaves_running=leaves_running,
        warnings=warnings,
    )


def acting(spec: dict | None) -> tuple[str | None, str | None]:
    """(permission mode, profile) an agent job's session acts in; (None, None) for a script job. The one reading the
    holds, consent and the usage gate share."""
    spec = spec or {}
    a = spec.get("agent") if spec.get("kind") == "agent" else None
    if not isinstance(a, dict):
        return None, None
    return a.get("permission"), a.get("account") or "default"


def _max_usage(mu) -> float:
    if isinstance(mu, bool) or not isinstance(mu, (int, float)) or not 0 < mu <= 100:
        raise JobFileError("max_usage is a percentage between 1 and 100")
    return mu


def _consent_or_refuse(what: str, root: Path, cwd: str | None) -> None:
    """An unattended mode (auto, bypassPermissions, dontAsk) acts as the user without a person: a job file is a repo
    commit, so the person at this machine consents once, by folder; the session acts in cwd, so consent must name
    that folder too, not only the repo that asks."""
    unconsented = [str(f) for f in dict.fromkeys((root, Path(cwd) if cwd else root)) if not config.consented(f)]
    if unconsented and all(config.follows_scripts(f) for f in unconsented):
        # the narrower consent of `vigil trust --scripts`: it never covers an agent that acts without asking
        raise JobFileError(
            f"{what} is refused: this folder's consent covers script jobs only (`vigil trust --scripts`), and a job "
            f"that acts as you without a prompt needs the full `vigil trust`: run on a terminal: vigil trust "
            f"{shlex.quote(str(root))}")
    if unconsented:
        raise JobFileError(
            f"{what} is refused: a job file is a repo commit, and it must not act as you without a person. "
            + (f"To allow it, run on a terminal: vigil trust {shlex.quote(str(root))} (it names the jobs and asks once)"
               if unconsented == [str(root)] else
               f"To allow it, list {', '.join(repr(f) for f in unconsented)} in trusted_roots in "
               f"{config.consent_path()} (the repo and, when it differs, the folder the session works in)")
        )


_RESERVED_ENV = {"HOME", "PATH", "USER", "LOGNAME", "SHELL", "TMPDIR", "CLAUDE_CONFIG_DIR", "NODE_OPTIONS",
                 "VIGIL_STATE_DIR", "VIGIL_CONFIG", "VIGIL_CLAUDE", "VIGIL_LAUNCHCTL", "VIGIL_USAGE_COMMAND"}
_RESERVED_ENV_PREFIXES = ("ANTHROPIC_", "CLAUDE_", "DYLD_", "LD_", "VIGIL_")
# control characters, and Unicode's own line separators (U+0085, U+2028, U+2029): str.splitlines() and most renderers
# break a line there, so a one-line field could render as several lines of the session's prompt
_CONTROL = re.compile(r"[\x00-\x1f\x7f\u0085\u2028\u2029]")


def _parse_run(value, root: Path, cwd: str | None) -> list[str]:
    """'run' is a string or a list. A string is split like a shell would (no shell runs it), and a first word that
    names a file relative to the job's directory becomes an absolute path, so `run = "bin/feed.py --once"` works.
    """
    import shlex

    if isinstance(value, str):
        argv = shlex.split(value)
    elif isinstance(value, list) and all(isinstance(a, str) for a in value):
        argv = list(value)
    else:
        raise JobFileError("run must be a string or a list of strings")
    if not argv:
        raise JobFileError("run is empty")
    base = (root / config.expand(cwd)).resolve() if cwd else root
    first = config.expand(argv[0])
    if "/" in first and not os.path.isabs(first):
        argv[0] = str((base / first).resolve())
    else:
        argv[0] = first
    return argv


def resolve_program(argv: list[str] | None) -> list[str] | None:
    """The argv with a bare program name (no `/`) made absolute, once at apply, on the PATH launchd gives a job: nothing looks the name up again at each fire. A name not
    found stays bare, and apply refuses it."""
    import shutil

    from vigil.backend import job_path

    if not argv or "/" in argv[0]:
        return argv
    found = shutil.which(argv[0], path=job_path())
    return [found, *argv[1:]] if found else argv


# the override of each command vigil starts by name; it counts only in a test sandbox (config.sandboxed())
TOOL_ENV = {"claude": "VIGIL_CLAUDE", "vinea": "VIGIL_VINEA", "axos": "VIGIL_AXOS", "meum": "VIGIL_MEUM",
            "vigil": "VIGIL_VIGIL", "codesign": "VIGIL_CODESIGN"}
_TOOL_FALLBACKS = {"claude": ("/opt/homebrew/bin/claude", "/usr/local/bin/claude")}


def resolve_tool(name: str) -> str | None:
    """Where a command vigil starts by name (claude, vinea, axos, meum, vigil, codesign) is, as an absolute path, or
    None when it is not found: the job PATH launchd gives, the usual install places. The one lookup of such a command:
    every place that starts one asks here. Never the PATH of the caller: it may reach into the repository (`.`, a
    direnv bin folder), and a file there would become the tool. The caller's environment chooses only inside a test
    sandbox (config.sandboxed(), the gate VIGIL_CONFIG has), through the command's TOOL_ENV variable.
    The path is kept as found, not its real path: claude's installer updates by moving the link's target."""
    import shutil

    from vigil.backend import job_path

    found = (os.environ.get(TOOL_ENV.get(name, "")) if config.sandboxed() else None) or shutil.which(name, path=job_path())
    if not found:
        found = next((c for c in _TOOL_FALLBACKS.get(name, ()) if os.access(c, os.X_OK)), None)
    return os.path.abspath(found) if found else None


def tools_off_path(spec: dict | None) -> list[tuple[str, str]]:
    """[(name, path)] of the recorded tools whose folder is none of the job PATH's (an install place, a test's
    override): the apply screen names each, so a tool from an unusual folder is seen before the yes."""
    from vigil.backend import job_path

    folders = {os.path.abspath(d) for d in job_path().split(os.pathsep) if d}
    return [(n, p) for n, p in sorted(((spec or {}).get("tools") or {}).items())
            if p and os.path.dirname(os.path.abspath(p)) not in folders]


def recorded_tool(spec: dict | None, name: str) -> str | None:
    """The path apply recorded for a command this job's run starts; None for a spec without one (an older vigil's,
    or one where apply did not find it), whose run looks the name up as before."""
    return ((spec or {}).get("tools") or {}).get(name)


def _script_of(argv: list[str], cwd: str) -> list[Path]:
    """The files an argv may start from: its program, and every argument after it read as a path relative to the
    folder it runs in, a `--flag=value`'s value too. One rule for every program instead of tables of the flags that
    take a value; `program_shas` keeps the ones that are
    files inside the job's root (a word that is no file, `-X dev`, `errexit`, drops out by itself), and of those past
    the script only the ones git tracks."""
    if not argv:
        return []
    out = [Path(argv[0])]
    for a in argv[1:]:
        for word in (a, a.split("=", 1)[1] if a.startswith("-") and "=" in a else None):
            if word and not word.startswith(("-", "+")):
                out.append(Path(cwd, config.expand(word)))
    return out


# the folders macOS protects (System Integrity Protection): a program there changes with the system only
_SYSTEM_DIRS = ("/bin/", "/sbin/", "/usr/bin/", "/usr/sbin/", "/usr/libexec/", "/System/")


def unhashed_script(spec: dict) -> str | None:
    """One sentence for a job that runs a script through an interpreter or a wrapper (env, nice, caffeinate, uv, ...)
    where apply finds no script of its root behind it to record, or a program outside its root and outside the system
    folders: a change to what it runs is not noticed. A note, not a refusal,
    for a job that is not protected (a protected one is refused this shape at apply, `protected_shape`); None else."""
    if spec.get("protected") or not spec.get("root"):
        return None
    # an agent job's run is claude; its wake check is a command the tick runs while the session sleeps
    keys = ("wake_check",) if spec.get("kind") == "agent" else ("run", "precheck")
    for key in keys:
        why = _unhashed_argv(spec.get(key), spec, key)
        if why:
            return why
    return None


def _unhashed_argv(argv: list[str] | None, spec: dict, key: str = "run") -> str | None:
    """`unhashed_script` for one argv of the spec (its run, its precheck or its wake check, whose files may also lie
    in the folder it runs in)."""
    if not argv:
        return None
    cwd = spec.get("cwd") or spec["root"]
    tops = _program_tops(spec["root"], cwd) if key == "wake_check" else [os.path.realpath(spec["root"])]
    where = " and ".join(dict.fromkeys([spec["root"], *([cwd] if len(tops) > 1 else [])]))
    said = "its wake check: " if key == "wake_check" else ""
    prog = os.path.basename(argv[0])
    if not (_family(prog) or _family(os.path.basename(os.path.realpath(argv[0]))) or prog in _PASS_ON or prog == "uv"):
        real = os.path.realpath(resolve_program(argv)[0])
        if not any(real.startswith(t.rstrip(os.sep) + os.sep) for t in tops) and not real.startswith(_SYSTEM_DIRS):
            # a program outside the folder: no sha covers it
            return (f"{said}no script recorded for {argv[0]}: it lies outside {where}, so a change to it is not "
                    "noticed; a script of the folder as the first word is")
        return None
    # by the shape: what apply can record, recorded yet or not
    found = (program_shas(None, None, cwd, spec["root"], argv) if key == "wake_check"
             else program_shas(argv, None, cwd, spec["root"]))
    if not set(found) - {os.path.realpath(resolve_program(argv)[0])}:
        return (f"{said}no script recorded behind {prog} in `{' '.join(argv)[:80]}`: a change to the file it runs is not "
                "noticed; a script of the folder as the first word (or an interpreter, plain flags, the script) is")
    return None


def unrecordable(spec: dict, key: str) -> str | None:
    """Why vigil cannot record what the spec's `run`, `precheck` or `wake_check` runs, in plain words, or None: the
    argv is not the one form `protected_shape` accepts (a program of the folder, or an interpreter with plain flags and
    then a script of the folder), so a wrapper, `-c`, `-m` or a system program would run code no sha covers. A wake
    check's folder is also the one it runs in, where it is recorded too (`program_files`). An agent job's run is
    claude, so only its precheck and wake check are looked at; a protected job's shape is refused at apply by the same
    rule."""
    argv = spec.get(key)
    if not argv or spec.get("protected") or not spec.get("root") or (key == "run" and spec.get("kind") == "agent"):
        return None
    cwd = spec.get("cwd") or spec["root"]
    tops = _program_tops(spec["root"], cwd) if key == "wake_check" else [spec["root"]]
    if any(protected_shape(argv, cwd, top) is None for top in tops):
        return None
    return (f"its {key.replace('_', ' ')} starts {argv[0]}; a script in this folder as the first word, or an interpreter with plain "
            "flags and then a script in this folder, is what vigil can record")


# the flags a protected job's interpreter may take before its script: single letters that take no value and run no
# code (`-c`, `-m`, `-W x`, `-X x`, `-o x` are not among them); the other interpreters take none
_PLAIN_FLAGS = {"python": set("IuBEsSObqdvPR"), "sh": set("euxv")}


def _family(name: str) -> str | None:
    """python, sh or other for an interpreter's file name (compared case-insensitively: macOS's framework Python is
    `Python`), None for any other program."""
    name = name.lower()
    if re.fullmatch(r"(python|pypy)(3(\.\d+)?)?", name):
        return "python"
    if name in ("sh", "bash", "zsh", "dash"):
        return "sh"
    return "other" if name in _INTERPRETERS else None


def protected_shape(argv: list[str] | None, cwd: str, root: str | Path) -> str | None:
    """Why this argv is not the one form a protected job may run, or None: the program is a file in the root, or an
    interpreter (by its real path's file name) followed by plain single-letter flags only and then a file in the root.
    Whatever else would decide what runs (a flag with a value, `-c`, `-m`, a wrapper like env, uv, nice or caffeinate,
    `sh -c`) is refused, since vigil could not record the file that runs."""
    if not argv:
        return None
    argv = resolve_program(argv)
    top = os.path.realpath(root)

    def in_root(f: str) -> bool:
        real = os.path.realpath(f)
        return real.startswith(top.rstrip(os.sep) + os.sep) and os.path.isfile(real)

    prog = argv[0]
    if "/" not in prog:
        return f"no program {prog} on the PATH a job runs with"
    fam = _family(os.path.basename(os.path.realpath(prog)))
    if fam is None:
        if in_root(prog):
            return None
        return (f"{prog} is not a file in {root}" + (", and it starts another program" if os.path.basename(prog) in _PASS_ON
                                                      or os.path.basename(prog) == "uv" else ""))
    for a in argv[1:]:
        if a.startswith("-"):
            if len(a) == 2 and a[1] in _PLAIN_FLAGS.get(fam, ()):
                continue
            return f"{a} after {os.path.basename(prog)}: only plain single-letter flags may come before the script"
        if in_root(os.path.join(cwd, config.expand(a))):
            return None
        return f"{a} is not a file in {root}"
    return f"{os.path.basename(prog)} with no script"


def program_files(run: list[str] | None, precheck: list[str] | None, cwd: str,
                  root: str | Path, wake_check: list[str] | None = None) -> tuple[list[str], list[str], list[str]]:
    """What the run, the precheck and a kept session's wake check start from, by real path: (`keep`, the script of each argv that lies inside the
    root: the program itself when it is a file of the folder, else the first file after the interpreter or wrapper;
    `more`, every other file of the argv inside the root, which `program_shas` keeps only when git tracks it;
    `outside`, the script of each argv that lies outside the root: the program when it is a file there and not under a
    system folder, else the first file after the interpreter, `/usr/bin/env python3 /abs/x.py` giving `/abs/x.py`).
    `vigil paths` lists the three; apply records the first two. A wake check's files count as inside when they lie in
    the root or in the folder it runs in (`cwd`): an on-call job's root is vigil's own folder and its check lies in the
    person's, and the tick runs it with nobody there, so it is recorded wherever it lies."""
    tops = _program_tops(root, cwd)

    def inside(f, tops) -> str | None:
        real = os.path.realpath(f)
        return real if any(real == t or real.startswith(t.rstrip(os.sep) + os.sep) for t in tops) \
            and os.path.isfile(real) else None

    keep, more, outside = [], [], []
    for argv, where in ((run, tops[:1]), (precheck, tops[:1]), (wake_check, tops)):
        argv = resolve_program(argv) or []
        if not argv:
            continue
        paths = _script_of(argv, cwd)
        files = [inside(f, where) for f in paths]
        rest = [f for f in files[1:] if f]
        if files[0]:  # the program is the folder's script: every file after it is an argument
            keep.append(files[0])
        elif rest:  # an interpreter or wrapper: the first file after it is the script
            keep.append(rest.pop(0))
        else:
            reals = [os.path.realpath(f) for f in paths]
            beyond = [r for f, r in zip(files[1:], reals[1:]) if not f and os.path.isfile(r)]
            if beyond:
                outside.append(beyond[0])
            elif os.path.isfile(reals[0]) and not reals[0].startswith(_SYSTEM_DIRS):
                outside.append(reals[0])
        more += rest
    return keep, more, outside


def program_shas(run: list[str] | None, precheck: list[str] | None, cwd: str, root: str | Path,
                 wake_check: list[str] | None = None) -> dict[str, str]:
    """The files the run, the precheck and the wake check start from that lie inside the job's root, by their real path, with their
    sha: the script (the program itself when it is a file of the folder, else the first file after the interpreter
    or wrapper), and every other file of the argv that git tracks in the
    folder's repository (`node --require ./trace.js`, `bash --rcfile rc.sh`: code someone committed). An untracked or
    ignored file is data the run may rewrite (`--out report.json`, `--state cache.db`) and is left out, as is every
    file but the script outside a repository. Files the
    script imports or reads are not covered."""
    keep, more, _ = program_files(run, precheck, cwd, root, wake_check)
    top, *rest = _program_tops(root, cwd)
    under = [f for f in more if f == top or f.startswith(top.rstrip(os.sep) + os.sep)]
    tracked = _tracked(top, under) + (_tracked(rest[0], [f for f in more if f not in under]) if rest else [])
    keep += [f for f in tracked if f not in keep]
    return {f: _sha(_file_bytes(Path(f))) for f in sorted(set(keep))}


def _program_tops(root: str | Path, cwd: str | None) -> list[str]:
    """The folders a job's recorded files may lie in, by real path: the root, and the folder it runs in when that lies
    outside the root (a wake check's only)."""
    top = os.path.realpath(root)
    here = os.path.realpath(cwd) if cwd else top
    return [top] if here == top or here.startswith(top.rstrip(os.sep) + os.sep) else [top, here]


def _tracked(top: str, files: list[str]) -> list[str]:
    """Those of `files` (real paths inside `top`) that git tracks in the repository `top` is in; none outside one or
    when git fails."""
    import subprocess

    if not files:
        return []
    try:
        from vigil.gitcmd import git

        res = git(top, "ls-files", "-z", "--full-name", "--", *files, capture_output=True, timeout=30)
        repo = git(top, "rev-parse", "--show-toplevel", capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if res.returncode != 0 or repo.returncode != 0:
        return []
    base = os.path.realpath(repo.stdout.strip())
    listed = {os.path.realpath(os.path.join(base, n)) for n in res.stdout.decode(errors="replace").split("\0") if n}
    return [f for f in files if f in listed]


def unresolved_programs(spec: dict) -> str | None:
    """A spec recorded before 0.7.13 with a bare program name, or before 0.7.15 without the path of the claude,
    vinea or axos command vigil starts for it, in one sentence; None when every program has its path. Such a run still looks
    the name up at each fire, so no job that ran stops; the tick's quiet re-record, or `vigil apply`, records the path."""
    bare = [spec[k][0] for k in ("run", "precheck") if spec.get(k) and "/" not in spec[k][0]]
    tools = (spec.get("tools") or {}) if "tools" in spec else None
    wanted = ["claude"] if spec.get("kind") == "agent" else []
    if spec.get("builtin") and spec.get("board"):
        wanted = ["vinea", *(["claude"] if spec.get("job") == "fleet-feed" else [])]
    bare += [t for t in wanted if not (tools or {}).get(t)]
    if spec.get("builtin") and spec.get("board"):  # optional: a feed whose apply did not find one shows no open
        # questions and offers no Tell or Open in terminal button, and no note; one that never looked gets the note
        bare += [t for t in ("axos", "meum") if t not in (tools or {})]
    if not bare:
        return None
    where = ("`vigil apply` in any folder" if spec.get("builtin") else f"`vigil apply` in {spec['root']}")
    return f"bare program name {', '.join(bare)}, looked up at each run: re-record with {where}"


def changed_program_files(spec: dict) -> list[tuple[str, str | None]]:
    """[(path, sha now)] of the recorded programs whose bytes differ from what apply recorded; the sha is None for a
    program that is gone."""
    out = []
    for f, sha in (spec.get("programs") or {}).items():
        now = _sha(_file_bytes(Path(f))) if os.path.isfile(f) else None
        if not sha_matches(sha, now):
            out.append((f, now))
    return out


def changed_programs(spec: dict) -> str | None:
    """The recorded programs whose bytes changed since apply, in one sentence; None when all are as recorded, or none
    is recorded (an older vigil's spec, until the tick records it). A run of any job refuses while it says something."""
    changed = [f"{f} ({'gone' if now is None else 'sha ' + now[:12] + ', not ' + spec['programs'][f][:12]})"
               for f, now in changed_program_files(spec)]
    if not changed:
        return None
    from vigil.sync import how_to_record  # sync imports this module

    return (f"the program it runs changed since apply: {', '.join(changed)}; vigil does not run it until it is "
            f"recorded: {how_to_record(spec['root'])}")


def folder_settings(folder: Path) -> dict | None:
    """What apply records of the Claude files a session in this folder loads (one byte hash decides drift). `tree`: one sha over every file of the tree
    (`claude_files`: everything under `.claude/` but the local settings, `CLAUDE.md`, `CLAUDE.local.md`, `.mcp.json`,
    the parents' `CLAUDE.md` and `CLAUDE.local.md` up to the root and their skills, agents, commands and rules up to
    the repository's top, keyed `../CLAUDE.md` and so on; `untracked` names those no commit holds),
    with `each`, the per-file shas, so a run can tell which changed; `carry`: the files that carry a command by the
    strict rule (`carries_command`), the consent reasons; `hook_files`: the files the hooks run outside the tree, each
    with its sha; `local`: the local settings files a session there loads (`local_settings_files`: the repository
    top's and the folder's own), apart, untracked, with one sha and their rule (`hold`), and `files`, their paths from
    the folder, when they are not the folder's own file alone. Nothing else is parsed. None when the folder has none of them."""
    files = claude_files(folder)
    each = {os.path.relpath(q, folder): _sha(_file_bytes(q)) for q in files}
    carry = {}
    for q in files:
        rel = os.path.relpath(q, folder)
        why = carries_command(q, claude_file_kind(rel))
        if why:
            carry[rel] = why
    out: dict = {"tree": _sha(repr(sorted(each.items())).encode()) if each else None, "each": each, "carry": carry}
    run = _settings(folder / ".claude" / "settings.json")[1]
    locals_ = local_settings_files(folder)
    if locals_:
        hold: list[str] = []
        for q in locals_:
            reasons, local_run = _read_settings(q, True, folder)[:2]
            hold += [r for r in reasons if r not in hold]
            run += local_run
        rels = [os.path.relpath(q, folder) for q in locals_]
        own = rels == [LOCAL_FILES[1]]  # the folder's own file alone: its sha as an older vigil recorded it
        out["local"] = {"sha": _sha(_file_bytes(locals_[0])) if own else
                        _sha(repr([(r, _sha(_file_bytes(q))) for r, q in zip(rels, locals_)]).encode()), "hold": hold}
        if not own:
            out["local"]["files"] = rels
    outside = {_hook_key(f, folder): _sha(_file_bytes(f)) for f in run}
    for key in list(outside):
        if key in each:  # in the tree: its sha is there, and the hook makes it carry one
            carry.setdefault(key, "is run by a hook in the folder's Claude settings")
            del outside[key]
    if outside:
        out["hook_files"] = dict(sorted(outside.items()))
    # the parents' files no commit holds (above the repository's top, or a parent's CLAUDE.local.md): held like the
    # folder's own local files; recorded only when there are any, so a recording without them stays as it was
    above = sorted(r for q in uncommitted_claude_files(folder, files) if (r := os.path.relpath(q, folder)) != LOCAL_FILES[0])
    if above:
        out["untracked"] = above
    return out if each or len(out) > 3 else None


def _sha(data: bytes) -> str:
    """The full sha256: the gate for a script, a brief and the Claude files, so never cut where it is stored; it is cut to 12 only where it is printed."""
    return hashlib.sha256(data).hexdigest()


def sha_matches(recorded: str | None, now: str | None) -> bool:
    """A recorded sha against one taken now. An older vigil stored 12 characters: such a record is compared by its
    prefix until the next apply records the full one."""
    if recorded is None or now is None:
        return recorded == now
    return now.startswith(recorded) if len(recorded) == 12 and len(now) > 12 else recorded == now


def _same_shas(a: dict, b: dict) -> list[str]:
    """The keys of two {name: sha} maps whose shas differ (a recorded, b now), by `sha_matches`."""
    return sorted(k for k in set(a) | set(b) if not sha_matches(a.get(k), b.get(k)))


# the settings keys known to change nothing about what a session runs: every other key holds for consent and is named,
# because Claude Code runs a command from more keys than any list of them knows (statusLine, otelHeadersHelper,
# awsAuthRefresh, awsCredentialExport, enabledPlugins with extraKnownMarketplaces, and whatever comes next). `hooks` and `permissions` are read apart.
_INERT_SETTINGS = {"$schema", "permissions", "hooks", "model", "language", "theme", "cleanupPeriodDays", "includeCoAuthoredBy",
                   "outputStyle", "autoUpdates", "preferredNotifChannel", "verbose", "spinnerTipsEnabled",
                   "alwaysThinkingEnabled", "effortLevel", "respectGitignore", "showTurnDuration",
                   "messageIdleNotifThresholdMs", "autoCompactEnabled",
                   "diffTool", "editorMode", "prefersReducedMotion", "showTurnDuration", "terminalProgressBarEnabled"}


# what Claude Code writes under .claude/ itself while it works (a worktree is a whole checkout; the lock changes with
# every scheduled task), the local settings (untracked, its own rule), and Finder's .DS_Store: not in the tree
_NOT_CLAUDE_FILES = {".claude/settings.local.json", ".claude/worktrees", ".claude/scheduled_tasks.lock"}
UNTRACKED_CLAUDE_FILES = ("CLAUDE.local.md",)  # in the tree, but untracked by design: the tick's commit gate leaves it out
# what Claude Code loads of each parent's `.claude/` up to the repository's top (skills, subagents, rules; commands too)
PARENT_CLAUDE_DIRS = ("skills", "agents", "commands", "rules")


def claude_files(folder: Path) -> list[Path]:
    """The tree of the folder's Claude files, in one walk: every file under `.claude/` (the project settings, skills
    with their scripts, agents, commands, rules, hook scripts, anything a session there may read or run), `.mcp.json`,
    and `CLAUDE.md` and `CLAUDE.local.md`, which every session there loads like the brief; of each parent folder up to
    the filesystem's root, the `CLAUDE.md` and `CLAUDE.local.md`, which Claude Code loads from every folder above the
    one it works in (also outside a repository); and of each parent up to the repository's top, everything under
    `.claude/skills/`, `.claude/agents/`, `.claude/commands/` and `.claude/rules/`, which Claude Code loads from every
    folder up to the top (none outside a repository; commands are not documented to, and are taken like skills).
    A parent's `.claude/settings.json` and `.mcp.json` stay out: Claude Code reads them from the folder it works in
    only; the repository top's local settings are `local_settings_files`. Nested `CLAUDE.md` files below the folder stay out. Left out: the local settings (their own rule),
    what Claude Code writes there itself (`worktrees/`, `scheduled_tasks.lock`) and `.DS_Store`. A symlinked directory
    counts as the link itself. Sorted, so the tree's sha is stable."""
    out = [folder / n for n in ("CLAUDE.md", *UNTRACKED_CLAUDE_FILES, ".mcp.json")
           if (folder / n).is_file() or (folder / n).is_symlink()]
    out += _walk(folder / ".claude", folder)
    top = repo_top(folder)
    in_repo = top is not None and top != folder
    for d in folder.parents:
        out += [d / n for n in ("CLAUDE.md", *UNTRACKED_CLAUDE_FILES) if (d / n).is_file() or (d / n).is_symlink()]
        if in_repo:
            for sub in PARENT_CLAUDE_DIRS:
                out += _walk(d / ".claude" / sub, d)
            in_repo = d != top
    return sorted(out)


def repo_top(folder: Path) -> Path | None:
    """The top of the repository the folder is in (the nearest folder with a `.git`), or None outside one."""
    return next((d for d in (folder, *folder.parents) if (d / ".git").exists()), None)


def local_settings_files(folder: Path) -> list[Path]:
    """The `.claude/settings.local.json` files a session in this folder loads, those there now: the one at the
    repository's top (in a worktree, the main checkout's top), which Claude Code reads and writes even when it starts
    in a subfolder, and the folder's own beside it, which it still reads when an earlier version left one there. The
    folder's own only outside a repository, when the top is the home folder, or when the top, its `.git` or its
    `.claude` is not this account's (Claude Code keeps the file with the folder's settings then)."""
    own = folder / ".claude" / "settings.local.json"
    top = _local_settings_top(folder)
    files = ([top / ".claude" / "settings.local.json"] if top is not None and top != folder else []) + [own]
    return [f for f in files if f.exists() or f.is_symlink()]


def _local_settings_top(folder: Path) -> Path | None:
    top = repo_top(folder)
    if top is None:
        return None
    top = _main_checkout(top)
    if top == config._account_home():
        return None
    for p in (top, top / ".git", top / ".claude"):
        try:
            if os.lstat(p).st_uid != os.getuid():
                return None
        except OSError:
            if p == top / ".claude":
                continue
            return None
    return top


def _main_checkout(top: Path) -> Path:
    """A worktree's main checkout (its `.git` file names a git dir whose `commondir` leads to the main `.git`); any
    other top as it is (a submodule's git dir has no `commondir`)."""
    dot = top / ".git"
    if not dot.is_file():
        return top
    try:
        line = dot.read_text().strip()
        if not line.startswith("gitdir:"):
            return top
        gitdir = Path(top, line[len("gitdir:"):].strip())
        common = Path(os.path.normpath(gitdir / (gitdir / "commondir").read_text().strip()))
    except (OSError, UnicodeDecodeError):
        return top
    return common.parent if common.name == ".git" and common.is_dir() else top


def uncommitted_claude_files(folder: Path, files: list[Path]) -> list[Path]:
    """The Claude files of the folder that no commit of its repository can hold: `CLAUDE.local.md` (untracked by
    design) and every file above the repository's top (all of the parents' files outside a repository). The tick's
    commit gate leaves them out; like the local settings, only the person's `vigil apply` on a terminal records them."""
    base = repo_top(folder) or folder
    return [f for f in files if f.name in UNTRACKED_CLAUDE_FILES or f.parent != base and base not in f.parents]


def _walk(top: Path, folder: Path) -> list[Path]:
    """Every file under `top` (a symlinked directory as the link itself), but what Claude Code writes itself."""
    out = []
    for dirpath, dirnames, filenames in os.walk(top):
        here = Path(dirpath)
        rel = str(here.relative_to(folder))
        dirnames[:] = sorted(n for n in dirnames if f"{rel}/{n}" not in _NOT_CLAUDE_FILES)
        out += [here / n for n in dirnames if (here / n).is_symlink()]
        out += [here / n for n in filenames if n != ".DS_Store" and f"{rel}/{n}" not in _NOT_CLAUDE_FILES]
    return out


def _file_bytes(p: Path) -> bytes:
    """What the sha takes of one file: a symlink by its target as well, so a link moved elsewhere is a change."""
    try:
        link = b"symlink:" + os.readlink(p).encode() + b"\0" if p.is_symlink() else b""
    except OSError:
        link = b"symlink:?\0"
    try:
        return link + (p.read_bytes() if p.is_file() else b"")
    except OSError:
        return link + b"?"


def session_folders(spec: dict) -> list[tuple[str, Path, dict | None]]:
    """Every folder an agent session loads Claude files from, with what apply recorded of it: (where, folder,
    recorded). `where` is "" for the folder it works in and "in the added folder <d>: " for each `--add-dir`; recorded
    is None for an added folder an older vigil did not record (nothing to compare with until a re-apply)."""
    a = spec.get("agent") or {}
    rec = recorded_folders(a)
    dirs = ([("", spec["cwd"])] if spec.get("cwd") else []) + [(_added(d), d) for d in a.get("add_dirs") or []]
    return [(where, Path(d), rec[where]) for where, d in dirs]


def moved_folders(spec: dict) -> str | None:
    """The folders a job works in whose real path is not the one apply recorded (a link swapped since), in one sentence; None when all are as recorded, or none is recorded (an older
    vigil)."""
    moved = [f"{d} is now {now}, not {real}" for d, real in (spec.get("real_dirs") or {}).items()
             if (now := os.path.realpath(d)) != real]
    if not moved:
        return None
    return f"the folder it works in moved since apply ({'; '.join(moved)}): runs are refused; `vigil apply` in {spec['root']} checks it again"


def _added(d: str) -> str:
    return f"in the added folder {d}: "


def recorded_folders(agent: dict | None) -> dict[str, dict | None]:
    """{where: recorded} of a spec's agent table (see session_folders), also for the tick's old spec against its new."""
    a = agent or {}
    marked = a.get("files_hash") == 3
    out = {"": _recorded(a.get("folder_settings") or {}, marked)}
    for d in a.get("add_dirs") or []:
        rec = (a.get("dir_settings") or {}).get(d)
        out[_added(d)] = None if rec is None else _recorded(rec, True)
    return out


def _recorded(fs: dict, marked: bool) -> dict | None:
    """A recording to compare with; None when there is none to compare with (a re-apply records one). One migration
    stays, for 0.7.9 and 0.7.10 recordings (`files_hash` 3): they hold the same per-file shas, so they are read as a
    tree, and an install of theirs is compared, not taken as it is now, when the tick re-records it. Older
    recordings, and those whose hooks were not followed to files, are not compared."""
    if "tree" in fs:
        return fs
    if not marked or any(d.get("hooks") and "hook_sha" not in d for d in (fs, fs.get("local") or {})):
        return None
    each = dict((fs.get("files") or {}).get("each") or {})
    for rel, sha in ((".claude/settings.json", fs.get("sha")), (".mcp.json", fs.get("mcp_sha"))):
        if sha:
            each[rel] = sha
    outside = {k: v for d in (fs, fs.get("local") or {}) for k, v in (d.get("hook_files") or {}).items() if k not in each}
    out = {"tree": _sha(repr(sorted(each.items())).encode()) if each else None, "each": each, "carry": {}}
    if fs.get("local"):
        out["local"] = {"sha": fs["local"].get("sha"), "hold": []}
    if outside:
        out["hook_files"] = outside
    return out


def claude_file_kind(rel: str) -> str:
    """skill, command, agent, settings (.claude/settings.json), mcp (.mcp.json), or other (CLAUDE.md, a rule, a hook
    script, anything else), from the path in the folder (a parent's path, `../.claude/skills/...`, as its own)."""
    if rel in (".claude/settings.json", ".mcp.json"):
        return "settings" if rel.endswith("settings.json") else "mcp"
    parts = Path(rel).parts
    while parts and parts[0] == "..":  # a parent's file: its kind from the folder that holds its `.claude`
        parts = parts[1:]
    if len(parts) >= 3 and parts[0] == ".claude":
        if parts[1] == "skills" and len(parts) >= 4:
            return "skill"
        if parts[1] in ("commands", "agents") and rel.endswith(".md"):
            return parts[1][:-1]
    return "other"


# the frontmatter keys that hold no command: name, description and argument-hint
# for skills and commands; for consent an agent may also name its tools and model. Every other key carries one (hooks,
# mcpServers, permissionMode, allowed-tools, and whatever comes next)
_INERT_FRONT = ("name", "description", "argument-hint")
_INERT_FRONT_AGENT = ("tools", "model")


def carries_command(path: Path, kind: str, run: bool = False) -> str | None:
    """Why a Claude file counts as carrying a command, in words; None when it does not. One strict rule for both gates: in a skill, command or agent file, any
    frontmatter key outside the inert ones, or a shell line anywhere (`!` followed by a backtick, or the fenced form,
    three backticks followed by `!`). The frontmatter is the lines after a first line that is exactly `---`, up to the
    next line that is exactly `---`; anything that cannot be read that way carries one too. The project settings carry
    one with a hook, any allow rule, or a key not known to be inert; `.mcp.json` with a server.

    `run`: for an unattended run that goes ahead with an unapproved change, only a skill or command Markdown file can
    pass; an agent, the settings, `.mcp.json`, a script or other file, CLAUDE.md, a rule or a symlink carry one.
    Without it (consent), other files are not judged: they run only through something that is (a hook in the settings,
    a session asking for it)."""
    if kind in ("settings", "mcp") and not run:
        reasons = _settings(path)[0] if kind == "settings" else _mcp(path)
        return "; ".join(reasons) or None
    if run:
        if path.is_symlink():
            return "is a symlink"
        if kind == "agent":
            return "is an agent file, and a changed agent file never runs unapproved"
        if kind in ("other", "settings", "mcp"):
            return "is not a skill or command file"
        if path.suffix != ".md":
            return "is not a Markdown file (a script or file the skill may run)"
    elif kind == "other" or path.suffix != ".md":
        return None
    try:
        text = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return "cannot be read as UTF-8 text"
    if "!`" in text:
        return "holds a shell line (! followed by a backtick)"
    if "```!" in text:  # Claude Code's fenced form, a block opened with three backticks and !
        return "holds a shell block (three backticks followed by !)"
    lines = text.split("\n")
    if lines[0] != "---":
        if text.lstrip("﻿ \t\r\n").startswith("---"):
            return "has frontmatter that does not open with a line that is exactly ---"
        return None
    try:
        close = lines.index("---", 1)
    except ValueError:
        return "has frontmatter with no closing line that is exactly ---"
    inert = _INERT_FRONT + (_INERT_FRONT_AGENT if kind == "agent" and not run else ())
    key = re.compile("(" + "|".join(re.escape(k) for k in inert) + r"):(\s|$)")
    first = True
    for line in lines[1:close]:
        if not line.strip() or line.startswith("#"):
            continue
        if line.startswith(" ") and not first:
            continue  # a value's continuation: the mapping's keys are at column 0
        if not key.match(line):
            return f"has frontmatter beyond {', '.join(inert[:-1])} and {inert[-1]} ({line.strip()[:40]})"
        first = False
    return None


# what a hook command may hold for vigil to follow it to the files it runs: no shell operator, no variable but these, no URL; a program by path, a system
# program, or a plain interpreter with a script
_SHELL_OPERATORS = (";", "|", "&", "<", ">", "`", "$(", "\n")
_INTERPRETERS = {"sh", "bash", "zsh", "dash", "python", "python3", "node", "bun", "deno", "ruby", "perl", "osascript"}
_PASS_ON = {"env", "xargs", "nohup", "exec", "command", "sudo", "nice", "time", "caffeinate"}  # run the next word
_MACH_O = (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xfe\xed\xfa\xcf", b"\xfe\xed\xfa\xce")


def hook_files(command: str, folder: Path) -> list[Path] | None:
    """The files a hook command runs or names, resolved the way Claude Code runs it (in the folder, with
    `$CLAUDE_PROJECT_DIR` the folder), inside or outside the folder. Followed are two forms only: a script given by its
    path, and an interpreter followed by a plain script path (each with the paths among the script's arguments).
    Everything else is None, a command vigil cannot follow, held for the person's yes: a shell operator, a variable other than `$CLAUDE_PROJECT_DIR` and
    `$HOME`, a URL, an assignment in front, an interpreter followed by a flag (`-c`, `-m`, `-fscript`, …) or by
    nothing, and any other program (make, awk, git, a binary given by its path): what it reads vigil cannot know."""
    import shlex

    if any(op in command for op in _SHELL_OPERATORS):
        return None
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    if not words:
        return None
    home = str(config._account_home())
    for i, w in enumerate(words):
        for var, val in (("${CLAUDE_PROJECT_DIR}", str(folder)), ("$CLAUDE_PROJECT_DIR", str(folder)),
                         ("${HOME}", home), ("$HOME", home)):
            w = w.replace(var, val)
        if w.startswith("~/"):
            w = home + w[1:]
        if "$" in w or "://" in w:
            return None
        words[i] = w
    prog, args = words[0], words[1:]
    name = os.path.basename(prog)
    if "=" in prog or name in _PASS_ON:
        return None
    if name in _INTERPRETERS:
        if not args or args[0].startswith("-"):
            return None
        named, rest = ([prog] if "/" in prog else []) + [args[0]], args[1:]
    elif "/" in prog and not _is_binary(Path(folder, prog)):
        named, rest = [prog], args
    else:
        return None
    files = [a for a in rest if not a.startswith("-") and ("/" in a or (folder / a).is_file())]
    return [Path(os.path.normpath(os.path.join(folder, a))) for a in named + files]


def _is_binary(p: Path) -> bool:
    """A compiled program (Mach-O), not a script whose bytes are its code."""
    try:
        with open(p, "rb") as f:
            return f.read(4) in _MACH_O
    except OSError:
        return False


def _hook_key(p: Path, folder: Path) -> str:
    """A hook file by its path from the folder, or from home (`~/...`), or absolute."""
    for top, show in ((str(folder), ""), (str(config._account_home()), "~/")):
        if str(p).startswith(top.rstrip(os.sep) + os.sep):
            return show + str(p)[len(top.rstrip(os.sep)) + 1:]
    return str(p)


def _settings(path: Path, local: bool = False) -> tuple[list[str], list[Path]]:
    return _read_settings(path, local)[:2]


def unfollowed_commands(path: Path, local: bool = False) -> list[str]:
    """The hook commands of a settings file that vigil cannot follow to a file, as written. For the screens a person
    reads (through `consent.plain_text`); never for a reason that a note or a board carries."""
    return _read_settings(path, local)[2]


def _read_settings(path: Path, local: bool = False, base: Path | None = None) -> tuple[list[str], list[Path], list[str]]:
    """A Claude Code settings file read for what runs a command: (the reasons it carries one, the files its hooks run).
    Both files carry one with a hook, any allow rule or any key not known to be inert (`_INERT_SETTINGS`); the project
    file also with `additionalDirectories`. Unreadable JSON or hooks of unknown shape
    carry one too. The reasons hold counts and key names, never a rule's or a command's text (they reach notes and
    boards); the third value is the hook commands vigil cannot follow, as written, for the screens a person reads.
    `base`: the folder the session works in, where its hooks run (the file's own folder when not given)."""
    import json

    try:
        cfg = json.loads(path.read_bytes())
    except OSError:
        return [], [], []
    except ValueError:
        return ["cannot be read (not valid JSON)"], [], []
    if not isinstance(cfg, dict):
        return ["cannot be read (not a JSON object)"], [], []
    out, files, unresolved = [], [], []
    try:
        perms = cfg.get("permissions") or {}
        hooks = [h for matchers in (cfg.get("hooks") or {}).values() for m in matchers
                 for h in (m["hooks"] if isinstance(m["hooks"], list) else 0)]  # 0: not iterable, an unknown shape
        if hooks:
            out.append("has hooks, commands Claude Code runs without a prompt")
        for h in hooks:
            if isinstance(h, dict) and h.get("command"):
                named = hook_files(str(h["command"]), base or path.parent.parent)
                files += named or []
                if named is None:
                    unresolved.append(str(h["command"]))
        # any allow rule: a session acts on it without asking, and no list of tools tells a harmless rule from one
        # that runs commands (Bash, an MCP tool) or writes outside the folder (`Edit(~/**)`, a shell profile)
        runs = [r.strip() for r in perms.get("allow") or [] if isinstance(r, str)]
        if runs:
            out.append(_allow_words(runs))
        also = sorted(k for k in cfg if k not in _INERT_SETTINGS)
        if perms.get("additionalDirectories") and not local:
            also.append("permissions.additionalDirectories")
    except (AttributeError, TypeError, KeyError):
        return ["cannot be read (hooks of unknown shape)"], [], []
    if also:
        out.append(f"sets {', '.join(also)}")
    if unresolved:
        n = len(unresolved)
        out.append(f"runs {n} hook command{'s' if n != 1 else ''} vigil cannot follow to a file, so no sha covers what "
                   f"{'they run' if n != 1 else 'it runs'}")
    return out, files, unresolved


def _allow_words(runs: list[str]) -> str:
    """The consent reason a settings file's allow rules give: their count only, since the reason reaches notes and
    boards and a rule may hold a credential or line breaks. A person sees the rules in `consent.claims`."""
    n = len(runs)
    return (f"allows {n} rule{'s' if n != 1 else ''} without a prompt (an allow rule lets a session run commands or "
            "write files as you without asking)")


def settings_rules(path: Path, local: bool = False) -> tuple[list[str], list[str]]:
    """A Claude Code settings file read for the consent screens: (its allow rules as written, its other reasons to carry
    a command, as `_settings` gives them). Both empty when the file is not there."""
    import json

    reasons = _settings(path, local)[0]
    try:
        perms = json.loads(path.read_bytes()).get("permissions") or {}
        rules = [r.strip() for r in perms.get("allow") or [] if isinstance(r, str)]
    except (OSError, ValueError, AttributeError, TypeError):
        rules = []
    words = _allow_words(rules) if rules else None
    return rules, [r for r in reasons if r != words]


def _mcp(path: Path) -> list[str]:
    import json

    try:
        servers = json.loads(path.read_bytes()).get("mcpServers")
    except OSError:
        return []
    except (ValueError, AttributeError):
        return ["cannot be read (not a JSON object)"]
    return ["names MCP servers, which start with every session"] if servers else []


def settings_hold(fs: dict | None) -> list[str]:
    """Why a folder's Claude files make a job count as unattended for consent, in words; empty when they do not: each
    file of the tree that carries a command, and the local settings' own rule."""
    fs = fs or {}
    return ([f"{rel} {why}" for rel, why in (fs.get("carry") or {}).items()]
            + [f"{local_label(fs)} {why}" for why in (fs.get("local") or {}).get("hold") or []])


def local_label(fs: dict | None) -> str:
    """The local settings files of a recording, by their paths from the folder: `.claude/settings.local.json` for
    the folder's own, `../../.claude/settings.local.json` for the repository top's."""
    return ", ".join(((fs or {}).get("local") or {}).get("files") or [LOCAL_FILES[1]])


def tree_changes(old: dict, now: dict) -> list[str]:
    """The files of the tree, and the files the hooks run outside it, that differ from the recording (added, changed
    or removed); [] when the tree's sha and the hook files are as recorded."""
    if old.get("tree") == now.get("tree") and old.get("hook_files") == now.get("hook_files"):
        return []
    out = []
    for a, b in ((old.get("each") or {}, now.get("each") or {}), (old.get("hook_files") or {}, now.get("hook_files") or {})):
        out += _same_shas(a, b)
    return out


def local_changed(old: dict, now: dict) -> bool:
    return not sha_matches((old.get("local") or {}).get("sha"), (now.get("local") or {}).get("sha"))


LOCAL_FILES = ("CLAUDE.local.md", ".claude/settings.local.json")


def local_files_changed(old: dict | None, now: dict | None) -> list[str]:
    """The folder's untracked files a session loads, CLAUDE.local.md, the local settings and the parents' files no
    commit holds (`untracked`: above the repository's top, or a parent's CLAUDE.local.md), that differ from the
    recording (added, changed or removed). No commit gates them, so only the person's `vigil apply` on a terminal
    records them: the tick and an apply without a terminal hold them. No
    recording counts as an empty one: a file there now is a change."""
    old, now = old or {}, now or {}
    a, b = old.get("each") or {}, now.get("each") or {}
    out = [rel for rel in sorted({LOCAL_FILES[0], *(old.get("untracked") or []), *(now.get("untracked") or [])})
           if not sha_matches(a.get(rel), b.get(rel))]
    if local_changed(old, now):
        out.append(local_label(now if now.get("local") else old))
    return out


def changed_holds(old: dict | None, now: dict | None, known: bool = True, run: bool = False) -> list[str]:
    """The consent reasons of what changed since `old` was recorded (all of them when nothing was recorded: `known`
    False): what the tick holds for a terminal apply, and what refuses a run in any mode. A changed file of the tree
    holds when it carries a command; a changed file a hook runs outside the tree always holds; a changed local settings
    file holds by its own rule. For a run (`run`), a changed local file's allow rules refuse nothing: Claude Code writes
    that file at every "always allow", and the run leaves the changed file out, so the run goes on and says so."""
    old, now = old or {}, now or {}
    if not known:
        return settings_hold(now)
    changed = tree_changes(old, now)
    carry = now.get("carry") or {}
    out = [f"{rel} {carry[rel]}" for rel in changed if rel in carry]
    out += [f"{k} is run by a hook" for k in changed if k in {**(old.get("hook_files") or {}), **(now.get("hook_files") or {})}]
    if local_changed(old, now):
        out += [f"{local_label(now if now.get('local') else old)} {why}" for why in (now.get("local") or {}).get("hold") or []
                if not (run and why.startswith("allows "))]
    return out


# vigil's own framing of a session's prompt (agent.build_prompt): the job's owner, why and role go into it verbatim and
# may not contain these lines, or a reader of the session could not tell vigil's words from the job's
_NAME = re.compile(r"[A-Za-z0-9:/_.@-]{1,80}")
FRAMING = ("You are running unattended as the background job", "Your human is this job's owner")


def brief_digest(path: Path) -> tuple[str, int]:
    """The sha256 of the brief file and its line count; the apply line shows the sha cut to 12."""
    data = path.read_bytes()
    return _sha(data), data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def _parse_agent(raw: dict, root: Path, schedule: Schedule, cwd: str | None = None) -> dict:
    if "run" in raw:
        raise JobFileError("agent jobs take a brief, not run")
    if not raw.get("brief"):
        raise JobFileError("agent jobs need a brief: a file in the repository the session reads")
    if schedule.keepalive:
        # a kept session (holder.py): one interactive session, resumed after each exit, that a person joins with
        # `vigil attach`; it never ends a turn into a close, and no usage gate stands between its restarts
        for k in ("linger", "max_usage"):
            if k in raw:
                raise JobFileError(f"a kept session (keepalive = true) takes no {k}: it stays open until it exits, "
                                   "and vigil starts it again")
    if "remote" in raw:
        if not schedule.keepalive:
            raise JobFileError("remote is for a kept session: an agent job with keepalive = true")
        if not isinstance(raw["remote"], bool):
            raise JobFileError("remote must be true or false")
    account = raw.get("profile", "default")  # the spec and the code keep the older name, account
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
    # shown on the apply line; a change in the tree is a settings change. Recorded even when empty, so a recording of
    # this vigil is told from an older one's (`_recorded`)
    agent["folder_settings"] = folder_settings(Path(cwd) if cwd else root) or {"tree": None}
    for k in ("model", "role"):
        if raw.get(k):
            agent[k] = str(raw[k])
    if agent.get("model", "").startswith("-"):
        raise JobFileError("model must be a model name; it may not start with a dash")
    if raw.get("permission"):
        if raw["permission"] not in _PERMISSION_MODES:
            raise JobFileError(f"permission must be one of {', '.join(sorted(_PERMISSION_MODES))}")
        if raw["permission"] in config.UNATTENDED_MODES:
            _consent_or_refuse(f'permission = "{raw["permission"]}"', root, cwd)
        agent["permission"] = raw["permission"]
    else:
        raise JobFileError("agent jobs say permission explicitly: one of "
                           f"{', '.join(sorted(_PERMISSION_MODES))} (acceptEdits is the usual one)")
    if "linger" in raw:
        lv = raw["linger"]
        agent["linger_s"] = 0 if lv in (0, "0", "0s") else parse_duration(lv)
    if "max_usage" in raw:
        agent["max_usage"] = _max_usage(raw["max_usage"])
    if raw.get("remote"):  # Remote Control: the session is also reachable from claude.ai and the Claude app
        agent["remote"] = True
    for k in ("channels", "sleep_after"):
        if k in raw and not schedule.keepalive:
            raise JobFileError(f"{k} is for a kept session: an agent job with keepalive = true")
    if "channels" in raw:
        chans = raw["channels"]
        if not isinstance(chans, list) or not all(isinstance(c, str) and _CHANNEL.fullmatch(c) for c in chans):
            raise JobFileError("channels must be a list of development channels as Claude Code names them "
                               "(server:name or plugin:name@marketplace), each one word that does not start with a dash")
        if chans:
            agent["channels"] = list(dict.fromkeys(chans))
    if "sleep_after" in raw:
        v = raw["sleep_after"]
        agent["sleep_after_s"] = 0 if v in (0, "0", "0s") else parse_duration(v)
    return agent
