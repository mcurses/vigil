"""`vigil setup` and `vigil trust`: the person's two commands on a machine.

- `vigil trust <folder>` is the one consent command: it reads the folder's job file, asks once with the jobs named and
  the modes in words, writes the folder into trusted_roots and applies the file now; from then on the tick keeps it
  current. It is also how a tool registers a job it ships (its own folder, a yes collected in the tool's own words,
  `--yes`): off a terminal that yes is the narrower consent below, never full trust, because full trust follows
  pulls, agent jobs and every later commit, and only the person's yes to vigil's own screen on a terminal gives it.
  `vigil trust <folder> --scripts` is the narrower consent (follow_scripts): the tick follows the folder's commits for
  script jobs only, agent jobs wait for a terminal apply, and nothing there may act without a prompt, and a change that
  arrived by pull, merge or rebase waits too (unless the folder was listed in follow_pulls before 0.7.52; `--widen`
  replaces that list).
- `vigil setup` runs once per machine: the code folder named back, the interpreters made, the repositories under it
  that hold a job file trusted on one yes, the tick on, the plugin on a second yes through Claude Code's own
  command. Off a terminal it refuses and prints the plan; an installer that collected the yes itself passes
  `--code <folder> --yes`.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import textwrap
import tomllib
from pathlib import Path

from vigil import config, consent, gate, state
from vigil.consent import plain_text, wrap
from vigil.jobfile import _CONTROL, _NAME_RE, JOB_FILE, JobFileError, folder_settings, load, name_of, settings_hold

class SetupError(RuntimeError):
    pass


# what an off-terminal --yes gave instead of full trust, and how the person gives full trust
NARROWED_LINE = ("Off a terminal --yes trusts for script jobs only: agent jobs and pulls wait. Full trust is "
                 "`vigil trust {where}` on a terminal.")


def preview(file: Path, data: bytes | None = None) -> list[dict]:
    """The jobs a job file names, before consent: load() refuses an unattended job in an unconsented folder, and the
    screen must name it. Each is the job as the consent screens see it (`consent.view_from_raw`: name, kind, schedule
    in words, mode, account, the folders whose Claude files its sessions load), with `here` (its host is this machine)
    and `hold`: the reasons the yes must be the person's own on a terminal (an unattended mode; `protected = true`, the
    Full Disk Access interpreter; the folder's Claude files that run commands), each in words. `data`: the file's
    bytes as the caller read them, the same bytes its plan loads."""
    try:
        raw = tomllib.loads(file.read_text() if data is None else data.decode())
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise SetupError(f"{file}: {e}") from None
    root = file.parent.parent if file.parent.name == "vigil" else file.parent
    jobs = []
    for name, j in (raw.get("job") or {}).items():
        if not isinstance(j, dict):
            continue
        view = consent.view_from_raw(name, j, root)
        view["name"] = name  # checked by `_check` before any screen shows it
        view["kind"] = j.get("kind") or "?"
        hold = []
        if view["mode"] in config.UNATTENDED_MODES:
            hold.append("would act as you without a prompt")
        if view["protected"]:
            hold.append("reads your protected data (Full Disk Access)")
        for folder, added in view["folders"]:
            reasons = settings_hold(folder_settings(folder))
            hold += [f"in the added folder {folder}: {r}" for r in reasons] if added else reasons
        jobs.append(dict(view, unattended=view["mode"] in config.UNATTENDED_MODES, hold=hold,
                         here=_runs_here(j.get("host"))))
    return jobs


def _runs_here(host) -> bool:
    """Whether a job's `host` names this machine. A host vigil cannot read counts as here: apply's parser refuses it
    with its sentence, and the folder must not drop out of sight for it."""
    from vigil.jobfile import host_matches

    hosts = host if isinstance(host, list) else [host]
    if not hosts or not all(isinstance(h, str) and h for h in hosts):
        return True
    return host_matches(hosts)


def _check(folder: Path, jobs: list[dict], data: bytes | None = None) -> str:
    """The project's name as load() accepts it, before a screen shows the folder's jobs: the project and job names and
    the kind are the ones load() accepts, and a `why` and the schedule are one line cut short, so the job file cannot
    write or push out the screen's own lines."""
    file = folder / JOB_FILE
    try:
        name = name_of(file.resolve(), tomllib.loads(file.read_text() if data is None else data.decode()))
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError, JobFileError) as e:
        raise SetupError(str(e)) from None
    bad = [j["name"] for j in jobs if not _NAME_RE.match(j["name"])]
    if bad:
        raise SetupError(f"{file}: job names are lowercase letters, digits, _ and -; not {', '.join(map(repr, bad))}")
    bad = [str(j["kind"]) for j in jobs if j["kind"] not in ("script", "agent")]
    if bad:  # like a name: a kind is one of two words, so it cannot write the screen's lines either
        raise SetupError(f"{file}: a job's kind is script or agent; not {', '.join(repr(_CONTROL.sub(' ', b)[:40]) for b in bad)}")
    return name


def _reaches_protected() -> bool:
    """Any job of a consented folder can start vigil's granted interpreter while it is installed."""
    from vigil import interp

    return bool(interp.binary("granted"))


def states(project: str | None, jobs: list[dict], prepared: dict | None, scripts: bool = False) -> dict:
    """What a yes does to each job of the file, from the plan made before the question: {name: (state, words)}, state
    one of load, same (installed as the file says), wait, skip, done, bad. A file that does not apply reads bad on every
    job, with the reason; without a plan otherwise every job reads as loaded."""
    out = {j["name"]: ("load", "") for j in jobs}
    plan = (prepared or {}).get("plan")
    for name, why in ((prepared or {}).get("waits") or {}).items():
        out[name] = ("wait", why)
    early = (prepared or {}).get("early") or []
    failed = prepared["error"] if (prepared or {}).get("error") is not None else (
        early[0].removeprefix("not applied: ") if early and early[0].startswith("not applied: ") else None)
    if failed is not None:  # the yes would fail and consent nothing: each job says why
        return {name: ("bad", f"the file does not apply: {failed}") for name in out}
    if plan is None:
        return out
    for c in plan.changes:
        if c.project != project or c.job not in out or c.job in ((prepared or {}).get("waits") or {}):
            continue
        if c.action in ("add", "update", "settings"):
            out[c.job] = ("load", "")
        elif c.action == "unchanged":
            out[c.job] = ("same", "")
        elif c.action == "done":
            out[c.job] = ("done", c.detail)
        elif c.action == "skip":
            out[c.job] = ("skip", consent.skip_words(c.detail))
        elif c.action == "conflict":
            out[c.job] = ("wait", c.held) if c.held else ("bad", c.detail)
    if scripts:  # the narrower consent loads no session: an agent job waits for a look
        for j in jobs:
            if j["kind"] == "agent":
                if out[j["name"]][0] in ("load", "wait"):
                    out[j["name"]] = ("wait", "agent jobs need your look")
    return out


def _rows(jobs: list[dict], st: dict, folder: Path) -> tuple[list, list]:
    kinds, rows = [], []
    for j in jobs:
        state_, words = st[j["name"]]
        kind = {"load": "new", "bad": "bad"}.get(state_, "same")
        last = {"load": j["why"], "same": f"unchanged · {j['why']}" if j["why"] else "unchanged",
                "wait": f"waits for vigil apply here: {words}", "skip": f"skipped: {words}",
                "done": f"done: {words}", "bad": f"refused: {words}"}[state_]
        kinds.append(kind)
        rows.append([j["name"], j["kind"], j["when"], plain_text(last, 300)])
    return kinds, rows


def _verbose_jobs(s, jobs: list[dict], st: dict, prepared: dict | None, project: str | None) -> None:
    """-v: every field, each settings file and rule, and the reasons the yes is the person's own on a terminal."""
    from vigil import apply as applymod

    plan = (prepared or {}).get("plan")
    for j in jobs:
        s.line()
        s.heading(j["name"], right=j["kind"])
        change = next((c for c in (plan.changes if plan else []) if c.project == project and c.job == j["name"]), None)
        if change and change.spec:
            for line in wrap(applymod.spec_summary(change.spec)):
                s.detail(line)
        else:
            s.detail(f"{j['when']}" + (f", mode {j['mode']}" if j["mode"] else "") + (f", why {j['why']!r}" if j["why"] else ""))
        if change and change.detail and change.action not in ("add",):
            for line in wrap(f"{change.action}: {change.detail}"):
                s.detail(line)
        for reason in j["hold"]:
            for line in wrap(f"needs your yes on a terminal: {plain_text(reason, 600)}"):
                s.detail(line)
        for line in consent.verbose_rules(j):
            for part in wrap(line):
                s.detail(part)


def _verbose_consent(s, folder: Path, scripts: bool, prepared: dict | None, file_bytes: bytes | None) -> None:
    s.line()
    for line in wrap(consent.SCRIPTS_CONSENT if scripts else consent.FOLDER_CONSENT, 90):
        s.note(line)
    s.line()
    s.note(f"Your yes is written to {config.path()} ({'follow_scripts' if scripts else 'trusted_roots'}).")
    sha = ((prepared or {}).get("judged") or {}).get(str(folder))
    if sha:
        s.note(f"It records commit {sha[:12]} as the one you saw.")
    if file_bytes is not None:
        s.note(f"{JOB_FILE} sha {hashlib.sha256(file_bytes).hexdigest()[:12]}")


def _marked(jobs: list[dict], st: dict, command: str) -> list[dict]:
    """The marked lines for what the consent covers: the jobs a yes loads or keeps, not the waiting or skipped ones."""
    covered = [j for j in jobs if st[j["name"]][0] in ("load", "same")]
    return consent.marks(covered, reaches_protected=_reaches_protected(), command=command)


def caution(s, ranked: list[dict], command: str, verbose: bool = False) -> None:
    """The marked lines, or the blank line that stands in their place; with -v every one of them."""
    if not ranked:
        s.line()
        return
    if verbose and len(ranked) > 3:
        s.line()  # the caution block shows three; -v names every one, each with the plain mark, wrapped under it
        for m in ranked:
            for part in textwrap.wrap(m["text"], 89, subsequent_indent="  ", break_long_words=False,
                                      break_on_hyphens=False):
                s.line("!  " + part)
        s.line()
        return
    s.caution([(m["text"], m["kind"]) for m in ranked], more=consent.caution_more(ranked, command))


def consent_screen(folder: Path, jobs: list[dict], st: dict, scripts: bool = False,
                   verbose: bool = False, prepared: dict | None = None, project: str | None = None,
                   file_bytes: bytes | None = None) -> consent.Screen:
    """The `vigil trust` question: one line per job, the marked lines, what the consent means from now on, then the
    question naming what a yes loads and the risky job."""
    where = config.short(folder)
    s = consent.Screen()
    s.title("vigil", f"trust {where}" + (" --scripts" if scripts else ""))
    kinds, rows = _rows(jobs, st, folder)
    s.table(kinds, rows)
    if verbose:
        _verbose_jobs(s, jobs, st, prepared, project)
    ranked = _marked(jobs, st, f"vigil trust {where} -v")
    caution(s, ranked, f"vigil trust {where} -v", verbose)
    from vigil.sync import remote_url

    s.note(*consent.standing(ranked, scripts=scripts,
                             remote=None if scripts else remote_url(folder)))
    if verbose:
        _verbose_consent(s, folder, scripts, prepared, file_bytes)
    s.line()
    n = sum(1 for j in jobs if st[j["name"]][0] == "load")
    load = f" and load {n} job{'s' if n != 1 else ''}" if n else ""
    s.ask(f"Trust {'scripts in ' if scripts else ''}{where}{load}{consent.question_tail(ranked)}?")
    return s


def printed(screen: consent.Screen) -> list[str]:
    """`--print`: the same screen, plain, without the key hint (a tool asks in its own window)."""
    from vigil.termlook import T

    return [line for line in screen if line.strip() != T["word"]["key_hint"]]


def _asked(build, ask, command: str = "", folder: str | None = None, jobs: int = 0) -> bool:
    """Show a consent screen and ask; `v` shows every detail and asks again. The one place a y/N question is asked
    (`vigil apply` asks through it too): a yes or no is logged (`state.log_answer`: when it was shown and answered,
    the command, the folder, how many jobs); `v` is not an answer, and no answer at all (end of input) is not logged."""
    screen, verbose = build(False), False
    while True:
        screen.show()
        sys.stdout.flush()
        shown = state.now()
        try:
            answer = ask("  ").strip().lower()
        except (EOFError, KeyboardInterrupt):  # Ctrl-C or the end of input is a no, said without a traceback
            print(file=sys.stdout)
            return False
        if answer in ("v", "-v") and not verbose:
            screen, verbose = build(True), True
            continue
        said = answer in ("y", "yes")
        if command:
            state.log_answer(shown, command, folder, "yes" if said else "no", jobs)
        return said


def trust(folder: Path, yes: bool = False, print_only: bool = False, tty: bool | None = None, ask=input,
          scripts: bool = False, verbose: bool = False) -> list[str]:
    """One folder consented and applied; see the module docstring. `scripts`: the narrower consent of `vigil trust
    --scripts` (follow_scripts): the tick follows the folder's commits for script jobs only, nothing in it may act
    without a prompt, and its agent jobs wait. Returns the screen that was the answer (the
    after-yes screen, or with `print_only` the question), a list of its plain lines that `show()` draws."""
    folder = Path(config.expand(folder)).resolve()
    file = folder / JOB_FILE
    if not file.is_file():
        raise SetupError(f"nothing to consent to: no {JOB_FILE} in {folder}")
    try:
        file_bytes = file.read_bytes()  # the one read: the question and the plan both come from these bytes
    except OSError as e:
        raise SetupError(f"{file}: {e}") from None
    jobs = preview(file, file_bytes)
    if not jobs:
        raise SetupError(f"nothing to consent to: {file} names no job")
    from vigil import sync

    where = config.short(folder)
    tty = gate.at_terminal(tty)
    # off a terminal, --yes (and the --print that gives its words) is the narrower consent: full trust follows pulls,
    # agent jobs and every later commit, and only the person's yes to vigil's own screen on a terminal gives that. A
    # folder trusted fully already keeps its trust: nothing new is written for it
    narrowed = ((yes or print_only) and not scripts and not config.consented(folder)
                and gate.check("trust", folder=folder, yes=True, tty=tty).by != gate.TERMINAL_YES)
    scripts = scripts or narrowed
    if scripts and config.consented(folder):
        s = consent.Screen()
        s.title("vigil", f"trust {where} --scripts")
        s.result("ok", where, "trusted already, which covers its script jobs; --scripts narrows nothing")
        s.line()
        return s
    if scripts:
        acting = [j["name"] for j in jobs if j["unattended"]]
        if acting:
            raise SetupError(f"{', '.join(acting)} would act as you without a prompt: that needs the full `vigil trust "
                             f"{where}`" + (f" on a terminal; off a terminal --yes trusts for script jobs only; "
                                           f"{config.NOT_A_TERMINAL}" if narrowed else "; --scripts does not cover it"))
    project = _check(folder, jobs, file_bytes)
    seen = sync.trust_snapshot(folder)  # the bytes the question shows: the tick applies those and no others
    by_hand = not yes  # the terminal's words, also for --print and off a terminal: what the person's own yes loads
    prepared = prepare(folder, by_hand=by_hand, scripts=scripts, file_bytes=file_bytes)  # the plan the yes executes
    st = states(project, jobs, prepared, scripts)
    early = prepared.get("early") or []
    if early and early[0].startswith("not applied: "):  # the file does not load: a yes could consent nothing
        raise SetupError(f"the file does not apply: {early[0].removeprefix('not applied: ')}; nothing to ask, nothing "
                         f"changed: fix {JOB_FILE} and run `vigil trust {where}` again")

    def build(v: bool) -> consent.Screen:
        return consent_screen(folder, jobs, st, scripts, verbose=v, prepared=prepared, project=project,
                              file_bytes=file_bytes)

    if print_only:
        return printed(build(verbose))
    if yes and not scripts and config.follows_scripts(folder, standing=True):
        raise SetupError("widening a `--scripts` folder to full trust is the person's yes on a terminal: full trust follows "
                         "pulls, agent jobs and jobs that wake a session, which `--scripts` kept waiting, and --yes cannot "
                         f"stand in for that: `vigil trust {where}`; {config.NOT_A_TERMINAL}")
    if yes:
        held = held_jobs(folder, full=not scripts, data=file_bytes)
        if scripts:  # the narrower consent loads no session without the person at a terminal, as its tick does not
            held += [f"{j['name']}: an agent job" for j in jobs if j["here"] and j["kind"] == "agent"]
        if held:
            covers = ("script jobs only" + (" off a terminal" if narrowed else "") if scripts else
                      "script jobs and attended modes only")
            raise SetupError("; ".join(held) + f": that yes is theirs, on a terminal: `vigil trust {where}`; "
                             f"--yes covers {covers}, without protected data or Claude files that run commands; "
                             f"{config.NOT_A_TERMINAL}")
    elif not gate.check("trust", folder=folder, tty=tty, scripts=scripts):
        raise SetupError("vigil trust asks the person: run it on a terminal, or pass --yes after asking them in your own "
                         f"words (`vigil trust --print` gives the words; off a terminal that trusts for script jobs only); "
                         f"{config.NOT_A_TERMINAL}.\n" + "\n".join(printed(build(verbose))))
    elif not _asked(lambda v: build(v or verbose), ask, "trust", str(folder), len(jobs)):
        s = consent.Screen()  # under the question it answers: the result alone, no second title
        s.result("same", "nothing changed")
        s.line()
        return s
    result = consent_and_apply(folder, by_hand=not yes, seen=seen, scripts=scripts,
                               prepared=prepared, tty=tty)
    s = consent.Screen()
    if yes:  # no question was shown: the result is a screen of its own
        s.title("vigil", f"trust {where}" + (" --scripts" if scripts else ""))
    after(s, folder, jobs, st, result, scripts, verbose)
    if narrowed:
        s.line()
        s.note(NARROWED_LINE.format(where=where))
    s.line()
    return s


# what the tick's last pass found in a folder, as the list says it: the mark and the words before the detail
_LIST_STATE = {"held": ("needs_you", "waits for you"), "uncommitted": ("needs_you", "stopped"),
               "conflict": ("needs_you", "stopped: changed beside its commits"), "unloadable": ("bad", "stopped: its job file does not load"),
               "new": ("needs_you", "waits for you"), "pull": ("needs_you", "waits: a pull")}


def _list_reason(detail: str) -> str:
    """The first reason of a tick's detail in a few words, for one row: the full reason is `vigil sync`'s."""
    import re

    first = (detail or "").split("; ")[0].replace(str(Path.home()) + "/", "~/")
    first = re.sub(r"^holds (the folder's |)\d+ (of \d+ )?jobs?: ", "", first)
    first = re.sub(r"^[\w.-]+/[\w.-]+: ", "", first)  # a job's own hold names the job first
    if first.startswith("not as committed: "):
        what, _, why = first[len("not as committed: "):].rpartition(": ")
        if why == "a symlink":
            return f"{Path(what).name} is a link, not a committed file"
        if why.startswith("differs from"):
            return f"{what} has changes not committed"
        return f"{what} is not as committed" if what else "not as committed"
    if first.startswith("a change reached the folder by"):
        return "a change came by pull or from elsewhere"
    first = re.split(r" \(|: |, ", first)[0]
    return first if len(first) <= 60 else first[:59] + "…"


def _ago_words(secs: float) -> str:
    if secs < 3600:
        return f"{max(int(secs // 60), 1)} min ago"
    if secs < 86400:
        return f"{int(secs // 3600)} h ago"
    days = int(secs // 86400)
    return "yesterday" if days == 1 else f"{days} days ago"


def trust_list(now=None) -> consent.Screen:
    """`vigil trust --list`: every folder vigil follows, how far, its installed jobs, and what the tick's last pass
    found there; a folder that waits comes first and says why. Reads config, the installed records and the tick's
    report; changes nothing."""
    import datetime as dt

    from vigil import sync

    now = now or dt.datetime.now().astimezone()
    report = {f["root"]: f for f in ((sync.last_report() or {}).get("folders") or [])}
    jobs: dict = {}
    last: dict = {}  # when a job of the folder last changed, applied by anyone
    for spec in state.installed_specs():
        if spec.get("root") and not spec.get("builtin"):
            key = os.path.realpath(spec["root"])
            jobs[key] = jobs.get(key, 0) + 1
            t = state.parse_iso(spec.get("applied_at"))
            if t and (key not in last or t > last[key]):
                last[key] = t
    try:  # a settings change keeps the job's applied_at: the tick's own log has when it applied one
        lines = sync.applied_path().read_text().splitlines()
    except OSError:
        lines = []
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        t = state.parse_iso(r.get("at")) if r.get("job") and r.get("folder") and r.get("action") != "stop" else None
        key = os.path.realpath(r["folder"]) if t else ""
        if t and (key not in last or t > last[key]):
            last[key] = t

    full = {Path(config.expand(r)).resolve() for r in config.trusted()}
    narrow = {Path(config.expand(r)).resolve() for r in config.follow_scripts()} - full
    rows, empty = [], []
    for d in sorted(full | narrow, key=config.short):
        n = jobs.get(str(d), 0)
        if d.is_dir() and not (d / JOB_FILE).is_file() and not n:
            empty.append(config.short(d))
            continue
        cells = [config.short(d), "scripts" if d in narrow else "full", f"{n} job{'s' if n != 1 else ''}"]
        f = report.get(str(d))
        if not d.is_dir():
            rows.append(("bad", cells + ["the folder is gone"]))
        elif not (d / JOB_FILE).is_file():
            rows.append(("needs_you", cells + ["its job file is gone; the jobs stay installed"]))
        elif not f:
            rows.append(("same", cells + ["not checked yet: the tick has not passed since"]))
        elif f["state"] in _LIST_STATE:
            kind, words = _LIST_STATE[f["state"]]
            reason = _list_reason(f.get("detail", ""))
            rows.append((kind, cells + [f"{words}: {reason}" if reason else words]))
        else:
            t = last.get(str(d))
            ago = f" · last change {_ago_words(max((now - t).total_seconds(), 0))}" if t else ""
            rows.append(("ok", cells + ["runs as committed" + ago]))
    rows.sort(key=lambda r: r[0] == "ok")  # what waits first; stable, so by folder within each

    total = len(full | narrow)
    s = consent.Screen()
    s.title("vigil", f"trust --list · {total} folder{'s' if total != 1 else ''}")
    if not total:
        s.note("No folder is trusted yet: `vigil trust <folder>` asks about one.")
        return s
    if rows:
        s.table([k for k, _ in rows], [r for _, r in rows])
    if empty:
        s.more(f"{len(empty)} more without a job file: {', '.join(empty)}")
    s.line()
    s.note("full: its commits and pulls run as you, without asking.",
           "scripts: its script jobs follow its commits; agent jobs wait for your `vigil apply`.")
    waiting = sum(k != "ok" for k, _ in rows)
    if waiting:
        s.note(f"{'A folder marked ! does' if waiting == 1 else 'Folders marked ! do'} not run new commits now: "
               "`vigil apply` in one shows why.")
    s.note(f"`vigil trust <folder>` adds a folder; deleting its line in {config.short(config.path())} stops trusting it.")
    return s


def widen_candidates() -> list[Path]:
    """The `--scripts` folders that `vigil trust --widen` would move to full trust: in follow_scripts, not trusted
    yet, holding a job file."""
    out = []
    for f in config.follow_scripts():
        d = Path(config.expand(f)).resolve()
        if not config.consented(d) and (d / JOB_FILE).is_file() and d not in out:
            out.append(d)
    return out


def widen_screen(folders: list[Path]) -> consent.Screen:
    """`vigil trust --widen`: one line per `--scripts` folder with the jobs that would follow its commits, pulls and
    merges, who reaches it (anyone who can push to its remote, else anyone who can commit in it), what full trust
    means from now on, and one question."""
    from vigil.sync import remote_url

    s = consent.Screen()
    s.title("vigil", "trust --widen")
    rows = []
    for d in folders:
        try:
            jobs = preview(d / JOB_FILE)
        except Exception:  # a file that does not load still widens; its jobs are named when it loads
            jobs = []
        names = [j["name"] + (" (agent)" if j["kind"] == "agent" else "") for j in jobs]
        rows.append([config.short(d), f"{len(jobs)} job{'s' if len(jobs) != 1 else ''}",
                     ", ".join(names[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")])
    s.table("new", rows)
    s.line()
    for d in folders:
        url = remote_url(d)
        who = (f"anyone who can push to {plain_text(url, 200)} runs as you there" if url
               else "anyone who can commit in it runs as you there")
        for line in wrap(f"{config.short(d)}: {who}.", 76):
            s.note(line)
    s.line()
    for line in wrap(consent.FOLLOW_LINE.format(where="these folders" if len(folders) != 1 else "this folder"), 76):
        s.note(line)
    s.line()
    s.ask(f"Trust {'these ' + str(len(folders)) + ' folders' if len(folders) != 1 else config.short(folders[0])} "
          "fully?")
    return s


def trust_widen(tty: bool | None = None, ask=input) -> consent.Screen:
    """`vigil trust --widen`: every `--scripts` folder to full trust with one question on a terminal (`config.widen`
    each). The tick then follows what reaches them; a new unattended agent and new protected data still wait."""
    if not gate.check("widen", tty=tty):
        raise SetupError("vigil trust --widen asks the person: full trust follows pulls and agent jobs, and only their "
                         f"yes on a terminal gives it; {config.NOT_A_TERMINAL}")
    folders = widen_candidates()
    if not folders:
        s = consent.Screen()
        s.title("vigil", "trust --widen")
        s.result("same", "nothing to widen", "no folder is trusted for scripts only")
        s.line()
        return s
    if not _asked(lambda v: widen_screen(folders), ask, "trust", str(folders[0]) if len(folders) == 1 else None,
                     sum(len(preview(d / JOB_FILE)) for d in folders)):
        s = consent.Screen()
        s.result("same", "nothing changed")
        s.line()
        return s
    s = consent.Screen()
    for d in folders:
        config.widen(d)
        s.result("ok", config.short(d), "trusted")
    s.line()
    return s


def after(s, folder: Path, jobs: list[dict], st: dict, result: dict, scripts: bool,
          verbose: bool = False) -> None:
    """After the yes: the folder, then one line per job: loaded, waiting with its reason, or skipped with its reason."""
    where = config.short(folder)
    again = " already" if result["consent"] and "already" in result["consent"][0] else ""
    s.result("ok", where, ("trusted for scripts" if scripts else "trusted") + again)
    if verbose:
        for line in result["consent"]:
            s.detail(line)
    if result["early"]:  # conflicts: the folder is consented, nothing of it applied
        s.result("bad", "not applied", plain_text(result["early"][0].removeprefix("not applied").lstrip(" ,:"), 600))
        s.next_step(f"vigil apply in {where}")
        return
    done = result["done"]
    width = max(len(j["name"]) for j in jobs)
    for j in jobs:
        state_, words = st[j["name"]]
        name = j["name"]
        if state_ == "load":
            s.result("new", name, f"loaded, runs {j['when']}", name_width=width)
            for line in done:
                if line.startswith("restarted") and f"/{j['name']}  " in line:
                    s.detail(line.split("  ", 1)[-1].strip())
        elif state_ == "same":
            s.result("same", name, "unchanged, installed as the file says", name_width=width)
        elif state_ == "wait":
            s.result("same", name, f"waiting: {words}", name_width=width)
        elif state_ == "skip":
            s.result("same", name, f"skipped: {words}", name_width=width)
        elif state_ == "done":
            s.result("same", name, f"done: {words}", name_width=width)
        else:
            s.result("bad", name, f"refused: {words}", name_width=width)
    for line in done:
        action, _, rest = line.partition(" ")
        job, _, detail = rest.strip().partition("  ")
        if action in ("remove", "not"):
            s.result("removed" if action == "remove" else "bad", job.split("/", 1)[-1],
                     "removed: no longer in the job file" if action == "remove" else detail.strip())
    if verbose:
        for line in done:
            s.detail(line.strip())


def prepare(folder: Path, by_hand: bool, scripts: bool = False, file_bytes: bytes | None = None) -> dict:
    """The one read of a folder before a consent question: the commit it is at (`judged`, what the yes records), then the
    job file loaded and planned as it would be under the consent. The question and the yes execute this plan, so a file
    or a pull that changes while the question waits is not loaded and not recorded as seen. `file_bytes`: the job file
    as the question's own read saw it; the plan loads those same bytes, never a second read, and a file that differs
    from them once the plan is made was edited meanwhile and is refused. Under
    `--scripts` an agent job is taken out of the plan and waits (`waits`): the
    narrower consent loads no session, on a terminal either."""
    import contextlib

    from vigil import sync

    prepared: dict = {"judged": sync.heads_now([folder]), "project": None, "plan": None, "early": None, "error": None,
                      "waits": {}}
    try:
        with config.provisional(folder) if not scripts else contextlib.nullcontext():
            prepared["project"], prepared["plan"], prepared["early"] = plan_now(folder, by_hand, file_bytes)
    except (SystemExit, RuntimeError, OSError) as e:
        prepared["error"] = e
    plan = prepared["plan"]
    if scripts and plan is not None:
        keep = []
        for c in plan.changes:
            spec = c.spec or {}
            if c.action in ("add", "update", "settings") and spec.get("kind") == "agent":
                prepared["waits"][c.job] = "agent jobs need your look"
            else:
                keep.append(c)
        plan.changes = keep
    if file_bytes is not None and (folder / JOB_FILE).read_bytes() != file_bytes:
        raise SetupError(f"{JOB_FILE} in {config.short(folder)} changed while it was read for the question: nothing "
                         f"changed, run `vigil trust {config.short(folder)}` again")
    return prepared


def consent_and_apply(folder: Path, by_hand: bool = True, seen: dict | None = None, scripts: bool = False,
                      prepared: dict | None = None, tty: bool = False, by: str = "trust") -> dict:
    """The file applied under a consent that holds in this process only, then the folder written into trusted_roots:
    an apply that fails outright (launchd unreachable, a file that does not load) consents nothing, so the tick cannot
    load minutes later what nobody saw applied. A conflict is not a
    failure: the folder is consented and the tick reports it until a person resolves it with vigil apply there.
    `prepared` (`prepare`): the plan made before the question, executed as it is; without one it is made here.
    Returns {consent: the config lines written, early: the conflict lines or None, done: what execute did}. Full
    trust is written only with `tty` (a person at a terminal); without one, only the narrower consent. `by`: the command
    named in the entry's record (`config.record_trust`)."""
    import contextlib

    from vigil import sync

    verdict = gate.check("trust", folder=folder, yes=True, tty=tty, scripts=scripts)
    if not verdict and not config.consented(folder):
        raise SetupError(verdict.why)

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
    if applied["early"] and applied["early"][0].startswith("not applied: "):
        raise SetupError(f"{applied['early'][0]}; the folder is not consented, nothing changed")
    sync.record_trust(folder, seen)
    if scripts:
        lines = [config.add_follow_scripts(folder, by, tty)]
    elif tty:
        lines = [config.add_trusted(folder, by, True)]
    else:  # no terminal got here only for a folder already in trusted_roots: nothing is written, nothing recorded
        lines = [f"{config.short(folder)} is already in trusted_roots"]
    return dict(applied, consent=lines)


def held_jobs(folder: Path, full: bool = True, data: bytes | None = None) -> list[str]:
    """The jobs of a folder whose yes is the person's own on a terminal, each with its reason: the one rule apply, the
    tick and `--yes` share (`apply._held`), read as if the folder were consented (`full`: in trusted_roots; else with
    the `--scripts` consent, which never makes it so). A file that does not load, or a launchd that gives no listing,
    holds nothing here: the apply then fails and consents nothing. `data`: the job file as the question read it."""
    import contextlib

    from vigil import apply as applymod

    with config.provisional(folder) if full else contextlib.nullcontext():
        try:
            plan = applymod.plan(load(folder / JOB_FILE, None if data is None else data.decode()), by_hand=False)
        except (JobFileError, SystemExit, RuntimeError, OSError, UnicodeDecodeError):  # applying it fails the same way, and consents nothing
            return []
    return [f"{c.job} {c.held}" for c in plan.conflicts if c.held]


def plan_now(folder: Path, by_hand: bool = True, data: bytes | None = None) -> tuple:
    """(project, plan, early): the folder's job file loaded and planned, nothing written; `data`, the file's bytes as
    the question read them, is what loads. `early` is the lines to report instead when the file does not load or the
    plan has conflicts, else None."""
    from vigil import apply as applymod

    try:
        project = load(folder / JOB_FILE, None if data is None else data.decode())
    except (JobFileError, UnicodeDecodeError) as e:
        return None, None, [f"not applied: {e}"]
    plan = applymod.plan(project, by_hand=by_hand)
    if plan.conflicts:
        return project, plan, [f"not applied, {len(plan.conflicts)} conflict(s): " +
                               "; ".join(f"{c.project}/{c.job}: {c.detail}" for c in plan.conflicts),
                               f"resolve them with `vigil apply` in {config.short(folder)}; the tick reports the folder until then"]
    return project, plan, None


def apply_plan(folder: Path, project, plan, early: list[str] | None, applied_by: str, by_hand: bool = True,
               judged: dict | None = None) -> dict:
    """Execute a plan made by `plan_now`, as the tick would (no question); conflicts are reported, not forced.
    `by_hand` False (a --yes) holds what only the person's terminal yes loads. `judged`: the commit the question
    showed, recorded in place of HEAD. Returns {early, done}: the conflict lines instead of an apply, or execute's
    lines."""
    from vigil import apply as applymod

    if early:
        return {"early": early, "done": []}
    done = applymod.execute(plan, ended_by="trust" if applied_by == "trust" else "apply", person=by_hand, judged=judged)
    for c in plan.changes:
        if c.action in ("add", "update", "settings"):
            spec = state.read_spec(c.project, c.job)
            if spec and not spec.get("builtin"):  # vigil's own jobs come with every plan, from no folder
                state.write_spec(dict(spec, applied_by=applied_by))
    return {"early": None, "done": done}


def _project_name(folder: Path, jobs: list[dict], data: bytes | None = None) -> str | None:
    try:
        return _check(folder, jobs, data)
    except SetupError:
        return None


def setup_screen(folders: list[Path], previews: dict, st: dict, prepared: dict, names: dict, verbose: bool = False,
                 asking: bool = True) -> consent.Screen:
    """`vigil setup`'s one question for the repositories under the code folder: a line per folder (saying which of its
    jobs act without a prompt or may run any command), the marked lines of all of them, one per kind, each job named
    by its folder as the row shows it, `~/code/shop/job`, what the consent means from now on, and the question."""
    s = consent.Screen()
    s.title("vigil", "setup")
    owner = {}  # a view's name -> (its folder, its job): the folder as its row shows it, so equal last names stay apart
    covered = []
    for d in folders:
        for j in previews[d]:
            if st[d][j["name"]][0] in ("load", "same"):
                owner[f"{config.short(d)}/{j['name']}"] = (d, j["name"])
                covered.append(dict(j, name=f"{config.short(d)}/{j['name']}"))
    ranked = consent.marks(covered, reaches_protected=_reaches_protected(), command="vigil setup -v",
                           here="in these folders")
    rows = []
    for d in folders:
        jobs = previews[d]
        loads = [j["name"] for j in jobs if st[d][j["name"]][0] == "load"]
        fact = f"loads {', '.join(loads)}" if loads else "loads nothing now"
        said = {}  # what lets a job of this folder act without a prompt or run any command: the row says so too
        for m in ranked:
            if m["rank"] == 1 or m.get("wide"):
                for n in m["names"]:
                    if owner.get(n, (None,))[0] == d:
                        why = "acts without a prompt" if m["rank"] == 1 else "may run any command"
                        if why not in said.setdefault(owner[n][1], []):
                            said[owner[n][1]].append(why)
        fact += "".join(f"; {n} {consent.join_and(whys)}" for n, whys in said.items())
        rows.append([config.short(d), f"{len(jobs)} job{'s' if len(jobs) != 1 else ''}", fact])
    s.table("new", rows)
    if verbose:
        for d in folders:
            s.line()
            s.heading(config.short(d))
            p = prepared[d] if not isinstance(prepared[d], SetupError) else None
            _verbose_jobs(s, previews[d], st[d], p, names[d])
    caution(s, ranked, "vigil setup -v", verbose)
    s.note(*consent.standing(ranked, where="these folders"))
    if verbose:
        s.line()
        for line in wrap(consent.FOLDER_CONSENT, 90):
            s.note(line)
        s.line()
        s.note(f"Your yes is written to {config.path()} (trusted_roots).")
    if asking:
        s.line()
        n = sum(1 for d in folders for j in previews[d] if st[d][j["name"]][0] == "load")
        s.ask(f"Trust these {len(folders)} folder{'s' if len(folders) != 1 else ''} and load {n} job{'s' if n != 1 else ''}"
              f"{consent.question_tail(ranked)}?")
    return s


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
          trust_dirs: list[Path] | None = None, verbose: bool = False) -> list[str]:
    """Once per machine; every step says what it did; a second run finds everything done. On a terminal the
    repositories under the code folder that hold a job file are the candidates, named in one question (plus any
    `--trust` folder). With `--yes` (an installer, nobody reads the output first) only the `--trust` folders are
    trusted, and only when no job there needs the person's own word; off a terminal for script jobs only, as `vigil
    trust --yes` does there (agent jobs refuse the folder); every other repository stays "new" in the
    tick's report (a cloned stranger's job file must not ride on
    another tool's installer)."""
    from vigil import interp, sync

    tty = gate.at_terminal(tty)
    # an installer's --yes trusts its --trust folders for script jobs only (`trust`): the gate's named grant
    narrow = yes and gate.check("trust", yes=True, tty=tty, scripts=True).by == gate.NARROW_SCRIPTS
    trust_dirs = [Path(config.expand(d)).resolve() for d in (trust_dirs or [])]
    for d in trust_dirs:
        if not (d / JOB_FILE).is_file():
            raise SetupError(f"--trust {config.short(d)}: no {JOB_FILE} there")
    code = (Path(config.expand(code)).resolve() if code else None) or config.code_root()
    if code is None:
        if not tty:
            raise SetupError("no code folder is recorded: say `vigil setup --code <folder>`, or set code_root in the config")
        try:
            answer = ask("the folder that holds your repositories (empty: none): ").strip()
        except (EOFError, KeyboardInterrupt):
            answer = ""
        code = Path(config.expand(answer)).resolve() if answer else None
    if code is not None and not code.is_dir():
        raise SetupError(f"{code} is not a folder")
    out = [f"code folder: {code}" if code else "no code folder: the repositories to trust are only those named with --trust"]
    if not tty and not yes:
        raise SetupError("vigil setup is the person's command: run it on a terminal (an installer that asked them itself "
                         f"passes --code {config.short(code)} --yes). It would: trust the repositories under {config.short(code)} "
                         "that hold a vigil/jobs.toml, turn the tick on, make vigil's two interpreters, and offer the Claude Code plugin.")
    # 1. the interpreters, first: the launchers written below then start them from the beginning
    try:
        if interp.complete():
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
        read = {d: (d / JOB_FILE).read_bytes() for d in candidates}  # the one read each question and plan come from
        previews = {d: preview(d / JOB_FILE, read[d]) for d in candidates}
        from vigil import sync

        seen = {d: sync.trust_snapshot(d) for d in candidates}  # the bytes this question names
        if yes:
            held = {d: h for d in candidates if (h := held_jobs(d, full=not narrow, data=read[d]))}
            for d in candidates:
                if narrow:  # off a terminal the narrower consent: it loads no session
                    agents = [f"{j['name']}: an agent job" for j in previews[d] if j["here"] and j["kind"] == "agent"]
                    if agents:
                        held[d] = held.get(d, []) + agents
                elif config.follows_scripts(d, standing=True):  # full trust follows pulls and agent jobs, which --scripts kept waiting
                    held[d] = ["widening a `--scripts` folder to full trust is the person's yes on a terminal"] + held.get(d, [])
            candidates = [d for d in candidates if d not in held]
        prepared = {}
        for d in candidates:  # the plan the yes executes, made before the question waits
            try:
                prepared[d] = prepare(d, by_hand=not yes, scripts=narrow, file_bytes=read[d])
            except SetupError as e:
                prepared[d] = e
        if candidates:
            names = {d: _project_name(d, previews[d], read[d]) for d in candidates}
            st = {d: states(names[d], previews[d], None if isinstance(prepared[d], SetupError) else prepared[d], narrow)
                  for d in candidates}

            def build(v: bool, asking: bool = True) -> consent.Screen:
                return setup_screen(candidates, previews, st, prepared, names, verbose=v, asking=asking)

            if narrow:  # no screen of full trust: it is not what this gives; each folder says so after its result
                agreed = True
            elif yes:
                out += [line for line in build(verbose, asking=False) if line]
                agreed = True
            else:
                agreed = _asked(lambda v: build(v or verbose), ask, "setup", str(candidates[0]) if len(candidates) == 1 else None,
                                sum(len(previews[d]) for d in candidates))
            if agreed:
                for d in candidates:
                    try:
                        if isinstance(prepared[d], SetupError):
                            raise prepared[d]
                        result = consent_and_apply(d, by_hand=not yes, seen=seen[d], prepared=prepared[d],
                                                   scripts=narrow, tty=tty, by="setup")
                    except SetupError as e:
                        out.append(f"✗ {config.short(d)}: {e}")
                        continue
                    shown = consent.Screen()
                    after(shown, d, previews[d], st[d], result, narrow, verbose)
                    out += [line.removeprefix("  ") for line in shown]
                    if narrow:
                        out.append(NARROWED_LINE.format(where=config.short(d)))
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
    from vigil import jobfile

    market = plugin_source()
    cmds = [f"claude plugin marketplace add {market or '<vigil checkout>'}", "claude plugin install vigil@vigil"]
    claude = jobfile.resolve_tool("claude")
    if not claude or not Path(claude).exists():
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
    except (EOFError, KeyboardInterrupt):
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
