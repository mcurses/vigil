"""The tick: vigil applies committed job files in consented folders by itself.

`vigil sync on` installs one builtin job, this-mac/sync, that runs `vigil sync run` every five minutes. A pass looks
in every folder of `trusted_roots` (the machine's config) for vigil/jobs.toml, and applies it as `vigil apply` would,
without the terminal question: a committed job in a consented folder runs without anyone typing apply (the whole purpose of vigil is to start unattended jobs; consent by folder). The gate is the commit: a
file, or a brief it names, that differs from HEAD is left alone until committed. Nothing is ever forced: a conflict
is reported (vigil sync, vigil status, the board's "Needs a look"), and a person resolves it with vigil apply there.
A fully trusted folder follows whatever reaches it (commits made here, pulls, merges); only a fixed list still waits
for a terminal `vigil apply` (`apply._held` with `follows`): a job turning `protected = true` (the Full Disk Access
interpreter), an agent job turning unattended (auto, dontAsk, bypassPermissions), and
what no commit of the folder carries (a run vigil cannot record, a file a hook runs outside the Claude files' tree, the
local settings). A folder never trusted and vigil's own config never reach the tick. New or changed Claude files that
run commands (hooks, MCP servers, a status line), an agent job's other profile or model, and a new agent job in an
attended mode are applied and recorded as unusual for the look-back.

A folder of `follow_scripts` (`vigil trust --scripts`) has the narrower consent: the tick follows its commits for script
jobs as in a trusted folder; a change of an agent job waits for a terminal
`vigil apply`, and a change that reached the folder by pull, merge or rebase (git's reflog since the commit vigil last
recorded for the folder) waits as well unless the folder is in `follow_pulls`. Every change the tick applies is one
line in `applied.jsonl` in the tick's state folder.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from vigil import config, backend, holds, state
from vigil.gitcmd import git
from vigil.jobfile import (RESERVED_PROJECT, Job, JobFileError, claude_files, load, program_shas, sha_matches,
                           this_host, uncommitted_claude_files)
from vigil.schedule import Schedule, format_duration

PROJECT, JOB = RESERVED_PROJECT, "sync"
EVERY_S = 300
FILE = Path("vigil") / "jobs.toml"
STATES = ("applied", "unchanged", "conflict", "uncommitted", "held", "unloadable", "failed", "new", "no longer consented")


def tick_job(every_s: int | None = None) -> Job:
    """The tick as a Job, built like the feeds: builtin, no job file, checked by every apply, never removed by one;
    without `every_s` at the default, marked so (see board.feed_job)."""
    root, default, every_s = str(state.state_root()), every_s is None, every_s or EVERY_S
    return Job(
        project=PROJECT, name=JOB, kind="script", schedule=Schedule.from_dict({"every_s": every_s}),
        host=[this_host()], owner="vigil", why="applies committed job files in trusted_roots by itself", root=root,
        run=[sys.executable, "-P", "-m", "vigil", "sync", "run"], cwd=root,
        timeout=120, run_at_load=True, restart_delay=10, builtin=True, default_every=default,
        priority="standard",  # short and mostly waiting; in the background band it gets no CPU on a saturated Mac
    )


def connected() -> dict | None:
    return state.read_spec(PROJECT, JOB)


FAILING_RUNS = 3  # this many failed or timed-out runs in a row say the tick is not applying anything


def health(hb: dict | None = None) -> dict:
    """Whether the tick's recent runs got through, from its heartbeat (an ok run of the tick leaves no run record, so
    the heartbeat's streak and last ok are the record): `healthy` is False after FAILING_RUNS failed or timed-out runs
    in a row, with how many ran so, the last result and `last_ok` (ISO or None)."""
    hb = state.read_heartbeat(PROJECT, JOB) if hb is None else hb
    n = hb.get("consecutive_failures")
    n = n if isinstance(n, int) and not isinstance(n, bool) else 0
    bad = hb.get("last_result") in ("failed", "timeout") and n >= FAILING_RUNS
    return {"healthy": not bad, "failing_runs": n if bad else 0, "last_result": hb.get("last_result") if bad else None,
            "last_ok": hb.get("last_ok")}


def unhealthy_words(h: dict) -> str:
    """The status header's sentence for a tick whose recent runs did not get through."""
    what = "timed out" if h.get("last_result") == "timeout" else "failed"
    ok = state.parse_iso(h.get("last_ok"))
    return (f"on, but its last {h['failing_runs']} runs {what} (last ok {_hhmm_day(ok)}); committed changes are not being "
            "applied")


def _hhmm_day(t) -> str:
    if not t:
        return "never"
    t = t.astimezone()
    return t.strftime("%H:%M") if t.date() == state.now().astimezone().date() else t.strftime("%a %d %b %H:%M")


def on(every_s: int | None = None) -> list[str]:
    from vigil import apply as applymod

    here = connected()
    if here and not here.get("builtin"):
        raise RuntimeError(f"{PROJECT}/{JOB} is installed from {here.get('root')} and is not vigil's tick; remove it first")
    roots = _roots()
    spec = tick_job(every_s).to_spec()
    applymod.install(spec)
    return [f"installed {PROJECT}/{JOB}: every {format_duration(spec['schedule']['every_s'])}, applies committed job files in "
            f"{len(roots)} consented folder{'s' if len(roots) != 1 else ''} (trusted_roots in {config.path()})"]


def off() -> str:
    spec = connected()
    if not spec:
        return "not on"
    if not backend.unload(spec["label"]):
        return f"{PROJECT}/{JOB}: launchd still holds it; its files are kept"
    for path in (*backend.unit_paths(spec["label"]), backend.launcher_path(PROJECT, JOB)):
        if path.exists():
            path.unlink()
    state.remove_spec(PROJECT, JOB)
    return f"removed {PROJECT}/{JOB}; the jobs it applied stay installed"


def report_path() -> Path:
    return state.job_dir(PROJECT, JOB) / "sync.json"


def last_report() -> dict | None:
    try:
        return json.loads(report_path().read_text())
    except (OSError, ValueError):
        return None


def _roots() -> list[Path]:
    """Every folder whose committed job file the tick applies: trusted_roots, then follow_scripts (`vigil trust
    --scripts`). Never vigil's on-call folder: `vigil oncall add` applies its jobs, the tick does not follow it."""
    from vigil import oncall

    return [r for r in dict.fromkeys(Path(config.expand(r)).resolve()
                                     for r in (config.trusted() + config.follow_scripts())) if not oncall.is_root(r)]


def consent_of(root) -> str:
    """"trusted" for a folder of trusted_roots, "scripts" for one of follow_scripts only."""
    return "scripts" if config.follows_scripts(root) else "trusted"


def scoped(plan, root):
    """The plan as a folder's consent lets every apply without a terminal take it (the tick, `--yes`, `--all`, `vigil
    trust --yes`: `apply.plan` ends here when not by hand). In a `--scripts` folder, an add or change of an agent job
    is held for a terminal `vigil apply`, as it would be in a folder without
    consent. In a folder `folder_hold` holds (`vigil undo <folder>`, or a pull that waits), every job of the folder is
    held, changed or not: the hold is the folder's. A trusted folder's plan is returned as is."""
    import dataclasses

    from vigil import apply as applymod

    pulled = folder_hold(root)
    if not pulled and not config.follows_scripts(root):
        return plan
    out = []
    for c in plan.changes:
        if pulled and c.action not in ("skip", "done", "conflict") and not vigils_own(c):
            out.append(dataclasses.replace(c, action="conflict", held=pulled, detail=pulled, scope="folder"))
            continue
        what = ("an agent job" if (c.spec or {}).get("kind") == "agent" and c.action in ("add", "update", "settings")
                and config.follows_scripts(root) else None)
        if what:
            why = f"{what} in a folder whose consent covers script jobs only (`vigil trust --scripts`)"
            c = dataclasses.replace(c, action="conflict", held=why,
                                    detail=f"{why}: `vigil apply` in {root} on a terminal loads it, as in a folder without consent")
        out.append(c)
    return applymod.Plan(out)


def _folder_holds_path() -> Path:
    return state.job_dir(PROJECT, JOB) / "folder-holds.json"


def folder_hold(root) -> str | None:
    """The one judge of a folder's hold, for the tick (through `scoped`), every apply without a terminal, a job's
    scheduled fire (runner) and the head vigil records (`remember_heads`): the hold in words while `vigil undo
    <folder>` holds the folder, else while a pull waits there (`pulled_hold`); None otherwise. While it stands the tick
    follows nothing there, no apply without a terminal loads its jobs and no job of it fires, until the person's
    `vigil apply` in it on a terminal."""
    undone = _undone_folder(root)
    if undone:
        return (f"{undone}: the folder follows nothing and none of its jobs runs until your `vigil apply` in "
                f"{Path(config.expand(str(root))).resolve()} on a terminal")
    return pulled_hold(root)


def _undone_folder(root) -> str | None:
    """The reason `vigil undo <folder>` held this folder with, or None."""
    held = (state.read_json(_folder_holds_path()) or {}).get(str(Path(config.expand(str(root))).resolve()))
    return held.get("reason") if isinstance(held, dict) and isinstance(held.get("reason"), str) else None


def hold_folder(root, reason: str) -> None:
    data = state.read_json(_folder_holds_path()) or {}
    data[str(Path(config.expand(str(root))).resolve())] = {"reason": reason, "at": state.iso(state.now())}
    state.write_json(_folder_holds_path(), data)


def release_folders(roots) -> None:
    """The person's terminal `vigil apply` in a folder ends its `vigil undo <folder>` hold."""
    data = state.read_json(_folder_holds_path()) or {}
    keys = {str(Path(config.expand(str(r))).resolve()) for r in roots if r}
    if keys & set(data):
        state.write_json(_folder_holds_path(), {k: v for k, v in data.items() if k not in keys})


def pulls_wait(root, standing: bool = False) -> bool:
    """Whether a change that reached the folder by pull, merge or rebase waits for a terminal `vigil apply`: in a
    `--scripts` folder not listed in follow_pulls (a list that is read, no longer written). A trusted folder follows pulls as it always did (see docs/consent-and-the-tick.md).
    `standing`: by the consent the config file holds, not one `vigil trust` holds in this process (`config.provisional`)."""
    return config.follows_scripts(root, standing=standing) and not config.follows_pulls(root)


def pulled_hold(root) -> str | None:
    """The pull half of `folder_hold` (which the tick, every apply without a terminal, a job's scheduled fire and
    `remember_heads` ask), and what a terminal `vigil apply` shows the person: in a folder whose pulls wait (by its standing consent), the
    hold in words while what HEAD holds reached it by pull, merge or rebase since the commit vigil last recorded
    (`arrival`); None otherwise. The hold is the folder's: a pulled file may be a helper a job sources or imports,
    which vigil does not record, so which job it touches cannot be told."""
    root = Path(config.expand(str(root))).resolve()
    held = _waiting_pull(root)
    if held is None:
        return None
    kinds, ranges = held
    files, _unread = _pulled_files(root, ranges)
    named = (f" ({', '.join(files[:5])}{', and more' if len(files) > 5 else ''})") if files else ""
    if _unread:
        named += f" ({_unread} step{'s' if _unread != 1 else ''} git could not read)"
    return (f"a change reached the folder by {', '.join(dict.fromkeys(kinds)) or 'pull'}{named} (git's reflog since "
            "the commit vigil last recorded), not by a commit made here; this folder's consent follows commits made here "
            "only, and a pulled file may be a helper any of its jobs sources or imports, which vigil does not record, so "
            f"every job of the folder waits, its scheduled runs too: `vigil apply` in {root} on a terminal loads it")


def _waiting_pull(root: Path) -> tuple[list[str], list[tuple[str, str]]] | None:
    """(the reflog kinds, the steps) of a pull that waits, or None: in a folder whose pulls wait (by its standing
    consent), everything that reached HEAD by pull, merge or rebase since the commit vigil last recorded."""
    if not pulls_wait(root, standing=True):
        return None
    how, kinds, ranges = _arrival(root)
    if how != "pull":
        return None
    return kinds, ranges


def pulled_detail(root) -> dict | None:
    """What the person approves when a pull is held (`pulled_hold`): {"how": the reflog kinds in words, "files": one
    entry per file the entries not made here changed (`_file_entries`), by its path in the repository at "top",
    "unknown": why git cannot name the files, or None}; None when no pull is held. The same judge as `pulled_hold`, so the screen and the hold never disagree."""
    root = Path(config.expand(str(root))).resolve()
    held = _waiting_pull(root)
    if held is None:
        return None
    kinds, ranges = held
    files, unreadable = _file_entries(root, ranges)
    try:
        top = _git(root, "rev-parse", "--show-toplevel").stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        top = ""
    files = _leading_first(root, top, files)
    words = [k for k in dict.fromkeys(kinds) if k not in ("commit", "commit (amend)", "commit (initial)", "revert")]
    reasons = [k for k in words if " " in k and not k.startswith("commit")]  # "no commit recorded …", "git failed: …"
    return {"how": ", ".join(k for k in words if k not in reasons) or "pull", "files": files, "top": top,
            "unreadable": unreadable,
            "unknown": None if files else ("; ".join(reasons) or "git cannot tell which files")}


def _leading_first(root: Path, top: str, files: list[dict]) -> list[dict]:
    """Mark the files vigil records for a job ("lead": a gated path of the folder, `gated_paths`, compared by file
    identity so a job file's letter case does not matter) and put them before the others, each group in the order it
    came. The screen never counts a leading file away; the others share one ceiling (FILES_SHOWN)."""
    base = Path(top) if top else root
    gated: set[tuple[int, int]] = set()
    try:
        for p in gated_paths(root, load(root / FILE)):
            try:
                st = os.stat(p)
                gated.add((st.st_dev, st.st_ino))
            except OSError:
                pass
    except Exception:
        pass

    def is_lead(f: dict) -> bool:
        path = base / f["path"]
        try:
            st = os.stat(path)
            if (st.st_dev, st.st_ino) in gated:
                return True
        except OSError:
            pass
        return False

    for f in files:
        f["lead"] = bool(is_lead(f))
    return [f for f in files if f["lead"]] + [f for f in files if not f["lead"]]


def _file_entries(root: Path, ranges: list[tuple[str, str]]) -> tuple[list[dict], int]:
    """One entry per file the steps changed, first seen first, and how many steps git could not diff (a timeout or a
    non-zero exit): {"path", "status" (A, M or D), "added", "deleted" (None for a binary file), "commits" (how many of
    the steps' commits touched it), "subject", "at" (the subject and time of the first such commit seen; None when no
    commit names it, as after a reset)}. Counts add up over the steps. Subject and path are git's text, not vigil's:
    whoever shows them cleans them. The author is not kept: who wrote a commit says nothing about how it arrived."""
    out: dict[str, dict] = {}
    unreadable = 0
    for old, new in ranges:
        try:
            status = _git(root, "diff", "-z", "--no-renames", "--name-status", old, new, "--")
            nums = _git(root, "diff", "-z", "--no-renames", "--numstat", old, new, "--")
            log = _git(root, "log", "-z", "--no-merges", "--no-renames", "--format=%x1e%at%x1f%s",
                       "--name-only", f"{old}..{new}", "--")
        except (OSError, subprocess.TimeoutExpired):
            unreadable += 1
            continue
        if status.returncode or nums.returncode:
            unreadable += 1
            continue
        parts = status.stdout.split("\0")
        for kind, path in zip(parts[0::2], parts[1::2]):
            if path:
                e = out.setdefault(path, {"path": path, "status": kind[:1], "added": 0, "deleted": 0, "commits": 0,
                                          "subject": None, "at": None})
                if e["status"] != kind[:1]:
                    e["status"] = "M"
        for row in nums.stdout.split("\0"):
            a, _, rest = row.partition("\t")
            d, _, path = rest.partition("\t")
            if path in out and out[path]["added"] is not None:
                if a == "-" or d == "-":
                    out[path]["added"] = out[path]["deleted"] = None
                else:
                    out[path]["added"] += int(a)
                    out[path]["deleted"] += int(d)
        for rec in (log.stdout.split("\x1e") if log.returncode == 0 else [])[1:]:
            head, *names = rec.split("\0")
            at, _, subject = head.partition("\x1f")
            for name in names:
                e = out.get(name.lstrip("\n"))
                if e is None:
                    continue
                e["commits"] += 1
                if e["subject"] is None:
                    e.update(subject=subject, at=int(at) if at.isdigit() else None)
    return list(out.values()), unreadable


def own_code_entries(root, old: dict | None, new: dict | None) -> list[dict]:
    """A job's own programs that changed since the person's last apply, as `_file_entries` shows a pulled file: the
    recorded sha (`old`, path to sha) is looked for in the file's last 50 commits; from that commit on, the diff counts
    against the file now, the commits since that touched it, and whether the file now differs from HEAD ("dirty").
    When no commit holds the approved bytes, counts and commits are None. A program recorded only now (`new`) has no
    base. Paths are shown relative to the folder."""
    from vigil.jobfile import _sha

    root = Path(config.expand(str(root))).resolve() if root else None
    old, new = old or {}, new or {}
    out = []
    for f in sorted(set(old) | set(new)):
        if sha_matches(old.get(f), new.get(f)):
            continue
        p = Path(f)
        rel = os.path.relpath(f, root) if root and (f + os.sep).startswith(str(root) + os.sep) else config.short(f)
        e = {"path": rel, "status": "M" if f in old else "A", "added": None, "deleted": None, "commits": 0,
             "subject": None, "at": None, "dirty": None, "base": f in old}
        if not p.exists():
            e["status"] = "D"
        out.append(e)
        if not root or f not in old or not p.is_file():
            continue
        try:
            top = _git(root, "rev-parse", "--show-toplevel")
            if top.returncode:
                continue
            path = os.path.relpath(os.path.realpath(f), os.path.realpath(top.stdout.strip()))
            hist = _git(root, "log", "-n", "50", "--format=%H", "HEAD", "--", path)
            base = None
            for sha in (hist.stdout.split() if hist.returncode == 0 else []):
                blob = git(root, "show", f"{sha}:{path}", capture_output=True, timeout=30)
                if blob.returncode == 0 and sha_matches(old[f], _sha(blob.stdout)):
                    base = sha
                    break
            dirty = _git(root, "diff", "--quiet", "HEAD", "--", path).returncode == 1
            tracked = _git(root, "ls-files", "--error-unmatch", "--", path).returncode == 0
            e["dirty"] = dirty or not tracked
            if base is None:
                continue
            nums = _git(root, "diff", "--numstat", base, "--", path)
            a, _, rest = nums.stdout.partition("\t")
            d = rest.partition("\t")[0]
            if nums.returncode == 0 and a and d:
                e["added"], e["deleted"] = (None, None) if "-" in (a, d) else (int(a), int(d))
            log = _git(root, "log", "--format=%at%x1f%s", f"{base}..HEAD", "--", path)
            commits = [ln.split("\x1f", 1) for ln in log.stdout.splitlines() if ln.count("\x1f") >= 1]
            if commits:
                at, subject = commits[0]
                e.update(commits=len(commits), subject=subject, at=int(at) if at.isdigit() else None)
        except (OSError, subprocess.TimeoutExpired):
            continue
    return out


# a file line: at most FILE_LINE characters after its mark, so with the mark and a margin of two it fits an 80-column
# terminal (`vigil sync` indents by four: two less); a subject is cut at SUBJECT_MAX (and shorter only where the line
# would not fit 80 columns), a path at PATH_MAX from the left; at most FILES_SHOWN files besides the leading ones (a job's
# own files, `_leading_first`), then a count with the command that shows them all
FILE_LINE = 76
SUBJECT_MAX, PATH_MAX = 36, 32
FILES_SHOWN = 12
DOCUMENT_SUFFIXES = {".md", ".markdown", ".txt", ".rst", ".adoc", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".pdf"}


def more_words(files: list[dict], kept: int, command: str) -> str:
    """"and N more files, K of them not documents: <command>" for the files behind the ceiling (a document is a name
    ending in `DOCUMENT_SUFFIXES`; the wording only, nothing else uses it)."""
    rest = files[kept:]
    k = sum(1 for f in rest if Path(f["path"]).suffix.lower() not in DOCUMENT_SUFFIXES)
    return f"and {len(rest)} more files" + (f", {k} of them not documents" if k else "") + f": {command}"
PULLED_HEADING = "Pulled into this folder, not written here"
CHANGED_HEADING = "Changed since your last apply"


def when_words(at, now=None) -> str:
    """A commit's time as a person says it: "today 14:41", "yesterday 09:02", else the date."""
    import datetime as dt

    if at is None:
        return ""
    t = dt.datetime.fromtimestamp(at).astimezone()
    now = (now or dt.datetime.now()).astimezone()
    if t.date() == now.date():
        return f"today {t:%H:%M}"
    if t.date() == now.date() - dt.timedelta(days=1):
        return f"yesterday {t:%H:%M}"
    return t.date().isoformat()


def shown_count(files: list[dict], shown: int | None = FILES_SHOWN) -> int:
    """How many of the files (leading ones first, `_leading_first`) a screen shows: every leading file, then `shown` of
    the others; all when `shown` is None."""
    return len(files) if shown is None else sum(1 for f in files if f.get("lead")) + shown


def count_words(n: int, unreadable: int = 0) -> str:
    """"9 files", or "9 files, 1 step unreadable" when git could not diff a step of the pull."""
    return f"{n} file{'s' if n != 1 else ''}" + (f", {unreadable} step{'s' if unreadable != 1 else ''} unreadable"
                                                 if unreadable else "")


def file_rows(files: list[dict], own: bool = False, now=None, room: int = FILE_LINE) -> list[tuple[str, str, str, str]]:
    """(mark kind, path, "+A −D", what the commits say) per file, each line at most `room` characters after its mark
    when the columns are aligned. Path and subject are cleaned as outside text (control, bidi and zero-width characters
    dropped; a `"` in a subject becomes `'`, so it cannot imitate the line's own quotes) and cut with "…", never
    wrapped. A file of several commits says only how many. `own`: a job's own program since the last apply."""
    from vigil.consent import plain_text
    from vigil.termlook import clean

    def cut_left(text: str, n: int) -> str:
        return text if len(text) <= n else "…" + text[len(text) - n + 1:]

    rows = []
    for e in files:
        kind = {"A": "new", "D": "removed"}.get(e.get("status"), "changed")
        path = cut_left(clean(e["path"]), PATH_MAX)
        a, d = e.get("added"), e.get("deleted")
        counts = "gone" if e.get("status") == "D" and own else (
            f"+{a} −{d}" if a is not None and d is not None else "binary" if e.get("commits") or not own else "")
        n = e.get("commits") or 0
        subject = plain_text(e["subject"], SUBJECT_MAX).replace('"', "'") if e.get("subject") is not None else None
        when = when_words(e.get("at"), now)
        if own and not n:
            tail = ("not run by this job before" if not e.get("base") else
                    "gone since your last apply" if e.get("status") == "D" else
                    "changed since your last apply" + (", not committed" if e.get("dirty") else ""))
            rows.append([kind, path, counts, ("", None, tail)])
            continue
        dirty = ", plus changes not committed" if own and e.get("dirty") else ""
        if n > 1:
            rows.append([kind, path, counts, (f"in {n} commits", None, dirty)])
        elif subject is None:
            tail = (f", {when}" if when else "") + dirty
            rows.append([kind, path, counts, ("", None, "no commit names it" if not own else tail.lstrip(", "))])
        else:
            rows.append([kind, path, counts, ("", subject, (f", {when}" if when else "") + dirty)])

    def info(lead, subject, tail) -> str:
        return lead + (f'"{subject}"' if subject is not None else "") + tail

    def shrink(text: str, n: int) -> str:
        return text if len(text) <= n else (text[:n - 1] + "…" if n > 1 else "…")

    w1 = max((len(r[2]) for r in rows), default=0)
    w0 = max((len(r[1]) for r in rows), default=0)
    # the path column gives way when even a subject of 8 would not fit
    least = max((len(info(r[3][0], shrink(r[3][1], 8) if r[3][1] else None, r[3][2])) for r in rows), default=0)
    room = room - w1 - 4
    if w0 + least > room:
        w0 = max(12, room - least)
        for r in rows:
            r[1] = cut_left(r[1], w0)
    budget = room - max((len(r[1]) for r in rows), default=0)
    out = []
    for kind, path, counts, (lead, subject, tail) in rows:
        text = info(lead, subject, tail)
        if len(text) > budget and subject is not None:
            subject = shrink(subject, max(8, len(subject) - (len(text) - budget)))
            text = info(lead, subject, tail)
        out.append((kind, path, counts, shrink(text, budget)))
    return out


def file_lines(heading: str, files: list[dict], more: str, indent: str = "  ", own: bool = False,
               shown: int | None = FILES_SHOWN, now=None, unreadable: int = 0) -> list[str]:
    """The heading and one plain line per file (`file_rows`), for `vigil status` and the tick's notes: every leading
    file and at most `shown` others, then "and N more files: <more>". `unreadable`: steps git could not diff."""
    from vigil.termlook import S

    rows = file_rows(files, own=own, now=now, room=FILE_LINE + 2 - len(indent))
    keep = rows[:shown_count(files, shown)]
    w0 = max((len(r[1]) for r in keep), default=0)
    w1 = max((len(r[2]) for r in keep), default=0)
    out = [indent + heading + (f" ({count_words(len(rows), unreadable)})" if unreadable else "")]
    for kind, path, counts, text in keep:
        out.append(f"{indent}{S[kind]} {path.ljust(w0)}  {counts.ljust(w1)}  {text}".rstrip())
    if len(rows) > len(keep):
        out.append(f"{indent}{S['same']} {more_words(files, len(keep), more)}")
    return out


def _pulled_files(root: Path, ranges: list[tuple[str, str]]) -> tuple[list[str], int]:
    """The files the reflog entries that did not come from a commit made here changed (`git diff --name-only` over
    each entry's step), by their path in the repository, first seen first; a commit made here in between is not
    named. And how many steps git could not diff (a timeout or a non-zero exit)."""
    files: list[str] = []
    unreadable = 0
    for old, new in ranges:
        try:
            res = _git(root, "diff", "--name-only", old, new, "--")
        except (OSError, subprocess.TimeoutExpired):
            unreadable += 1
            continue
        if res.returncode == 0:
            files += [f for f in res.stdout.splitlines() if f.strip() and f not in files]
        else:
            unreadable += 1
    return files, unreadable


# git's reflog subjects (`%gs`, up to the colon) that mean the commit was made in this checkout; every other subject
# (pull, merge, rebase, reset, checkout, am, a merge commit's "commit (merge)", one this list does not know) counts as
# arrived from elsewhere: unknown waits. A revert is made here when it is the clean inverse of a commit the checkout
# already held (`_made_here_revert`); a cherry-pick copies another's commit: it waits
COMMIT_SUBJECTS = ("commit", "commit (amend)", "commit (initial)")


def reflog_kind(subject: str) -> str:
    """"commit" for a reflog subject this checkout made by committing, "pull" for every other."""
    return "commit" if subject.split(":", 1)[0].strip() in COMMIT_SUBJECTS else "pull"


def _heads_path() -> Path:
    return state.job_dir(PROJECT, JOB) / "heads.json"


def _head(root: Path) -> str | None:
    if _git_marker(root) is None:
        return None
    try:
        res = _git(root, "rev-parse", "--verify", "-q", "HEAD")
    except (OSError, subprocess.TimeoutExpired):
        return None
    sha = res.stdout.strip()
    return sha if res.returncode == 0 and sha else None


def heads_now(roots) -> dict:
    """The commit each folder is at now, by resolved path: what an apply judges, to record exactly that later."""
    out = {}
    for r in roots:
        root = str(Path(config.expand(str(r))).resolve())
        if sha := _head(Path(root)):
            out[root] = sha
    return out


def remember_heads(roots, person: bool = False, judged: dict | None = None) -> None:
    """The commit each folder was at when vigil last recorded it (an apply, `vigil trust`, the tick's pass): the reflog
    is read from there on. Without a `person` at a terminal (the tick, --yes, --all off a terminal, `vigil trust
    --yes`), a folder `folder_hold` holds (a pull that waits, or `vigil undo <folder>`) keeps its recorded commit:
    nothing but the person's terminal apply records the head past it, whatever else that apply recorded. `judged` maps a folder to
    the commit the person was shown before the question; that commit is recorded, not HEAD at execute time, so a pull
    that landed while the question waited still shows as a pull afterwards."""
    data = state.read_json(_heads_path()) or {}
    changed = False
    for root in dict.fromkeys(str(Path(r).resolve()) for r in roots if r):
        if not person and folder_hold(root):
            continue
        sha = (judged or {}).get(root) or _head(Path(root))
        if sha and data.get(root) != sha:
            data[root] = sha
            changed = True
    if changed:
        state.write_json(_heads_path(), data)


def arrival(root: Path) -> tuple[str, list[str]]:
    """How what the folder's HEAD holds now got there since the commit vigil last recorded for it: ("commit", subjects)
    when every reflog entry since is a commit made here (or there is none), ("pull", subjects) when any is not, when no
    commit is recorded, or when the recorded one is not in the reflog; ("no repository", []) outside git. The
    subjects are each entry's kind, newest first (`reflog_kind`'s first word: commit, revert, pull, merge, rebase...).
    Never the author field: who wrote a commit says nothing about how it reached this checkout."""
    how, kinds, _ = _arrival(root)
    return how, kinds


def _arrival(root: Path) -> tuple[str, list[str], list[tuple[str, str]]]:
    """`arrival`, plus each step (commit before, commit after) of the entries not made here, oldest first."""
    if _git_marker(root) is None:
        return "no repository", [], []
    since = (state.read_json(_heads_path()) or {}).get(str(root))
    if not since:
        return "pull", ["no commit recorded for the folder"], []
    try:
        res = _git(root, "reflog", "show", "--format=%H %gs", "HEAD")
    except (OSError, subprocess.TimeoutExpired) as e:
        return "pull", [f"git failed: {_short_error(str(e))}"], []
    if res.returncode != 0:
        return "pull", [f"git failed: {_short_error(res.stderr) or f'exit {res.returncode}'}"], []
    entries, found = [], False
    for line in res.stdout.splitlines():
        sha, _, subject = line.partition(" ")
        if sha == since:
            found = True
            break
        entries.append((sha, subject))
    if not found:
        kinds = [(s.split(":", 1)[0].strip().split() or ["?"])[0] for _, s in entries]
        return "pull", kinds[:20] + ["the commit vigil recorded is not in the reflog"], [(since, "HEAD")]
    kinds, ranges = [], []
    for i, (sha, subject) in enumerate(entries):
        before = entries[i + 1][0] if i + 1 < len(entries) else since
        word = subject.split(":", 1)[0].strip()
        if reflog_kind(subject) == "commit":
            kinds.append(word)
        elif word == "revert" and _made_here_revert(root, before, sha):
            kinds.append("revert")
        else:
            ranges.append((before, sha))
            kinds.append(word if word.startswith("commit") else (word.split() or ["?"])[0])  # "commit (merge)" whole
    return ("pull" if ranges else "commit"), kinds[:20], ranges[::-1]


def _made_here_revert(root: Path, before: str, after: str) -> bool:
    """Whether the step from `before` to `after` is a revert this checkout made of a commit it already held: `after`
    is one commit on top of `before`, its message names the reverted commit ("This reverts commit <sha>"), that commit
    is in `before`'s history, and the step's change is exactly that commit's change undone (same patch id). A revert
    whose conflicts were resolved by hand, or of a commit fetched but never merged, waits like a pull."""
    try:
        parent = _git(root, "rev-parse", "-q", "--verify", f"{after}^")
        msg = _git(root, "log", "-1", "--format=%B", after)
        if parent.returncode or parent.stdout.strip() != before or msg.returncode:
            return False
        named = re.findall(r"This reverts commit ([0-9a-f]{40})", msg.stdout)
        if len(named) != 1:
            return False
        reverted = named[0]
        if _git(root, "merge-base", "--is-ancestor", reverted, before).returncode:
            return False
        undo = _git(root, "diff", "--binary", reverted, f"{reverted}^", "--")
        step = _git(root, "diff", "--binary", before, after, "--")
        if undo.returncode or step.returncode or not step.stdout:
            return False
        return _patch_id(root, undo.stdout) == _patch_id(root, step.stdout) is not None
    except (OSError, subprocess.TimeoutExpired):
        return False


def _patch_id(root: Path, diff: str) -> str | None:
    res = git(root, "patch-id", "--stable", input=diff, capture_output=True, text=True, timeout=30)
    return (res.stdout.split() or [None])[0] if res.returncode == 0 else None


def picks(root) -> bool:
    """Whether the tick applies the job file of this folder: the test run_once makes, a folder of trusted_roots
    itself (not one under or above it) that holds vigil/jobs.toml."""
    folder = Path(config.expand(str(root))).resolve()
    try:
        roots = _roots()
    except config.ConfigError:
        return False  # a config that does not parse never stops a refusal from being written: the tick picks nothing
    return folder in roots and (folder / FILE).is_file()


def how_to_record(root) -> str:
    """The command that records a changed job file or program for this folder: the tick only where it picks the
    folder, else `vigil apply` there."""
    if picks(root):
        return f"commit it and wait for the tick, or `vigil apply` in {root}"
    return f"run `vigil apply` in {root}"


def _gate(root: Path, project) -> tuple[str, str] | None:
    """The tick's commit gate for one consented folder: (state, detail) when it leaves the folder alone, None when
    what is on disk is what the tick may apply."""
    if _git_marker(root) is None:
        # a consented folder that is no repository (an installed tool's own folder, adopted with `vigil trust`): the
        # bytes `vigil trust` saw, and only those; a changed file waits for `vigil trust` again. No repository means
        # no .git from the folder up: with one there, a git that fails is "uncommitted"
        changed = changed_since_trust(root, project)
        if changed:
            return "held", changed[:300]
    else:
        dirty = _uncommitted(root, gated_paths(root, project))
        if dirty:
            return "uncommitted", "not as committed: " + "; ".join(dirty)[:300]
    return None


def tick_plan(project, root: Path | None = None) -> tuple[tuple[str, str] | None, object]:
    """The tick's own judgment of a folder, the one every other judge asks (`_one_folder`, `tick_would_apply`, an agent
    job's fire in `agent._committed_recording`): (the commit gate's (state, detail), None) when the gate leaves the
    folder alone, else (None, the plan the tick takes: `apply.plan` without a terminal, which holds through `_held`
    and `scoped` what only the person loads). `root` is the consented folder as the tick reads it, never the job
    file's resolved place: a `vigil/` linked elsewhere must still meet its own folder's gate."""
    from vigil import apply as applymod

    where = root or project.root.resolve()
    gate = _gate(where, project)
    if gate:
        return gate, None
    return None, applymod.plan(project, by_hand=False, follows=follows(where))


def follows(root) -> bool:
    """Whether the tick follows what reaches this folder (full trust): it then holds only the fixed list
    (`apply._held`). A `--scripts` folder keeps its narrower consent (`scoped`)."""
    return bool(config.consented(root)) and not config.follows_scripts(root)


def tick_would_apply(project, plan=None, forced: bool = False) -> bool:
    """Whether the next tick applies this project's plan without anyone: the tick is installed (`connected`), the folder
    is trusted (`picks`), and the tick's own judgment (`tick_plan`) holds no conflict, held or not. A plan made with
    --force says nothing about the tick, which plans without it."""
    if forced or connected() is None or not picks(project.root):
        return False
    gate, plan = tick_plan(project)
    return gate is None and not plan.conflicts


def vigils_own(c) -> bool:
    """Whether a plan's change is one of vigil's own builtin jobs (the feeds, the tick), which come with every plan and
    no folder's job file lists: the reserved project, or a spec, planned or installed, that says builtin. Never the
    project's name alone: `vigil` (where the feeds lived before 0.6.0) is a name any folder may take, and its jobs are
    recorded, held and named like any other project's."""
    if c.project == RESERVED_PROJECT or (c.spec or {}).get("builtin"):
        return True
    if c.spec is not None:  # the plan built it from a job file: a folder's job, whatever the state folder says
        return False
    installed = state.read_spec(c.project, c.job) or {}  # a removal: builtin only as vigil wrote it (the record store)
    return bool(installed.get("builtin")) and config.spec_unrecorded(installed) is None


def _folder_changes(plan, skip=()) -> list:
    """The changes of a plan that come from the folder's job file: vigil's own jobs, which come with every plan, and
    the re-records an upgrade explains (`skip`) are not."""
    return [c for c in plan.changes if c.action in ("add", "update", "settings", "remove")
            and not vigils_own(c) and (c.project, c.job) not in skip]


def tick_every() -> str:
    """The tick's interval as its recorded schedule says (the tick is installed when this is asked)."""
    spec = connected()
    try:
        return format_duration(spec["schedule"]["every_s"]) if spec else ""
    except (KeyError, TypeError):
        return ""


def _one_folder(root: Path, file: Path, entry: dict) -> None:
    """The tick's pass over one consented folder: load, gate, plan and apply; `entry` records what came of it."""
    from vigil import apply as applymod, gate

    if not (verdict := gate.check("apply", folder=root, tty=False)):  # the tick is never a person: consent covers it
        entry.update(state="no longer consented", detail=verdict.why[:300])
        return
    try:
        project = load(file)
    except Exception as e:  # any error, not only the parser's own: one folder's file never stops the others
        what = " ".join(line.strip() for line in str(e).splitlines())  # the parser's first line is only the path
        entry.update(state="unloadable", detail=(what if isinstance(e, JobFileError) else f"{type(e).__name__}: {what}")[:300])
        return
    # the fixed list (`_held`), an undone job, an agent job of a `--scripts` folder and a pull where pulls wait are
    # held for a terminal apply (`tick_plan`: `_held`, `scoped`)
    gate, plan = tick_plan(project, root)
    if gate:
        entry.update(state=gate[0], detail=gate[1])
        return
    jobs = {(c.project, c.job) for c in plan.changes if c.project == project.name and c.action != "skip"}
    total = f"{len(jobs)} job{'s' if len(jobs) != 1 else ''}"
    conflicts = [c for c in plan.changes if c.action == "conflict"]
    whole = [c for c in conflicts if not (c.local or c.held) or c.scope == "folder"]
    if whole:
        # the folder waits whole when the tick cannot tell which jobs a change touches: a conflict that is no one's
        # yes (a hand edit, a job of another folder: something beside the folder's commits touched vigil's record), a
        # pull (a pulled helper belongs to no job vigil knows), an undone job (its code can run from any job of the
        # folder); nothing of the folder is recorded
        said = list(dict.fromkeys(c.detail if c.scope == "folder" and c.held and c.held == c.detail
                                  else f"{c.project}/{c.job}: {c.detail}" for c in conflicts))
        entry.update(state="held" if all(c.local or c.held for c in conflicts) else "conflict",
                     detail=f"holds the folder's {total}: " + "; ".join(said)[:600])
        if any(c.scope == "folder" and c.held for c in conflicts) and (pulled := pulled_detail(root)):
            entry["pulled"] = pulled  # the files, for `vigil status` and `vigil sync` on this Mac; never on a board
        return
    # every other hold is the job's own (its untracked local files, its yes on a terminal, its undo): the others'
    # changes are applied in the same pass
    held = {(c.project, c.job): c for c in conflicts}
    plan = applymod.Plan([c for c in plan.changes if c.action != "conflict"])
    plan, upgraded = _upgrades(plan, entry)
    changes = _folder_changes(plan, upgraded)
    how, kinds, ranges = _arrival(root)
    since = (state.read_json(_heads_path()) or {}).get(str(root))
    pulled = _pulled_paths(root, ranges) if how == "pull" else set()
    records = [_applied_record(root, c, how, kinds, pulled) for c in changes]
    done = applymod.execute(plan, ended_by="tick")
    records = [r for r in records if r["action"] != "remove" or not state.read_spec(*r["job"].split("/", 1))]
    def recorded():
        return (state.read_json(_heads_path()) or {}).get(str(root))

    if ranges and not held and recorded() == since:
        remember_heads([root])  # a pull that passed with nothing to apply: recorded, so it is counted once
    if ranges and recorded() != since:  # the recorded commit moved past the pull: it passed, and is counted
        records.append(_pull_record(root, how, kinds, ranges))
    _append_applied(records)
    for c in plan.changes:
        if (c.project, c.job) in upgraded:
            continue  # re-recorded after an upgrade: who applied it stays (execute keeps applied_by)
        if c.action in ("add", "update", "settings"):
            spec = state.read_spec(c.project, c.job)
            if spec and not spec.get("builtin"):  # vigil's own jobs come with every plan, from no folder
                state.write_spec(dict(spec, applied_by="sync"))
    entry["done"] = [line.strip() for line in done if not _upgrade_line(line, upgraded)] + entry.pop("_upgraded", [])
    entry["state"] = "applied" if entry["done"] else "unchanged"
    done = entry["done"]
    entry["detail"] = f"{project.name}: {len(done)} change{'s' if len(done) != 1 else ''}" if done else project.name
    applied = {(c.project, c.job) for c in plan.changes if c.action in ("add", "update", "settings", "remove")}
    holds.jobs_pass({k: c.detail for k, c in held.items() if not applymod.undone_reason(state.read_spec(*k))},
                    jobs, applied)  # an undone job's hold is open already, from `vigil undo`
    if held:
        entry.update(state="held", held_jobs=sorted(f"{p}/{j}" for p, j in held), detail=(
            f"holds {len(held)} of {total}: " + "; ".join(f"{p}/{j}: {c.detail}" for (p, j), c in sorted(held.items()))
            + (f"; {entry['detail']} applied" if done else ""))[:600])


def applied_path() -> Path:
    return state.job_dir(PROJECT, JOB) / "applied.jsonl"


def _what_changed(old: dict | None, new: dict | None) -> dict:
    """What a change did to a job's record, as data: {"new": true} for an added job, {"removed": true} for one taken
    out; each program as [old sha, new sha]; the brief by its sha; any other changed key as [old, new]."""
    from vigil import apply as applymod

    if new is None:
        return {"removed": True}
    old = old or {}
    out: dict = {"new": True} if not old else {}
    po, pn = old.get("programs") or {}, new.get("programs") or {}
    progs = {f: [po.get(f), pn.get(f)] for f in sorted(set(po) | set(pn)) if po.get(f) != pn.get(f)}
    if progs:
        out["programs"] = progs
    if not old:
        for k in ("run", "precheck", "schedule", "cwd"):
            if new.get(k):
                out[k] = new[k]
        if new.get("kind") == "agent":
            a = new.get("agent") or {}
            out["agent"] = {k: a.get(k) for k in ("account", "permission", "brief", "brief_sha", "model") if a.get(k)}
        return out
    for k in applymod.changed_keys(old, new):
        if k == "programs":
            continue
        if k == "agent":
            oa, na = old.get("agent") or {}, new.get("agent") or {}
            for sub in sorted(set(oa) | set(na)):
                if oa.get(sub) == na.get(sub):
                    continue
                if sub in ("folder_settings", "dir_settings"):
                    out[f"agent.{sub}"] = "changed"  # the Claude files: their shas are in the job's spec
                elif sub not in ("brief_lines", "files_hash"):
                    out[f"agent.{sub}"] = [oa.get(sub), na.get(sub)]
            continue
        out[k] = [old.get(k), new.get(k)]
    return out


def _applied_record(root: Path, c, how: str, kinds: list[str],
                    pulled: set | None = None) -> dict:
    """One line of applied.jsonl for a change the tick is about to apply (the old record is read before it). `unusual`:
    what makes it worth a look afterwards, in words, [] when nothing does: what the tick held before a trusted folder
    followed (`apply.followed_kinds`), a program the job starts that its old installed record did not hold
    (whatever commit it first appeared in), and a program of the job a pull changed (`pulled`: the pulled files by their full path)."""
    from vigil import apply as applymod

    old = state.read_spec(c.project, c.job)
    if old is not None and config.spec_unrecorded(old):  # installed by nobody: the look-back names it as new
        old = None
    new = c.spec if c.action != "remove" else None
    unusual = applymod.followed_kinds(new, old) + applymod.brief_kinds(new, old)
    progs = sorted((new or {}).get("programs") or {})
    fresh = [p for p in progs if p not in ((old or {}).get("programs") or {})]
    if fresh:
        unusual.append("starts a new program (" + ", ".join(_in(root, p) for p in fresh[:3]) + ")")
    by_pull = [p for p in progs if p in (pulled or ()) and p not in fresh]
    if by_pull:
        unusual.append("its program changed by a pull (" + ", ".join(_in(root, p) for p in by_pull[:3]) + ")")
    commit = _head(root)
    consent = consent_of(root)
    if consent == "scripts" and new is not None and new.get("kind") != "agent":
        # nobody was asked: the folder's consent covers script jobs, and this one is new or changed
        unusual.append(f"{'loaded' if c.action == 'add' else 'changed'} at commit {(commit or 'none')[:12]} in a folder "
                       "trusted for script jobs only, without a question")
    return {"at": state.iso(state.now()), "folder": str(root), "job": f"{c.project}/{c.job}", "action": c.action,
            "changed": _what_changed(old, new), "commit": commit, "arrived": how, "reflog": kinds,
            "consent": consent, "unusual": unusual}


def _in(root: Path, path: str) -> str:
    """A path by its place in the folder, or shortened when outside it."""
    rel = os.path.relpath(path, root)
    return rel if not rel.startswith("..") else _short(path)


def fired_record(old: dict, new: dict) -> dict:
    """The applied.jsonl line of a committed change a scheduled fire recorded before the tick did
    (`agent.store_committed_recording`), as the tick would have written it, so the look-back counts and names it (a
    changed brief of an unattended agent). Read before the spec is written; appended by the caller."""
    import types

    root = Path(old["root"])
    how, kinds, _ranges = _arrival(root)
    c = types.SimpleNamespace(project=old["project"], job=old["job"], action="settings", spec=new)
    return _applied_record(root, c, how, kinds)


def _pulled_paths(root: Path, ranges: list[tuple[str, str]]) -> set[str]:
    """The files a pull changed, by their full real path."""
    try:
        top = os.path.realpath(_git(root, "rev-parse", "--show-toplevel").stdout.strip() or root)
    except (OSError, subprocess.TimeoutExpired):
        return set()
    return {os.path.join(top, f) for f in _pulled_files(root, ranges)[0]}


def remote_url(root) -> str | None:
    """The URL the folder pulls from: its branch's upstream remote, else `origin`, else its one remote; without the
    credentials a URL may carry (`https://user:token@host/...` reads `https://host/...`). None without a remote."""
    root = Path(config.expand(str(root)))
    try:
        names = _git(root, "remote").stdout.split()
        if not names:
            return None
        branch = _git(root, "symbolic-ref", "-q", "--short", "HEAD").stdout.strip()
        name = _git(root, "config", "--get", f"branch.{branch}.remote").stdout.strip() if branch else ""
        if name not in names:
            name = "origin" if "origin" in names else (names[0] if len(names) == 1 else "")
        if not name:
            return None
        url = _git(root, "remote", "get-url", name).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    return strip_credentials(url) or None


def strip_credentials(url: str) -> str:
    """A remote URL without a user and password: `scheme://user:pass@host/x` reads `scheme://host/x`; an scp-like
    `git@host:x` names no secret and stays."""
    return re.sub(r"^([A-Za-z][A-Za-z0-9+.-]*://)[^/@]*@", r"\1", url.strip())


def _pull_record(root: Path, how: str, kinds: list[str], ranges: list[tuple[str, str]]) -> dict:
    """The applied.jsonl line of a pull that passes (counted, and named when unusual): the files, the commits'
    authors, the remote; `unusual` when the pull changed any file (up to three named), or when git could not list what it changed."""
    authors: list[str] = []
    for old, new in ranges:
        try:
            res = _git(root, "log", "--format=%ae", f"{old}..{new}", "--")
        except (OSError, subprocess.TimeoutExpired):
            continue
        authors += [a for a in res.stdout.split() if a not in authors]
    files, unreadable = _pulled_files(root, ranges)
    unusual = []
    if files:
        unusual.append("changed " + ", ".join(files[:3]) + (f" and {len(files) - 3} more" if len(files) > 3 else ""))
    if unreadable:
        unusual.append("whose files git could not list")
    return {"at": state.iso(state.now()), "folder": str(root), "job": None, "action": "pull",
            "files": files[:50], "authors": authors[:20], "remote": remote_url(root), "commit": _head(root),
            "arrived": how, "reflog": kinds, "consent": consent_of(root), "unusual": unusual}


def _append_applied(records: list[dict]) -> None:
    if not records:
        return
    path = applied_path()
    state.ensure_dir(path.parent)
    with state.private_open(path, "a") as f:  # it names folders and commits
        for r in records:
            f.write(json.dumps(r, sort_keys=True) + "\n")


def applied_summary(days: int = 1, now=None) -> dict:
    """What the tick applied on this Mac over the last `days`, as data for the look-back:
    {"days", "count", "folders", "jobs", "by_arrival": {"commit": n, "pull": n, ...}, "by_action": {...}, "unusual":
    [...]}. `count` is every line: each job change and each pull that passed. `unusual` lists each line with unusual
    words, oldest first: {"at", "folder", "job", "action", "arrived", "commit", "words"}, `words` the line for a
    person (`unusual_words`)."""
    import datetime as dt

    now = now or state.now()
    cutoff = now - dt.timedelta(days=days)
    out: dict = {"days": days, "count": 0, "folders": 0, "jobs": 0, "by_arrival": {}, "by_action": {}, "unusual": []}
    try:
        text = applied_path().read_text()
    except OSError:
        return out
    folders, jobs = set(), set()
    for line in text.splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        try:
            at = state.parse_iso(rec.get("at"))
        except (TypeError, ValueError):
            at = None
        if at is None or at < cutoff or at > now:
            continue
        if rec.get("action") == "stop":  # a session's stop, off a terminal: named below, no change applied
            if rec.get("unusual"):
                u = {k: rec.get(k) for k in ("at", "folder", "job", "action", "arrived", "commit")}
                u["words"] = unusual_words(rec)
                out["unusual"].append(u)
            continue
        out["count"] += 1
        folders.add(rec.get("folder"))
        if rec.get("job"):
            jobs.add(rec.get("job"))
        arrived, action = str(rec.get("arrived")), str(rec.get("action"))
        out["by_arrival"][arrived] = out["by_arrival"].get(arrived, 0) + 1
        out["by_action"][action] = out["by_action"].get(action, 0) + 1
        if rec.get("unusual"):
            u = {k: rec.get(k) for k in ("at", "folder", "job", "action", "arrived", "commit")}
            u["words"] = unusual_words(rec)
            out["unusual"].append(u)
    out["folders"], out["jobs"] = len(folders), len(jobs)
    return out


def unusual_words(rec: dict) -> str:
    """One unusual line of the applied record in words: the folder, what (a job, or a pull) and why (each reason one
    line, cut: a commit's author address cannot write the screen)."""
    from vigil.consent import plain_text

    why = "; ".join(plain_text(r, 200) for r in rec.get("unusual") or [])
    what = f"a pull {why}" if rec.get("action") == "pull" and not rec.get("job") else f"{rec.get('job')}: {why}"
    return f"{_short(str(rec.get('folder')))}: {what}"


def _seen_mark_path() -> Path:
    return state.job_dir(PROJECT, JOB) / "lookback-seen.json"


def mark_seen(line: int) -> None:
    """`vigil status` printed the unusual rows up to line number `line` of applied.jsonl (the last it printed) to a
    person at a terminal: the board drops its line, and the next status shows only the rows after that line."""
    state.write_json(_seen_mark_path(), {"line": line})


def _seen_line(lines: list[str]) -> int | None:
    """The seen mark as a line count, or None when there is none (or it is past the end of a shorter file). A mark
    an older vigil wrote, `{"at": time}`, is converted once: the number of leading rows not newer than that time."""
    data = state.read_json(_seen_mark_path()) or {}
    mark = data.get("line")
    if mark is None and data.get("at"):
        try:
            seen = state.parse_iso(data["at"])
        except (TypeError, ValueError):
            return None
        mark = 0
        for text in lines:
            try:
                at = state.parse_iso(json.loads(text).get("at"))
            except (TypeError, ValueError, AttributeError):
                break
            if at is None or at > seen:
                break
            mark += 1
        mark_seen(mark)
    if not isinstance(mark, int) or isinstance(mark, bool) or mark < 0 or mark > len(lines):
        return None
    return mark


def unseen(now=None) -> list[dict]:
    """The unusual rows of applied.jsonl after the seen mark (`mark_seen`, a line count), whatever their age, oldest
    first; each carries its `line` number. With no mark (or one past the end of a file that got shorter) the mark is
    line 0, so every unusual row there is counts; the first status printed to a person writes the mark."""
    try:
        lines = applied_path().read_text().splitlines()
    except OSError:
        return []
    mark = _seen_line(lines) or 0
    out = []
    for n, text in enumerate(lines, 1):
        if n <= mark:
            continue
        try:
            rec = json.loads(text)
        except ValueError:
            continue
        if not isinstance(rec, dict) or not rec.get("unusual"):
            continue
        u = {k: rec.get(k) for k in ("at", "folder", "job", "action", "arrived", "commit")}
        u["words"], u["line"] = unusual_words(rec), n
        out.append(u)
    return out


def lookback_lines(now=None, fresh: list[dict] | None = None) -> list[str]:
    """`vigil status`'s look-back: how much the tick applied in the last 24 hours and in how many folders, then each
    unusual row not yet seen (`unseen`, or `fresh` as the caller read it) in words; [] when the tick applied nothing."""
    now = now or state.now()
    s = applied_summary(days=1, now=now)
    fresh = unseen() if fresh is None else fresh
    if not s["count"] and not fresh:
        return []
    out = ([f"look-back: {s['count']} change{'s' if s['count'] != 1 else ''} applied in {s['folders']} "
            f"folder{'s' if s['folders'] != 1 else ''} in the last 24 hours"
            + (f"; {len(fresh)} worth a look:" if fresh else "")] if s["count"] else
           [f"look-back: {len(fresh)} worth a look:"])
    out += [f"  {_hhmm(u['at'])}  {u['words']}" for u in fresh]
    return out


def board_line(now=None) -> str | None:
    """The board's one line while unusual rows of the last day are unseen (`unseen`, what `vigil status` prints); None
    on a quiet day, once a status on a terminal printed them, or after a day."""
    import datetime as dt

    now = now or state.now()
    fresh = []
    for u in unseen():  # the board keeps a row for a day; status keeps showing it
        try:
            at = state.parse_iso(u["at"])
        except (TypeError, ValueError):
            at = None
        if at is not None and now - dt.timedelta(days=1) <= at <= now:
            fresh.append(u)
    if not fresh:
        return None
    named = "; ".join(u["words"] for u in fresh[:2]) + (f"; and {len(fresh) - 2} more" if len(fresh) > 2 else "")
    return f"{named} (`vigil status` shows them)"


def _pinned(bare: str, path: str | None) -> bool:
    """A program or tool path the tick may record without a person: the one regular file the bare name resolves to
    with exactly the PATH the job's runs use (backend.job_path(); PATH is a key a job cannot set), never the tick's
    own PATH or an override in its environment."""
    import shutil

    found = shutil.which(bare, path=backend.job_path())
    return bool(path and found and found == path and os.path.isfile(os.path.realpath(path)))


_TOOL_NAMES = {"claude": "claude", "vinea": "vinea", "axos": "axos", "meum": "meum"}


def _upgrades(plan, entry: dict):
    """The changes in a consented folder's plan that only re-record what an older vigil wrote (`upgrade_only`): kept
    when the record is older than this vigil and every path it pins resolves with the run's own PATH, and reported one
    line each ("re-recorded after the upgrade to X: launcher, spec, program path /usr/bin/x"); dropped otherwise, so a
    newer vigil's record is never rewritten and a path the run's PATH cannot reproduce waits for `vigil apply`. They
    write the launcher atomically and the spec, and load nothing."""
    from vigil import __version__, apply as applymod

    keep, upgraded, lines = [], set(), []
    for c in plan.changes:
        old = state.read_spec(c.project, c.job) if c.action in ("settings", "unchanged") else None
        what = applymod.upgrade_only(old, c) if old else None
        if what is None:
            keep.append(c)  # an ordinary change of a committed job file, or nothing an upgrade explains
            continue
        if applymod.version_newer(old.get("vigil_version")):
            continue  # a newer vigil wrote it: left as it is
        if not what:
            keep.append(c)
            continue
        if not all(_pinned(_TOOL_NAMES.get(a, a) if kind == "tool" else a, b)
                   for kind, a, b in what if kind in ("program", "tool")):
            continue  # the run's PATH does not give this path: `vigil apply` records it
        keep.append(c)
        upgraded.add((c.project, c.job))
        words = [w for w in ("launcher", "spec") if any(k == w for k, _a, _b in what)]
        words += [f"program path {b}" for kind, _a, b in what if kind in ("program", "tool")]
        lines.append(f"{c.project}/{c.job}: re-recorded after the upgrade to {__version__}: {', '.join(words)}")
    entry["_upgraded"] = lines
    return applymod.Plan(keep), upgraded


def _upgrade_line(line: str, upgraded: set) -> bool:
    """execute's own line for a change the upgrade pass reports in its words."""
    parts = line.split()
    return len(parts) > 1 and tuple(parts[1].split("/", 1)) in upgraded


def _record_gone_pull(root: Path) -> None:
    """A consented folder whose job file is gone: a pull that reached it is recorded before the folder is skipped, as
    unusual ("its job file is gone, deleted by a pull"), under the names of the jobs installed from the folder, so
    the look-back and the board name it. Recorded once: not again while the folder's last applied row already carries
    this commit with that reason. The recorded commit stays where a judged apply left it, so a later pull that
    restores the job file still judges what this one changed."""
    how, kinds, ranges = _arrival(root)
    if how != "pull" or not ranges:
        return
    head = _head(root)
    last = None
    try:
        for text in applied_path().read_text().splitlines():
            try:
                rec = json.loads(text)
            except ValueError:
                continue
            if isinstance(rec, dict) and rec.get("folder") == str(root):
                last = rec
    except OSError:
        pass
    if last and last.get("commit") == head and GONE_WORDS in (last.get("unusual") or []):
        return
    names = sorted(f"{sp['project']}/{sp['job']}" for sp in state.installed_specs()
                   if sp.get("root") and Path(sp["root"]).resolve() == Path(root).resolve())
    record = _pull_record(root, how, kinds, ranges)
    record["unusual"] = [*record["unusual"], GONE_WORDS]
    record["job"] = ", ".join(names) or None
    _append_applied([record])


GONE_WORDS = "its job file is gone, deleted by a pull"


def run_once() -> dict:
    """One pass over the consented folders; the report is kept beside the tick's state and returned."""
    folders = []
    for root in _roots():
        file = root / FILE
        if not file.is_file():
            _record_gone_pull(root)
            continue
        entry = {"root": str(root), "state": "unchanged", "detail": "", "done": []}
        folders.append(entry)
        try:
            _one_folder(root, file, entry)
        except Exception as e:  # one folder never stops the pass: it is reported, and the others go on
            entry.update(state="failed", detail=f"{type(e).__name__}: {' '.join(str(e).split())}"[:300])
    consented = {f["root"] for f in folders} | {str(r) for r in _roots()}
    for spec in state.installed_specs():  # a protected job an older vigil recorded without its script's hash
        if spec.get("protected") and spec.get("programs") is None and spec.get("root") in consented:
            ok, line = record_from_commit(spec)
            entry = next((f for f in folders if f["root"] == spec["root"]), None)
            if ok and entry is not None:
                entry["done"].append(line)
    # a repository under the code folder with a job file that nobody consented to: reported, never loaded (rule 11:
    # a new folder needs the person's word, now one command)
    code = config.code_root()
    if code and code.is_dir():
        from vigil.setup import preview, repositories_with_jobs

        for d in repositories_with_jobs(code):
            if str(d) in consented:
                continue
            try:
                n = len(preview(d / FILE))
            except Exception:
                n = 0
            folders.append({"root": str(d), "state": "new", "done": [],
                            "detail": f"{n} job{'s' if n != 1 else ''}, not consented; `vigil trust {_short(str(d))}` loads them"})
    for spec in state.installed_specs():
        if spec.get("applied_by") in ("sync", "trust") and not spec.get("builtin") and spec.get("root") and str(Path(spec["root"]).resolve()) not in consented:
            folders.append({"root": spec["root"], "state": "no longer consented", "done": [],
                            "detail": f"{spec['project']}/{spec['job']} was applied by the tick and the folder left "
                                      "trusted_roots; it stays installed until vigil apply or a job-file change by hand"})
    holds.folders_pass(PROJECT, JOB, folders)  # held and conflict folders are holds, in the tick's own folder
    report = {"at": state.iso(state.now()), "folders": folders}
    from vigil import wake

    try:  # the sleeping kept sessions' wake checks: one line per job checked
        woke = wake.wake_pass()
    except Exception as e:  # a wake pass never stops the tick
        woke = [f"wake pass failed: {type(e).__name__}: {' '.join(str(e).split())}"[:300]]
    if woke:
        report["wakes"] = woke
    path = report_path()
    state.ensure_dir(path.parent)
    with state.private_open(path, "w") as f:  # it names folders
        f.write(json.dumps(report, indent=1) + "\n")
    return report


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return git(root, *args, capture_output=True, text=True, timeout=30)


def gated_paths(root: Path, project) -> list[Path]:
    """The files a folder's jobs are made of, which the tick loads only as consented: the job file, the briefs, the
    scripts the jobs start from inside the root, and an agent job's folder Claude files (hooks, allow rules, MCP
    servers), also in the folder added with --add-dir."""
    file = root / FILE
    paths = [file] + [root / j.agent["brief"] for j in project.jobs if j.kind == "agent" and j.agent.get("brief")]
    for j in project.jobs:
        paths += [Path(f) for f in program_shas(j.run, j.precheck, j.cwd or j.root, j.root, j.wake_check) if Path(f) not in paths]
    for j in project.jobs:
        if j.kind != "agent":
            continue
        for here in dict.fromkeys([Path(j.cwd or j.root), Path(j.root)]):
            files = claude_files(here)
            skip = set(uncommitted_claude_files(here, files))  # no commit holds them: held as local files are
            paths += [f for f in files if f not in paths and f not in skip]
    return paths


def _shas(paths: list[Path]) -> dict[str, str]:
    from vigil.jobfile import _file_bytes, _sha

    return {str(p): (_sha(_file_bytes(p)) if p.exists() or p.is_symlink() else "gone") for p in paths}


def trust_snapshot(root: Path) -> dict[str, str] | None:
    """For a folder without a repository, taken before `vigil trust` asks: the sha of each file the tick would load.
    None for a folder in a repository (the commit is its gate) or a job file that does not load (nothing is consented)."""
    if _git_marker(root) is not None:
        return None
    try:
        return _shas(gated_paths(root, load(root / FILE)))
    except Exception:
        return None


def record_trust(root: Path, snapshot: dict[str, str] | None) -> None:
    """After the consent: the bytes the person was asked about, so the tick applies those and no others."""
    if snapshot is None:
        return
    config.record_trusted_files(root, snapshot)  # the record store under the config folder, which `vigil protect` covers


def changed_since_trust(root: Path, project) -> str | None:
    """For a folder without a repository: what differs from the bytes `vigil trust` recorded, in one sentence; None
    when nothing does. A folder trusted before the record existed has none, and waits for `vigil trust` as well."""
    recorded = config.trusted_files(root)
    if recorded is None:
        return f"no repository, and no record of what `vigil trust` saw (trusted by an older vigil): `vigil trust {_short(str(root))}` again"
    now = _shas(gated_paths(root, project))
    diff = [_short(p) for p in sorted(set(now) | set(recorded)) if not sha_matches(recorded.get(p), now.get(p))]
    if not diff:
        return None
    return (f"no repository, and changed since `vigil trust`: {', '.join(diff)}; waits for `vigil trust "
            f"{_short(str(root))}` again")


def _git_marker(folder: Path) -> Path | None:
    """The nearest folder from `folder` up to the top that holds a .git (a folder or a worktree's file), or None."""
    for d in (folder, *folder.parents):
        if (d / ".git").exists():
            return d
    return None


def _uncommitted(root: Path, paths: list[Path]) -> list[str]:
    """The given files that are not exactly what their repository's HEAD holds, by name with the reason. Committed is
    defined positively: the file is in HEAD and byte for byte identical to it. A file HEAD does not have (untracked, or ignored by
    .gitignore, which `git status` would not show) is uncommitted; so is a symlink, whose target git does not gate.
    Every file is checked against the repository it lives in, by its path from that repository's top (the job file's
    root may be a subfolder of it, and an agent job's settings may be in the folder it works in); outside any
    repository it is uncommitted."""
    out = []
    for p in paths:
        if p.is_symlink():
            out.append(f"{_name(p, root)}: a symlink; the committed file must be the file itself")
            continue
        repo, why = _repository_of(p.parent)  # the job file's root may be a subfolder of its repository
        if repo is None:
            out.append(f"{_name(p, root)}: git failed: {why}" if _git_marker(p.parent)
                       else f"{p}: outside any git repository, so nothing counts as committed")
            continue
        if not p.is_relative_to(repo):  # a folder on the way is a link into another repository
            out.append(f"{_name(p, root)}: lies in {repo} through a link, so it does not count as committed")
            continue
        rel = str(p.relative_to(repo))
        try:
            # the bytes HEAD holds against the bytes on disk: the index is not asked, so a skip-worktree or
            # assume-unchanged flag cannot make an edited file read as committed; a
            # file under a clean filter or line-ending conversion reads as uncommitted, the safe side
            blob = git(repo, "cat-file", "blob", f"HEAD:{rel}", capture_output=True, timeout=30)
            in_head = blob.returncode == 0
            same = in_head and blob.stdout == p.read_bytes()
        except (OSError, subprocess.TimeoutExpired) as e:
            out.append(f"{_name(p, root)}: git failed: {_short_error(str(e))}")
            continue
        if not in_head:
            # a file git ignores can never be committed, so "commit it" would be no way out: say so and name the one
            ignored = _git(repo, "check-ignore", "-q", "--", rel).returncode == 0
            out.append(f"{_name(p, root)}: ignored by git, so no commit can hold it; only `vigil apply` in {root} "
                       f"on a terminal records it, or move it out of the folder" if ignored
                       else f"{_name(p, root)}: not in the last commit")
        elif not same:
            out.append(f"{_name(p, root)}: differs from the last commit")
    return out


def not_committed(p: Path, root: Path) -> str | None:
    """Why a file is not what its repository's HEAD holds (`_uncommitted`, named from `root`), or None when it is; a
    removed file is committed when HEAD no longer holds it either."""
    if p.exists() or p.is_symlink():
        return next(iter(_uncommitted(root, [p])), None)
    d = next((d for d in p.parents if d.is_dir()), p.parent)
    repo, _why = _repository_of(d)
    if repo is None or not p.is_relative_to(repo):
        return f"{p}: removed, outside any git repository, so nothing counts as committed"
    try:
        held = _git(repo, "cat-file", "-e", f"HEAD:{p.relative_to(repo)}").returncode == 0
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"{p}: git failed: {_short_error(str(e))}"
    return f"{p}: removed, but the last commit still holds it" if held else None


def record_from_commit(spec: dict) -> tuple[bool, str]:
    """A protected job recorded by an older vigil, without program hashes: its scripts' hashes taken from what the
    commit holds, once, without a person. Recorded only when every script it starts is a file in a repository, byte for byte the one at HEAD; the spec
    then names that commit (`programs_from_commit`). Exactly once per spec: a spec with hashes is never re-recorded
    here, only by apply or by the tick's commit gate. (True, the line to log) when recorded; (False, the refusal with
    its command) when not."""
    root = spec["root"]
    fix = how_to_record(root)
    from vigil.jobfile import _sha

    files = [Path(f) for f in program_shas(spec.get("run"), spec.get("precheck"), spec.get("cwd") or root, root,
                                  spec.get("wake_check"))]
    if not files:
        return False, f"a protected job without a recorded script, and none found in its folder to record: {fix}"
    shas, why, head = {}, [], None
    for f in files:
        repo, err = _repository_of(f.parent)
        if repo is None or f.is_symlink():
            why.append(f"{f}: {'a symlink' if f.is_symlink() else 'in no repository' + (f' ({err})' if err else '')}")
            continue
        try:
            data = f.read_bytes()  # one read: the bytes compared are the bytes hashed
            blob = git(repo, "cat-file", "blob", f"HEAD:{f.relative_to(repo)}", capture_output=True, timeout=30)
            at = _git(repo, "rev-parse", "--short", "HEAD")
        except (OSError, subprocess.TimeoutExpired) as e:
            why.append(f"{f}: git failed: {_short_error(str(e))}")
            continue
        if blob.returncode != 0:
            why.append(f"{f}: not in the last commit")
        elif blob.stdout != data:
            why.append(f"{f}: differs from the last commit")
        else:
            shas[str(f)] = _sha(data)
            head = head or at.stdout.strip()
    if why:
        return False, (f"a protected job without a recorded script, and its script is not as committed ({'; '.join(why)}): "
                       f"vigil does not run it until it is recorded: {fix}")
    stored = state.read_spec(spec["project"], spec["job"]) or {}
    if stored.get("programs") is not None:
        return True, "recorded already"
    stored.update(programs=shas, programs_from_commit={"commit": head, "at": state.iso(state.now()), "shown": False})
    state.write_spec(stored)
    return True, (f"{spec['project']}/{spec['job']}: script recorded from the commit {head} "
                  f"({', '.join(f'{f} sha {h[:12]}' for f, h in shas.items())})")


def _repository_of(folder: Path) -> tuple[Path | None, str]:
    """The top of the repository `folder` is in, or None with git's short reason."""
    try:
        res = _git(folder, "rev-parse", "--show-toplevel")
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, _short_error(str(e))
    if res.returncode == 0 and res.stdout.strip():
        return Path(res.stdout.strip()).resolve(), ""
    return None, _short_error(res.stderr) or f"exit {res.returncode}"


def _short_error(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:120] if lines else ""


def _name(p: Path, root: Path) -> str:
    return str(p.relative_to(root)) if p.is_relative_to(root) else str(p)


def lines(report: dict | None, spec: dict | None) -> list[str]:
    """What `vigil sync` prints: the tick, the last pass, one line per folder."""
    out = []
    if not spec:
        out.append("off: `vigil sync on` installs the tick that applies committed job files in trusted_roots by itself")
    else:
        every = format_duration(spec["schedule"]["every_s"])
        hb = state.read_heartbeat(PROJECT, JOB)
        last = hb.get("last_end")
        out.append(f"on: every {every}, last pass {_hhmm(last) if last else 'not yet'}"
                   + (f" ({hb['last_result']})" if last and hb.get("last_result") not in (None, "ok") else ""))
    if report:
        out.append(f"last report {_hhmm(report['at'])}: {len(report['folders'])} folder"
                   f"{'s' if len(report['folders']) != 1 else ''} with a job file")
        for f in report["folders"]:
            out.append(f"  {_short(f['root'])}: {f['state']}" + (f", {f['detail']}" if f.get("detail") else ""))
            for line in f.get("done") or []:
                out.append(f"    {line}")
            out += pulled_lines(f, "    ")
    from vigil.termlook import visible

    return [visible(line, one_line=True) for line in out]  # a job file's text: its control characters made visible


def pulled_lines(folder: dict, indent: str = "  ", named: bool = False) -> list[str]:
    """A held pull of one folder of the tick's report, as `vigil status` and `vigil sync` print it: the heading, then
    the files (`file_lines`); [] when the folder holds no pull. Built when shown, so "today" is today. `named`: the
    heading names the folder (status lists several; `vigil sync` prints the folder on the line above)."""
    pulled = folder.get("pulled") if folder.get("state") in ("held", "conflict") else None
    if not isinstance(pulled, dict):
        return []
    more = f"`vigil apply -v` in {_short(folder['root'])}"
    heading = PULLED_HEADING + (f" ({_short(folder['root'])})" if named else "")
    if not pulled.get("files"):
        from vigil.consent import plain_text

        return [f"{indent}{heading}", f"{indent}· which files cannot be told: {plain_text(pulled.get('unknown') or '?', 120)}"]
    return file_lines(heading, pulled["files"], more, indent, unreadable=pulled.get("unreadable") or 0)


def attention(report: dict | None) -> list[dict]:
    """Folders that need a person, as Status items for the boards."""
    items = []
    for f in (report or {}).get("folders") or []:
        if f["state"] in ("conflict", "held", "unloadable", "failed", "no longer consented"):  # a hold says how many jobs it stops
            items.append({"label": config.short(f["root"]), "state": "warn",
                          "detail": config.short_paths(f"{f['state']}: {f['detail']}")})
        elif f["state"] == "new":
            items.append({"label": config.short(f["root"]), "state": "info",
                          "detail": config.short_paths(f"new: {f['detail']}")})
    return items


def _short(path: str) -> str:
    home = str(config._account_home())
    return "~" + path[len(home):] if path.startswith(home + "/") else path


def _hhmm(iso: str | None) -> str:
    t = state.parse_iso(iso)
    return t.strftime("%a %H:%M") if t else "?"
