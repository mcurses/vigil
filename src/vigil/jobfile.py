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
RESERVED_PROJECT = "this-mac"  # the builtin feeds' project: a name no repo may take, so nothing can collide with them

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_SHELLISH = re.compile(r"\$\(|\||&&|;|\$[A-Za-z_{]")
_KNOWN_FIELDS = {
    "kind", "run", "cwd", "every", "at", "calendar", "keepalive", "once", "host", "owner", "why",
    "timeout", "run_at_load", "restart_delay", "precheck", "protected",
    # agent jobs
    "brief", "profile", "model", "permission", "role", "max_usage", "linger",
}
_AGENT_FIELDS = ("brief", "profile", "model", "permission", "role", "max_usage", "linger")
# retired fields (the suite owner's rulings on the leanness critic, 2026-11-05 for 0.6.0 and 2026-11-09 for 0.7.4): no
# job used them, and they carried most of the security findings; a file that names one is refused with the reason, so
# it can be brought back with a use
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
}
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
    grace: int | None = None
    env: dict[str, str] = field(default_factory=dict)
    overlap: bool = False
    run_at_load: bool = False
    restart_delay: int = 10
    agent: dict = field(default_factory=dict)
    precheck: list[str] | None = None
    protected: bool = False  # reads macOS-protected data: runs on vigil's granted interpreter (interp.py)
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

    def _agent_spec(self) -> dict:
        """The agent table as the spec stores it. A session whose cwd is another folder gets the job's own root as an
        additional working directory (add_dirs): its brief, settings and reports live there, and a session that must
        ask about every read and write in its own repo is half a job (owner's go, 2026-11-07). Only the root; a change
        to it is a settings change the gate sees."""
        if self.kind != "agent" or not self.cwd or self.cwd == self.root:
            return self.agent
        return dict(self.agent, add_dirs=[self.root])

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
            "cwd": self.cwd or self.root,
            "timeout_s": self.timeout,
            "grace_s": self.effective_grace(),
            "env": self.env,
            "overlap": self.overlap,
            "run_at_load": self.run_at_load,
            "restart_delay_s": self.restart_delay,
            "agent": self._agent_spec(),
            "precheck": self.precheck,
            "protected": self.protected,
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
        if (d / ".git").exists():
            break  # the repository's top: a folder above it belongs to another project, or to none
    raise JobFileError(f"no {JOB_FILE} found in {here} or a parent directory up to the repository's top "
                       "(`vigil init` writes one to start from)")


def _sanitize(name: str) -> str:
    s = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")
    return s or "project"


def is_job_ref(project: str, job: str) -> bool:
    """Both halves of a typed project/job are names a job file can produce: no path, so `vigil run ../x/y` cannot read
    a spec.json outside the state directory (the security critic, 2026-11-10)."""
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
    if project_name == RESERVED_PROJECT:
        raise JobFileError(f"project {project_name!r} is reserved for vigil's own feed jobs; name the project")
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


WHY_MAX = 300


def _string(raw: dict, k: str) -> str | None:
    """raw[k] when it is a string, None when absent; any other type is refused, so a list or table cannot skip the
    checks a string meets, or reach the prompt as its repr (the security critic, 2026-11-10)."""
    v = raw.get(k)
    if v is None or isinstance(v, str):
        return v
    raise JobFileError(f"{k} must be a string")


def _flag(raw: dict, k: str) -> bool:
    """raw[k] when it is a TOML boolean, False when absent: `protected = "false"` is refused, not read as true."""
    v = raw.get(k, False)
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
        raise JobFileError(f"unknown fields: {', '.join(sorted(unknown))}; the fields are "
                           + ", ".join(sorted(_KNOWN_FIELDS)) + " (a cron-like schedule is `calendar`)")
    for k in ("kind", "cwd", "permission"):
        _string(raw, k)
    for k in ("protected", "run_at_load", "keepalive"):
        _flag(raw, k)
    for k in ("owner", "why", "model", "role", "brief", "profile"):
        v = _string(raw, k)
        if v is not None and _CONTROL.search(v):
            raise JobFileError(f"{k} must be one line without control characters: the apply line and the prompt show it as is")
        if k == "why" and v is not None and len(v) > WHY_MAX:
            # the prompt carries it whole, the trust question cuts its line at 300 (the security critic, 2026-11-09)
            raise JobFileError(f"why is longer than {WHY_MAX} characters: say it shorter; the trust question shows it whole")
    for k in ("role", "profile", "model"):
        # names, not prose: a role is placed inside vigil's own sentence in the prompt, so a quote or a sentence in
        # it would speak in vigil's voice (the security critic, 2026-11-14)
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
        cwd = str((root / os.path.expanduser(cwd)).resolve())

    env: dict[str, str] = {}  # the field is retired; the spec keeps the key for installed jobs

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
    agent = _parse_agent(raw, root, schedule, cwd) if kind == "agent" else {}
    protected = _flag(raw, "protected")
    if protected and kind == "agent":
        raise JobFileError("protected = true is refused for an agent job: an unattended Claude session never "
                           "runs with the machine's privacy grants; give the protected read to a script job")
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
        grace=None,
        env=dict(env),
        overlap=False,
        run_at_load=_flag(raw, "run_at_load"),
        restart_delay=parse_duration(raw["restart_delay"]) if "restart_delay" in raw else 10,
        agent=agent,
        precheck=precheck,
        protected=protected,
        warnings=warnings,
    )


_RESERVED_ENV = {"HOME", "PATH", "USER", "LOGNAME", "SHELL", "TMPDIR", "CLAUDE_CONFIG_DIR", "NODE_OPTIONS",
                 "VIGIL_STATE_DIR", "VIGIL_CONFIG", "VIGIL_CLAUDE", "VIGIL_LAUNCHCTL", "VIGIL_USAGE_COMMAND"}
_RESERVED_ENV_PREFIXES = ("ANTHROPIC_", "CLAUDE_", "DYLD_", "LD_", "VIGIL_")
# control characters, and Unicode's own line separators (U+0085, U+2028, U+2029): str.splitlines() and most renderers
# break a line there, so a one-line field could render as several lines of the session's prompt (the security critic,
# 2026-11-08, second run)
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
    base = (root / os.path.expanduser(cwd)).resolve() if cwd else root
    first = os.path.expanduser(argv[0])
    if "/" in first and not os.path.isabs(first):
        argv[0] = str((base / first).resolve())
    else:
        argv[0] = first
    return argv


def folder_settings(folder: Path) -> dict | None:
    """What the folder's own committed Claude Code files add to a session there: `.claude/settings.json` applies once
    the folder is trusted (allow rules widen what the job's permission mode lets through; a hook is a command Claude
    Code runs without a prompt in any mode; the `also` keys change the session's environment), and `.mcp.json` names
    servers started at session start. vigil reads and reports them: the counts and each file's sha, so the apply line
    shows them and a change shows as a settings change. For consent they count as unattended (`settings_hold`): a hook,
    an `also` key or an MCP server makes an attended mode "run commands as you", so the trust question names them,
    `--yes` refuses them and the tick holds a change in them (the security critic's finding 2, 2026-11-08, the fourth
    report of it; the owner's verdict: close it). None when neither file exists."""
    import hashlib
    import json

    out: dict = _read_settings(folder / ".claude" / "settings.json") or {}
    local = _read_settings(folder / ".claude" / "settings.local.json")
    if local:
        out["local"] = local  # untracked, so the commit gate cannot see it: what runs a command in it holds
    files = _read_claude_files(folder)
    if files:
        out["files"] = files
    mcp = folder / ".mcp.json"
    try:
        mdata = mcp.read_bytes()
    except OSError:
        mdata = None
    if mdata is not None:
        out["mcp_sha"] = hashlib.sha256(mdata).hexdigest()[:12]
        try:
            servers = json.loads(mdata).get("mcpServers") or {}
            out["mcp"] = len(servers) if isinstance(servers, dict) else 0
        except (ValueError, AttributeError, TypeError):
            out["mcp"] = 0
            out["unreadable"] = True
    return out or None


# the settings keys known to change nothing about what a session runs: every other key holds for consent and is named,
# because Claude Code runs a command from more keys than any list of them knows (statusLine, otelHeadersHelper,
# awsAuthRefresh, awsCredentialExport, enabledPlugins with extraKnownMarketplaces, and whatever comes next; the
# security critic's second run, 2026-11-08). `hooks` and `permissions` are read apart.
_INERT_SETTINGS = {"$schema", "permissions", "hooks", "model", "language", "theme", "cleanupPeriodDays", "includeCoAuthoredBy",
                   "outputStyle", "autoUpdates", "preferredNotifChannel", "verbose", "spinnerTipsEnabled",
                   "alwaysThinkingEnabled", "effortLevel", "respectGitignore", "showTurnDuration", "disableAllHooks",
                   "skipDangerousModePermissionPrompt", "messageIdleNotifThresholdMs", "autoCompactEnabled",
                   "diffTool", "editorMode", "prefersReducedMotion", "showTurnDuration", "terminalProgressBarEnabled"}


# what Claude Code writes under .claude/ itself while it works (a worktree is a whole checkout; the lock changes with
# every scheduled task), the two settings files (read apart, each its own part), and Finder's .DS_Store: not hashed
_NOT_CLAUDE_FILES = {".claude/settings.json", ".claude/settings.local.json", ".claude/worktrees",
                     ".claude/scheduled_tasks.lock"}
UNTRACKED_CLAUDE_FILES = ("CLAUDE.local.md",)  # hashed, but untracked by design: the tick's commit gate leaves it out


def claude_files(folder: Path) -> list[Path]:
    """The folder's Claude files besides the two settings files, in one walk: every file under `.claude/` (skills
    with their scripts, agents, commands, rules, hook scripts, anything a session there may read or run; the security
    critic, 2026-11-14, findings 1 and 2), and `CLAUDE.md` and `CLAUDE.local.md`, which every session there loads like
    the brief. Left out: what Claude Code writes there itself (`worktrees/`, `scheduled_tasks.lock`) and `.DS_Store`.
    A symlinked directory counts as the link itself. Sorted, so their sha is stable."""
    out = [folder / n for n in ("CLAUDE.md", *UNTRACKED_CLAUDE_FILES) if (folder / n).is_file() or (folder / n).is_symlink()]
    for dirpath, dirnames, filenames in os.walk(folder / ".claude"):
        here = Path(dirpath)
        rel = str(here.relative_to(folder))
        dirnames[:] = sorted(n for n in dirnames if f"{rel}/{n}" not in _NOT_CLAUDE_FILES)
        out += [here / n for n in dirnames if (here / n).is_symlink()]
        out += [here / n for n in filenames if n != ".DS_Store" and f"{rel}/{n}" not in _NOT_CLAUDE_FILES]
    return sorted(out)


# 3: every file under .claude/ and CLAUDE.md (0.7.9); 2: every file of a skill's folder, agents and commands (0.7.8);
# 1 (unmarked, before 0.7.8): SKILL.md, agents and commands. A record of an older hashing is compared by it.
FILES_HASH = 3


def _file_bytes(p: Path) -> bytes:
    """What the files sha takes of one file: a symlink by its target as well, so a link moved elsewhere is a change."""
    try:
        link = b"symlink:" + os.readlink(p).encode() + b"\0" if p.is_symlink() else b""
    except OSError:
        link = b"symlink:?\0"
    try:
        return link + (p.read_bytes() if p.is_file() else b"")
    except OSError:
        return link + b"?"


def _files_sha(folder: Path, files: list[Path], read) -> str | None:
    if not files:
        return None
    h = hashlib.sha256()
    for p in files:
        h.update(str(p.relative_to(folder)).encode() + b"\0" + read(p) + b"\0")
    return h.hexdigest()[:12]


def _legacy_files_shas(folder: Path) -> dict:
    """The files sha as the older hashings took it, so an install recorded then is compared with what it recorded and
    does not drift merely because the hashing changed."""
    def plain(p: Path) -> bytes:
        try:
            return p.read_bytes()
        except OSError:
            return b"?"

    base = folder / ".claude"
    v1 = sorted(p for pattern in ("agents/**/*.md", "skills/*/SKILL.md", "commands/**/*.md")
                for p in base.glob(pattern) if p.is_file())
    v2 = [p for pattern in ("agents/**/*.md", "commands/**/*.md") for p in base.glob(pattern) if p.is_file()]
    try:
        tops = [d for d in (base / "skills").iterdir() if d.is_dir()]
    except OSError:
        tops = []
    for top in tops:
        for dirpath, dirnames, filenames in os.walk(top):
            here = Path(dirpath)
            v2 += [here / n for n in dirnames if (here / n).is_symlink()]
            v2 += [here / n for n in filenames if n != ".DS_Store"]
    # no file under a hashing: no sha, as that vigil recorded no files part then
    return {"sha_v1": _files_sha(folder, v1, plain) if v1 else None,
            "sha_v2": _files_sha(folder, sorted(v2), _file_bytes) if v2 else None}


def recorded_folder_settings(agent: dict | None) -> dict:
    """What apply recorded of the folder, for a comparison. Apply marks its recordings (`files_hash`); one without
    the mark and without a files part is an older vigil's that saw no file its hashing took, so it compares with that
    hashing (still none: no drift, though CLAUDE.md or a rule exists), and a re-apply records the current one."""
    a = agent or {}
    fs = dict(a.get("folder_settings") or {})
    if not fs.get("files") and a.get("files_hash") != FILES_HASH:
        fs["files"] = {"hash": 2, "sha": None}
    return fs


def claude_file_kind(rel: str) -> str:
    """skill, command, agent, or other (CLAUDE.md, a rule, a hook script, anything else), from the path in the folder."""
    parts = Path(rel).parts
    if len(parts) >= 3 and parts[0] == ".claude":
        if parts[1] == "skills" and len(parts) >= 4:
            return "skill"
        if parts[1] in ("commands", "agents") and rel.endswith(".md"):
            return parts[1][:-1]
    return "other"


def _read_claude_files(folder: Path) -> dict | None:
    """Their count, the ones that carry a command (`carry`, by the strict rule, for consent), one sha over all of them
    and one per file (`each`, so a run can tell which changed), and the shas of the older hashings; None when there
    are none."""
    files = claude_files(folder)
    if not files:
        return None
    each, carry = {}, []
    for p in files:
        rel = str(p.relative_to(folder))
        each[rel] = hashlib.sha256(_file_bytes(p)).hexdigest()[:12]
        why = carries_command(p, claude_file_kind(rel))
        if why:
            carry.append(f"{rel} {why}")
    return {"n": len(files), "carry": carry, "sha": _files_sha(folder, files, _file_bytes), "hash": FILES_HASH,
            "each": each, **_legacy_files_shas(folder)}


def files_shas(recorded: dict | None, now: dict | None) -> tuple[str | None, str | None, bool]:
    """The recorded files sha and the one to compare it with now, and whether the record is of an older hashing:
    then the comparison is by that hashing, so nothing drifts merely because the hashing changed."""
    rf, nf = (recorded or {}).get("files") or {}, (now or {}).get("files") or {}
    if rf and rf.get("hash") != FILES_HASH:
        return rf.get("sha"), nf.get(f"sha_v{rf.get('hash') or 1}"), True
    return rf.get("sha"), nf.get("sha"), False


# the frontmatter keys that hold no command (the owner's verdict, 2026-11-14): name, description and argument-hint
# for skills and commands; for consent an agent may also name its tools and model. Every other key carries one (hooks,
# mcpServers, permissionMode, allowed-tools, and whatever comes next)
_INERT_FRONT = ("name", "description", "argument-hint")
_INERT_FRONT_AGENT = ("tools", "model")


def carries_command(path: Path, kind: str, run: bool = False) -> str | None:
    """Why a Claude file counts as carrying a command, in words; None when it does not. One strict rule for both gates
    (the owner's verdicts on the security critic's finding 1, 2026-11-14): in a skill, command or agent file, any
    frontmatter key outside the inert ones, or a `!` followed by a backtick anywhere. The frontmatter is the lines
    after a first line that is exactly `---`, up to the next line that is exactly `---`; anything that cannot be read
    that way carries one too.

    `run`: for an unattended run that goes ahead with an unapproved change, only a skill or command Markdown file can
    pass; an agent, a script or other file, CLAUDE.md, a rule or a symlink carry one. Without it (consent), only
    skill, command and agent Markdown files are judged: the rest runs only through something that is (a hook in the
    settings, a session asking for it)."""
    if run:
        if path.is_symlink():
            return "is a symlink"
        if kind == "agent":
            return "is an agent file, and a changed agent file never runs unapproved"
        if kind == "other":
            return "is not a skill or command (CLAUDE.md, a rule, a hook script or another file a session reads or runs)"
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


def _runs_outside(command: str, folder: Path) -> bool:
    """Whether a hook command runs something that is not a file in the folder, so the files sha cannot cover it (the
    security critic, 2026-11-14, finding 2): a path in it outside the folder, or no path into the folder at all (a
    program from PATH). `$CLAUDE_PROJECT_DIR` is the folder."""
    import shlex

    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    inside = False
    top = os.path.realpath(folder)
    for w in words:
        for var in ("${CLAUDE_PROJECT_DIR}", "$CLAUDE_PROJECT_DIR"):
            if w.startswith(var):
                w = str(folder) + w[len(var):]
        if "/" not in w or w.startswith("-"):
            continue
        real = os.path.realpath(os.path.join(folder, os.path.expanduser(w)))
        if real == top or real.startswith(top.rstrip(os.sep) + os.sep):
            inside = True
        else:
            return True
    return not inside


def _read_settings(path: Path) -> dict | None:
    """One Claude Code settings file: its sha, the allow-rule and hook counts, defaultMode, and `also`, the keys that
    are not known to be inert; `unreadable` when the JSON or the hooks' shape cannot be read (a hold, not a 0)."""
    import hashlib
    import json

    try:
        data = path.read_bytes()
    except OSError:
        return None
    out: dict = {"sha": hashlib.sha256(data).hexdigest()[:12]}
    try:
        cfg = json.loads(data)
        if not isinstance(cfg, dict):
            raise TypeError("not an object")
        perms = cfg.get("permissions") or {}
        out["allow"] = len(perms.get("allow") or [])
        if any(isinstance(r, str) and r.strip() in CATCH_ALL_BASH for r in perms.get("allow") or []):
            out["bash_all"] = True  # recorded only when present, so a folder without one keeps its recorded settings
        hooks = cfg.get("hooks") or {}
        n, outside = 0, []
        for event, matchers in hooks.items():
            if not isinstance(matchers, list):
                raise TypeError(f"hooks.{event} is not a list")
            for m in matchers:
                if not isinstance(m, dict) or not isinstance(m.get("hooks"), list):
                    raise TypeError(f"hooks.{event} holds an entry of unknown shape")
                n += len(m["hooks"])
                outside += [str(h.get("command"))[:120] for h in m["hooks"]
                            if isinstance(h, dict) and h.get("command") and _runs_outside(str(h["command"]), path.parent.parent)]
        out["hooks"] = n
        if outside:
            out["outside"] = outside  # what it runs is not in the folder, so no sha of vigil's covers it
        if perms.get("defaultMode"):
            out["default_mode"] = str(perms["defaultMode"])
        also = sorted(k for k in cfg if k not in _INERT_SETTINGS)
        if perms.get("additionalDirectories"):
            also.append("permissions.additionalDirectories")
        if also:
            out["also"] = also
    except (ValueError, AttributeError, TypeError):
        out["unreadable"] = True
    return out


# the allow rules that let every shell command through: under an attended mode they are bypassPermissions for commands,
# so they hold like a hook (the security critic, 2026-11-09); every narrower rule holds nothing
# a shell, env or xargs in front runs any command, so those prefix rules count too (the security critic, 2026-11-10);
# the list is the exact spellings, no pattern matching
CATCH_ALL_BASH = ("Bash", "Bash(*)", "Bash(*:*)", "Bash(sh:*)", "Bash(bash:*)", "Bash(zsh:*)", "Bash(env:*)",
                  "Bash(xargs:*)")
HOLD_PARTS = ("settings", "local", "mcp", "files")  # each with its own sha: a hold is on a part that gives a reason and changed


def settings_hold(fs: dict | None, part: str | None = None) -> list[str]:
    """Why a folder's Claude files make a job count as unattended for consent, in words; empty when they do not. With
    `part`, the reasons of that file alone (the settings, the local settings, .mcp.json, or the other Claude files)."""
    if not fs:
        return []
    out = []
    if part in (None, "settings"):
        if fs.get("hooks"):
            out.append(f"runs {fs['hooks']} hook{'s' if fs['hooks'] != 1 else ''} from the folder's Claude settings without a prompt")
        if fs.get("bash_all"):
            out.append("allows every command without a prompt (a catch-all Bash allow is bypassPermissions for commands)")
        if fs.get("also"):
            out.append(f"sets {', '.join(fs['also'])} in the folder's Claude settings")
        if fs.get("unreadable"):
            out.append("has Claude settings that cannot be read (not valid JSON, or hooks of unknown shape)")
    local = fs.get("local") or {}
    if part in (None, "local"):
        # the untracked file holds like the project's for what runs a command (the owner's verdict on the security
        # critic's finding 4, 2026-11-14): hooks, statusLine and a catch-all allow; its narrower allow rules stay usable
        if local.get("hooks"):
            out.append(f"runs {local['hooks']} hook{'s' if local['hooks'] != 1 else ''} from the folder's local Claude "
                       "settings (hooks in .claude/settings.local.json) without a prompt")
        if "statusLine" in (local.get("also") or []):
            out.append("sets statusLine in the folder's local Claude settings (.claude/settings.local.json), a command")
        if local.get("bash_all"):
            out.append("allows every command without a prompt (a catch-all Bash allow in permissions.allow of "
                       ".claude/settings.local.json)")
        if local.get("unreadable"):
            out.append("has local Claude settings that cannot be read (.claude/settings.local.json: not valid JSON, or "
                       "hooks of unknown shape)")
    if part in (None, "mcp") and fs.get("mcp"):
        out.append(f"starts {fs['mcp']} MCP server{'s' if fs['mcp'] != 1 else ''} from the folder's .mcp.json")
    files = fs.get("files") or {}
    if part in (None, "files") and files.get("carry"):
        n = len(files["carry"])
        out.append(f"runs commands from {n} of the folder's Claude skills, agents or commands without a prompt: "
                   + "; ".join(files["carry"][:4]) + (f"; and {n - 4} more" if n > 4 else ""))
    return out


def part_changed(old: dict | None, now: dict | None, part: str) -> bool:
    """Whether one part of the recorded folder settings differs now; the files by the hashing they were recorded with."""
    if part == "files":
        was, is_, _ = files_shas(old, now)
        return was != is_
    if part == "local":
        return ((old or {}).get("local") or {}).get("sha") != ((now or {}).get("local") or {}).get("sha")
    key = {"settings": "sha", "mcp": "mcp_sha"}[part]
    return (old or {}).get(key) != (now or {}).get(key)


def changed_holds(old: dict | None, now: dict | None, known: bool = True) -> list[str]:
    """The consent reasons of the parts that changed since `old` was recorded (every part's, when nothing was
    recorded: `known` False): what the tick holds for a terminal apply, and what refuses a run in any mode. A part
    that gives no reason never holds, and a recording from an older vigil that did not know a part holds only when
    that part gives a reason."""
    return [r for part in HOLD_PARTS if not known or part_changed(old, now, part) for r in settings_hold(now, part)]


# vigil's own framing of a session's prompt (agent.build_prompt): the job's owner, why and role go into it verbatim and
# may not contain these lines, or a reader of the session could not tell vigil's words from the job's (the security
# critic's finding 3, 2026-11-08)
_NAME = re.compile(r"[A-Za-z0-9:/_.@-]{1,80}")
FRAMING = ("You are running unattended as the background job", "Your human is this job's owner")


def brief_digest(path: Path) -> tuple[str, int]:
    """A short sha256 of the brief file and its line count, as the apply line shows them."""
    data = path.read_bytes()
    return hashlib.sha256(data).hexdigest()[:12], data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def _parse_agent(raw: dict, root: Path, schedule: Schedule, cwd: str | None = None) -> dict:
    if "run" in raw:
        raise JobFileError("agent jobs take a brief, not run")
    if not raw.get("brief"):
        raise JobFileError("agent jobs need a brief: a file in the repository the session reads")
    if schedule.keepalive:
        raise JobFileError("agent jobs cannot be keepalive yet")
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
    folder = folder_settings(Path(cwd) if cwd else root)
    if folder:
        agent["folder_settings"] = folder  # shown on the apply line; a change to the file is a settings change
    agent["files_hash"] = FILES_HASH  # tells this recording from an older vigil's (recorded_folder_settings)
    for k in ("model", "role"):
        if raw.get(k):
            agent[k] = str(raw[k])
    if agent.get("model", "").startswith("-"):
        raise JobFileError("model must be a model name; it may not start with a dash")
    if raw.get("permission"):
        if raw["permission"] not in _PERMISSION_MODES:
            raise JobFileError(f"permission must be one of {', '.join(sorted(_PERMISSION_MODES))}")
        if raw["permission"] in config.UNATTENDED_MODES:
            # auto (a classifier decides) and bypassPermissions (nobody does) act as the user without a person: a job
            # file is a repo commit, so the person at this machine consents once, by folder; the session acts in cwd,
            # so consent must name that folder too, not only the repo that asks
            unconsented = [str(f) for f in dict.fromkeys((root, Path(cwd) if cwd else root)) if not config.consented(f)]
            if unconsented:
                raise JobFileError(
                    f'permission = "{raw["permission"]}" is refused: a job file is a repo commit, and it must not act '
                    f"as you without a person. To allow it, list {', '.join(repr(f) for f in unconsented)} in "
                    f"trusted_roots in {config.path()} (the repo and, when it differs, the folder the session works in)"
                )
        agent["permission"] = raw["permission"]
    else:
        raise JobFileError("agent jobs say permission explicitly: one of "
                           f"{', '.join(sorted(_PERMISSION_MODES))} (acceptEdits is the usual one)")
    if "linger" in raw:
        lv = raw["linger"]
        agent["linger_s"] = 0 if lv in (0, "0", "0s") else parse_duration(lv)
    if "max_usage" in raw:
        mu = raw["max_usage"]
        if isinstance(mu, bool) or not isinstance(mu, (int, float)) or not 0 < mu <= 100:
            raise JobFileError("max_usage is a percentage between 1 and 100")
        agent["max_usage"] = mu
    return agent
