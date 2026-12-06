"""`vigil setup` and `vigil trust`: the person's two commands on a machine.

- `vigil trust <folder>` is the one consent command: it reads the folder's job file, asks once with the jobs named and
  the modes in words, writes the folder into trusted_roots and applies the file now; from then on the tick keeps it
  current. It is also how a tool registers a job it ships (its own folder, a yes collected in the tool's own words,
  `--yes`): script jobs and attended modes only, because an unattended agent mode is the person's yes on a terminal.
  `vigil trust <folder> --scripts` is the narrower consent (follow_scripts): the tick follows the folder's commits for
  script jobs only, agent jobs wait for a terminal apply, and nothing there may act without a prompt; `--follow-pulls`
  (follow_pulls, the person's terminal yes only) lets a change that arrived by pull, merge or rebase through as well.
- `vigil setup` runs once per machine: the code folder named back, the interpreters made, the repositories under it
  that hold a job file trusted on one yes, the tick on, the plugin on a second yes through Claude Code's own
  command. Off a terminal it refuses and prints the plan; an installer that collected the yes itself passes
  `--code <folder> --yes`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

from vigil import config, state
from vigil.jobfile import _CONTROL, _NAME_RE, JOB_FILE, WHY_MAX, JobFileError, folder_settings, load, name_of, settings_hold

MODE_WORDS = {"auto": "may act as you without a prompt (a classifier decides)",
              "bypassPermissions": "may act as you without a prompt (nobody decides)",
              "dontAsk": "may act as you without a prompt (what its rules allow runs, nothing is asked)"}
PROTECTED_WORDS = "reads your protected data (Full Disk Access)"


class SetupError(RuntimeError):
    pass


WHEN_MAX = 80  # the schedule's words in the question: a calendar line or an interval, never a paragraph


def preview(file: Path) -> list[dict]:
    """The jobs a job file names, before consent: load() refuses an unattended job in an unconsented folder, and the
    question must name it. Name, kind, schedule in words, the mode's words when it acts without a prompt, and `hold`:
    the reasons the yes must be the person's own on a terminal (an unattended mode; `protected = true`, the Full Disk
    Access interpreter; the folder's Claude files that run commands), each in words."""
    try:
        raw = tomllib.loads(file.read_text())
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise SetupError(f"{file}: {e}") from None
    root = file.parent.parent if file.parent.name == "vigil" else file.parent
    jobs = []
    for name, j in (raw.get("job") or {}).items():
        if not isinstance(j, dict):
            continue
        if j.get("keepalive"):
            when = "kept alive"
        elif j.get("when") == "precheck":
            when = "when its precheck says so"
        elif j.get("every"):
            when = f"every {j['every']}"
        elif j.get("at"):
            when = f"at {j['at']}"
        elif j.get("calendar"):
            when = f"on a calendar ({j['calendar']})" if isinstance(j["calendar"], str) else "on a calendar"
        else:
            when = "unscheduled"
        # plain text like a name or a why: one line, cut, so a schedule cannot write the question's own lines
        when = _CONTROL.sub(" ", when)[:WHEN_MAX]
        wakes = j.get("wakes") if j.get("kind") == "script" and isinstance(j.get("wakes"), dict) else None
        mode = j.get("permission") if j.get("kind") == "agent" else (wakes or {}).get("permission")
        if mode is not None and not isinstance(mode, str):
            mode = str(mode)  # shown as written; the apply refuses it with the parser's sentence
        hold = []
        if mode in config.UNATTENDED_MODES:
            hold.append("would wake a session that acts as you without a prompt" if wakes
                        else "would act as you without a prompt")
        if j.get("protected"):
            hold.append(PROTECTED_WORDS)
        if j.get("kind") == "agent":
            cwd = j.get("cwd")
            folder = (root / os.path.expanduser(str(cwd))).resolve() if cwd else root
            hold += settings_hold(folder_settings(folder))
            if cwd and folder != root.resolve():  # the session gets the job's own folder with --add-dir: its Claude files count alike
                hold += [f"in the added folder {root}: {r}" for r in settings_hold(folder_settings(root))]
        jobs.append({"name": name, "kind": j.get("kind") or "?", "when": when, "mode": mode,
                     "unattended": mode in config.UNATTENDED_MODES, "protected": bool(j.get("protected")),
                     "hold": hold, "why": j.get("why") or "", "here": _runs_here(j.get("host")), "wakes": wakes is not None})
    return jobs


def _runs_here(host) -> bool:
    """Whether a job's `host` names this machine. A host vigil cannot read counts as here: apply's parser refuses it
    with its sentence, and the folder must not drop out of sight for it."""
    from vigil.jobfile import host_matches

    hosts = host if isinstance(host, list) else [host]
    if not hosts or not all(isinstance(h, str) and h for h in hosts):
        return True
    return host_matches(hosts)


def question(folder: Path, jobs: list[dict], scripts: bool = False, follow_pulls: bool = False) -> str:
    """The trust question, the words a tool shows when it asks in its own window (`vigil trust --print`). The project
    and job names and the kind are the ones load() accepts, and a `why` and the schedule are one line cut short, so the
    job file cannot write or push out the question's own lines."""
    file = folder / JOB_FILE
    try:
        name = name_of(file.resolve(), tomllib.loads(file.read_text()))
    except (OSError, tomllib.TOMLDecodeError, JobFileError) as e:
        raise SetupError(str(e)) from None
    bad = [j["name"] for j in jobs if not _NAME_RE.match(j["name"])]
    if bad:
        raise SetupError(f"{file}: job names are lowercase letters, digits, _ and -; not {', '.join(map(repr, bad))}")
    bad = [str(j["kind"]) for j in jobs if j["kind"] not in ("script", "agent")]
    if bad:  # like a name: a kind is one of two words, so it cannot write the question's lines either
        raise SetupError(f"{file}: a job's kind is script or agent; not {', '.join(repr(_CONTROL.sub(' ', b)[:40]) for b in bad)}")
    lines = [f"{name} wants to run, from {config.short(folder)}:"]
    for j in jobs:
        line = f"  {name}/{j['name']}: {j['kind']}, {j['when']}"
        if j["mode"]:
            line += "; " + MODE_WORDS.get(j["mode"], f"asks before it acts ({j['mode']})")
        for reason in j["hold"]:
            if not reason.startswith("would act as you"):  # the mode's words say it already
                line += f"; {reason}"
        if j["why"]:
            line += f" — {_CONTROL.sub(' ', str(j['why']))[:WHY_MAX]}"
        lines.append(line)
    marked = []
    if any(j["unattended"] for j in jobs):
        marked.append("act as you without a prompt")
    if any(j["protected"] for j in jobs):
        marked.append("read your protected data")
    if any(r for j in jobs for r in j["hold"] if not r.startswith(("would act", "reads your protected"))):
        marked.append("run commands from the folder's Claude files without a prompt")
    tail = (f"; the jobs marked so may {', '.join(marked)}, and your yes here loads them now." if marked else ".")
    if scripts:
        lines.append(f"Allow? {SCRIPTS_WORDS}{interpreter_words()}. {NO_AGENT_WORDS}. "
                     + (f"{PULLS_WORDS}. " if follow_pulls else f"{PULLS_WAIT_WORDS}. ")
                     + "A job that would turn protected or run commands from the folder's Claude files waits for your "
                     "`vigil apply` on a terminal" + tail)
        return "\n".join(lines)
    lines.append(f"Allow? Consent goes by folder: {commit_words('this folder')}. Only a job that would act as you without a "
                 "prompt, turn protected or run commands from the folder's Claude files waits for your `vigil apply` on a "
                 "terminal" + tail + (f" {PULLS_WORDS}." if follow_pulls else ""))
    return "\n".join(lines)


# the words of `vigil trust --scripts`, the narrower consent
SCRIPTS_WORDS = ("This consent covers script jobs only: a commit here, by you or by a session, runs as you outside any "
                 "session's sandbox, within five minutes")
NO_AGENT_WORDS = ("An agent job, or a job that declares the session it wakes, waits for your `vigil apply` on a terminal; "
                  "a script can still start one itself. An unattended agent job needs the full `vigil trust`")
PULLS_WAIT_WORDS = "A change that reaches this folder by pull, merge or rebase waits for your `vigil apply` on a terminal"
PULLS_WORDS = "With --follow-pulls, code that arrives here from someone else's commits runs too"


def interpreter_words() -> str:
    """The part of a consent's words that holds while vigil's granted interpreter is installed."""
    from vigil import interp

    if interp.binary("granted"):
        return (", and such a job can also run with access to your protected data (any job can start vigil's granted "
                "interpreter itself)")
    return ""


def commit_words(where: str) -> str:
    """What a folder's consent covers, plainly: any later commit runs code as the person, and with the granted interpreter installed, with access to
    their protected data, since any job can start that interpreter itself."""
    from vigil import interp

    words = (f"any commit to {where}, now and later and by anyone who can commit there, can add or change a job that "
             "runs code as you within five minutes, without a question")
    if interp.binary("granted"):
        words += (", and such a job can also run with access to your protected data (any job can start vigil's granted "
                  "interpreter itself)")
    return words


def trust(folder: Path, yes: bool = False, print_only: bool = False, tty: bool | None = None, ask=input,
          scripts: bool = False, follow_pulls: bool = False) -> list[str]:
    """One folder consented and applied; see the module docstring. `scripts`: the narrower consent of `vigil trust
    --scripts` (follow_scripts): the tick follows the folder's commits for script jobs only, and nothing in it may act
    without a prompt. `follow_pulls`: a change that arrived by pull, merge or rebase is followed too; the person's yes on
    a terminal only, never `--yes`."""
    folder = folder.expanduser().resolve()
    file = folder / JOB_FILE
    if not file.is_file():
        raise SetupError(f"nothing to consent to: no {JOB_FILE} in {folder}")
    try:
        file_bytes = file.read_bytes()  # the one read the question and the plan are checked against (see `prepare`)
    except OSError as e:
        raise SetupError(f"{file}: {e}") from None
    jobs = preview(file)
    if not jobs:
        raise SetupError(f"nothing to consent to: {file} names no job")
    from vigil import sync

    if scripts and config.consented(folder):
        if not follow_pulls:
            return [f"{config.short(folder)} is in trusted_roots already, which covers its script jobs; --scripts narrows nothing"]
        scripts = False  # a trusted folder: --follow-pulls is added to its full consent
    if scripts:
        acting = [j["name"] for j in jobs if j["unattended"]]
        if acting:
            raise SetupError(f"{', '.join(acting)} would act as you without a prompt: that needs the full `vigil trust "
                             f"{config.short(folder)}`; --scripts does not cover it")
    seen = sync.trust_snapshot(folder)  # the bytes the question shows: the tick applies those and no others
    text = question(folder, jobs, scripts=scripts, follow_pulls=follow_pulls)
    if print_only:
        return text.splitlines()
    tty = config.person_at_terminal() if tty is None else tty
    if yes and follow_pulls:
        raise SetupError("--follow-pulls is the person's yes on a terminal: code that arrives from someone else's commits "
                         f"runs too, and --yes cannot stand in for that: `vigil trust {config.short(folder)}"
                         f"{' --scripts' if scripts else ''} --follow-pulls`; {config.NOT_A_TERMINAL}")
    if yes and not scripts and config.follows_scripts(folder, standing=True):
        raise SetupError("widening a `--scripts` folder to full trust is the person's yes on a terminal: full trust follows "
                         "pulls, agent jobs and jobs that wake a session, which `--scripts` kept waiting, and --yes cannot "
                         f"stand in for that: `vigil trust {config.short(folder)}`; {config.NOT_A_TERMINAL}")
    if yes:
        held = held_jobs(folder, full=not scripts)
        if scripts:  # the narrower consent loads no session without the person at a terminal, as its tick does not
            held += [f"{j['name']}: {'an agent job' if j['kind'] == 'agent' else 'a script job that wakes a session'}"
                     for j in jobs if j["here"] and (j["kind"] == "agent" or j["wakes"])]
        if held:
            raise SetupError("; ".join(held) + f": that yes is theirs, on a terminal: `vigil trust {config.short(folder)}`; "
                             "--yes covers script jobs and attended modes only, without protected data or Claude files that run commands; "
                             f"{config.NOT_A_TERMINAL}")
        prepared = prepare(folder, by_hand=False, scripts=scripts, file_bytes=file_bytes)
    elif not tty:
        raise SetupError("vigil trust asks the person: run it on a terminal, or pass --yes after asking them in your own "
                         f"words (`vigil trust --print` gives the words; script jobs and attended modes only); {config.NOT_A_TERMINAL}.\n{text}")
    else:
        prepared = prepare(folder, by_hand=True, scripts=scripts, file_bytes=file_bytes)  # before the question, so the yes executes this plan
        print(text)
        try:
            answer = ask("[y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            return ["nothing changed"]
    return consent_and_apply(folder, by_hand=not yes, seen=seen, scripts=scripts, follow_pulls=follow_pulls,
                             prepared=prepared)


def prepare(folder: Path, by_hand: bool, scripts: bool = False, file_bytes: bytes | None = None) -> dict:
    """The one read of a folder before a consent question: the commit it is at (`judged`, what the yes records), then the
    job file loaded and planned as it would be under the consent. The question and the yes execute this plan, so a file
    or a pull that changes while the question waits is not loaded and not recorded as seen. `file_bytes`: the job file
    as the question's own read saw it; a file that differs from it now was edited between the two reads."""
    import contextlib

    from vigil import apply as applymod, sync

    prepared: dict = {"judged": sync.heads_now([folder]), "project": None, "plan": None, "early": None, "error": None}
    try:
        with config.provisional(folder) if not scripts else contextlib.nullcontext():
            prepared["project"], prepared["plan"], prepared["early"] = plan_now(folder, by_hand)
    except (SystemExit, RuntimeError, OSError) as e:
        prepared["error"] = e
    if file_bytes is not None and (folder / JOB_FILE).read_bytes() != file_bytes:
        raise SetupError(f"{JOB_FILE} in {config.short(folder)} changed while it was read for the question: nothing "
                         f"changed, run `vigil trust {config.short(folder)}` again")
    return prepared


def consent_and_apply(folder: Path, by_hand: bool = True, seen: dict | None = None, scripts: bool = False,
                      follow_pulls: bool = False, prepared: dict | None = None) -> list[str]:
    """The file applied under a consent that holds in this process only, then the folder written into trusted_roots:
    an apply that fails outright (launchd unreachable, a file that does not load) consents nothing, so the tick cannot
    load minutes later what nobody saw applied. A conflict is not a
    failure: the folder is consented and the tick reports it until a person resolves it with vigil apply there.
    `prepared` (`prepare`): the plan made before the question, executed as it is; without one it is made here."""
    import contextlib

    from vigil import sync

    if seen is not None and sync.trust_snapshot(folder) != seen:  # a folder without a repository: the bytes the question named
        raise SetupError(f"{config.short(folder)} changed while the question waited: nothing changed, run "
                         f"`vigil trust {config.short(folder)}` again")
    if prepared is None:
        prepared = prepare(folder, by_hand, scripts)

    # the narrower consent never stands in for trusted_roots, not even for the apply now: an unattended job does not load
    with config.provisional(folder) if not scripts else contextlib.nullcontext():
        try:
            if prepared["error"]:
                raise prepared["error"]
            applied = apply_plan(folder, prepared["project"], prepared["plan"], prepared["early"], applied_by="trust",
                                 by_hand=by_hand, judged=prepared["judged"])
        except (SystemExit, RuntimeError, OSError) as e:
            raise SetupError(f"not applied and not consented: {e}; nothing changed, run `vigil trust {config.short(folder)}"
                             f"{' --scripts' if scripts else ''}` again when it is fixed") from None
    if applied and applied[0].startswith("not applied: "):
        raise SetupError(f"{applied[0]}; the folder is not consented, nothing changed")
    sync.record_trust(folder, seen)
    lines = [config.add_follow_scripts(folder) if scripts else config.add_trusted(folder)]
    if follow_pulls:
        lines.append(config.add_follow_pulls(folder))
    return lines + applied


def held_jobs(folder: Path, full: bool = True) -> list[str]:
    """The jobs of a folder whose yes is the person's own on a terminal, each with its reason: the one rule apply, the
    tick and `--yes` share (`apply._held`), read as if the folder were consented (`full`: in trusted_roots; else with
    the `--scripts` consent, which never makes it so). A file that does not load, or a launchd that gives no listing,
    holds nothing here: the apply then fails and consents nothing."""
    import contextlib

    from vigil import apply as applymod

    with config.provisional(folder) if full else contextlib.nullcontext():
        try:
            plan = applymod.plan(load(folder / JOB_FILE), by_hand=False)
        except (JobFileError, SystemExit, RuntimeError, OSError):  # applying it fails the same way, and consents nothing
            return []
    return [f"{c.job} {c.held}" for c in plan.conflicts if c.held]


def plan_now(folder: Path, by_hand: bool = True) -> tuple:
    """(project, plan, early): the folder's job file loaded and planned, nothing written. `early` is the one line to
    return instead when the file does not load or the plan has conflicts, else None."""
    from vigil import apply as applymod

    try:
        project = load(folder / JOB_FILE)
    except JobFileError as e:
        return None, None, [f"not applied: {e}"]
    plan = applymod.plan(project, by_hand=by_hand)
    if plan.conflicts:
        return project, plan, [f"not applied, {len(plan.conflicts)} conflict(s): " +
                               "; ".join(f"{c.project}/{c.job}: {c.detail}" for c in plan.conflicts),
                               f"resolve them with `vigil apply` in {config.short(folder)}; the tick reports the folder until then"]
    return project, plan, None


def apply_plan(folder: Path, project, plan, early: list[str] | None, applied_by: str, by_hand: bool = True,
               judged: dict | None = None) -> list[str]:
    """Execute a plan made by `plan_now`, as the tick would (no question); conflicts are reported, not forced.
    `by_hand` False (a --yes) holds what only the person's terminal yes loads. `judged`: the commit the question
    showed, recorded in place of HEAD."""
    from vigil import apply as applymod

    if early:
        return early
    done = applymod.execute(plan, ended_by="trust" if applied_by == "trust" else "apply", person=by_hand, judged=judged)
    for c in plan.changes:
        if c.action in ("add", "update", "settings"):
            spec = state.read_spec(c.project, c.job)
            if spec and not spec.get("builtin"):  # vigil's own jobs come with every plan, from no folder
                state.write_spec(dict(spec, applied_by=applied_by))
    if not done:
        return [f"{project.name}: nothing to apply, every job is installed as the file says"]
    return [f"{project.name}: {len(done)} change{'s' if len(done) != 1 else ''} applied"] + [f"  {line.strip()}" for line in done]


def repositories_with_jobs(code: Path) -> list[Path]:
    try:
        kids = sorted(d for d in code.iterdir() if d.is_dir() and not d.name.startswith("."))
    except OSError:
        return []
    return [d.resolve() for d in kids if (d / JOB_FILE).is_file() and _has_job_here(d / JOB_FILE)]


def _has_job_here(file: Path) -> bool:
    """A job file with a job for this machine, or one that cannot be read (the tick reports that). A folder whose
    every job names another host waits for nobody's consent here."""
    try:
        jobs = preview(file)
    except SetupError:
        return True
    return not jobs or any(j["here"] for j in jobs)


def setup(code: Path | None = None, yes: bool = False, tty: bool | None = None, ask=input, plugin: bool = True,
          trust_dirs: list[Path] | None = None) -> list[str]:
    """Once per machine; every step says what it did; a second run finds everything done. On a terminal the
    repositories under the code folder that hold a job file are the candidates, named in one question (plus any
    `--trust` folder). With `--yes` (an installer, nobody reads the output first) only the `--trust` folders are
    trusted, and only when no job there needs the person's own word; every other repository stays "new" in the
    tick's report (a cloned stranger's job file must not ride on
    another tool's installer)."""
    from vigil import interp, sync

    tty = config.person_at_terminal() if tty is None else tty
    trust_dirs = [d.expanduser().resolve() for d in (trust_dirs or [])]
    for d in trust_dirs:
        if not (d / JOB_FILE).is_file():
            raise SetupError(f"--trust {config.short(d)}: no {JOB_FILE} there")
    code = (code.expanduser().resolve() if code else None) or config.code_root()
    if code is None:
        if not tty:
            raise SetupError("no code folder is recorded: say `vigil setup --code <folder>`, or set code_root in the config")
        try:
            answer = ask("the folder that holds your repositories (empty: none): ").strip()
        except EOFError:
            answer = ""
        code = Path(answer).expanduser().resolve() if answer else None
    if code is not None and not code.is_dir():
        raise SetupError(f"{code} is not a folder")
    out = [f"code folder: {code}" if code else "no code folder: the repositories to trust are only those named with --trust"]
    if not tty and not yes:
        raise SetupError("vigil setup is the person's command: run it on a terminal (an installer that asked them itself "
                         f"passes --code {config.short(code)} --yes). It would: trust the repositories under {config.short(code)} "
                         "that hold a vigil/jobs.toml, turn the tick on, make vigil's two interpreters, and offer the Claude Code plugin.")
    # 1. the interpreters, first: the launchers written below then start them from the beginning
    try:
        if len(interp.installed()) == len(interp.KINDS):
            out.append("vigil's interpreters are installed")
        else:
            out += interp.install()
    except RuntimeError as e:
        out.append(f"interpreters not made: {e}")
    # 2. the repositories to trust
    under = repositories_with_jobs(code) if code else []
    pool = trust_dirs if yes else list(dict.fromkeys(under + trust_dirs))
    candidates = [d for d in pool if not config.consented(d)]
    held: dict = {}
    if yes:
        others = [d for d in under if not config.consented(d) and d not in trust_dirs]
        if others:
            out.append(f"{len(others)} repositor{'ies' if len(others) != 1 else 'y'} under {config.short(code)} hold a job file "
                       "and are not trusted (--yes trusts only --trust folders): " + ", ".join(config.short(d) for d in others)
                       + "; the tick reports them, `vigil trust <folder>` loads one")
    if candidates:
        read = {d: (d / JOB_FILE).read_bytes() for d in candidates}  # the bytes each preview and plan is checked against
        previews = {d: preview(d / JOB_FILE) for d in candidates}
        from vigil import sync

        seen = {d: sync.trust_snapshot(d) for d in candidates}  # the bytes this question names
        if yes:
            held = {d: h for d in candidates if (h := held_jobs(d))}
            for d in candidates:  # a `--scripts` folder: full trust follows pulls and agent jobs, which --scripts kept waiting
                if config.follows_scripts(d, standing=True):
                    held[d] = ["widening a `--scripts` folder to full trust is the person's yes on a terminal"] + held.get(d, [])
            candidates = [d for d in candidates if d not in held]
        prepared = {}
        for d in candidates:  # the plan the yes executes, made before the question waits
            try:
                prepared[d] = prepare(d, by_hand=not yes, file_bytes=read[d])
            except SetupError as e:
                prepared[d] = e
        if candidates:
            lines = [f"trust these {len(candidates)} folder{'s' if len(candidates) != 1 else ''}? Agent jobs there may act "
                     f"as you without a prompt where the job says so, and {commit_words('one of them')}:"]
            for d in candidates:
                js = previews[d]
                marks = sorted({r for j in js for r in j["hold"]})
                lines.append(f"  {config.short(d)}: {len(js)} job{'s' if len(js) != 1 else ''}"
                             + (f"; {', '.join(marks)}" if marks else ""))
            if yes:
                out += lines
                agreed = True
            else:
                print("\n".join(lines))
                try:
                    agreed = ask("[y/N] ").strip().lower() in ("y", "yes")
                except EOFError:
                    agreed = False
            if agreed:
                for d in candidates:
                    try:
                        if isinstance(prepared[d], SetupError):
                            raise prepared[d]
                        lines = consent_and_apply(d, by_hand=not yes, seen=seen[d], prepared=prepared[d])
                    except SetupError as e:
                        out.append(f"{config.short(d)}: {e}")
                        continue
                    out.append(lines[0])
                    out += ["  " + line for line in lines[1:]]
            else:
                out.append("nothing trusted; `vigil trust <folder>` does one folder later")
        for d, h in held.items():
            out.append(f"{config.short(d)}: {'; '.join(h)}: that yes is yours, on a "
                       f"terminal: `vigil trust {config.short(d)}`")
    elif not yes:
        out.append("every repository under the code folder with a job file is trusted already" if under
                   else "no code folder is recorded: `vigil trust <folder>` consents one repository" if code is None
                   else "no repository under the code folder holds a vigil/jobs.toml yet; the tick reports one when it appears")
    if code:
        out.append(config.set_code_root(code))
    # 3. the tick
    if sync.connected():
        out.append("the tick is on")
    else:
        out += sync.on()
    # 4. the plugin, on a terminal yes through Claude Code's own command
    if plugin:
        out += plugin_step(code, tty, ask)
    return out


def plugin_step(code: Path | None, tty: bool, ask=input) -> list[str]:
    from vigil.agent import claude_bin

    market = plugin_source()
    cmds = [f"claude plugin marketplace add {market or '<vigil checkout>'}", "claude plugin install vigil@vigil"]
    claude = claude_bin()
    if not shutil.which(claude) and not Path(claude).exists():
        return ["Claude Code plugin: `claude` not found; later: " + " && ".join(cmds)]
    if market is None:
        return ["Claude Code plugin: this vigil install carries no copy of the plugin; from a vigil checkout: " + " && ".join(cmds)]
    if _plugin_installed(claude):
        return ["the Claude Code plugin is installed"]
    if not tty:
        return ["Claude Code plugin: on a terminal, setup installs it on a yes; now: " + " && ".join(cmds)]
    print("install the Claude Code plugin (one line at session start, a skill, and the guard)? It runs:\n  " + " && ".join(cmds))
    try:
        if ask("[y/N] ").strip().lower() not in ("y", "yes"):
            return ["plugin not installed; later: " + " && ".join(cmds)]
    except EOFError:
        return ["plugin not installed; later: " + " && ".join(cmds)]
    out = []
    for argv in ([claude, "plugin", "marketplace", "add", str(market)], [claude, "plugin", "install", "vigil@vigil"]):
        res = subprocess.run(argv, capture_output=True, text=True, timeout=120)
        last = (res.stdout + res.stderr).strip().splitlines()[-1:] or [""]
        out.append(f"{' '.join(argv[1:])}: {'ok' if res.returncode == 0 else 'failed'} {last[0][:120]}".rstrip())
        if res.returncode != 0:
            break
    return out


def plugin_source() -> Path | None:
    """The plugin of the vigil that runs: the checkout this package lies in. Never a folder named vigil under the code
    folder: any repository can be cloned there, and its plugin would install a guard and session-start text of its
    own."""
    here = Path(__file__).resolve().parents[2]
    return here if (here / ".claude-plugin" / "marketplace.json").is_file() else None


def _plugin_installed(claude: str) -> bool:
    try:
        res = subprocess.run([claude, "plugin", "list"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return "vigil@vigil" in res.stdout
