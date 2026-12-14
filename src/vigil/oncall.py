"""On-call agents: a kept session in a person's folder that vigil keeps in its own job file, never in that folder.

    vigil oncall add <folder> --name N --brief TEXT [--channel SPEC]... [--wake-check CMD]
          [--mode default|plan|acceptEdits] [--profile P] [--sleep-after 3d] (--print | --yes)
    vigil oncall list [--json]
    vigil oncall remove <name>

The jobs live in `<config dir>/oncall/vigil/jobs.toml` (project `oncall`), each brief in
`<config dir>/oncall/briefs/<name>/brief.md`; a job's `cwd` is the person's folder, and nothing is written there or
committed. `oncall add` applies the job itself: the folder is not a trusted root and the tick does not follow it.
A session sleeps after `sleep_after` without a new turn, and its wake check wakes it (wake.py).

The consent is the per-job yes `oncall add` records: on a terminal it asks; `--yes` gives it only in default or plan
mode (acceptEdits changes files without asking: that is the terminal's question) and where a yes without a terminal
may load (nothing protected, no Claude files in the folder that run commands), and otherwise refuses with the reason.
Remote Control is not offered here.
"""

from __future__ import annotations

import getpass
import json
import os
import shlex
import shutil
import sys
import tomllib
from pathlib import Path

from vigil import config, state

PROJECT = "oncall"
FOLDER = "oncall"
DEFAULT_SLEEP_AFTER = "3d"
# the modes an on-call session may take, as the CLI names them -> the job file's permission
MODES = {"default": "manual", "plan": "plan", "acceptEdits": "acceptEdits"}
ACCEPT_EDITS_WORDS = ("In acceptEdits it changes files in {folder} without asking, also while nobody is attached; "
                      "that yes is yours on a terminal: --yes never gives it.")
# the modes `oncall add --yes` may give without a terminal: the session asks before it changes a file
YES_MODES = ("default", "plan")
SHARE_LINE = ("To share this job, move its entry (and its brief) into the repository's vigil/jobs.toml by hand; "
              "`vigil oncall add` writes nothing there.")


class OncallError(Exception):
    """A refusal, in one sentence."""


def root() -> Path:
    """vigil's folder of on-call jobs, beside its config file."""
    return Path(config.expand(str(config.path()))).parent / FOLDER


def job_file() -> Path:
    return root() / "vigil" / "jobs.toml"


def brief_rel(name: str) -> str:
    return f"briefs/{name}/brief.md"


def is_root(path) -> bool:
    """Whether `path` is vigil's on-call folder (by real path)."""
    if not path:
        return False
    try:
        return os.path.realpath(str(path)) == os.path.realpath(str(root()))
    except (OSError, config.ConfigError):
        return False


def is_oncall(spec: dict | None) -> bool:
    """An installed job of the on-call file."""
    return bool(spec) and spec.get("project") == PROJECT and is_root(spec.get("root"))


# --- the file ---------------------------------------------------------------------------------------------------------

def _read() -> dict:
    """The on-call file's jobs, as raw tables in their order; {} when there is none yet."""
    path = job_file()
    if not path.is_file():
        return {}
    data = tomllib.loads(path.read_text())
    jobs = data.get("job") or {}
    return dict(jobs) if isinstance(jobs, dict) else {}


def _value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, list):
        return "[" + ", ".join(_value(x) for x in v) + "]"
    return json.dumps(v)  # a JSON string is a TOML basic string


def render(jobs: dict) -> str:
    """The whole on-call file: vigil writes it, from data, never by editing text."""
    out = ["# Written by `vigil oncall add` and `vigil oncall remove`; edits by hand are overwritten.",
           f'project = "{PROJECT}"']
    for name, raw in jobs.items():
        out += ["", f"[job.{name}]"] + [f"{k} = {_value(v)}" for k, v in raw.items()]
    return "\n".join(out) + "\n"


def _write(jobs: dict) -> None:
    path = job_file()
    state.ensure_dir(path.parent)
    with state.private_open(path, "w") as f:
        f.write(render(jobs))


def _write_brief(name: str, text: str) -> Path:
    path = root() / brief_rel(name)
    state.ensure_dir(path.parent)
    with state.private_open(path, "w") as f:
        f.write(text.rstrip("\n") + "\n")
    return path


def _drop_brief(name: str) -> None:
    shutil.rmtree(root() / "briefs" / name, ignore_errors=True)


def entry(folder: Path, name: str, mode: str, profile: str | None, channels: list[str], wake_check: str | None,
          sleep_after: str) -> dict:
    """The job table `oncall add` writes."""
    from vigil.jobfile import this_host

    raw: dict = {"kind": "agent", "keepalive": True, "cwd": str(folder), "brief": brief_rel(name),
                 "permission": MODES[mode]}
    if profile:
        raw["profile"] = profile
    if channels:
        raw["channels"] = list(dict.fromkeys(channels))
    if wake_check:
        raw["wake_check"] = shlex.split(wake_check)
    raw["sleep_after"] = sleep_after
    raw.update(host=this_host(), owner=f"human:{getpass.getuser()}", why=f"on call in {config.short(folder)}")
    return raw


# --- add --------------------------------------------------------------------------------------------------------------

def _check_args(folder: Path, name: str, brief: str, mode: str, channels: list[str]) -> None:
    from vigil.jobfile import _CHANNEL, is_job_ref

    if not folder.is_dir():
        raise OncallError(f"{folder} is not a folder")
    if is_root(folder) or str(folder).startswith(os.path.realpath(str(root())) + os.sep):
        raise OncallError(f"{folder} is vigil's own on-call folder; name the folder the session works in")
    if not is_job_ref(PROJECT, name):
        raise OncallError(f"{name}: not a job name (lowercase letters, digits, '-' and '_')")
    if mode not in MODES:
        why = ("acts as you without a prompt; an on-call session takes default, plan or acceptEdits"
               if mode in config.UNATTENDED_MODES else "an on-call session takes default, plan or acceptEdits")
        raise OncallError(f"--mode {mode}: {why}")
    if not brief.strip():
        raise OncallError("--brief is empty: say what the session is on call for")
    bad = [c for c in channels if not _CHANNEL.fullmatch(c)]
    if bad:
        raise OncallError(f"--channel {bad[0]!r}: a channel is one word of letters, digits and : @ / . _ -")
    if name in _read():
        raise OncallError(f"an on-call job {name} exists; `vigil oncall remove {name}` first")


def _spec(raw: dict, name: str, brief: str):
    """The job as apply would install it, parsed from a copy of the on-call folder so nothing is written yet."""
    import tempfile

    from vigil.jobfile import JobFileError, _parse_job
    from vigil.schedule import ScheduleError

    with tempfile.TemporaryDirectory(prefix="vigil-oncall-") as tmp:
        b = Path(tmp) / brief_rel(name)
        b.parent.mkdir(parents=True)
        b.write_text(brief)
        try:
            job = _parse_job(PROJECT, name, raw, Path(tmp))
            spec = job.to_spec()
        except (JobFileError, ScheduleError) as e:
            raise OncallError(str(e)) from None
    top = Path(os.path.realpath(root()))  # as load() makes a root: its real path
    added = str(top / Path(brief_rel(name)).parent)
    agent = dict(spec["agent"], add_dirs=[added])
    return dict(spec, root=str(top), agent=agent)


def _hold(spec: dict) -> str | None:
    """Why a yes without a terminal may not load this job (apply's own fixed list), or None."""
    from vigil import apply as applymod

    return applymod._held(spec, None) or applymod._local_held(spec, None)


def screen(spec: dict, raw: dict, verbose: bool = False, asking: bool = True, printing: bool = False):
    """What a yes keeps: the session, its folder, what it may do there, its sleep and wake; the question last."""
    from vigil import consent
    from vigil import setup as setupmod

    a = spec["agent"]
    folder = spec["cwd"]
    s = consent.Screen()
    s.title("vigil", "oncall add")
    s.heading(f"{PROJECT}/{spec['job']}", "on-call session")
    mode = next((k for k, v in MODES.items() if v == a.get("permission")), a.get("permission"))
    s.note(consent.plain_text(
        f"One Claude session as you (profile {a.get('account', 'default')}, {mode} mode) in {config.short(folder)}, "
        f"started again whenever it exits, that you join with `vigil attach {PROJECT}/{spec['job']}`.", 400))
    s.note(f"Nothing is written into {config.short(folder)}; the job and its brief live in {config.short(root())}.")
    ranked = consent.marks([consent.view_from_spec(spec)], command="vigil oncall add --print")
    setupmod.caution(s, ranked, "vigil oncall add --print", verbose)
    if a.get("permission") == "acceptEdits":
        s.note(ACCEPT_EDITS_WORDS.format(folder=config.short(folder)))
    if a.get("channels"):
        s.note(consent.plain_text("It loads development channels " + ", ".join(a["channels"])
                                  + ": servers that send it messages without a prompt.", 400))
    sleep_s = a.get("sleep_after_s") or 0
    if sleep_s:
        from vigil.schedule import format_duration

        s.note(f"It sleeps after {format_duration(sleep_s)} without a new turn"
               + (f"; `{consent.plain_text(shlex.join(spec['wake_check']), 200)}` tells the tick when mail waits, "
                  "and a wake starts it (at most 6 a day, 10 min apart); the mail itself never passes through vigil."
                  if spec.get("wake_check") else "; `vigil run` wakes it."))
    if spec.get("wake_check"):
        from vigil.jobfile import unhashed_script

        unhashed = unhashed_script(spec)  # a program vigil records no file of: named, as a precheck's is
        if unhashed:
            s.note(consent.plain_text(unhashed, 400))
    if printing:
        s.note(SHARE_LINE)
    s.line()
    if asking:
        s.ask("Keep this session on call?")
    return s


def _install(name: str, spec: dict, person: bool) -> list[str]:
    """Apply the on-call file and take this job's change: the plan's other jobs are not touched here."""
    from vigil import apply as applymod
    from vigil.jobfile import load

    project = load(job_file())
    job = next(j for j in project.jobs if j.name == name)
    applymod.record_kept_yes(job.to_spec(), "session")  # the yes this command was given, for this one job
    plan = applymod.plan(project, by_hand=person)
    mine = [c for c in plan.changes if c.project == PROJECT and c.job == name]
    bad = [c for c in mine if c.action == "conflict"]
    if bad or not mine:
        raise OncallError(bad[0].detail if bad else f"{name}: apply made no change for it")
    done = applymod.execute(applymod.Plan(mine), ended_by="apply", person=person)
    for c in mine:
        installed = state.read_spec(c.project, c.job)
        if installed:
            state.write_spec(dict(installed, applied_by="oncall"))
    return done


def add(folder, name: str, brief: str, channels: list[str] | None = None, wake_check: str | None = None,
        mode: str = "default", profile: str | None = None, sleep_after: str = DEFAULT_SLEEP_AFTER,
        print_only: bool = False, yes: bool = False, tty: bool | None = None, ask=input) -> int:
    """`vigil oncall add`: 0 when the job was added (or shown, with print_only), 1 when held or declined."""
    from vigil import apply as applymod

    folder = Path(config.expand(str(folder))).resolve()
    channels = list(channels or [])
    _check_args(folder, name, brief, mode, channels)
    raw = entry(folder, name, mode, profile, channels, wake_check, sleep_after)
    spec = _spec(raw, name, brief)
    if print_only:
        screen(spec, raw, verbose=True, asking=False, printing=True).show()
        return 0
    tty = (os.isatty(0) and os.isatty(1)) if tty is None else tty
    if yes and mode not in YES_MODES:
        print(f"vigil: oncall add {name}: held: --mode {mode} changes files in {config.short(folder)} without asking; "
              "that yes is the person's on a terminal: run the same `vigil oncall add` without --yes and answer its "
              f"question; --yes covers {' and '.join(YES_MODES)} only", file=sys.stderr)
        return 1
    if yes:
        held = _hold(spec)
        if held:
            print(f"vigil: oncall add {name}: held: {held}; on a terminal, run the same `vigil oncall add` without "
                  "--yes and answer its question", file=sys.stderr)
            return 1
    elif not tty:
        print(f"vigil: oncall add {name}: no terminal to ask on; `vigil oncall add ... --print` shows what a yes "
              "keeps, and --yes gives it where a yes without a terminal may", file=sys.stderr)
        return 1
    else:
        from vigil import setup as setupmod

        if not setupmod._asked(lambda v: screen(spec, raw, verbose=v), ask, "oncall add", str(folder), 1):
            print("nothing added")
            return 1
    jobs = _read()
    before = job_file().read_text() if job_file().is_file() else None
    _write_brief(name, brief)
    _write({**jobs, name: raw})
    try:
        done = _install(name, spec, person=not yes)
    except Exception as e:
        applymod.forget_kept_yes(PROJECT, name)
        _drop_brief(name)
        if before is None:
            job_file().unlink(missing_ok=True)
        else:
            with state.private_open(job_file(), "w") as f:
                f.write(before)
        if isinstance(e, OncallError):
            print(f"vigil: oncall add {name}: nothing added: {e}", file=sys.stderr)
            return 1
        raise
    for line in done:
        print(line)
    print(f"on call: {PROJECT}/{name} in {config.short(folder)}; join it with `vigil attach {PROJECT}/{name}`")
    return 0


# --- list and remove --------------------------------------------------------------------------------------------------

def rows() -> list[dict]:
    """Each on-call job of the file, with its installed state."""
    from vigil import status as statusmod

    jobs = _read()
    installed = {j["job"]: j for j in statusmod.collect(PROJECT)["jobs"]} if jobs else {}
    out = []
    for name, raw in jobs.items():
        kept = (installed.get(name) or {}).get("kept") or {}
        out.append({"name": name, "folder": raw.get("cwd"), "mode": raw.get("permission"),
                    "profile": raw.get("profile") or "default", "channels": raw.get("channels") or [],
                    "wake_check": raw.get("wake_check"), "sleep_after": raw.get("sleep_after"),
                    "installed": name in installed,
                    "state": kept.get("state") or ("installed" if name in installed else "not installed"),
                    "since": kept.get("since"), "attach": f"vigil attach {PROJECT}/{name}"})
    return out


def list_jobs(as_json: bool = False) -> int:
    rs = rows()
    if as_json:
        print(json.dumps({"file": str(job_file()), "jobs": rs}, indent=1))
        return 0
    if not rs:
        print("no on-call jobs; `vigil oncall add <folder> --name N --brief TEXT` adds one")
        return 0
    for r in rs:
        print(f"{r['name']:16} {r['state']:13} {config.short(r['folder'] or '')}  ({r['mode']}, profile {r['profile']})")
    return 0


def remove(name: str) -> int:
    """Unload the job, then delete its entry and its brief; no question."""
    from vigil import apply as applymod
    from vigil.jobfile import load

    jobs = _read()
    if name not in jobs and state.read_spec(PROJECT, name) is None:
        print(f"vigil: oncall remove: no on-call job {name}", file=sys.stderr)
        return 1
    jobs.pop(name, None)
    _write(jobs)
    project = load(job_file())
    plan = applymod.plan(project, by_hand=True)
    mine = [c for c in plan.changes if c.project == PROJECT and c.job == name and c.action == "remove"]
    for line in applymod.execute(applymod.Plan(mine), ended_by="apply", person=True):
        print(line)
    applymod.forget_kept_yes(PROJECT, name)
    _drop_brief(name)
    print(f"removed the on-call job {name}")
    return 0
