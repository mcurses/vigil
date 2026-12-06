"""What a yes to `vigil trust`, `vigil apply` or `vigil setup` lets happen, and the screens that ask it.

The screens are drawn with termlook, vigil's copy of the suite's terminal look: with colour off each matches its pattern
(consent, consent-risky, consent-protected, consent-scripts, after, plan) in layout, in vigil's words. One line per job,
then the marked lines: one per kind of thing a yes lets happen without asking, naming every job it holds for, the
gravest kind first; at most three kinds, then a count:

1. a job acts without a prompt, and as which account: one line for every such job, never behind the count, the jobs
   without any check named first;
2. it runs commands or writes files (the allow rules and the other Claude files that carry a command);
3. it reaches protected data: a job that declares it, and every job of a folder while vigil's granted interpreter is
   installed, since any job can start it;
4. it wakes a session on another account or model;
5. it reads files or the web; folded into a stronger line of the same job when there is one.

A rule is put in words only where the words cannot understate it; any other rule is shown as written and counts as
wide. A program given by path (`./ls`) is shown with its path and counts as any command. `-v` shows everything: each settings file and rule, the full consent paragraph, the fields, hashes and the
config path.
"""

from __future__ import annotations

import io
import os
import re
import sys
import textwrap
from pathlib import Path

from vigil import config
from vigil.termlook import Look, clean

# The standing explanation of consent by folder: `vigil trust --help`, the README and `-v` say it, in these words.
FOLDER_CONSENT = (
    "Consent goes by folder. Once you trust a folder, any commit to it, now and later and by anyone who can commit "
    "there (a collaborator's commit you pull, a session working in the folder), can add or change a job that runs code "
    "as you within five minutes, without a question; a job acts as you with what its mode and the folder's Claude "
    "files allow. While vigil's granted interpreter is installed, such a job can also run with access to your "
    "protected data, since any job can start that interpreter itself. What still waits for your `vigil apply` on a "
    "terminal: a job turning protected, an agent job (or the session a script wakes) turning to a mode without "
    "prompts, an unattended job's profile changing, the folder's Claude files that run commands when new or changed, "
    "and a program vigil cannot record.")
SCRIPTS_CONSENT = (
    "`vigil trust <folder> --scripts` is narrower: it covers script jobs only. A commit here, by you or by a session, "
    "runs as you outside any session's sandbox, within five minutes. An agent job, or a job that declares the session "
    "it wakes, waits for your `vigil apply` on a terminal; a script can still start one itself. An unattended agent "
    "job needs the full `vigil trust`. A change that reaches the folder by pull, merge or rebase waits for your "
    "`vigil apply` on a terminal, unless the folder follows pulls (`--follow-pulls`, your yes on a terminal): then "
    "code that arrives here from someone else's commits runs too.")
PULLS_LINE = "With --follow-pulls, code that arrives here from someone else's commits runs too."

RAW_MAX = 60  # a rule shown as written: one line, cut, so a settings file cannot write the screen's own lines


def plain_text(text, limit: int) -> str:
    """Text from a job file or a Claude file, made one line and cut: it cannot write or push out the screen's lines.
    Control, direction and invisible characters are dropped and white space runs become one space (`clean`)."""
    text = clean(text)
    return text if len(text) <= limit else text[:limit - 1] + "…"


class Screen(list):
    """A screen: the plain lines (what `--print`, a pipe, a log and a test get) and the termlook calls that draw it.
    Every termlook component is a method; `show` draws it on a stream, in colour where that stream takes it."""

    def __init__(self):
        super().__init__()
        self.ops: list = []

    def __getattr__(self, name):
        if name.startswith("_") or not callable(getattr(Look, name, None)):
            raise AttributeError(name)

        def record(*args, **kwargs):
            self.ops.append((name, args, kwargs))
            self[:] = self._plain()
            return self
        return record

    def _plain(self) -> list[str]:
        buf = io.StringIO()
        self.draw(buf, env={})
        return buf.getvalue().splitlines()

    def draw(self, stream, env=None) -> None:
        look = Look(stream, env)
        for name, args, kwargs in self.ops:
            getattr(look, name)(*args, **kwargs)

    def show(self, stream=None) -> None:
        self.draw(stream or sys.stdout)

    def plain(self) -> str:
        return "\n".join(self) + "\n"


def wrap(text: str, width: int = 86) -> list[str]:
    return textwrap.wrap(text, width, break_long_words=True, break_on_hyphens=False) or [""]


# --- schedules in words ---------------------------------------------------------------------------------------------

def _span(seconds: int) -> str:
    from vigil.schedule import format_duration

    for unit, word in ((86400, "d"), (3600, "h"), (60, "min")):
        if seconds % unit == 0:
            return f"{seconds // unit} {word}"
    return f"{seconds} s" if seconds < 60 else format_duration(seconds)


def schedule_words(sched) -> str:
    """A Schedule as a person says it: 'every 1 h', 'daily 02:00', 'Mon 08:00'."""
    from vigil.schedule import _WEEKDAYS, _describe_entry, format_once_at

    if sched.every is not None:
        return f"every {_span(sched.every)}"
    if sched.keepalive:
        return "always on"
    if sched.watch:
        return "when its precheck says so"
    if sched.once_at is not None:
        return f"once {format_once_at(sched.once_at)}"
    out = []
    for e in sched.calendar:
        hm = f"{e['Hour']:02d}:{e['Minute']:02d}" if "Hour" in e and "Minute" in e else None
        if hm and set(e) == {"Hour", "Minute"}:
            out.append(f"daily {hm}")
        elif hm and set(e) == {"Hour", "Minute", "Weekday"}:
            out.append(f"{_WEEKDAYS[e['Weekday']]} {hm}")
        else:
            out.append(_describe_entry(e))
    return ", ".join(out) or "unscheduled"


def when_words(job: dict, limit: int = 60) -> str:
    """The schedule of a job as the job file writes it, before consent; one line, cut. A schedule vigil cannot read
    is shown as written (apply refuses it with the parser's sentence)."""
    from vigil.schedule import Schedule

    try:
        words = schedule_words(Schedule.from_job(job))
    except Exception:  # shown as written: the apply refuses it with its own sentence
        given = next((k for k in ("every", "at", "calendar", "keepalive", "when") if job.get(k) not in (None, False)), None)
        words = f"{given} {job[given]}" if given else "unscheduled"
    return plain_text(words, limit)


# --- rules in words -------------------------------------------------------------------------------------------------

# a program that starts other programs (git through aliases, hooks and config; a shell; an interpreter; a runner)
_ANY_COMMAND = {"git", "sh", "bash", "zsh", "fish", "dash", "ksh", "csh", "tcsh", "env", "xargs", "find", "make", "npm",
                "npx", "pnpm", "yarn", "bun", "deno", "node", "pip", "pip3", "uv", "uvx", "ruby", "perl", "php", "lua",
                "osascript", "sudo", "su", "ssh", "docker", "podman", "kubectl", "awk", "gawk", "sed", "nohup", "exec",
                "eval", "source", ".", "timeout", "time", "nice", "watch", "cargo", "go", "java", "swift", "xcrun",
                "brew", "launchctl", "gh", "open", "command", "builtin", "screen", "tmux", "vigil", "claude", "just",
                "rake", "gradle", "mvn", "poetry", "pipx", "tox", "nox", "pytest", "jq"}
# a program whose every use is what its name says; "run mkdir" cannot understate `Bash(mkdir …)`
_NAMED_ONLY = {"mkdir", "ls", "cat", "echo", "pwd", "wc", "head", "tail", "grep", "which", "diff", "date", "true",
               "stat", "du", "df", "basename", "dirname"}
_EDIT = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
_READ = {"Read", "Grep", "Glob", "LS"}
_WEB = {"WebFetch", "WebSearch"}
_SHELL_SIGNS = re.compile(r"[;&|`$<>(){}\n]")


def _program(rule: str) -> str:
    """The program a Bash rule names, as written (`./ls` for `Bash(./ls:*)`); "" for any other rule."""
    m = re.fullmatch(r"Bash\((.*)\)", rule.strip(), re.S)
    return re.split(r"[\s:*]", m.group(1).strip(), maxsplit=1)[0] if m else ""


def rule_words(rule: str) -> tuple[str | None, int]:
    """(the words for one allow rule, its rank): 'run any command', 'run mkdir', 'edit files' (2), 'read files',
    'read the web' (5); (None, 2) for a rule vigil shows as written, which counts as wide. A program given by path or
    with a prefix (`./ls`, `bin/ls`) is never the system tool of that name: it runs any command."""
    m = re.fullmatch(r"([A-Za-z_][\w-]*)(?:\((.*)\))?", rule.strip(), re.S)
    if not m:
        return None, 2
    tool, spec = m.group(1), m.group(2)
    if tool == "Bash":
        if spec is None or spec.strip() in ("", "*", ":*"):
            return "run any command", 2
        if _SHELL_SIGNS.search(spec):
            return None, 2
        prog = re.split(r"[\s:*]", spec.strip(), maxsplit=1)[0]
        if "/" in prog or prog in _ANY_COMMAND or re.fullmatch(r"python[\d.]*|pip[\d.]*|node\d*|ruby[\d.]*|perl[\d.]*", prog):
            return "run any command", 2
        if prog in _NAMED_ONLY:
            return f"run {prog}", 2
        return None, 2
    if tool in _EDIT and spec is None:
        return "edit files", 2
    if tool in _READ:
        return "read files", 5
    if tool in _WEB:
        return "read the web", 5
    return None, 2


def join_and(items: list[str]) -> str:
    items = [i for i in items if i]
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


# --- a job as the consent screens see it ----------------------------------------------------------------------------

def view_from_raw(name: str, j: dict, root: Path) -> dict:
    """A job of a job file before consent (load() refuses an unattended job in a folder nobody consented to, and the
    screen must name it)."""
    kind = j.get("kind") or "?"
    wakes = j.get("wakes") if kind == "script" and isinstance(j.get("wakes"), dict) else None
    mode = j.get("permission") if kind == "agent" else (wakes or {}).get("permission")
    src = j if kind == "agent" else (wakes or {})
    account = src.get("profile") or src.get("account") or "default"
    folders = []
    if kind == "agent":
        cwd = j.get("cwd")
        folder = (root / os.path.expanduser(str(cwd))).resolve() if cwd else root
        folders.append((folder, False))
        if cwd and folder != root.resolve():  # the session gets the job's own folder with --add-dir: its files count
            folders.append((root, True))
    return {"name": plain_text(name, 40), "kind": kind, "when": when_words(j), "why": plain_text(j.get("why") or "", 300),
            "mode": None if mode is None else plain_text(mode, 30), "account": plain_text(account, 40),
            "model": plain_text(src.get("model"), 40) if src.get("model") else None,
            "protected": bool(j.get("protected")), "wakes": wakes is not None, "folders": folders}


def view_from_spec(spec: dict) -> dict:
    """A job as apply is about to install it."""
    from vigil.schedule import Schedule

    agent, wakes = spec.get("agent") or {}, spec.get("wakes") or {}
    src = agent if spec["kind"] == "agent" else wakes
    folders = []
    if spec["kind"] == "agent":
        cwd = Path(spec.get("cwd") or spec["root"])
        folders.append((cwd, False))
        if spec.get("root") and cwd.resolve() != Path(spec["root"]).resolve():
            folders.append((Path(spec["root"]), True))
    try:
        when = schedule_words(Schedule.from_dict(spec["schedule"]))
    except Exception:
        when = "-"
    return {"name": spec["job"], "kind": spec["kind"], "when": when, "why": plain_text(spec.get("why") or "", 300),
            "mode": src.get("permission"), "account": src.get("account") or "default", "model": src.get("model"),
            "protected": bool(spec.get("protected")), "wakes": bool(wakes), "folders": folders}


def claims(view: dict) -> dict:
    """What the Claude files of a job's folders let its sessions do without asking: `words` (rank 2, in words),
    `reads` (rank 5), `raw` (rules shown as written), `other` (the other reasons a file carries a command, as
    written), `files` (the settings files with allow rules), `rules` [(file, rule)]."""
    from vigil.jobfile import folder_settings, settings_rules

    out = {"words": [], "reads": [], "raw": [], "other": [], "files": [], "rules": []}
    for folder, added in view["folders"]:
        where = f"{config.short(folder)}/" if added else ""
        said = f"in the added folder {config.short(folder)}: " if added else ""  # as apply and the tick say it
        for rel, local in ((".claude/settings.json", False), (".claude/settings.local.json", True)):
            rules, reasons = settings_rules(folder / rel, local)
            label = where + rel
            if rules:
                out["files"].append(label)
            for r in rules:
                shown = plain_text(r, RAW_MAX)
                out["rules"].append((label, shown))
                words, rank = rule_words(r)
                if words is None or "/" in _program(r):  # a program given by path is also shown as written
                    out["raw"] += [shown] if shown not in out["raw"] else []
                if words is not None:
                    bucket = out["reads"] if rank == 5 else out["words"]
                    bucket += [words] if words not in bucket else []
            out["other"] += [plain_text(f"{said}{rel} {why}", 200) for why in reasons]
        try:
            fs = folder_settings(folder) or {}
        except OSError:
            fs = {}
        for rel, why in (fs.get("carry") or {}).items():
            if rel != ".claude/settings.json":  # its reasons are read above, rule by rule
                out["other"].append(plain_text(f"{said}{rel} {why}", 200))
    if view["mode"] == "acceptEdits" and "edit files" not in out["words"]:
        out["words"].append("edit files")
    return out


def _reads(items: list[str]) -> str:
    files, web = "read files" in items, "read the web" in items
    return "read files and the web" if files and web else "read files" if files else "read the web" if web else ""


def _short_rule(rule: str) -> str:
    """A rule by its program or tool, for the bracket after a marked line: `Bash(git:*)` is git, `Bash(./ls:*)` is
    ./ls (as written, path included), `Edit` is edit."""
    m = re.fullmatch(r"([A-Za-z_][\w-]*)(?:\((.*)\))?", rule.strip(), re.S)
    if not m:
        return plain_text(rule, 20)
    if m.group(1) == "Bash" and m.group(2) and m.group(2).strip() not in ("*", ":*"):
        return plain_text(re.split(r"[\s:*]", m.group(2).strip(), maxsplit=1)[0], RAW_MAX)
    return m.group(1).lower()


def _source(c: dict, command: str) -> str:
    """Where a marked line's rules come from: up to three rules by name and their files, or their count and `-v`."""
    if not c["rules"]:
        return ""
    if len(c["rules"]) > 3:
        return f" ({len(c['rules'])} rules: `{command}`)"
    names = ", ".join(dict.fromkeys(_short_rule(r) for _f, r in c["rules"]))
    return f" ({names}; {', '.join(dict.fromkeys(c['files']))})"


# the modes without a prompt, gravest first: the order of the parts of the line that names such jobs
_GRAVEST = ("bypassPermissions", "auto", "dontAsk")


def _line(rank: int, one: str, many: str, names: list[str], **kind) -> dict:
    """A marked line of one kind: `one` and `many` are its words for one job and for several, `{who}` for their
    names; jobs of the same kind join one line."""
    return dict(kind, rank=rank, one=one, many=many, names=list(names))


def unprompted(parts: list[dict]) -> dict:
    """The one marked line for every job that acts without a prompt: its parts (a mode, a kind of job, an account),
    the jobs without any check first, each naming its jobs. It ranks first, so it is never behind the count."""
    parts = sorted(parts, key=lambda p: p["grave"])
    return {"rank": 1, "text": "; ".join(p["text"] for p in parts), "names": [n for p in parts for n in p["names"]],
            "parts": parts}


def marks(views: list[dict], reaches_protected: bool = False, command: str = "vigil trust -v") -> list[dict]:
    """The marked lines for the jobs a yes loads: one line per kind, naming every job it holds for, the gravest kind
    first (stable within a rank). Each is {rank, text, names} and what kind of line it is (rules, files, protected,
    account); the line for the jobs that act without a prompt also has its `parts`. `command` is where the full list
    of rules is, named when a job has more than three."""
    acting: dict = {}  # (gravity, script, mode, account, model) -> the names: the parts of the one rank-1 line
    out: list[dict] = []
    for v in views:
        name, acct = v["name"], v["account"] or "default"
        c = claims(v)
        first = v["mode"] in config.UNATTENDED_MODES
        if first:
            script = v["kind"] == "script"
            grave = (_GRAVEST.index(v["mode"]) if v["mode"] in _GRAVEST else len(_GRAVEST), script)
            acting.setdefault((grave, script, v["mode"], acct, v["model"]), []).append(name)
        words = [w for w in c["words"] if not (w.startswith("run ") and w != "run any command" and "run any command" in c["words"])]
        runs = [w[4:] for w in words if w.startswith("run ") and w != "run any command"]
        verbs = (["run any command"] if "run any command" in words else []) + ([f"run {join_and(runs)}"] if runs else [])
        verbs += [w for w in words if not w.startswith("run ")]
        raw = [f"use {r}" for r in c["raw"][:3]]
        if len(c["raw"]) > 3:
            n = len(c["raw"]) - 3
            raw.append(f"{n} more rule{'s' if n != 1 else ''} vigil cannot put in words")
        reads = _reads(c["reads"])
        source = _source(c, command)
        if verbs or raw or reads:
            said = f"{{who}} may {join_and(verbs + raw + [reads])} as you without asking{source}"
            out.append(_line(2 if verbs or raw else 5, said, said, [name], rules=True))
        out += [_line(2, f"{{who}}: {why}", f"{{who}}: {why}", [name], files=True) for why in c["other"]]
        if v["protected"]:
            out.append(_line(3, "{who} reads your protected data (Full Disk Access)",
                             "{who} read your protected data (Full Disk Access)", [name], protected=True))
        model = f", model {v['model']}" if v["model"] else ""
        if not first and v["kind"] == "script" and v["wakes"]:
            out.append(_line(4, f"{{who}} wakes a session on your {acct} account{model}",
                             f"{{who}} wake sessions on your {acct} account{model}", [name], account=acct))
        elif not first and v["kind"] == "agent" and (acct != "default" or v["model"]):
            out.append(_line(4, f"{{who}} starts sessions on your {acct} account{model}",
                             f"{{who}} start sessions on your {acct} account{model}", [name], account=acct))
    if reaches_protected:
        said = "any job here can reach your protected data (it can start vigil's granted interpreter)"
        out.append(_line(3, said, said, [], protected=True))
    grouped: list[dict] = []
    for m in out:  # jobs of the same kind, in the same words: one line
        same = next((g for g in grouped if g["one"] == m["one"]), None)
        if same:
            same["names"] += m["names"]
        else:
            grouped.append(m)
    for m in grouped:  # `{who}` stands first, so a job file's words after it are never replaced
        one, many = m.pop("one"), m.pop("many")
        m["text"] = (one if len(m["names"]) <= 1 else many).replace("{who}", join_and(m["names"]), 1)
    parts = []
    for (grave, script, mode, acct, model), names in acting.items():
        many = len(names) > 1
        said = (f"{{who}} wake{'' if many else 's'} a session that acts as you without any prompt" if script
                else f"{{who}} act{'' if many else 's'} as you without any prompt")
        said += {"bypassPermissions": " or check", "auto": " (a classifier decides what runs)"}.get(mode, "")
        said += f", on your {acct} account" + (f", model {model}" if model else "")
        parts.append({"grave": grave, "text": said.replace("{who}", join_and(names), 1), "names": names})
    return sorted(([unprompted(parts)] if parts else []) + grouped, key=lambda m: m["rank"])


def question_tail(ranked: list[dict]) -> str:
    """What the question adds for the most serious marked line: the risky job, by name."""
    if not ranked:
        return ""
    top = ranked[0]
    names = join_and(top["names"])
    if top["rank"] == 1:
        return f", {names} acting without prompts"
    if top.get("protected"):
        return ", with access to protected data"
    if top["rank"] == 4:
        return f", {names} on your {top['account']} account"
    if top.get("files"):
        return f", {names} with {'its' if len(top['names']) == 1 else 'their'} Claude files"
    return f", {names} with {'its' if len(top['names']) == 1 else 'their'} rules"


def standing(ranked: list[dict], where: str = "this folder", scripts: bool = False,
             follow_pulls: bool = False) -> list[str]:
    """The lines that say what the consent means from now on."""
    if scripts:
        return ["From now on, commits made here change script jobs as you, without asking;",
                "a script can still start a session itself. "
                + ("Agent jobs wait." if follow_pulls else "Pulls and agent jobs wait.")] + ([PULLS_LINE] if follow_pulls else [])
    acting = [n for m in ranked if m["rank"] == 1 for n in m["names"]]
    including = (f", including what {join_and(acting)} may do" if acting
                 else ", including these rules" if any(m.get("rules") for m in ranked) else "")
    return [f"From now on, a commit to {where} by anyone who can commit there",
            f"changes what runs as you{including}, without asking."] + ([PULLS_LINE] if follow_pulls else [])


def caution_more(ranked: list[dict], command: str) -> str | None:
    """The tail of the marked lines: past three, the command that shows the rest."""
    return f"`{command}`" if len(ranked) > 3 else None


_PROFILE_SKIP = re.compile(r"^profile (.+?) is not this person's profile")
_HOST_SKIP = re.compile(r"^host (.+?) is not this machine")


def skip_words(detail: str) -> str:
    """Why a job is skipped on this Mac, as the after screen says it."""
    m, h = _PROFILE_SKIP.match(detail), _HOST_SKIP.match(detail)
    return (f'no Claude profile "{plain_text(m.group(1), 40)}" on this Mac' if m
            else f"for {plain_text(h.group(1), 60)}, not this machine" if h else plain_text(detail, 600))


def verbose_rules(view: dict) -> list[str]:
    """For -v: each settings file and each of its rules, with the words the short screen used."""
    c = claims(view)
    lines = []
    for label in dict.fromkeys(f for f, _ in c["rules"]):
        rules = [r for f, r in c["rules"] if f == label]
        lines.append(f"{label}: {len(rules)} allow rule{'s' if len(rules) != 1 else ''}")
        for r in rules:
            words, _rank = rule_words(r)
            lines.append(f"  {r}: " + (words if words else "shown as written, counted as wide"))
    lines += c["other"]
    return lines
