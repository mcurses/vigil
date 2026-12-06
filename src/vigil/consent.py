"""What a yes to `vigil trust`, `vigil apply` or `vigil setup` lets happen, and the screens that ask it.

The screens are drawn with termlook, vigil's copy of the suite's terminal look: with colour off each matches its pattern
(consent, consent-risky, consent-protected, consent-scripts, after, plan) in layout, in vigil's words. One line per job,
then the marked lines: one per kind of thing a yes lets happen without asking, naming every job it holds for, the
gravest kind first; at most three kinds, then a count that names the kinds it holds back ("2 more: protected data,
another account (`vigil trust -v`)", each line passed to termlook with its `kind`):

1. a job acts without a prompt, and as which account: one line for every such job, the jobs without any check
   named first;
2. it may run any command: one line for every job whose rules allow any command or hold a rule shown as written; the
   job's other rules are said on it too. Neither this line nor the first is ever behind the count. A rule shown as
   written is named once on it, at most RAW_SHOWN (3) per job; past that the line says how many more there are and
   gives the one command that shows all, and still says the job may run any command. A Claude file that carries a command (a hook, an MCP
   server, a status line) counts as any command too: one line for every such job, directly under the rules one, never
   counted away; it names at most RAW_SHOWN reasons per job (the settings and MCP ones first), then "and N more files"
   with the command, and with several jobs a reason holds no `;`, so none reads as another job's part. Then the narrower kinds of the same rank: named commands (one line) and
   edit files (one line);
3. it reaches protected data: a job that declares it, and every job of a folder while vigil's granted interpreter is
   installed, since any job can start it;
4. it wakes a session on another account or model;
5. it reads files or the web; folded into a stronger line of the same job when there is one.

A rule is put in words only where the words cannot understate it; any other rule is shown as written and counts as
wide. A program given by path (`./ls`), or with a `*` glued to its name (`tail*`, which matches tailscale), is shown as
written and counts as any command. `-v` shows everything: each settings file and rule, the full consent paragraph, the fields, hashes and the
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
    "prompts, a program vigil cannot record, and what no commit carries (the local Claude settings, a file a hook runs "
    "outside the folder); vigil's own config never arrives through a folder. New commands in the folder's Claude "
    "files, an agent's other profile or model and a new agent job are applied, and `vigil status` lists them "
    "afterwards with what else was unusual; `vigil undo <folder>` stops what the last change loaded.")
SCRIPTS_CONSENT = (
    "`vigil trust <folder> --scripts` is narrower: it covers script jobs only. A commit here, by you or by a session, "
    "runs as you outside any session's sandbox, within five minutes. An agent job, or a job that declares the session "
    "it wakes, waits for your `vigil apply` on a terminal; a script can still start one itself. An unattended agent "
    "job needs the full `vigil trust`. A change that reaches the folder by pull, merge or rebase waits for your "
    "`vigil apply` on a terminal when it changes a job's file or a code-like file (executable, a shebang, a script or "
    "config name), unless the folder follows pulls (`--follow-pulls`, your yes on a terminal): then code that arrives "
    "here from someone else's commits runs too. The code-like list is a list of names, not a proof; a markdown file an "
    "agent job reads is input.")
# what the full consent means from now on, on the trust screen, `vigil trust --widen` and `vigil setup`
FOLLOW_LINE = ("From now on, whatever reaches {where} (your commits, pulls and merges) runs as you without asking, "
               "except a new unattended agent, new protected data and vigil's config; what ran is shown afterwards, "
               "and `vigil undo` stops it.")
PULLS_LINE = "With --follow-pulls, code that arrives here from someone else's commits runs too."

RAW_SHOWN = 3  # rules shown as written that a marked line names per job; the rest are counted, with the command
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


def _first_word(spec: str) -> str:
    """The program a Bash rule's pattern names, as written: up to the first white space or `:`. A `*` glued to it
    stays part of it (`tail*` matches tailscale too, as Claude Code reads it), so `tail*` is never tail."""
    return re.split(r"[\s:]", spec.strip(), maxsplit=1)[0]


def _program(rule: str) -> str:
    """The program a Bash rule names, as written (`./ls` for `Bash(./ls:*)`); "" for any other rule."""
    m = re.fullmatch(r"Bash\((.*)\)", rule.strip(), re.S)
    return _first_word(m.group(1)) if m else ""


def rule_words(rule: str) -> tuple[str | None, int]:
    """(the words for one allow rule, its rank): 'run any command', 'run mkdir', 'edit files' (2), 'read files',
    'read the web' (5); (None, 2) for a rule vigil shows as written, which counts as wide. A program given by path or
    with a prefix (`./ls`, `bin/ls`) is never the system tool of that name: it runs any command. A `*` glued to the
    name (`tail*`) matches other programs too: shown as written."""
    m = re.fullmatch(r"([A-Za-z_][\w-]*)(?:\((.*)\))?", rule.strip(), re.S)
    if not m:
        return None, 2
    tool, spec = m.group(1), m.group(2)
    if tool == "Bash":
        if spec is None or spec.strip() in ("", "*", ":*"):
            return "run any command", 2
        if _SHELL_SIGNS.search(spec):
            return None, 2
        prog = _first_word(spec)
        if "*" in prog:  # `tail*` is any program whose name starts so: shown as written
            return None, 2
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
    written), `files` (the settings files with allow rules), `rules` [(file, rule)], `each` [(file, rule, words,
    wide)]: every rule with its words and whether it lets the session run any command (or is shown as written)."""
    from vigil.jobfile import folder_settings, settings_rules

    out = {"words": [], "reads": [], "raw": [], "other": [], "files": [], "rules": [], "each": []}
    rest: list[str] = []  # the reasons of skill, command and agent files: they follow the settings and MCP ones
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
                wide = words is None or "/" in _program(r)  # a program given by path is also shown as written
                if wide:
                    out["raw"] += [shown] if shown not in out["raw"] else []
                out["each"].append((label, shown, words, wide or words == "run any command"))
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
                (out["other"] if rel in (".mcp.json", ".claude/settings.local.json") else rest).append(
                    plain_text(f"{said}{rel} {why}", 200))
    out["other"] += rest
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
        return plain_text(_first_word(m.group(2)), RAW_MAX)
    return m.group(1).lower()


def _source(rules: list, command: str) -> tuple[str, str] | str:
    """Where a job's part of a marked line comes from: (its rules by name, their files) for up to three rules, else
    their count and the command that shows them."""
    if len(rules) <= 3:
        return (", ".join(dict.fromkeys(_short_rule(r) for _f, r in rules)),
                ", ".join(dict.fromkeys(f for f, _r in rules)))
    return f"{len(rules)} rules: `{command}`"


def _bracket(parts: list[dict], command: str) -> str:
    """The bracket after a marked line of rules: for one job its rules and files, for several each job's."""
    said = [(p["name"], _source(p["rules"], command)) for p in parts if p["rules"]]
    if not said:
        return ""
    if len(parts) == 1:
        src = said[0][1]
        return f" ({src[0]}; {src[1]})" if isinstance(src, tuple) else f" ({src})"
    return " (" + "; ".join(f"{n}: {src[0]} in {src[1]}" if isinstance(src, tuple) else f"{n}: {src}"
                            for n, src in said) + ")"


def _rules_line(kind: str, parts: list[dict], command: str) -> dict:
    """One marked line for one kind of rules (`any`, `named`, `edit`, `reads`), naming every job it holds for: what
    they may do (a rule shown as written is named, up to RAW_SHOWN per job, then counted), then where each job's rules come from."""
    wide = any(p["any"] for p in parts)
    runs = list(dict.fromkeys(r for p in parts for r in p["runs"]))
    verbs = (["run any command"] if wide else []) + ([f"run {join_and(runs)}"] if runs and not wide else [])
    verbs += ["edit files"] if any(p["edit"] for p in parts) else []
    every = list(dict.fromkeys(r for p in parts for r in p["raw"]))
    shown = list(dict.fromkeys(r for p in parts for r in p["raw"][:RAW_SHOWN]))
    more = len(every) - len(shown)
    verbs += ["run any command"] if more and not wide and "run any command" not in verbs else []  # the limit hides no kind
    verbs += [f"use {', '.join(shown) + f' and {more} more' if more else join_and(shown)}"] if shown else []
    verbs += [_reads([w for p in parts for w in p["reads"]])]
    names = [p["name"] for p in parts]
    # past RAW_SHOWN the job has more than three rules, so its bracket gives their count and the command for all
    text = f"{join_and(names)} may {join_and(verbs)} as you without asking{_bracket(parts, command)}"
    return {"rank": 5 if kind == "reads" else 2, "wide": kind == "any", "text": text, "names": names, "rules": True,
            "kind": {"any": "any command", "named": "named commands", "edit": "edit files", "reads": "reads"}[kind]}


def _rule_parts(name: str, c: dict) -> dict:
    """A job's rules by kind: {kind: its part of that line}. A job that may run any command (or has a rule shown as
    written) says all its rules on that line; else named commands and edits are a line each, and its reads join the
    first of them; a job that only reads is on the reads line."""
    def part(rules, **said):
        return dict({"name": name, "any": False, "runs": [], "edit": False, "raw": [], "reads": []},
                    rules=[(f, r) for f, r, *_ in rules], **said)

    each = c["each"]
    reads = [e for e in each if e[2] in ("read files", "read the web")]
    if any(e[3] for e in each):
        return {"any": part(each, any="run any command" in c["words"], edit="edit files" in c["words"],
                            raw=c["raw"], reads=c["reads"],
                            runs=[w[4:] for w in c["words"] if w.startswith("run ") and w != "run any command"])}
    out = {}
    named = [e for e in each if (e[2] or "").startswith("run ")]
    if named:
        out["named"] = part(named + reads, runs=[w[4:] for w in c["words"] if w.startswith("run ")], reads=c["reads"])
    if "edit files" in c["words"]:
        folded = [] if named else reads
        out["edit"] = part([e for e in each if e[2] == "edit files"] + folded, edit=True,
                           reads=[] if named else c["reads"])
    if not out and reads:
        out["reads"] = part(reads, reads=c["reads"])
    return out


def _files_line(carried: list, command: str) -> dict:
    """The one marked line for Claude files that carry a command (a hook, an MCP server, a status line): such a file
    lets a session run any command, so it is wide. Each job's reasons are named, at most RAW_SHOWN of them (the
    settings and MCP ones first), then "and N more files" with the command that shows all. With several jobs a
    reason holds no `;`, so no reason can read as the start of another job's part."""
    names = [n for n, _ in carried]

    def said(why: list[str], sep: str) -> str:
        more = len(why) - RAW_SHOWN
        return sep.join(why[:RAW_SHOWN] + ([f"and {more} more files: `{command}`"] if more > 0 else []))

    inside = (said(carried[0][1], "; ") if len(carried) == 1
              else "; ".join(f"{n}: " + said([w.replace(";", ",") for w in why], ", ") for n, why in carried))
    return {"rank": 2, "wide": True, "files": True, "kind": "Claude files", "names": names,
            "text": f"{join_and(names)} may run any command as you through Claude files ({inside})"}


def ordered(lines: list[dict]) -> list[dict]:
    """The marked lines, gravest first: acting without a prompt, then running any command (the rules line, then the
    Claude files that carry a command), so none of them is ever behind the count of three; stable within a rank."""
    return sorted(lines, key=lambda m: (m["rank"], not m.get("wide"), bool(m.get("files"))))


# the modes without a prompt, gravest first: the order of the parts of the line that names such jobs
_GRAVEST = ("bypassPermissions", "auto", "dontAsk")


def _line(rank: int, one: str, many: str, names: list[str], **extra) -> dict:
    """A marked line of one kind: `one` and `many` are its words for one job and for several, `{who}` for their
    names; jobs of the same kind join one line."""
    return dict(extra, rank=rank, one=one, many=many, names=list(names))


def unprompted(parts: list[dict]) -> dict:
    """The one marked line for every job that acts without a prompt: its parts (a mode, a kind of job, an account),
    the jobs without any check first, each naming its jobs. It ranks first, so it is never behind the count."""
    parts = sorted(parts, key=lambda p: p["grave"])
    return {"rank": 1, "text": "; ".join(p["text"] for p in parts), "names": [n for p in parts for n in p["names"]],
            "parts": parts, "kind": "acting without a prompt"}


def marks(views: list[dict], reaches_protected: bool = False, command: str = "vigil trust -v",
          here: str = "here") -> list[dict]:
    """The marked lines for the jobs a yes loads: one line per kind, naming every job it holds for, the gravest kind
    first (`ordered`). Each is {rank, text, names} and what kind of line it is (rules, wide, files, protected,
    account); the line for the jobs that act without a prompt also has its `parts`. `command` is where the full list
    of rules is, named when a job has more than three. A caller that shows jobs of several folders names each view
    `~/code/folder/job`, the folder as its row shows it."""
    acting: dict = {}  # (gravity, script, mode, account, model) -> the names: the parts of the one rank-1 line
    kinds: dict = {"any": [], "named": [], "edit": [], "reads": []}  # kind -> each job's part of that one line
    out: list[dict] = []
    carried: list = []  # (job, the reasons its Claude files carry a command): the one files line
    for v in views:
        name, acct = v["name"], v["account"] or "default"
        c = claims(v)
        first = v["mode"] in config.UNATTENDED_MODES
        if first:
            script = v["kind"] == "script"
            grave = (_GRAVEST.index(v["mode"]) if v["mode"] in _GRAVEST else len(_GRAVEST), script)
            acting.setdefault((grave, script, v["mode"], acct, v["model"]), []).append(name)
        for kind, part in _rule_parts(name, c).items():
            kinds[kind].append(part)
        if c["other"]:
            carried.append((name, c["other"]))
        if v["protected"]:
            out.append(_line(3, "{who} reads your protected data (Full Disk Access)",
                             "{who} read your protected data (Full Disk Access)", [name], protected=True, kind="protected data"))
        model = f", model {v['model']}" if v["model"] else ""
        if not first and v["kind"] == "script" and v["wakes"]:
            out.append(_line(4, f"{{who}} wakes a session on your {acct} account{model}",
                             f"{{who}} wake sessions on your {acct} account{model}", [name], account=acct, kind="another account"))
        elif not first and v["kind"] == "agent" and (acct != "default" or v["model"]):
            out.append(_line(4, f"{{who}} starts sessions on your {acct} account{model}",
                             f"{{who}} start sessions on your {acct} account{model}", [name], account=acct, kind="another account"))
    if reaches_protected:
        said = f"any job {here} can reach your protected data (it can start vigil's granted interpreter)"
        out.append(_line(3, said, said, [], protected=True, kind="protected data"))
    grouped: list[dict] = [_rules_line(k, parts, command) for k, parts in kinds.items() if parts]
    if carried:
        grouped.append(_files_line(carried, command))
    for m in out:  # jobs of the same kind, in the same words: one line
        same = next((g for g in grouped if g.get("one") == m["one"]), None)
        if same:
            same["names"] += m["names"]
        else:
            grouped.append(m)
    for m in grouped:  # `{who}` stands first, so a job file's words after it are never replaced
        if "one" in m:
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
    return ordered(([unprompted(parts)] if parts else []) + grouped)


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
    wide = [m for m in ranked if m["rank"] == 2 and m.get("wide")]  # every line of a job that may run any command
    who = list(dict.fromkeys(n for m in wide for n in m["names"])) or top["names"]
    what = [w for w, on in (("rules", any(not m.get("files") for m in wide) or not wide),
                            ("Claude files", any(m.get("files") for m in wide))) if on]
    return f", {join_and(who)} with {'its' if len(who) == 1 else 'their'} {join_and(what)}"


def standing(ranked: list[dict], where: str = "this folder", scripts: bool = False,
             follow_pulls: bool = False, remote: str | None = None) -> list[str]:
    """The lines that say what the consent means from now on. Full trust says who can reach the folder: anyone who
    can push to the remote it pulls from (`remote`, without credentials), else anyone who can commit in it."""
    if scripts:
        return ["From now on, commits made here change script jobs as you, without asking;",
                "a script can still start a session itself. "
                + ("Agent jobs wait." if follow_pulls else "Pulls that bring code, and agent jobs, wait.")] \
            + ([PULLS_LINE] if follow_pulls else [])
    who = (f"Anyone who can push to {plain_text(remote, 200)} runs as you here." if remote
           else "Anyone who can commit in this folder runs as you here." if where == "this folder"
           else f"Anyone who can commit in {where}, or push to where it pulls from, runs as you there.")
    return wrap(who, 76) + wrap(FOLLOW_LINE.format(where=where), 76)


def caution_more(ranked: list[dict], command: str) -> str | None:
    """The tail of the marked lines: past three, the command that shows the rest. The count names the kinds it holds:
    the caller passes each line as (text, its `kind`)."""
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
