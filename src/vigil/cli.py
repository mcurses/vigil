"""vigil command line."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from vigil import __version__, apply as applymod, config, backend, gate, runner, state, status as statusmod, sync as syncmod
from vigil.config import ConfigError
from vigil.jobfile import JobFileError, find_job_file, is_job_ref, load
from vigil.schedule import ScheduleError, format_duration


def _project(args):
    path = Path(args.file) if args.file else find_job_file()
    return load(path)


def _resolve_spec(ref: str, file: str | None) -> dict:
    """'project/job', or a job name in the project of the current directory's job file."""
    if "/" in ref:
        project, job = ref.split("/", 1)
    else:
        try:
            project, job = load(Path(file) if file else find_job_file()).name, ref
        except JobFileError:
            installed = [f"{s['project']}/{s['job']}" for s in state.installed_specs()]
            raise SystemExit(f"vigil: {ref}: outside a project, name a job as project/job"
                             + (f"; installed: {', '.join(installed)}" if installed else "")) from None
    if not is_job_ref(project, job):
        raise SystemExit(f"vigil: {ref}: not a job name")
    spec = state.read_spec(project, job)
    if not spec:
        others = [s["job"] for s in state.installed_specs(project)]
        hint = f"; installed in {project}: {', '.join(others)}" if others else f"; nothing of {project} is installed (run `vigil apply` first)"
        raise SystemExit(f"vigil: {project}/{job} is not installed on this machine{hint}")
    return spec


def _retired_settings() -> None:
    from vigil import config

    for line in config.retired_settings():
        print(f"vigil: {config.path()}: {line}", file=sys.stderr)


def cmd_diff(args) -> int:
    _retired_settings()
    plan = applymod.plan(_project(args), force=args.force, check_owner=True)
    _print_plan(plan, verbose=True)
    if plan.conflicts:
        print("\nconflicts: vigil apply would stop; resolve them or pass --force")
    elif any(c.action in ("add", "update", "settings", "remove") for c in plan.changes):
        print("\nrun `vigil apply` to make it so")
    return 1 if plan.conflicts else 0


def cmd_init(args) -> int:
    from vigil import init as initmod

    if args.print:
        sys.stdout.write(initmod.render(Path.cwd().name))
        return 0
    path = initmod.write(Path.cwd(), force=args.force)
    print(f"wrote {path.relative_to(Path.cwd())}: every field is commented; uncomment a job, then `vigil diff` and `vigil apply`")
    return 0


def _fail(what: str, sentence: str, command: str | None = None) -> None:
    """An error, as the suite writes one: the screen's title, then one sentence and the next step, on stderr."""
    from vigil.termlook import Look

    look = Look(sys.stderr)
    look.title("vigil", what)
    look.error(consent_plain(sentence), command)
    look.line()


def consent_plain(text: str) -> str:
    from vigil.consent import plain_text

    return plain_text(text, 4000)


_ROW_KIND = {"add": "new", "update": "changed", "settings": "changed", "remove": "removed", "conflict": "bad",
             "skip": "same", "done": "same", "unchanged": "same"}


def _job_name(c, home: str | None) -> str:
    return c.job if c.project == home else f"{c.project}/{c.job}"


SHORT_WHY = 12


def _plan_rows(s, plan, home: str | None, verbose: bool) -> None:
    """A plan as trust shows its jobs: one short line per change (its mark, name, kind, schedule, why), the unchanged
    ones counted. `-v` lists the unchanged ones too and adds, per change, what changes, what it installs and the plist
    diff."""
    from vigil import consent
    from vigil.consent import plain_text, wrap

    shown = [c for c in plan.changes if c.action != "unchanged" or (verbose and c.detail != "builtin")]
    kinds, rows = [], []
    for c in shown:
        spec = c.spec or (state.read_spec(c.project, c.job) if c.action == "remove" else None)
        view = consent.view_from_spec(spec) if spec else {"kind": "", "when": "", "why": ""}
        why = view["why"]
        if len(why) < SHORT_WHY and c.action in ("update", "settings", "unchanged"):
            why = ""  # a clipped description this short says nothing: it goes with its separator
        last = {"add": why or "new",
                "update": f"changed · {why}" if why else "changed",
                "settings": f"settings change · {why}" if why else "settings change",
                "remove": f"stops: {why}" if why else "stops: no longer in the job file",
                "unchanged": f"unchanged · {why}" if why else "unchanged",
                "skip": f"skipped: {consent.skip_words(c.detail)}",
                "done": f"done: {c.detail}",
                "conflict": f"waits for your yes: {c.held}" if c.held else f"conflict: {c.detail}"}.get(c.action, c.detail)
        kinds.append("needs_you" if c.action == "conflict" and c.held else _ROW_KIND.get(c.action, "same"))
        # a job that runs at load fires as soon as launchd has it: the row says so before the yes
        when = view["when"] + (", and at load" if spec and spec.get("run_at_load") and c.action != "remove" else "")
        rows.append([_job_name(c, home), view["kind"], when, plain_text(last, 4000)])
    if rows:
        s.table(kinds, rows)
    from vigil.jobfile import tools_off_path

    for c in shown:  # a tool from outside the job PATH's folders, one line each, also without -v
        for name, path in tools_off_path(c.spec) if c.action != "remove" else ():
            s.detail(plain_text(f"{_job_name(c, home)} starts {name} from {path}, outside the job PATH", 4000))
    for c in shown:  # a job whose processes outlive its stop: named also without -v
        if c.action != "remove" and (c.spec or {}).get("leaves_running"):
            s.detail(plain_text(f"{_job_name(c, home)} {applymod.LEAVES_RUNNING_WORDS.lower()}", 4000))
    for c in shown:  # a kept session's channels feed it as the person: named also without -v
        chans = ((c.spec or {}).get("agent") or {}).get("channels") if c.action != "remove" else None
        if chans:
            s.detail(plain_text(f"{_job_name(c, home)} loads {applymod.channel_words(chans)}", 4000))
    same = sum(1 for c in plan.changes if c.action == "unchanged" and c.detail != "builtin")
    if same and not verbose:
        s.more(f"{same} unchanged")
    if not verbose:
        return
    for c in shown:
        if c.action in ("unchanged", "skip", "done", "conflict") and not c.plist_diff:
            continue
        s.line()
        s.heading(_job_name(c, home), right=c.action)
        if c.detail:
            for line in wrap(plain_text(c.detail, 4000)):
                s.detail(line)
        if c.spec and c.action not in ("add", "remove"):  # an add's detail is that summary
            for line in wrap(applymod.spec_summary(c.spec)):
                s.detail(line)
        for line in c.plist_diff.rstrip().splitlines():
            s.detail(plain_text(line, 4000))


def _changed_code(asked, shown: set | None = None) -> str:
    """The note under an apply's marked lines: which jobs a yes lets run code changed since the last yes (a new job is
    its + row). A job whose changed files stand under their own heading (`shown`: (project, job)) is left out: the
    heading says it."""
    changed = [c for c in asked if c.action != "add" and (c.project, c.job) not in (shown or set())]
    one = len({c.project for c in changed}) <= 1  # across folders a name is its folder's project/job
    code = [c.job if one else f"{c.project}/{c.job}" for c in changed if not c.prompt_keys]
    said = [c for c in changed if c.prompt_keys]

    def who(names: list[str]) -> str:
        return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names) if len(names) <= 3 \
            else f"{len(names)} jobs"

    parts = []
    if code:
        parts.append(f"{who(code)} run{'s' if len(code) == 1 else ''} code that changed since your last yes")
    if said:
        keys = ", ".join(sorted({k for c in said for k in c.prompt_keys}))
        parts.append(f"{who([c.job if one else f'{c.project}/{c.job}' for c in said])}: {keys} changed since your last yes")
    return "; ".join(parts)


def _file_section(s, heading: str, files: list[dict], verbose: bool, own: bool = False, unreadable: int = 0,
                  why: str | None = None) -> None:
    """What a yes takes, file by file, under its heading: one line each (path, +A −D, the commit's subject and when),
    a job's own files (they lead the list) always, the others up to FILES_SHOWN lines unless verbose, then the count with the
    command that shows them all; then `why`, the section's own line."""
    rows = syncmod.file_rows(files, own=own)
    keep = rows if verbose else rows[:syncmod.shown_count(files)]
    s.heading(heading, right=syncmod.count_words(len(rows), unreadable))
    if keep:
        s.table([r[0] for r in keep], [list(r[1:]) for r in keep])
    if len(rows) > len(keep):
        s.more(syncmod.more_words(files, len(keep), "`vigil apply -v`"))
    if why:
        s.more(why)
    s.line()


def _pulled_section(s, detail: dict, verbose: bool) -> None:
    if detail.get("files"):
        _file_section(s, syncmod.PULLED_HEADING, detail["files"], verbose, unreadable=detail.get("unreadable") or 0,
                      why=PULLED_WHY)
        return
    from vigil.consent import plain_text

    s.heading(syncmod.PULLED_HEADING)
    s.more(f"which files cannot be told: {plain_text(detail.get('unknown') or '?', 120)}")
    s.more(PULLED_WHY)
    s.line()


PULLED_WHY = "vigil asks because this code came from another copy of the repository."


def _protected_marks(changes, command: str) -> list[dict]:
    """The protected-data lines for the jobs of a folder, asked or not: a job that declares Full Disk Access, or any job
    while vigil's granted interpreter is installed."""
    from vigil import consent, interp

    have = [(c, c.spec or state.read_spec(c.project, c.job)) for c in changes if c.action != "remove"]
    have = [(c, sp) for c, sp in have if sp]
    several = len({c.project for c, _sp in have}) > 1
    views = [dict(consent.view_from_spec(sp), name=f"{c.project}/{c.job}" if several else c.job) for c, sp in have]
    marks = consent.marks(views, reaches_protected=bool(views) and bool(interp.binary("granted")), command=command)
    return [m for m in marks if m.get("kind") == "protected data"]


def _pulled_ranked(ranked: list[dict], changes, command: str) -> list[dict]:
    """The marked lines of a pulled screen: the lines of the jobs a yes loads, and the protected data line as its own
    line when any job of the folder can reach it and no line says so yet. Why it asks is the section's own line
    (`PULLED_WHY`), not a marked line."""
    from vigil import consent

    extra = [] if any(m.get("kind") == "protected data" for m in ranked) else _protected_marks(changes, command)
    return consent.ordered(ranked + extra)


def _own_code(asked, pulled: dict | None) -> tuple[list[dict], list[str]]:
    """The programs of the asked jobs that changed since the last apply (`sync.own_code_entries`), one entry per file,
    a file the pull already shows left out; and the jobs that run them."""
    seen = {os.path.realpath(os.path.join(pulled.get("top") or "", f["path"])) for f in (pulled or {}).get("files") or []}
    files, jobs = [], []
    for c in asked:
        if c.action not in ("update", "settings") or not c.spec:
            continue
        old = (state.read_spec(c.project, c.job) or {}).get("programs") or {}
        entries = syncmod.own_code_entries(c.spec.get("root"), old, c.spec.get("programs") or {})
        root = c.spec.get("root") or ""
        for e in entries:
            where = os.path.realpath(os.path.join(root, e["path"]))
            if where in seen:
                continue
            seen.add(where)
            files.append(e)
            jobs.append(c.job)
    return files, list(dict.fromkeys(jobs))


def _who(names: list[str]) -> str:
    from vigil.consent import join_and

    return join_and(names) if len(names) <= 3 else f"{len(names)} jobs"


def _yes_no(s, pulled_jobs: list[str] | None, own_jobs: list[str], folders: int = 1) -> None:
    """One line for what a yes does, one for what a no leaves, for a pull (every job of the folder or folders, named up
    to three) or a job's own changed code."""
    from vigil.consent import join_and

    if pulled_jobs is not None:
        n = len(pulled_jobs)
        one = n == 1
        if n <= 3:
            who = join_and(pulled_jobs)
            s.line(f"Yes: {who} run{'s' if one else ''} with these files from now on.")
            s.line(f"No: {who} wait{'s' if one else ''} until you apply.")
        else:
            of = "this folder" if folders == 1 else "these folders"
            s.line(f"Yes: all {n} jobs of {of} run with these files from now on.")
            s.line(f"No: all {n} jobs of {of} wait until you apply.")
    elif own_jobs:
        who = _who(own_jobs)
        one = len(own_jobs) == 1
        s.line(f"Yes: {who} run{'s' if one else ''} this code from now on.")
        s.line(f"No: {who} do{'es' if one else ''} not run until you apply.")
    else:
        return
    s.line()


def _apply_marks(changes, folders: list[str], command: str) -> list[dict]:
    """The marked lines of an apply: what the jobs that run new code may do without asking, and protected data for
    every job while vigil's granted interpreter is installed."""
    from vigil import consent, interp

    asked = [c for c in changes if c.spec and c.action in ("add", "update", "settings")]
    several = len({c.project for c in asked}) > 1  # `--all`: each job named with its project, as names repeat
    views = [dict(consent.view_from_spec(c.spec), name=f"{c.project}/{c.job}" if several else c.spec["job"])
             for c in asked]
    return consent.marks(views, reaches_protected=bool(views) and bool(interp.binary("granted")), command=command)


def _ask_kept(project, plan, where: str) -> bool:
    """A kept session's own yes, one job and one question at a time (then its Remote Control, a question of its own),
    before the folder's plan is asked; True when any yes was recorded, so the plan is made again."""
    from vigil import consent

    said_yes = False
    specs = {j.name: j.to_spec() for j in project.jobs}
    for c in [c for c in plan.conflicts if c.kept and c.job in specs]:
        spec = specs[c.job]
        while (wait := applymod.kept_wait(spec)) is not None:
            what, why = wait

            def build(v: bool, what=what, why=why) -> consent.Screen:
                s = consent.Screen()
                s.title("vigil", f"apply {where}")
                s.heading(f"{c.project}/{c.job}", "Remote Control" if what == "remote" else "kept session")
                s.note(consent.plain_text(why, 300))
                if what == "session":
                    s.note("Only this job: a yes for the folder, the tick and every --yes never start a kept session. "
                           "Point no terminal app's own session at it: one conversation, one starter.")
                s.line()
                s.ask("Allow Remote Control for this session?" if what == "remote" else "Keep this session open?")
                return s

            if not _ask_screen(build, "apply", str(project.root), 1):
                break
            applymod.record_kept_yes(spec, what)
            said_yes = True
    return said_yes


def _ask_screen(build, command: str, folder: str | None, jobs: int) -> bool:
    """Show a plan and ask; `v` shows every detail and asks again. The question is asked, and its answer logged, by
    `setup._asked`, the one place."""
    from vigil import setup as setupmod

    return setupmod._asked(build, input, command, folder, jobs)


def _after_rows(s, plan, done: list[str], home: str | None) -> int:
    """After the yes: one line per job: loaded, reloaded, removed, skipped with its reason. Returns how many changes
    were loaded."""
    from vigil import consent
    from vigil.consent import plain_text

    import re

    lines = {}
    for line in done:
        hit = re.match(r"^(not removed|\S+)\s+(\S+)  (.*)$", line, re.S)
        if hit:
            lines.setdefault(hit.group(2), []).append((hit.group(1), hit.group(3).strip()))
    acted = [c for c in plan.changes if c.action not in ("unchanged", "conflict")]
    width = max((len(_job_name(c, home)) for c in acted), default=0)
    loaded = 0
    for c in acted:
        name = _job_name(c, home)
        said = dict(lines.get(f"{c.project}/{c.job}", []))
        when = consent.view_from_spec(c.spec)["when"] if c.spec else ""
        if c.action == "add":
            s.result("new", name, f"loaded, runs {when}", name_width=width)
        elif c.action in ("update", "settings"):
            s.result("changed", name, f"reloaded, runs {when}", name_width=width)
        elif c.action == "remove":
            if "not removed" in said:
                s.result("bad", name, said["not removed"], name_width=width)
            else:
                s.result("removed", name, "removed", name_width=width)
        elif c.action == "skip":
            s.result("same", name, f"skipped: {consent.skip_words(c.detail)}", name_width=width)
        elif c.action == "done":
            s.result("same", name, f"done: {plain_text(c.detail, 600)}", name_width=width)
        if "restarted" in said:
            s.detail(said["restarted"])
        if "processes" in said:  # what a removal ended, or what a replaced job's earlier runs keep running
            s.detail(plain_text(said["processes"], 600))
        loaded += c.action in ("add", "update", "settings", "remove")
    for line in done:
        if line.startswith("launcher"):
            s.note(plain_text(line, 600))
    return loaded


def cmd_apply(args) -> int:
    _retired_settings()
    if getattr(args, "all", False):
        return cmd_apply_all(args)
    from vigil import consent

    project = _project(args)
    where = config.short(project.root)
    verbose = getattr(args, "verbose", False)
    # the gate: a person at a terminal, without --yes, is asked and loads what needs their word; an apply without a
    # terminal or with --yes holds it as the tick does, asks for nothing it cannot ask, and off a terminal applies only
    # where the folder's consent record covers it, removals and reloads included
    yes = getattr(args, "yes", False)
    verdict = gate.check("apply", folder=project.root, yes=yes)
    tty = verdict.person or verdict.by == gate.TERMINAL_YES  # a person on a terminal, with or without --yes
    person = verdict.person  # the person's own word: only it is asked, and only it loads what needs their yes
    # a launcher imports the vigil that wrote it: one from a git working tree runs that tree's uncommitted code at every
    # fire, so it takes the person's --from-checkout
    backend.FROM_CHECKOUT = backend.FROM_CHECKOUT or getattr(args, "from_checkout", False)
    tree = backend.checkout_of(backend.package_root())
    if tree and not backend.FROM_CHECKOUT:
        _fail(f"apply {where}", f"nothing applied; this vigil runs from the git working tree {tree}, and every launcher it "
              "writes would import that code at each fire", "apply with the installed vigil, or pass --from-checkout to mean it")
        return 1
    if not verdict:
        # off a terminal vigil does only what a record made there covers: a folder with no trust has none, --yes or not.
        # The plan is read (nothing written) only to name new code, which also waits for a person
        new = [c for c in applymod.plan(project, force=args.force, by_hand=False).changes if c.runs_new_code]
        said = (f"{applymod.ask_words(new)} and no terminal is here to ask; the tick does not apply this folder either, "
                "as it is not one of vigil's trusted folders; " if new else "")
        print(f"vigil: apply {where}: nothing applied; {said}{verdict.why}", file=sys.stderr)
        return 1
    judged = syncmod.heads_now([project.root]) if person else None  # the commit read first: the plan and the pull are judged after it
    plan = applymod.plan(project, force=args.force, by_hand=person, check_owner=True)
    if person and any(c.kept for c in plan.conflicts) and _ask_kept(project, plan, where):
        plan = applymod.plan(project, force=args.force, by_hand=True, check_owner=True)
    beyond = [c.forced for c in plan.changes if c.forced]
    if beyond and not tty:
        # off a terminal --force resolves only what the folder's own job file covers: a job recorded for another folder
        # is that folder's consent, and a cwd outside the repo is beyond this one's; both are the person's --force
        print(f"vigil: apply {where}: nothing applied; off a terminal --force does not reach {'; '.join(beyond)}: the "
              f"person runs `vigil apply --force` in {where} on a terminal ({config.NOT_A_TERMINAL})", file=sys.stderr)
        return 1
    note = backend.source_note(backend.package_root())

    def screen(v: bool, asking: str | None = None) -> consent.Screen:
        s = consent.Screen()
        s.title("vigil", f"apply {where}")
        if asking is not None:  # what a yes takes leads the screen: the files, then the jobs
            if pulled:
                _pulled_section(s, pulled, v)
            if own_files:
                _file_section(s, syncmod.CHANGED_HEADING, own_files, v, own=True)
        if not plan.changes:
            s.more("no jobs")
        _plan_rows(s, plan, project.name, v or bool(plan.conflicts))
        if v:
            s.line()
            s.note(*([f"launchers: each {note}"] if note else []), f"job file {project.file}", f"config {config.path()}")
        if asking is None:
            s.line()
            return s
        ranked = _apply_marks(asked, [where], f"vigil apply -v")
        if pulled:
            ranked = _pulled_ranked(ranked, folder_jobs, "vigil apply -v")
        from vigil import setup as setupmod

        setupmod.caution(s, ranked, "vigil apply -v", v)
        if changed := _changed_code(asked, {(c.project, c.job) for c in asked if c.job in own_jobs}):
            s.note(consent_plain(changed))
            s.line()
        if v and pull:
            s.note(consent_plain(pull))
            s.line()
        _yes_no(s, [c.job for c in folder_jobs] if pulled else None, own_jobs)
        s.ask(asking + consent.question_tail(ranked) + "?")
        return s

    if plan.conflicts:
        screen(True).show()
        sys.stdout.flush()
        if any(c.held for c in plan.conflicts):
            _fail(f"apply {where}", "nothing applied; the jobs held above are the person's yes: they type `vigil apply` on a "
                  f"terminal, without --yes ({config.NOT_A_TERMINAL})")
        else:
            _fail(f"apply {where}", "nothing applied; resolve the conflicts above or pass --force")
        return 1
    # `vigil once` passes the entry typed at this terminal; off one, a session typed it, and it asks like any other
    asked = [c for c in plan.changes if c.runs_new_code and not (tty and c.job == getattr(args, "yes_for", None))]
    # a by-hand plan skips `scoped`, so the pull is judged here: the person is shown it (it names the files) and the yes
    # takes it, also when nothing runs new code; the head is recorded past it only by that yes (`execute(person=...)`)
    folder_jobs = [c for c in plan.changes if c.action != "remove" and not c.detail.startswith("builtin")]
    pull = syncmod.pulled_hold(project.root) if person else None
    pulled = (syncmod.pulled_detail(project.root) or {"how": "pull", "files": [], "unknown": None}) if pull else None
    # a job's own changed program, shown file by file where no tick follows the folder's commits (where one does, a
    # committed change is the tick's to record)
    own_files, own_jobs = (_own_code(asked, pulled) if person and not syncmod.picks(project.root)
                           else ([], []))
    if (asked or pull) and person:
        n = sum(1 for c in plan.changes if c.action in ("add", "update", "settings", "remove"))
        words = f"Load {n} job{'s' if n != 1 else ''} in {where}" if n else f"Take the pulled change in {where}"
        if not _ask_screen(lambda v: screen(v or verbose, words), "apply", str(project.root), n):
            _fail(f"apply {where}", "nothing applied")
            return 1
    else:
        # the plan is shown before anything is written or loaded: a job with run_at_load, keepalive or a near one-off
        # time fires as soon as launchd has it, so the line must be read first
        screen(verbose).show()
        sys.stdout.flush()
    if asked and not yes and not tty:
        if syncmod.tick_would_apply(project, plan, forced=args.force):
            every = syncmod.tick_every()
            _fail(f"apply {where}", "nothing applied here; this folder is trusted and the change is committed, so vigil's next "
                  f"tick (every {every}) applies it: nothing to do")
            return 1
        # say why the tick will not take it either, so nobody waits for a tick that never comes
        why_not_tick = ("" if syncmod.picks(project.root) else
                        "; the tick does not apply this folder either, as it is not one of vigil's trusted folders")
        _fail(f"apply {where}", f"nothing applied; {applymod.ask_words(asked)} and no terminal is here to ask{why_not_tick}",
              "say to the person what it installs and why, and on their yes run `vigil apply --yes`"
              if verdict.by in (gate.TRUSTED, gate.SCRIPTS) else
              f"say to the person what it installs and why; on their yes, `vigil trust {where} --yes` gives "
              "scripts-only trust off a terminal, and committed script jobs then follow")
        return 1
    done = applymod.execute(plan, person=person, judged=judged)
    if tty:
        config.backfill_trust(project.root, "apply")  # a folder trusted before vigil recorded it gets its record now
    if person:
        syncmod.release_folders([project.root])  # the person's apply ends a `vigil undo <folder>` hold
    rows = consent.Screen()
    loaded = _after_rows(rows, plan, done, project.name)
    s = consent.Screen()
    s.result("ok", where, f"{loaded} change{'s' if loaded != 1 else ''} loaded" if loaded else "up to date")
    s.ops += rows.ops
    if verbose:
        for line in done:
            s.detail(consent_plain(line))
    tightened = applymod.tighten_plists()
    if tightened:
        s.note(f"made {tightened} installed plist(s) private (0600); vigil before 0.4.0 wrote them readable by everyone")
    s.line()
    s.show()
    return 0


def cmd_apply_all(args) -> int:
    """`vigil apply --all`: every folder with a job installed on this Mac, each planned as `vigil apply` there would
    plan it, one combined plan grouped by folder and one question. A folder that refuses (a conflict, a held job, a job
    file that is gone or does not load, new code off a terminal, with --yes or without) is named and skipped; the others apply,
    and the exit code is 1 when any refused. vigil's own jobs come with every folder's plan: they show and apply once."""
    from vigil import consent

    if args.file or args.force:
        _fail("apply --all", "--all takes neither --file nor --force", "apply such a folder on its own")
        return 2
    from vigil.jobfile import JOB_FILE

    verbose = getattr(args, "verbose", False)
    yes = getattr(args, "yes", False)
    tty = gate.at_terminal()  # a person on a terminal, with or without --yes; each folder asks the gate below
    person = gate.person(yes)
    backend.FROM_CHECKOUT = backend.FROM_CHECKOUT or getattr(args, "from_checkout", False)
    tree = backend.checkout_of(backend.package_root())
    if tree and not backend.FROM_CHECKOUT:
        _fail("apply --all", f"nothing applied; this vigil runs from the git working tree {tree}, and every launcher it "
              "writes would import that code at each fire", "apply with the installed vigil, or pass --from-checkout to mean it")
        return 1
    roots = sorted({s["root"] for s in state.installed_specs() if s.get("root") and not s.get("builtin")})
    if not roots:
        s = consent.Screen()
        s.title("vigil", "apply --all")
        s.more("no folder has a job installed on this Mac")
        s.line()
        s.show()
        return 0

    def own(c) -> bool:
        return c.detail.startswith("builtin")

    refused: list[tuple[str, str]] = []
    todo: list[tuple[str, applymod.Plan]] = []
    own_changes: dict[tuple[str, str], object] = {}
    asked: list = []
    judged: dict = {}  # each folder's commit as judged and shown: the yes records that, not HEAD at execute time
    pulled: list[tuple] = []  # (folder, hold, files) whose pulled change the yes would take (a by-hand plan skips `scoped`)
    pulled_jobs: dict[str, list] = {}  # folder -> the changes of its jobs, which a yes on its pull lets run
    own_code: dict[str, list[dict]] = {}  # folder -> the changed files of its jobs' programs
    own_jobs: list = []  # the changes (jobs) that run those files
    groups: list[tuple] = []  # (where, right, plan or None, refused sentence or None), in the order shown
    same: list[tuple[str, int]] = []
    for root in roots:
        where = config.short(root)
        try:
            project = load(Path(root) / JOB_FILE)
        except (JobFileError, ConfigError, OSError) as e:
            gone = not (Path(root) / JOB_FILE).exists()
            from vigil.termlook import visible

            groups.append((where, "refused", None, visible(str(e)[:300])))
            refused.append((where, "its job file is gone" if gone else "its job file was refused, for the reason above"))
            continue
        verdict = gate.check("apply", folder=root, yes=yes)  # what an apply here may do; judged below, per case
        if person:
            judged.update(syncmod.heads_now([root]))  # read before the plan and the pull are judged
        plan = applymod.plan(project, by_hand=person, check_owner=True)
        for c in plan.changes:
            if own(c):
                own_changes.setdefault((c.project, c.job), c)
        mine = applymod.Plan([c for c in plan.changes if not own(c)])
        mine.home = project.name
        pull = syncmod.pulled_hold(root) if person and not mine.conflicts else None
        if pull:
            pulled.append((where, pull, syncmod.pulled_detail(root) or {"how": "pull", "files": [], "unknown": None}))
            pulled_jobs[where] = [c for c in mine.changes if c.action != "remove"]
        if mine.conflicts:
            groups.append((where, "refused", mine, None))
            refused.append((where, "held for the person's `vigil apply` on a terminal, without --yes"
                            if any(c.held for c in mine.conflicts) else "a conflict: resolve it there, or pass --force there"))
            continue
        if all(c.action == "unchanged" for c in mine.changes):
            if pull:
                groups.append((where, "a pulled change", mine, None))
            else:
                same.append((where, len(mine.changes)))
            if verdict:  # a folder no consent covers gets nothing written off a terminal, not even its launchers
                todo.append((where, mine))  # an unchanged job still gets its launcher and full shas recorded, as apply does
            continue
        new_code = [c for c in mine.changes if c.runs_new_code]
        reloads = [c for c in mine.changes if c.action in ("add", "update", "remove")]
        if reloads and not tty and not new_code:
            # an add, update or remove loads, reloads or unloads a job: a stopped job in another folder stays stopped
            groups.append((where, "refused", mine, None))
            refused.append((where, "a job would be loaded, reloaded or removed: run `vigil apply` in that folder"))
            continue
        if new_code and not tty:
            # off a terminal --all records only what runs no new code, --yes or not: a session's yes vouches for the
            # folder it stands in, never for whatever waits in every other one
            groups.append((where, "refused", mine, None))
            if syncmod.tick_would_apply(project, mine):
                refused.append((where, "this folder is trusted and the change is committed, so vigil's next tick "
                                       "applies it: nothing to do"))
            else:
                refused.append((where, f"{applymod.ask_words(new_code)}: run `vigil apply --all` in a terminal tab"))
            continue
        if not verdict:
            groups.append((where, "refused", mine, None))
            refused.append((where, "no consent record covers it off a terminal: run `vigil apply --all` in a terminal tab"))
            continue
        asked += new_code
        if person and not syncmod.picks(root):  # as apply in the folder shows it
            detail = next((d for w, _p, d in pulled if w == where), None)
            files, jobs = _own_code(new_code, detail)
            if files:
                own_code[where] = files
                own_jobs += [c for c in new_code if c.job in jobs]
        n = len(new_code)
        groups.append((where, f"{n} need{'s' if n == 1 else ''} your yes" if n else "", mine, None))
        todo.append((where, mine))
    ours = applymod.Plan(list(own_changes.values()))
    ours.home = None
    if ours.conflicts:
        groups.append((OWN_JOBS_WORDS, "refused", ours, None))
        refused.append((OWN_JOBS_WORDS, "a builtin job's spec is unreadable: `vigil board connect`, `vigil fleet "
                                        "connect` or `vigil sync on` rewrites it"))
    elif not tty and any(c.action in ("add", "update", "remove") or c.runs_new_code for c in ours.changes):
        # vigil's own jobs (the tick, the feeds) are no exception: off a terminal --all loads, reloads and removes nothing
        groups.append((OWN_JOBS_WORDS, "refused", ours, None))
        refused.append((OWN_JOBS_WORDS, "a job would be loaded, reloaded or removed: run `vigil apply` in a folder "
                                        "or `vigil apply --all` in a terminal tab"))
    elif any(c.action != "unchanged" for c in ours.changes):
        groups.append((OWN_JOBS_WORDS, "", ours, None))
        todo.append((OWN_JOBS_WORDS, ours))
    else:
        todo.append((OWN_JOBS_WORDS, ours))  # unchanged, not shown: apply rewrites a launcher an older vigil wrote
    changing = [w for w, p in todo if any(c.action != "unchanged" for c in p.changes)]
    note = backend.source_note(backend.package_root())

    def screen(v: bool, asking: str | None = None) -> consent.Screen:
        s = consent.Screen()
        s.title("vigil", f"apply · {len(roots)} folder{'s' if len(roots) != 1 else ''}")
        if note and v:
            s.note(f"launchers: each {note}")
            s.line()
        for where, right, plan, error in groups:
            s.heading(where, right)
            for w, _pull, detail in pulled:  # what a yes takes leads the folder: its pulled files
                if w == where and asking is not None:
                    _pulled_section(s, detail, v)
            if where in own_code and asking is not None:
                _file_section(s, syncmod.CHANGED_HEADING, own_code[where], v, own=True)
            if plan is not None:
                _plan_rows(s, plan, getattr(plan, "home", None), v or bool(plan.conflicts))
            if error:
                s.row("bad", "jobs.toml", consent_plain(error))
                s.detail("nothing in this folder is applied until that is fixed")
            for w, pull, _detail in pulled:
                if w == where and (asking is None or v):
                    s.note(consent_plain(pull))
            s.line()
        if same:
            n = sum(k for _w, k in same)
            s.more(f"{', '.join(w for w, _k in same)}: unchanged, {n} job{'s' if n != 1 else ''}")
            s.line()
        if asking is None:
            return s
        ranked = _apply_marks(asked, [], "vigil apply --all -v")
        if pulled:
            ranked = _pulled_ranked(ranked, [c for cs in pulled_jobs.values() for c in cs], "vigil apply --all -v")
        from vigil import setup as setupmod

        if ranked:
            s.ops.pop()  # the caution block opens with its own blank line
            setupmod.caution(s, ranked, "vigil apply --all -v", v)
        if changed := _changed_code(asked, {(c.project, c.job) for c in own_jobs}):
            s.note(consent_plain(changed))
            s.line()
        if pulled:
            cs = [c for cs in pulled_jobs.values() for c in cs]
            _yes_no(s, [f"{c.project}/{c.job}" if len(pulled) > 1 else c.job for c in cs], [], len(pulled))
        elif own_jobs:
            many = len({c.project for c in own_jobs}) > 1
            _yes_no(s, None, [f"{c.project}/{c.job}" if many else c.job for c in own_jobs])
        s.ask(asking + consent.question_tail(ranked) + "?")
        return s

    if (changing or pulled) and person:
        folders = set(changing) | {w for w, _p, _d in pulled}
        n, k = len(folders), sum(1 for w, p in todo if w in folders for c in p.changes
                                 if c.action in ("add", "update", "settings", "remove"))
        words = (f"Load {'these ' if k != 1 else 'this '}{k} job{'s' if k != 1 else ''} in {n} folder{'s' if n != 1 else ''}" if k
                 else f"Take the pulled change{'s' if len(pulled) != 1 else ''} in {', '.join(w for w, _p, _d in pulled)}")
        if not _ask_screen(lambda v: screen(v or verbose, words), "apply", None, k):
            _fail("apply --all", "nothing applied")
            return 1
    else:
        screen(verbose).show()
        sys.stdout.flush()
    s = consent.Screen()
    loaded = 0
    for where, plan in todo:
        done = applymod.execute(plan, person=person, judged=judged)
        if any(c.action not in ("unchanged", "conflict") for c in plan.changes):
            rows = consent.Screen()
            k = _after_rows(rows, plan, done, getattr(plan, "home", None))
            s.result("ok", where, f"{k} change{'s' if k != 1 else ''} loaded")
            s.ops += rows.ops
            loaded += k
        else:
            for line in done:
                if line.startswith("launcher"):
                    s.note(consent_plain(line))
    if loaded:
        n = len(changing)
        s.more(f"{loaded} change{'s' if loaded != 1 else ''} loaded in {n} folder{'s' if n != 1 else ''}")
    else:
        s.more("nothing to load" + ("; the folders named below were not applied" if refused else ""))
    tightened = applymod.tighten_plists()
    if tightened:
        s.note(f"made {tightened} installed plist(s) private (0600); vigil before 0.4.0 wrote them readable by everyone")
    s.line()
    s.show()
    if refused:
        from vigil.termlook import Look

        sys.stdout.flush()
        look = Look(sys.stderr)
        for where, why in refused:
            look.error(consent_plain(f"{where} not applied: {why}"))
        look.line()
    return 1 if refused else 0


OWN_JOBS_WORDS = "vigil's own jobs"


def _print_plan(plan, verbose: bool) -> None:
    """`vigil diff`'s plan, as it was (diff moves to the suite's look in its own change); a job file's text is printed
    with its control characters made visible (`termlook.visible`)."""
    from vigil.termlook import visible

    if not plan.changes:
        print("no jobs")
    elif note := backend.source_note(backend.package_root()):
        print(f"launchers: each {note}")
    for c in plan.changes:
        if c.action == "unchanged" and c.detail == "builtin":
            continue  # vigil's own feeds are checked on every apply; they get a row only when something is to do
        print(visible(f"{c.action:9} {c.project}/{c.job}  {c.detail}".rstrip(), one_line=True))
        if verbose and c.plist_diff:
            print(visible("  " + c.plist_diff.replace("\n", "\n  ").rstrip()))


# a run that started in a background wake of the Mac and failed (runner.CAUSES "asleep"): state skipped, its own words
ASLEEP_LEGEND = ("the last run started while the Mac was in a background wake (asleep) and failed, so it counts as no "
                 "failure; a job that gets no run done turns late as before")

STATE_LEGEND = {
    "running": "a run is going now",
    "ok": "the last run succeeded and the next one isn't overdue",
    "failing": "the last run failed or timed out, or its wrapper died mid-run",
    "refused": "the next run is refused until your vigil apply (a changed script, a moved folder) or vigil trust (a folder without your consent); launchd still fires it, and only the first refusal is recorded",
    "late": "no run finished within the interval (or since the calendar time) plus the run's timeout",
    "stopped": "the last run was stopped with vigil stop",
    "skipped": "its precheck said there was nothing to do, so the last run did not start its work",
    "held": "due, but the profile's usage was over the job's limit (late only if launchd stops firing it); or the "
            "sync tick, which found a folder whose job file waits for your consent (vigil sync); or undone with vigil undo, "
            "until your vigil apply on a terminal",
    "waiting": "installed, hasn't run yet, not overdue",
    "done": "a one-off that has had its run",
    "failed": "a one-off that ran once and failed or timed out; it does not run again",
    "down": "a keepalive job that isn't running",
    "unloaded": "installed, but launchd doesn't have it: vigil apply",
    "unknown": "the scheduler gave no listing (launchctl list, systemctl --user list-units), so whether it has the job can't be said (a login session? the program on PATH?)",
    "unreadable": "its spec.json can't be read (-v says why); the other jobs are unaffected",
}


def _ago(iso: str | None, now) -> str:
    t = state.parse_iso(iso)
    if not t:
        return "-"
    secs = (now - t).total_seconds()
    return f"{format_duration(abs(secs))} ago" if secs >= 0 else f"in {format_duration(-secs)}"


def _leftover_lines(data: dict) -> list[str]:
    """Plain status: a script job with processes from earlier runs still running, one line each."""
    from vigil.leftovers import earlier

    out = []
    for j in data["jobs"]:
        old = earlier(j.get("leftovers"))
        if old:
            n = len(old)
            out.append(f"leftovers: {j['project']}/{j['job']}: {n} process{'es' if n != 1 else ''} from earlier runs "
                       f"still running (oldest {format_duration(max(i['age_s'] for i in old))}); vigil status -v lists them")
    return out


LEFTOVER_COMMAND_SHOWN = 80


def _leftover_detail(j: dict, data: dict) -> list[str]:
    """status -v: a script job's leftover processes, one line each, or why vigil cannot know them."""
    if j.get("kind") != "script":
        return []
    out = []
    for i in j.get("leftovers") or []:
        cmd = i["command"] if len(i["command"]) <= LEFTOVER_COMMAND_SHOWN else i["command"][:LEFTOVER_COMMAND_SHOWN - 3] + "..."
        out.append(f"  leftover pid {i['pid']}, {format_duration(i['age_s'])} old, {i['words']}: {cmd}")
    return out


def _scheduler_lines(data: dict) -> None:
    for note in (data.get("scheduler") or {}).get("notes") or []:
        print(f"{data['scheduler']['name']}: {note}")


def _protect_line() -> None:
    from vigil import protect

    words = protect.status_line()
    if words:
        print(f"protect: {words}")


def _own_code_lines(j: dict) -> list[str]:
    """A stopped job's own programs that changed since the last apply, one line each under their heading (only on
    this Mac's `vigil status`: the lines carry commit subjects and authors, which a board or note never does)."""
    from vigil.jobfile import changed_program_files

    spec = state.read_spec(j["project"], j["job"]) or {}
    changed = dict(changed_program_files(spec)) if spec.get("programs") and not spec.get("builtin") else {}
    if not changed:
        return []
    old = {f: sha for f, sha in spec["programs"].items() if f in changed}
    files = syncmod.own_code_entries(spec.get("root"), old, changed)
    where = config.short(spec["root"]) if spec.get("root") else "its folder"
    return syncmod.file_lines(f"{syncmod.CHANGED_HEADING} ({j['project']}/{j['job']})", files,
                              f"`vigil apply -v` in {where}", "  ", own=True)


def cmd_around(args) -> int:
    """`vigil status --around <time>`: the jobs that were running in that minute, to tell which of them a privacy
    dialog of "vigil jobs" came from."""
    try:
        when = statusmod.parse_around(args.around)
    except ValueError as e:
        print(f"vigil: {e}", file=sys.stderr)
        return 2
    data = statusmod.around(when, args.project)
    if args.json:
        json.dump(data, sys.stdout, indent=2)
        print()
        return 0
    head = f"running at {when.strftime('%Y-%m-%d %H:%M')}"
    if not data["jobs"]:
        print(f"{head}: no job of vigil's ran then")
    else:
        print(f"{head}:")
        for r in data["jobs"]:
            s = state.parse_iso(r["start"])
            e = state.parse_iso(r["end"]) if r["end"] else None
            span = f"{s.strftime('%H:%M:%S')}-{e.strftime('%H:%M:%S') if e else 'still running'}"
            res = "" if not r["end"] else f", {r['result'] or '?'}"
            trig = f", {r['trigger']}" if r.get("trigger") else ""
            mark = "" if r["what"] == "script" else f"  [{r['what']}]"
            print(f"  {r['project']}/{r['job']}  {span}{res}{trig}{mark}")
        if any(r["what"] != "script" for r in data["jobs"]):
            print("an agent or a kept session is a Claude session: it reads and searches files as its brief and "
                  "permissions allow, so it is the likelier source of a folder or volume prompt")
    if data["unrecorded"]:
        print(f"not told: {', '.join(data['unrecorded'])} keep no record of a run that went well")
    return 0


def _trust_unrecorded_lines(data: dict) -> list[str]:
    return [f"full trust, how it was given not recorded: {f}" for f in data.get("trust_unrecorded") or []]


def _not_adopted_lines(data: dict) -> None:
    """Once, after the upgrade or a lost record store: that the store was rebuilt, and what the move found in the state
    folder and did not take as the person's."""
    if data.get("rebuilt"):
        from vigil import termlook

        print(termlook.visible(config.rebuilt_words(data["rebuilt"]), one_line=True))
        config.clear_rebuilt()
    for line in data.get("not_adopted") or []:
        print(f"found in the state folder, not adopted: {line}")
    if data.get("not_adopted"):
        config.clear_not_adopted()


def cmd_status(args) -> int:
    if getattr(args, "around", None):
        return cmd_around(args)
    data = statusmod.collect(args.project, args.owner, leftovers=True)
    if args.json:
        json.dump(data, sys.stdout, indent=2)
        print()
        return 0
    now = state.parse_iso(data["generated_at"])
    for j in data["jobs"]:  # a job stopped until the person's apply comes before anything else
        if j.get("stopped"):
            print(j["stopped"])
            for line in _own_code_lines(j):
                print(line)
    rows = [("JOB", "KIND", "STATE", "SCHEDULE", "LAST RUN", "RESULT", "TOOK", "NEXT", "OWNER")]
    for j in data["jobs"]:
        running = j["state"] == "running"
        last = _ago(j["current_start"], now) + " (now)" if running else _ago(j["last_end"], now)
        nxt = _ago(j["next_run"], now) if j["next_run"] else "-"
        shown = (f"held: {j['undone']}" if j.get("undone") else j["stopped_by"] if j.get("stopped_by")
                 else statusmod.shown_state(j))
        if (j.get("processes") or 0) > 1:  # a job that is more than its one process says how many run
            shown += f", {j['processes']} processes"
        rows.append((f"{j['project']}/{j['job']}", j["kind"] or "-", shown,
                     j["schedule_text"] or "-", last,
                     j["result_text"] or "-", j["took_text"] or "-", nxt, j["owner"] or "-"))
    if len(rows) == 1:
        if args.owner:
            owners = sorted({s.get("owner") or "-" for s in state.installed_specs(args.project)})
            print(f"no jobs with an owner containing {args.owner!r}"
                  + (f"; owners here: {', '.join(owners)}" if owners else "; nothing is installed"))
        elif args.project:
            projects = sorted({s["project"] for s in state.installed_specs()})
            print(f"no jobs of project {args.project} on this machine"
                  + (f"; installed: {', '.join(projects)}" if projects else "; nothing is installed"))
        else:
            print("no jobs installed on this machine: in a project, `vigil init` writes an annotated vigil/jobs.toml "
                  "and `vigil apply` installs its jobs")
        _scheduler_lines(data)
        _protect_line()
        _not_adopted_lines(data)
        if args.verbose:
            for line in _trust_unrecorded_lines(data):
                print(line)
        return 0
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    for r in rows:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip())
    seen = sorted({j["state"] for j in data["jobs"]}, key=list(STATE_LEGEND).index)
    legend = []
    for st in seen:
        slept = [statusmod.asleep(j) for j in data["jobs"] if j["state"] == st]
        if any(slept):
            legend.append(f"skipped: {ASLEEP_LEGEND}")
        if not all(slept):
            legend.append(f"{statusmod.SHOWN.get(st, st)}: {STATE_LEGEND[st]}")
    print("\n" + "; ".join(legend))
    for j in data["jobs"]:  # shown once: a protected job's script hash taken from the commit after an upgrade
        if j.get("recorded"):
            print(f"note: {j['project']}/{j['job']}: {j['recorded']}")
            statusmod.mark_recorded_shown(j["project"], j["job"])
    for j in data["jobs"]:  # an unattended job whose folder drifted since apply: what its next run does, how to approve
        if j.get("drift") and not j.get("stopped"):  # a stopped job's item was printed first
            print(f"drift: {j['project']}/{j['job']}: {j['drift']}")
    for j in data["jobs"]:  # why the last run failed, in vigil's own words, when vigil knows it
        if j.get("cause") and (j["state"] in ("failing", "failed") or statusmod.asleep(j)):
            print(f"cause: {j['project']}/{j['job']}: {j['cause']}")
    for line in _leftover_lines(data):  # processes earlier runs left running, out of reach of the group kill (vigil stop ends them)
        print(line)
    for j in data["jobs"]:  # a launcher an older vigil wrote (without the no-site flag, say): apply rewrites it
        if j.get("launcher"):
            print(f"launcher: {j['project']}/{j['job']}: {j['launcher']}")
    shapes: dict[str, list[str]] = {}  # Claude's own files of a shape vigil does not read: once per file, with its jobs
    for j in data["jobs"]:
        for note in j.get("claude_files") or []:
            shapes.setdefault(note, []).append(f"{j['project']}/{j['job']}")
    for note, names in shapes.items():
        print(f"claude: {note} ({', '.join(names[:3])}{f' and {len(names) - 3} more' if len(names) > 3 else ''}); "
              "what vigil reads from it cannot be told")
    from vigil import board

    split = board.failures(data["jobs"], data.get("sync"))
    folders = board.apply_folders(split)
    if len(folders) > 1:  # one command for them all, not a path each (the stopped lines above name the folders)
        print(f"approval: {board.all_folders_words(len(folders))}")
    sync = data.get("sync") or {}
    if sync.get("on") and not args.project and not args.owner:
        from vigil.sync import attention

        trouble = attention(sync.get("report"))
        if sync.get("sync_healthy") is False:  # the tick itself is not getting through: nothing is applied
            from vigil.sync import unhealthy_words

            print("sync: " + unhealthy_words({"failing_runs": sync["sync_failing_runs"], "last_ok": sync.get("sync_last_ok"),
                                              "last_result": sync.get("sync_last_result")}))
        else:
            from vigil.termlook import visible

            print(visible("sync: on; " + ("; ".join(f"{t['label']} {t['detail']}" for t in trouble) if trouble
                                          else "every consented folder's job file is applied as committed (vigil sync lists them)"),
                          one_line=True))
        for f in (sync.get("report") or {}).get("folders") or []:  # a held pull: the files the person would approve
            for line in syncmod.pulled_lines(f, "  ", named=True):
                print(line)
    if not args.project and not args.owner:
        fresh = syncmod.unseen()  # the board's window: the unusual rows not yet shown
        for line in syncmod.lookback_lines(fresh=fresh):  # what the tick applied in the last day, those rows in words
            print(line)
        sys.stdout.flush()
        if fresh and config.person_at_terminal() and sys.stdout.isatty():
            syncmod.mark_seen(fresh[-1]["line"])  # a person saw them printed: the board drops its line
    _scheduler_lines(data)
    if not args.project and not args.owner:
        from vigil import holds

        line = holds.words(data.get("holds"))
        if line:
            print(line)
    _protect_line()
    _not_adopted_lines(data)
    if args.verbose:
        for line in _trust_unrecorded_lines(data):
            print(line)
        for line in statusmod.quiet_lines(data["jobs"]):  # an older vigil's records: the jobs run as they are
            print(line)
        from vigil.termlook import visible  # the heartbeat's fields are the job's own writing: no control sequence shows raw

        for j in data["jobs"]:
            print(f"\n{j['project']}/{j['job']}: {j['why'] or '-'}")
            if j.get("file"):
                print(f"  from {j['file']}")
            elif j.get("root"):
                print(f"  installed by a vigil command, not from a job file (state in {j['root']})")
            if j.get("interpreter"):
                from vigil.interp import SETTINGS, kind_of

                ip = j["interpreter"]
                via = f" (launched as {ip['path']})" if ip["real"] != ip["path"] else ""
                kind = kind_of(ip["real"])
                if kind == "granted":
                    print(f"  runs as {ip['real']}: vigil's granted interpreter, the one to allow under {SETTINGS}")
                elif kind == "jobs":
                    print(f"  runs as {ip['real']}: vigil's interpreter without grants, in the app \"vigil jobs\" "
                          "(org.vigil.jobs), the name a privacy dialog shows (protected = true moves a job to the "
                          "granted one, own_identity = true to an app of its own)")
                elif kind == "own":
                    print(f"  runs as {ip['real']}: its own app (own_identity = true), the name a privacy dialog "
                          "shows; never granted anything by vigil")
                elif kind == "plain":
                    print(f"  runs as {ip['real']}: vigil's interpreter without grants (protected = true moves a job to the granted one)")
                elif backend.name() == "launchd":
                    print(f"  runs as {ip['real']}{via}: macOS grants folder and disk access per program; `vigil python install` "
                          "gives vigil interpreters of its own, so a grant never goes to this shared one")
                else:
                    print(f"  runs as {ip['real']}{via}")
            if j.get("priority") == "standard":
                print("  priority standard: launchd runs it at full CPU and disk speed on the performance cores "
                      "(the default, background, throttles it)")
            if j.get("launcher_source"):
                print(f"  its launcher {j['launcher_source']}")
            if j.get("unhashed"):
                print(f"  {j['unhashed']}")
            if j.get("error"):
                print(f"  {j['error']}")
            if j.get("last_error") and j.get("last_result") != "ok":
                which = "previous run" if j["state"] == "running" else "last run"
                print(f"  {which} {visible(j['last_result'], one_line=True)}: {visible(j['last_error'], one_line=True)}")
            if j.get("brief_changed"):
                print(f"  brief changed since apply: the next run reads it as it is now; `vigil apply` records it")
            if j.get("add_dirs"):
                print(f"  its session also works in {', '.join(j['add_dirs'])}: the job's own repo (brief, settings, reports)")
            if j.get("channels"):
                print(f"  its session loads {applymod.channel_words(j['channels'])}")
            if j.get("confinement"):
                print(f"  confined to its folder: {j['confinement']['words']} (vigil passes "
                      f"{', '.join(j['confinement']['passes'])})")
            if j["session_id"]:
                words = j.get("session_text") or j["agent_state"] or "state unknown"
                if j["state"] == "running":
                    print(f"  session {j['session_id']} on profile {j['profile']}: {words}; claude attach {j['session_id']}")
                else:
                    ended = state.parse_iso(j["last_end"])
                    when = ended.strftime("%H:%M") if ended else "?"
                    print(f"  session {j['session_id']} on profile {j['profile']} ended {when} (it was {words}); "
                          f"its conversation: claude attach {j['session_id']}")
            if j.get("last_tokens_error"):
                print(f"  last run's tokens unknown: {visible(j['last_tokens_error'], one_line=True)}")
            for line in _leftover_detail(j, data):
                print(line)
            if j["late_since"]:
                print(f"  late since {j['late_since']}")
            if j["last_log"]:
                print(f"  last log {visible(j['last_log'], one_line=True)}")
        seen = data.get("leftovers") or {}
        if seen and not seen.get("known") and any(j.get("kind") == "script" for j in data["jobs"]):
            print(f"\nprocesses earlier runs left running: {seen.get('why')}")
        if not args.project and not args.owner:
            stray = state.unclaimed_dirs()
            if stray:
                print(f"\n{len(stray)} state director{'ies belong' if len(stray) != 1 else 'y belongs'} to no installed "
                      f"job: {', '.join(str(d) for d in stray)}; `vigil cost` skips them; remove them by hand")
    return 0


def cmd_cost(args) -> int:
    import datetime as dt
    from vigil import cost

    until = state.now()
    if args.since:
        since = dt.datetime.fromisoformat(args.since)
        since = since if since.tzinfo else since.astimezone()
    else:
        since = until - dt.timedelta(days=args.days)
    data = cost.summarize(cost.read_runs(since, args.project), since, until, with_runs=args.runs)
    if args.json:
        json.dump(data, sys.stdout, indent=2)
        print()
        return 0
    print(f"vigil runs from {data['since']} to {data['until']}")
    if not data["jobs"]:
        print("no runs in this period")
        return 0
    rows = [("JOB", "RUNS", "SKIPPED", "FAILED", "STOPPED", "TIME", "INPUT", "OUTPUT", "CACHE READ", "CACHE WRITE")]
    for j in [*data["jobs"], {**data["total"], "project": "", "job": "TOTAL"}]:
        t = j["tokens"]
        name = f"{j['project']}/{j['job']}" if j["project"] else j["job"]
        q = "?" if j.get("tokens_unknown") else ""  # a floor: some runs gave no count
        rows.append((name, str(j["runs"]), str(j["skipped"]), str(j["failed"]), str(j.get("stopped", 0)),
                     format_duration(j["work_s"]),
                     cost.fmt_tokens(t["input"]) + q, cost.fmt_tokens(t["output"]) + q,
                     cost.fmt_tokens(t["cache_read"]) + q, cost.fmt_tokens(t["cache_write"]) + q))
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    for r in rows:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip())
    if data["total"].get("tokens_unknown"):
        n = data["total"]["tokens_unknown"]
        print(f"\n?: a floor; {n} agent run{'s' if n != 1 else ''} gave no token count (transcript missing or "
              "unreadable; `vigil status -v` names it)")
    if args.runs and data.get("runs"):
        print("\nEach run (WORK is the work, TOTAL the whole run with its linger):")
        rows = [("START", "JOB", "TRIGGER", "RESULT", "WORK", "TOTAL", "OUTPUT")]
        for r in data["runs"]:
            t = r["tokens"] or {}
            rows.append(((r["start"] or "?")[:16].replace("T", " "), f"{r['project']}/{r['job']}", r["trigger"] or "?",
                         r["result"] or "?", format_duration(r["work_s"]), format_duration(r["duration_s"] or 0),
                         (cost.fmt_tokens(t["output"]) if t else "?" if r["tokens_unknown"] else "-")))
        widths = [max(len(x[i]) for x in rows) for i in range(len(rows[0]))]
        for x in rows:
            print("  ".join(c.ljust(w) for c, w in zip(x, widths)).rstrip())
    print(f"\n{data['note']}")
    return 0


def cmd_run(args) -> int:
    spec = _resolve_spec(args.job, args.file)
    name = f"{spec['project']}/{spec['job']}"
    before = state.read_heartbeat(spec["project"], spec["job"])
    # before the gate reads its folders: the spec vigil wrote, or nothing runs (`runner.installed_refusal`)
    unrecorded = runner.installed_refusal(spec)
    if unrecorded:
        trigger = "manual" if gate.person() else "session"
        code = runner._refuse(spec, trigger, unrecorded, needs="apply", hold="held_change")
    else:
        verdict = gate.check("run", spec=spec)
        if not verdict:
            print(f"vigil: run {name}: not run; {verdict.why}", file=sys.stderr)
            return 1
        # typed on a terminal it runs as typed; off one, a session asked for it, and it runs as a fire does: committed
        # instructions only, its precheck and its time kept
        trigger, who = (("manual", "person") if verdict.by in (gate.TERMINAL, gate.TERMINAL_YES)
                        else ("session", "session"))
        from vigil import agent, wake

        if agent.kept(spec) and runner.live_wrapper(before) and wake.request_wake(spec["project"], spec["job"], who):
            # its wrapper waits asleep and holds the job: it starts the session on this request
            print(f"{spec['project']}/{spec['job']}: woken; its session starts in a few seconds: "
                  f"{agent.attach_command(spec)}")
            return 0
        code = runner.run_job(spec, trigger)
    hb = state.read_heartbeat(spec["project"], spec["job"])
    if hb.get("last_log") and hb.get("last_log") != before.get("last_log") and hb.get("last_trigger") == trigger:
        print(f"{name}: {hb.get('last_result')} (exit {hb.get('last_exit')}, "
              f"{format_duration(hb.get('last_duration_s'))})  log {hb.get('last_log')}")
    elif runner.live_wrapper(hb):
        print(f"{name}: already running, skipped")
    else:  # it did not run and nothing runs: say why, not "already running" (an unknown kind, a one-off done)
        print(f"{name}: not run: {hb.get('last_error') or 'see the lines above'}")
    return code


def cmd_once(args) -> int:
    """Write a one-off job entry into the project's job file and apply it."""
    import json as _json

    from vigil.jobfile import JOB_FILE, this_host
    from vigil.schedule import parse_once_at

    path = Path(args.file) if args.file else find_job_file()
    project = load(path)
    when = parse_once_at(args.at)
    if when <= state.now():
        raise SystemExit(f"vigil: {args.at} has passed")
    if bool(args.run) == bool(args.agent):
        raise SystemExit("vigil: name what runs: --run <command>, or --agent with --brief <file>")
    if args.agent and not args.brief:
        raise SystemExit("vigil: an agent one-off takes --brief <file>, a file in the repository")
    name = args.name or "once-" + when.strftime("%Y%m%d-%H%M")
    if not is_job_ref(project.name, name):
        raise SystemExit(f"vigil: {name}: not a job name")
    if any(j.name == name for j in project.jobs):
        raise SystemExit(f"vigil: {path} already has a job {name}; pass --name")
    owner = args.owner or (f"role:{args.role}" if args.role else None)
    if not owner:
        raise SystemExit("vigil: pass --owner (or --role, which owns the job then)")
    why = args.why or (f"one-off: {args.brief}" if args.agent else f"one-off: {args.run}")
    fields: list[tuple[str, object]] = [("kind", "agent" if args.agent else "script")]
    if args.run:
        fields.append(("run", args.run))
    if args.agent and not args.permission:
        args.permission = "acceptEdits"
    for key in ("brief", "profile", "model", "permission", "role"):
        if getattr(args, key):
            fields.append((key, getattr(args, key)))
    # host defaults to the platform, not this machine's name: the entry lands in a tracked file
    fields += [("once", True), ("at", when.strftime("%Y-%m-%d %H:%M")), ("host", args.host or "mac"),
               ("owner", owner), ("why", why)]
    if args.timeout:
        fields.append(("timeout", args.timeout))
    entry = f"\n[job.{name}]\n" + "".join(
        f"{k} = {'true' if v is True else _json.dumps(v)}\n" for k, v in fields)
    text = path.read_text()
    print(f"adding to {path.relative_to(Path.cwd()) if path.is_relative_to(Path.cwd()) else path}:")
    print(entry.rstrip("\n").replace("\n", "\n  ") + "\n")
    path.write_text(text + ("" if text.endswith("\n") or not text else "\n") + entry)
    try:
        load(path)
    except (JobFileError, ScheduleError):
        path.write_text(text)
        raise
    print(f"wrote job {name}")
    if args.no_apply:
        print("not applied (--no-apply); run `vigil apply` to install it")
        return 0
    args.yes_for = name  # the entry was typed by the person at this terminal; anything else in the file still asks
    return cmd_apply(args)


def cmd_board(args) -> int:
    return _board_cmd(args, "board")


def cmd_fleet(args) -> int:
    return _board_cmd(args, "fleet")


def cmd_python(args) -> int:
    """`vigil python`: the interpreters macOS sees running the jobs, vigil's own two copies."""
    from vigil import interp

    if backend.name() != "launchd":
        print("vigil python: not needed on Linux: it has no Full Disk Access or privacy grants to give a program, so "
              "every job, protected = true or not, runs on the interpreter vigil runs with")
        return 0
    if args.python_cmd == "install":
        gate.check("own")  # vigil's own files: no folder's word, installed anywhere (docs/consent-gate.md)
    if args.python_cmd == "remove" and not (verdict := gate.check("python remove")):
        print(f"vigil: python remove: nothing removed; {verdict.why}", file=sys.stderr)
        return 1
    if args.python_cmd == "install":
        for line in interp.install():
            print(line)
        return 0
    if args.python_cmd == "remove":
        print(interp.remove())
        return 0
    for line in interp.lines():
        print(line)
    return 0


def _fail_long(what: str, e: Exception) -> None:
    """An error whose sentence carries the screen a person must be told (the not-a-terminal refusal): the sentence as
    the error, the screen under it."""
    first, _, rest = str(e).partition("\n")
    _fail(what, first)
    if rest:
        print(rest, file=sys.stderr)


def cmd_paths(args) -> int:
    """`vigil paths <folder>`: the files a folder's jobs run, read-only."""
    from vigil import paths as pathsmod

    try:
        found = pathsmod.folder_paths(Path(args.folder))
    except (pathsmod.PathsError, config.ConfigError) as e:
        print(f"vigil: paths {config.short(Path(config.expand(args.folder)).resolve())}: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(found))
    else:
        pathsmod.screen(found).show()
    return 0


def cmd_setup(args) -> int:
    """`vigil setup`: once per machine, the person's command."""
    from vigil import setup as setupmod

    try:
        for line in setupmod.setup(Path(args.code) if args.code else None, yes=args.yes, plugin=not args.no_plugin,
                                   trust_dirs=[Path(d) for d in args.trust or []], verbose=args.verbose):
            print(line)
    except (setupmod.SetupError, config.ConfigError) as e:
        _fail_long("setup", e)
        return 1
    return 0


def cmd_trust(args) -> int:
    """`vigil trust <folder>`: the one consent command, also how a tool registers a job it ships."""
    from vigil import setup as setupmod

    if args.list:
        if args.folder or args.yes or args.print or args.scripts or args.widen:
            print("vigil: trust --list takes no folder and no other flag: it lists every folder vigil follows",
                  file=sys.stderr)
            return 1
        try:
            setupmod.trust_list().show()
        except config.ConfigError as e:
            _fail_long("trust --list", e)
            return 1
        return 0
    if args.widen:
        if args.folder or args.yes or args.print or args.scripts:
            print("vigil: trust --widen takes no folder and no other flag: it asks about every --scripts folder",
                  file=sys.stderr)
            return 1
        try:
            setupmod.trust_widen().show()
        except (setupmod.SetupError, config.ConfigError) as e:
            _fail_long("trust --widen", e)
            return 1
        return 0
    if not args.folder:
        print("vigil: trust needs a folder (or --list, or --widen)", file=sys.stderr)
        return 1
    try:
        shown = setupmod.trust(Path(args.folder), yes=args.yes, print_only=args.print, scripts=args.scripts,
                               verbose=args.verbose)
    except (setupmod.SetupError, config.ConfigError) as e:
        _fail_long(f"trust {config.short(Path(config.expand(args.folder)).resolve())}", e)
        return 1
    if hasattr(shown, "show"):
        shown.show()
    else:
        print("\n".join(shown))
    return 0


def cmd_protect(args) -> int:
    """`vigil protect [--claude-settings] [--print | off]`: the managed-settings drop-in that denies sessions' edits to vigil's config (and, with the flag, Claude's settings)."""
    from vigil import protect

    try:
        if args.print:
            lines = protect.print_plan(args.claude_settings, both=not args.claude_settings)
        elif args.protect_cmd == "off":
            lines = protect.remove()
        else:
            lines = protect.install(claude_settings=args.claude_settings)
    except protect.ProtectError as e:
        print(f"vigil: {e}", file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    return 0


def cmd_sync(args) -> int:
    """`vigil sync`: the tick that applies committed job files in consented folders by itself."""
    from vigil import sync

    if args.sync_cmd == "on":
        gate.check("own")  # vigil's own job: no folder's word, installed anywhere (docs/consent-gate.md)
    if args.sync_cmd == "off" and not (verdict := gate.check("sync off")):
        print(f"vigil: sync off: nothing removed; {verdict.why}", file=sys.stderr)
        return 1
    if args.sync_cmd == "on":
        from vigil.schedule import parse_duration

        for line in sync.on(parse_duration(args.every) if args.every else None):
            print(line)
        return 0
    if args.sync_cmd == "off":
        print(sync.off())
        return 0
    if args.sync_cmd == "run":
        report = sync.run_once()
        for line in sync.lines(report, sync.connected()):
            print(line)
        # a folder that waits for consent is the person's to decide, not a failed pass: status shows the tick held
        return 0 if all(f["state"] in ("applied", "unchanged", "uncommitted", "held", "new", "no longer consented") for f in report["folders"]) else 1
    for line in sync.lines(sync.last_report(), sync.connected()):
        print(line)
    return 0


def _board_cmd(args, kind: str) -> int:
    """`vigil board …` and `vigil fleet …`: the same four verbs for vigil's two boards in vinea."""
    from vigil import board

    job = board.KINDS[kind]["job"]
    if args.board_cmd in ("connect", "disconnect"):
        gate.check("own")  # vigil's own job: no folder's word, installed anywhere (docs/consent-gate.md)
    if args.board_cmd == "connect":
        board_id = args.board or board.default_board_id(kind)
        from vigil.schedule import parse_duration

        every = parse_duration(args.every) if args.every else None
        for line in board.connect(board_id, every, getattr(args, "ask_to", None), kind):
            print(line)
        return 0
    if args.board_cmd == "disconnect":
        print(board.disconnect(kind))
        return 0
    if args.board_cmd == "feed":
        spec = board.connected(kind)
        board_id = args.board or (spec or {}).get("board")
        if not board_id:
            raise SystemExit(f"vigil: no board: pass --board <owner>/<project>/<board>, or vigil {kind} connect first")
        print("fed " + ", ".join(board.feed(board_id, kind)))
        return 0
    spec = board.connected(kind)
    if not spec:
        print(f"not connected: `vigil {kind} connect` applies the board to vinea as {board.default_board_id(kind)} "
              "and installs the feed job")
        return 0
    hb = state.read_heartbeat(board.PROJECT, job)
    print(f"board {spec['board']}, fed by {board.PROJECT}/{job} every "
          f"{format_duration(spec['schedule']['every_s'])}; last feed {hb.get('last_result') or 'none yet'}"
          + (f" at {hb['last_end']}" if hb.get("last_end") else ""))
    print(f"open it: vinea open {spec['board']}  (vinea://board/{spec['board']})")
    return 0


def cmd_internal_run(args) -> int:
    """What a launchd agent runs. Only a job folder inside vigil's own state directory whose spec, written there by
    apply, is that job's: a path, `..`, or a
    spec.json written anywhere else is no job."""
    label = f"vigil.{args.project}.{args.job}"
    root = os.path.realpath(state.state_root())
    where = os.path.realpath(state.job_dir(args.project, args.job)) if is_job_ref(args.project, args.job) else ""
    spec = state.read_spec(args.project, args.job) if where.startswith(root.rstrip(os.sep) + os.sep) else None
    if not spec:
        print(f"vigil: {args.project}/{args.job} is no installed job (no spec of {label} in vigil's state directory); "
              "was it removed?", file=sys.stderr)
        return 2
    # a press of Run now on vigil's board (press.py) runs as a fire does, not as a run typed at a terminal: committed
    # instructions only, the precheck too
    # a press of Run now starts the job's own launcher with VIGIL_TRIGGER=board in the environment (an argument would
    # put it on the command line, which `vigil stop` does not take for the job's)
    return runner.run_installed(spec, "board" if os.environ.get("VIGIL_TRIGGER") == "board" else "launchd")


def cmd_logs(args) -> int:
    spec = _resolve_spec(args.job, args.file)
    logdir = state.job_dir(spec["project"], spec["job"]) / "logs"
    logs = sorted(logdir.glob("*.log")) if logdir.is_dir() else []
    if not logs:
        print("no runs yet")
        return 0
    if args.list:
        for p in logs:
            print(p)
        return 0
    for p in logs[-args.n:]:
        if args.n > 1:
            print(f"==> {p} <==")
        sys.stdout.write(p.read_text(errors="replace"))
    return 0


def cmd_undo(args) -> int:
    """`vigil undo <job>`: the person stops and holds a job; `vigil undo <folder>` the folder and every job installed
    from it; a terminal `vigil apply` in its folder lifts it."""
    if not gate.check("undo"):
        print("vigil: vigil undo is the person's command: run it on a terminal "
              f"({config.NOT_A_TERMINAL})", file=sys.stderr)
        return 1
    folder = Path(config.expand(args.job))
    if ("/" in args.job or args.job in (".", "..")) and folder.is_dir():
        here = folder.resolve()
        installed = any(sp.get("root") and Path(config.expand(str(sp["root"]))).resolve() == here
                        for sp in state.installed_specs() if not sp.get("builtin"))
        try:
            followed = here in syncmod._roots()
        except ConfigError:
            followed = False
        if not followed and not installed:
            print(f"vigil: {config.short(folder)} is not a folder the tick follows or one a job was installed from",
                  file=sys.stderr)
            return 1
        for line in applymod.undo_folder(folder):
            print(line)
        return 0
    spec = _resolve_spec(args.job, args.file)
    try:
        for line in applymod.undo(spec):
            print(line)
    except RuntimeError as e:
        print(f"vigil: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_attach(args) -> int:
    """Join a kept session's terminal; the one interface other programs use. 0 on a detach, 3 when the session ended
    while attached; 1 with one line on stderr when there is no such job, it is not a kept session, or it is not held."""
    from vigil import agent, holder

    ref = args.job
    if "/" in ref:
        project, _, job = ref.partition("/")
        spec = state.read_spec(project, job) if is_job_ref(project, job) else None
    else:
        found = [s for s in state.installed_specs() if s.get("job") == ref]
        if len(found) > 1:
            raise SystemExit(f"vigil: {ref}: more than one installed job has this name; name it as "
                             + " or ".join(f"{s['project']}/{s['job']}" for s in found))
        spec = found[0] if found else None
    if not spec:
        raise SystemExit(f"vigil: {ref}: no such job installed on this machine")
    name = f"{spec['project']}/{spec['job']}"
    if not agent.kept(spec):
        raise SystemExit(f"vigil: {name} is not a kept session (an agent job with keepalive = true)")
    try:
        conn = holder.connect(holder.socket_path(spec["project"], spec["job"]))
    except OSError:
        from vigil import wake

        if wake.asleep_since(spec["project"], spec["job"]):
            raise SystemExit(f"vigil: {name} is asleep; `vigil run {name}` wakes it") from None
        raise SystemExit(f"vigil: {name} is not running; `vigil status {name}` says why") from None
    if not (os.isatty(0) and os.isatty(1)):
        conn.close()
        raise SystemExit(f"vigil: {name}: attach needs a terminal")
    print(f"vigil: attached to {name}; detach with {holder.DETACH_WORDS}", file=sys.stderr)
    code = holder.attach(conn)
    print(f"\r\nvigil: {'detached from' if code == holder.EXIT_DETACHED else 'the session ended:'} {name}",
          file=sys.stderr)
    return code


def cmd_oncall(args) -> int:
    from vigil import oncall

    if args.oncall_cmd == "list":
        return oncall.list_jobs(args.json)
    if args.oncall_cmd == "remove":
        return oncall.remove(args.name)  # asks the gate: off a terminal only a session added off one
    if args.oncall_cmd == "allow":
        if not args.list and not args.remove and not args.program:
            print("vigil: oncall allow: name the wake command (a program and its arguments), or pass --list or "
                  "--remove <program or command>", file=sys.stderr)
            return 2
        if (args.list or args.remove) and args.program:
            print("vigil: oncall allow: --list and --remove take no command after them", file=sys.stderr)
            return 2
        if args.cwd and (args.list or args.remove):
            print("vigil: oncall allow: --in names the folder of a command to allow; --list and --remove take every "
                  "folder", file=sys.stderr)
            return 2
        return oncall.allow(args.program, list_only=args.list, remove_program=args.remove, as_json=args.json,
                            args=args.args, cwd=args.cwd)
    try:
        return oncall.add(args.folder, args.name, args.brief, channels=args.channel, wake_check=args.wake_check,
                          mode=args.mode, profile=args.profile, sleep_after=args.sleep_after,
                          print_only=args.print_only, yes=args.yes)
    except oncall.OncallError as e:
        print(f"vigil: oncall add: {e}", file=sys.stderr)
        return 1


def cmd_stop(args) -> int:
    from vigil import stopping

    spec = _resolve_spec(args.job, args.file)
    name = f"{spec['project']}/{spec['job']}"
    verdict = gate.check("stop", spec=spec, leftovers=args.with_leftovers)
    if not verdict:
        print(f"vigil: stop {name}: nothing stopped; {verdict.why}", file=sys.stderr)
        return 1
    # what it does is said first, and done without a question: the person (or a session) asked for the stop
    print(f"{name}: " + stopping.stop(spec, tell=lambda line: print(f"{name}: {line}", flush=True),
                                      with_leftovers=args.with_leftovers, person=verdict.by != gate.SESSION_STOP))
    if verdict.by == gate.SESSION_STOP:  # named once in the look-back of `vigil status` and the board
        stopping.look_back(spec)
    return 0


def cmd_restart(args) -> int:
    """`vigil restart <job>`: a keepalive job onto its installed code again: its run's own process tree ends, the job
    stays installed and loaded, and launchd starts it within its restart delay. Grants nothing new, so it runs off a
    terminal too, wherever the installed job is the one vigil recorded (the gate)."""
    spec = _resolve_spec(args.job, args.file)
    name = f"{spec['project']}/{spec['job']}"
    if not runner.long_lived(spec["schedule"]):
        print(f"vigil: restart {name}: not a keepalive job; `vigil run {name}` starts a run now", file=sys.stderr)
        return 1
    stop = applymod.stop_of(spec)
    if stop:
        print(f"vigil: restart {name}: {applymod.stopped_words(stop, name)}; {applymod.start_words(stop, name)} "
              "loads it again", file=sys.stderr)
        return 1
    verdict = gate.check("restart", spec=spec)
    if not verdict:
        print(f"vigil: restart {name}: nothing restarted; {verdict.why}", file=sys.stderr)
        return 1
    print(f"{name}: {runner.restart_job(spec)}")
    return 0


def cmd_start(args) -> int:
    """`vigil start <job>`: the counterpart of `vigil stop`: clears the stop and loads the installed job again, when it
    is the one vigil recorded. Off a terminal only a stop a session made (the gate)."""
    spec = _resolve_spec(args.job, args.file)
    name = f"{spec['project']}/{spec['job']}"
    verdict = gate.check("start", spec=spec)
    if not verdict:
        print(f"vigil: start {name}: not started; {verdict.why}", file=sys.stderr)
        return 1
    changed = _job_file_changed(spec)
    config.clear_stopped(name)
    backend.load(spec["label"])
    print(f"{name}: loaded again, as installed" + (f"; {changed}" if changed else ""))
    return 0


def _job_file_changed(spec: dict) -> str | None:
    """Whether the job file's entry differs from the installed job, in words with what records it; None when not."""
    from vigil.jobfile import JOB_FILE

    root = spec.get("root")
    if spec.get("builtin") or not root:
        return None
    try:
        project = load(Path(root) / JOB_FILE)
        job = next((j for j in project.jobs if j.name == spec["job"]), None)
    except (JobFileError, ConfigError, ScheduleError, OSError):
        return f"its job file in {root} does not load now; `vigil apply` there says why"
    if job is None:
        return f"its job file in {root} no longer names it; `vigil apply` there removes it"
    if backend.render(job.to_spec()) != backend.read_installed(spec["label"]) or applymod.changed_keys(spec, job.to_spec()):
        return f"its job file changed since it was applied; `vigil apply` in {root} records the change"
    return None


def checkout_version(start: Path | None = None) -> str | None:
    """The version in a vigil checkout's pyproject.toml at or above the working directory, if any."""
    import tomllib

    here = (start or Path.cwd()).resolve()
    for d in [here, *here.parents]:
        pp = d / "pyproject.toml"
        if pp.is_file():
            try:
                data = tomllib.loads(pp.read_text())
            except (OSError, tomllib.TOMLDecodeError):
                return None
            proj = data.get("project") or {}
            return str(proj.get("version")) if proj.get("name") == "vigil" else None
    return None


def version_line() -> str:
    """What runs is the installed vigil, not the checkout: say so when they differ, so a forgotten reinstall shows.
    Run from a checkout that is not installed, it also loads every installed job's file with this version and names
    what the upgrade would refuse, so the reinstall is prepared before anything fails."""
    line = f"vigil {__version__}"
    co = checkout_version()
    if co and co != __version__:
        return line + f" is installed; this checkout is {co} and is not what runs (uv tool install --reinstall .)"
    installed = installed_version()
    if co and installed and installed != __version__:
        line += f" is this checkout; {installed} is installed and is what runs (uv tool install --reinstall .)"
        line += upgrade_check()
    return line


def installed_version() -> str | None:
    """The version of the installed `vigil` (on the job PATH), when it is not this very code."""
    import subprocess

    from vigil.jobfile import resolve_tool

    exe = resolve_tool("vigil")
    if not exe or Path(exe).resolve() == Path(sys.argv[0]).resolve():
        return None
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}  # the installed one, not this checkout again
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=20, env=env).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    words = out.split()
    return words[1] if len(words) > 1 and words[0] == "vigil" else None


def upgrade_check() -> str:
    """Every installed job's file loaded with this version: the files the upgrade would refuse, with the reason."""
    from vigil.jobfile import JOB_FILE

    roots = sorted({s["root"] for s in state.installed_specs() if s.get("root") and not s.get("builtin")})
    refused = []
    for root in roots:
        path = Path(root) / JOB_FILE
        if not path.is_file():
            continue
        try:
            load(path)
        except (JobFileError, ScheduleError) as e:
            from vigil.termlook import visible

            refused.append((path, visible(e)))
    if not refused:
        return f"\nafter the upgrade every installed job file still loads ({len(roots)} checked)"
    out = [f"\nafter the upgrade {len(refused)} of {len(roots)} installed job files would not load; fix them first:"]
    for path, why in refused:
        lines = [l.strip() for l in why.splitlines()[1:] if l.strip()] or [why.strip()]
        groups: dict[str, list[str]] = {}  # the same reason for several jobs is said once, with the jobs' names
        for l in lines:
            job, _, reason = l.partition(": ")
            name = job[4:] if job.startswith("job ") else job
            groups.setdefault(reason or l, []).append(name)
        out.append(f"  {path}:")
        for reason, jobs in groups.items():
            who = f"{len(jobs)} jobs ({', '.join(jobs)})" if len(jobs) > 1 else jobs[0]
            out.append(f"    {who}: {reason[:300]}")
    return "\n".join(out)


class _Help(argparse.HelpFormatter):
    """The help lists the commands a person uses: the hidden ones (an alias, the launcher's entry) stay out."""

    def _format_action(self, action):
        if isinstance(action, argparse._SubParsersAction):
            action._choices_actions = [a for a in action._choices_actions if a.help != argparse.SUPPRESS]
        return super()._format_action(action)


class _Version(argparse.Action):
    def __init__(self, option_strings, dest, **kw):
        super().__init__(option_strings, dest, nargs=0, **kw)

    def __call__(self, parser, namespace, values, option_string=None):
        print(version_line())
        parser.exit()


def build_parser() -> argparse.ArgumentParser:
    """vigil's command line: every subcommand, each in docs/consent-gate.md (ConsentGateTests checks it)."""
    ap = argparse.ArgumentParser(
        prog="vigil",
        formatter_class=_Help,
        description="Per-project background jobs on launchd (macOS) or systemd user units (Linux), with heartbeats: a project lists its jobs in "
                    "vigil/jobs.toml, apply installs them on this Mac, status says whether each is ok, failing or late.",
        epilog="Start here: `vigil init` writes an annotated vigil/jobs.toml in this project. "
               "Jobs run while the Mac is awake: launchd fires a missed time on wake, nothing runs while the Mac is off "
               "(Linux: see docs/linux.md in the vigil repository). "
               "AXOS (role) is optional: agent jobs run without it.",
    )
    ap.add_argument("--version", action=_Version, help="the installed version (and whether this checkout differs)")
    sub = ap.add_subparsers(dest="cmd", metavar="<command>")

    def with_file(p):
        p.add_argument("--file", "-f", help="job file (default: vigil/jobs.toml in this or a parent directory)")
        return p

    p = sub.add_parser("init", help="write an annotated vigil/jobs.toml to start from (every field commented)")
    p.add_argument("--print", action="store_true", help="print it instead")
    p.add_argument("--force", action="store_true", help="overwrite an existing file")
    p.set_defaults(fn=cmd_init)
    p = with_file(sub.add_parser("apply", help="install, update and load this project's jobs as launchd agents; "
                                               "a job that leaves the file is uninstalled on the next apply"))
    p.add_argument("--force", action="store_true", help="overwrite agents edited by hand")
    p.add_argument("--from-checkout", action="store_true",
                   help="this vigil runs from a git working tree: write launchers that import it anyway (a developer's try)")
    p.add_argument("--yes", action="store_true", help="the person said yes (on a terminal, or to the session in its own words): load jobs that would run new code without asking; never protected data, an unattended mode or Claude files that run commands")
    p.add_argument("--all", action="store_true", help="every folder with a job installed on this Mac, from any folder: one combined plan, one question; a folder that refuses is named and skipped")
    p.add_argument("-v", "--verbose", action="store_true", help="every detail: unchanged jobs, what each change installs, "
                                                                "the plist diffs, the job file and config paths")
    p.set_defaults(fn=cmd_apply)
    p = with_file(sub.add_parser("diff", help="show what apply would change"))
    p.add_argument("--force", action="store_true", help=argparse.SUPPRESS)
    p.set_defaults(fn=cmd_diff)
    for name in ("status",):
        p = sub.add_parser(name, help="every job installed on this machine and its state")
        p.add_argument("--json", action="store_true", help="machine-readable output (the one source for feeders)")
        p.add_argument("--project", help="only this project")
        p.add_argument("--owner", help="only jobs whose owner contains this text (human:ann, role:ann, ann)")
        p.add_argument("-v", "--verbose", action="store_true",
                       help="per job: why it exists, the job file it comes from, the session and profile, the "
                            "attach command, the last log")
        p.add_argument("--around", metavar="TIME",
                       help="the jobs that were running in that minute (HH:MM today, or an ISO time), from their run "
                            "records and the jobs up now; to tell which one a privacy dialog came from")
        p.set_defaults(fn=cmd_status)
    p = sub.add_parser("cost", help="what the runs cost: runs, time and tokens per job")
    p.add_argument("--week", action="store_true", help="the last 7 days (the default)")
    p.add_argument("--days", type=int, default=7, help="the last N days")
    p.add_argument("--since", help="from this date or ISO time instead")
    p.add_argument("--project", help="only this project")
    p.add_argument("--runs", action="store_true", help="also each run: when, how it ended, its work and its cost")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_cost)
    p = with_file(sub.add_parser("run", help="run a job now, through the same wrapper"))
    p.add_argument("job", help="job name, or project/job")
    p.set_defaults(fn=cmd_run)
    p = with_file(sub.add_parser("logs", help="show a job's latest run log"))
    p.add_argument("job", help="job name, or project/job")
    p.add_argument("-n", type=int, default=1, help="show the last N runs")
    p.add_argument("--list", action="store_true", help="list log files")
    p.set_defaults(fn=cmd_logs)
    p = with_file(sub.add_parser("stop", help="stop a job's current run and end the processes its runs started "
                                              "(found by their marker; a job that leaves them running lists them); a "
                                              "keepalive job is also unloaded, or launchd would restart it, and held: "
                                              "the tick leaves it stopped until `vigil apply` on a terminal"))
    p.add_argument("job", help="job name, or project/job")
    p.add_argument("--with-leftovers", action="store_true",
                   help="also end the processes its runs started outside the run's own tree (on a terminal only)")
    p.set_defaults(fn=cmd_stop)
    p = with_file(sub.add_parser("start", help="clear a `vigil stop` and load the installed job again; off a terminal "
                                               "only a stop a session made"))
    p.add_argument("job", help="job name, or project/job")
    p.set_defaults(fn=cmd_start)
    p = with_file(sub.add_parser("restart", help="a keepalive job onto its installed code again: end its run's own "
                                                 "process tree and let launchd start it; it stays installed"))
    p.add_argument("job", help="job name, or project/job")
    p.set_defaults(fn=cmd_restart)
    p = sub.add_parser("attach", help="join a kept session (an agent job with keepalive = true) on this terminal; "
                                      "Ctrl-\\ detaches and leaves it running",
                       description="Exits 0 on a detach and 3 when the session ended while attached; 1, with one line "
                                   "on stderr, when there is no such job, it is not a kept session, or it is not running.")
    p.add_argument("job", help="project/job, or a job name that only one installed project has")
    p.set_defaults(fn=cmd_attach)
    p = sub.add_parser("oncall", help="kept sessions in a folder of yours that vigil keeps in its own job file: "
                                      "nothing is written into the folder")
    osub = p.add_subparsers(dest="oncall_cmd", metavar="add|list|remove|allow", required=True)
    q = osub.add_parser("add", help="add an on-call session in <folder> and load it")
    q.add_argument("folder", help="the folder the session works in")
    q.add_argument("--name", required=True, help="the job's name (lowercase letters, digits, '-' and '_')")
    q.add_argument("--brief", required=True, help="what the session is on call for (the text, kept in vigil's folder)")
    q.add_argument("--channel", action="append", default=[], metavar="SPEC",
                   help="a development channel its session loads (repeatable)")
    q.add_argument("--wake-check", metavar="CMD", help="a command that exits 0 when messages wait, 1 when none; "
                                                      "the tick runs it while the session sleeps")
    q.add_argument("--mode", default="default", help="default, plan or acceptEdits")
    q.add_argument("--profile", help="the Claude profile it runs as")
    q.add_argument("--sleep-after", default="3d", metavar="DURATION",
                   help="end the session after this long without a new turn (0: never); default 3d")
    how = q.add_mutually_exclusive_group(required=False)
    how.add_argument("--print", dest="print_only", action="store_true", help="show what a yes keeps; change nothing")
    how.add_argument("--yes", action="store_true", help="refused: an on-call session is the person's yes on a "
                                                          "terminal; the refusal names the command to type there")
    q.set_defaults(fn=cmd_oncall)
    q = osub.add_parser("list", help="the on-call sessions and their state")
    q.add_argument("--json", action="store_true")
    q.set_defaults(fn=cmd_oncall)
    q = osub.add_parser("remove", help="unload an on-call session and delete its job and brief")
    q.add_argument("name")
    q.set_defaults(fn=cmd_oncall)
    q = osub.add_parser("allow", help="on a terminal only: let an on-call wake check added off a terminal (`oncall add "
                                      "--yes`) run exactly this command (program and arguments), while the program "
                                      "and the files among its arguments stay as they are now")
    q.add_argument("program", nargs="?", help="a path, or a name on the PATH a job runs with")
    q.add_argument("args", nargs=argparse.REMAINDER,
                   help="the wake check's arguments, exactly as it passes them (`--` before the program also works)")
    how = q.add_mutually_exclusive_group(required=False)
    how.add_argument("--list", action="store_true", help="the allowed commands, and whether each changed since")
    how.add_argument("--remove", metavar="COMMAND",
                     help="take a command off the allowed list (a program alone: every command of it)")
    q.add_argument("--json", action="store_true", help="with --list: as JSON")
    q.add_argument("--in", dest="cwd", metavar="FOLDER",
                   help="the folder the wake check runs in (the on-call session's folder); the current one by default. "
                        "Comes before the program")
    q.set_defaults(fn=cmd_oncall)
    p = with_file(sub.add_parser("undo", help="by the person, on a terminal: stop a job and hold it (\"undone by the "
                                              "person\"), so the tick does not load it again; the repository is not "
                                              "touched; a terminal `vigil apply` in its folder lifts it"))
    p.add_argument("job", help="job name, or project/job; or a folder the tick follows (a path): its last change's jobs and the folder")
    p.set_defaults(fn=cmd_undo)
    p = with_file(sub.add_parser("once", help="add a one-off job to the job file and apply it",
                                 description="Adds a [job.<name>] entry to the project's job file, a tracked file: "
                                             "the brief, role and why you give land in the repository."))
    p.add_argument("at", help='when, as "YYYY-MM-DD HH:MM" (local time)')
    p.add_argument("--name", help="job name (default: once-<date>-<time>)")
    p.add_argument("--run", help="a script job: the command, as in the job file")
    p.add_argument("--agent", action="store_true", help="an agent job: a Claude session with a brief")
    p.add_argument("--brief", help="the brief file, inside the repository")
    p.add_argument("--profile", help="the Claude profile: default, or the name in ~/.claude-<name>")
    p.add_argument("--model")
    p.add_argument("--permission",
                   help="an agent one-off's permission mode (default acceptEdits; auto, bypassPermissions and dontAsk need this "
                        "repo's folder in the local config's trusted_roots)")
    p.add_argument("--role", help="the AXOS role the session claims; also the owner unless --owner is given")
    p.add_argument("--timeout", help="e.g. 90m")
    p.add_argument("--owner")
    p.add_argument("--why")
    p.add_argument("--host", help="mac, any, or a machine name (default: mac)")
    p.add_argument("--no-apply", action="store_true", help="only write the entry")
    p.add_argument("--yes", action="store_true", help="the person said yes to this one-off; needed without a terminal, as for apply")
    p.add_argument("--force", action="store_true", help=argparse.SUPPRESS)
    p.set_defaults(fn=cmd_once)
    p = sub.add_parser("board", help="vigil's own board in vinea: connect, disconnect, feed, or show the state")
    bsub = p.add_subparsers(dest="board_cmd")
    bp = bsub.add_parser("connect", help="apply the board to vinea and install the feed job (a launch agent)")
    bp.add_argument("--board", help="board id <owner>/<project>/<board>; default <user>/<host>/vigil")
    bp.add_argument("--every", default="5m", help="feed interval (default 5m)")
    bp.add_argument("--ask-to", help="who answers questions typed on the board: an AXOS address such as "
                    "role:ann/shop/lead (default: board_ask_to in the config, else the board takes no questions)")
    bsub.add_parser("disconnect", help="remove the feed job; the board stays in vinea")
    bp = bsub.add_parser("feed", help="push this Mac's jobs and costs to the board once")
    bp.add_argument("--board", help="board id (default: the connected one)")
    p.set_defaults(fn=cmd_board)
    p = sub.add_parser("fleet", help="the fleet strip in vinea: every live Claude session on this Mac and every job "
                                     "that is not ok, grey unless something waits for you; connect, disconnect, feed, or show the state")
    bsub = p.add_subparsers(dest="board_cmd")
    bp = bsub.add_parser("connect", help="apply the fleet board to vinea and install the feed job (a launch agent)")
    bp.add_argument("--board", help="board id <owner>/<project>/<board>; default <user>/<host>/fleet")
    bp.add_argument("--every", help="feed interval (default 5m)")
    bp.add_argument("--ask-to", help="who answers questions typed on the board, as for `vigil board connect` "
                    "(default: board_ask_to in the config)")
    bsub.add_parser("disconnect", help="remove the feed job; the board stays in vinea")
    bp = bsub.add_parser("feed", help="push this Mac's sessions and jobs to the fleet board once")
    bp.add_argument("--board", help="board id (default: the connected one)")
    p.set_defaults(fn=cmd_fleet)
    p = sub.add_parser("python", help="vigil's own interpreters, the programs macOS sees running the jobs: show, install "
                                      "(two signed copies: plain, in the app \"vigil jobs\" every job runs on, and "
                                      "granted for jobs with protected = true), remove")
    psub = p.add_subparsers(dest="python_cmd")
    psub.add_parser("install", help="copy the interpreter vigil runs with twice into vigil's state, put the plain one in "
                                    "the app vigil-jobs.app, and sign each as vigil's (ad-hoc)")
    psub.add_parser("remove", help="remove the copies; the launchers fall back on the next apply")
    p.set_defaults(fn=cmd_python)
    p = sub.add_parser("setup", help="once per machine, by the person: trust the repositories under the code folder that hold "
                                     "a job file (asked once, named), turn the tick on, make vigil's interpreters, offer the "
                                     "Claude Code plugin; off a terminal it refuses and prints the plan")
    p.add_argument("--code", help="the folder that holds your repositories (default: code_root from the config; asked once on a terminal when none is recorded)")
    p.add_argument("--yes", action="store_true", help="for an installer that asked the person itself: no questions; trusts only "
                                                      "the folders named with --trust (off a terminal for script jobs "
                                                      "only, as `trust --yes`)")
    p.add_argument("--trust", action="append", metavar="DIR", help="a folder to trust (with --yes: the only ones trusted; "
                                                                   "on a terminal: added to the repositories under the code folder)")
    p.add_argument("--no-plugin", action="store_true", help="skip the Claude Code plugin step")
    p.add_argument("-v", "--verbose", action="store_true", help="every detail of the question: each job's fields, each "
                                                                "settings file and rule, the full consent and the config path")
    p.set_defaults(fn=cmd_setup)
    from vigil import consent

    p = sub.add_parser("trust", help="consent to one folder's jobs: asks once with the jobs named, writes the folder into "
                                     "trusted_roots and applies its job file now; the tick keeps it current. Also how a tool "
                                     "registers a job it ships (its own folder, --yes after asking in its own words)",
                       description="\n\n".join("\n".join(consent.wrap(t, 100)) for t in
                                               (consent.FOLDER_CONSENT, consent.SCRIPTS_CONSENT)),
                       formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("folder", nargs="?", help="the folder that holds vigil/jobs.toml (a repository, or an installed tool's own folder)")
    p.add_argument("--list", action="store_true", help="every folder vigil follows: full trust or scripts only, its "
                                                       "installed jobs, and whether its commits run or wait (and why)")
    p.add_argument("--widen", action="store_true", help="move every --scripts folder to full trust: one screen with "
                                                        "their jobs and who can push to them, one question; terminal only")
    p.add_argument("--yes", action="store_true", help="the person said yes elsewhere: off a terminal it trusts for script jobs "
                                                      "only, as --scripts (agent jobs and pulls wait); full trust is "
                                                      "the question on a terminal")
    p.add_argument("--print", action="store_true", help="print the question's words (for a tool that asks in its own window)")
    p.add_argument("-v", "--verbose", action="store_true", help="every detail: each job's fields, each settings file and "
                                                                "rule, the full consent, the commit and job file hashes, "
                                                                "the config path")
    p.add_argument("--scripts", action="store_true", help="the narrower consent: the tick follows the folder's commits for "
                                                          "script jobs only; agent jobs wait for a terminal apply, and none "
                                                          "may act without a prompt (written to follow_scripts)")
    p.set_defaults(fn=cmd_trust)
    p = sub.add_parser("paths", help="the files a folder's jobs run (their programs, briefs and the Claude files a session "
                                     "loads), for a tool that syncs the folder; reads the job file, needs no consent, writes nothing")
    p.add_argument("folder", help="the folder that holds vigil/jobs.toml")
    p.add_argument("--json", action="store_true", help="one JSON object: folder, globs, paths (relative to the folder), "
                                                      "outside (absolute), unlisted, jobs, vigil")
    p.set_defaults(fn=cmd_paths)
    p = sub.add_parser("protect", help="by the person, with sudo: a managed-settings drop-in that denies sessions' edits to "
                                       "vigil's config, and with --claude-settings Claude's settings too; `off` removes it, --print shows both")
    p.add_argument("protect_cmd", nargs="?", choices=["off"])
    p.add_argument("--claude-settings", action="store_true", help="also deny edits to settings.json and settings.local.json of every Claude config folder vigil knows of (~/.claude and each profile an installed job names)")
    p.add_argument("--print", action="store_true", help="print the target and the JSON; change nothing")
    p.set_defaults(fn=cmd_protect)
    p = sub.add_parser("sync", help="the tick that applies committed job files in trusted_roots by itself: on, off, "
                                    "run once, or show the last pass")
    ssub = p.add_subparsers(dest="sync_cmd")
    sp = ssub.add_parser("on", help="install the tick (a launch agent): every 5 minutes it applies, without asking, "
                                    "every vigil/jobs.toml in a folder of trusted_roots that matches its last commit")
    sp.add_argument("--every", help="interval (default 5m)")
    ssub.add_parser("off", help="remove the tick; the jobs it applied stay installed")
    ssub.add_parser("run", help="one pass now, by hand; exit 1 when a folder has a conflict or does not load")
    p.set_defaults(fn=cmd_sync)
    p = sub.add_parser("_run", help=argparse.SUPPRESS)
    p.add_argument("project")
    p.add_argument("job")
    p.set_defaults(fn=cmd_internal_run)
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 0
    try:
        return args.fn(args)
    except KeyboardInterrupt:
        if args.cmd == "_run":
            raise  # a job's run keeps its own handling of an interrupt
        print("\nvigil: stopped (Ctrl-C)", file=sys.stderr)
        return 130
    except (JobFileError, ScheduleError) as e:
        from vigil.termlook import visible

        print(f"vigil: {visible(e)}", file=sys.stderr)  # its text quotes the job file: no escape reaches the terminal
        return 2
    except ConfigError as e:
        print(f"vigil: the local config is not readable, {e}", file=sys.stderr)
        return 2
    except RuntimeError as e:
        print(f"vigil: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
