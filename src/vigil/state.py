"""Local state: one directory per job holding its applied spec, heartbeat, lock and run logs.

Layout under $VIGIL_STATE_DIR (default ~/.local/state/vigil):

    <project>/<job>/spec.json       what `apply` installed (the wrapper reads it)
    <project>/<job>/heartbeat.json  what the last run did, or what the current run is doing
    <project>/<job>/lock            held by a running wrapper (flock)
    <project>/<job>/logs/*.log      one file per run
    <project>/<job>/launchd.log     the wrapper's own stdout/stderr, as launchd captured it
"""

from __future__ import annotations

import datetime as dt
import json
import os
import stat
import tempfile
from pathlib import Path


def private_open(path: Path, mode: str, fresh: bool = False):
    """open(), but the file is readable by its owner only (logs hold job output): one it creates from the first byte,
    one that existed with wider bits from now on. A symlink at the path is refused, not followed. `fresh`: a temp
    name that is replaced afterwards; whatever is there is removed first and the file must be new (O_EXCL)."""
    flags = {"w": os.O_WRONLY | os.O_CREAT | os.O_TRUNC, "a": os.O_WRONLY | os.O_CREAT | os.O_APPEND,
             "a+": os.O_RDWR | os.O_CREAT | os.O_APPEND}[mode] | os.O_NOFOLLOW
    if fresh:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        flags |= os.O_EXCL
    fd = os.open(path, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        return os.fdopen(fd, mode)
    except BaseException:
        os.close(fd)
        raise


def ensure_dir(path: Path) -> Path:
    """mkdir -p with 0700 for what it creates (the state root and job directories); the state root, when it is there
    already and the person's own, is made 0700 too: an older vigil or a hand mkdir may have left it readable by every
    account, and its listing names the projects and jobs."""
    missing = []
    p = path
    while not p.exists():
        missing.append(p)
        p = p.parent
    for d in reversed(missing):
        d.mkdir(mode=0o700, exist_ok=True)
    root = state_root()
    if path == root or root in path.parents:
        try:
            st = root.lstat()
            if stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and stat.S_IMODE(st.st_mode) & 0o077:
                root.chmod(0o700)
        except OSError:
            pass
    return path


def state_root() -> Path:
    from vigil import config

    env = os.environ.get("VIGIL_STATE_DIR")
    if env:
        return Path(config.expand(env))
    base = os.environ.get("XDG_STATE_HOME") or config._account_home() / ".local" / "state"
    return Path(base) / "vigil"


def job_dir(project: str, job: str) -> Path:
    return state_root() / project / job


def now() -> dt.datetime:
    return dt.datetime.now().astimezone()


def iso(t: dt.datetime | None) -> str | None:
    return t.isoformat(timespec="seconds") if t else None


def parse_iso(s: str | None) -> dt.datetime | None:
    return dt.datetime.fromisoformat(s) if s else None


def write_json(path: Path, data: dict) -> None:
    ensure_dir(path.parent)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def read_json(path: Path) -> dict | None:
    """The JSON object in the file; None when it is missing, unreadable (any OSError, bytes that are not UTF-8, JSON
    that does not parse: all ValueError), or JSON that is not an object (a list or a number in a state file would stop
    every reader that asks it for a key). A job's own script can write its heartbeat: no byte in it may stop a reader."""
    try:
        data = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _spec_is_its_own(spec: dict, project: str, job: str) -> bool:
    """Whether a spec read from a job's folder belongs to it: its project, job and label are that folder's
    (`vigil.<project>.<job>`). A spec with another label is no job of vigil's: nothing runs, unloads or removes the
    launch agent it names."""
    return (isinstance(spec, dict) and spec.get("project") == project and spec.get("job") == job
            and spec.get("label") == f"vigil.{project}.{job}")


def read_spec(project: str, job: str) -> dict | None:
    """The installed spec of project/job, or None when there is none, it is not valid JSON, or it is not this job's
    (`_spec_is_its_own`): the one place a spec is read."""
    spec = read_json(job_dir(project, job) / "spec.json")
    return spec if spec is not None and _spec_is_its_own(spec, project, job) else None


def write_spec(spec: dict, fresh: bool = False) -> None:
    """Write a job's spec, and record its digest and hashes in the config folder's record store
    (`config.record_installed`), which `vigil start`, `vigil restart` and every fire compare against. `fresh`: a spec
    built from the job file (apply's install, a settings change): recorded always. Any other write changes a spec read
    from the state folder, and is recorded only when the file there now is the one vigil recorded (or there is no
    file and no record): a spec changed outside vigil is never recorded by a write that read it back, so the job stays
    refused until an apply writes it fresh."""
    from vigil import config

    with config._records_lock():
        path = job_dir(spec["project"], spec["job"]) / "spec.json"
        name = f"{spec['project']}/{spec['job']}"
        ok = fresh
        if not ok:
            on_disk = read_json(path)
            ok = (config.installed_record(name) is None if on_disk is None and not path.exists()
                  else on_disk is not None and config.spec_unrecorded(on_disk) is None)
        write_json(path, spec)
        if ok:
            config.record_installed(spec)


def mark_done(project: str, job: str) -> dict | None:
    """Record in the spec that this one-off job has had its run; apply then leaves it alone."""
    spec = read_spec(project, job)
    if spec is None:
        return None
    spec["done_at"] = iso(now())
    write_spec(spec)
    return spec


def remove_spec(project: str, job: str) -> None:
    from vigil import config

    try:
        (job_dir(project, job) / "spec.json").unlink()
    except FileNotFoundError:
        pass
    config.drop_installed(f"{project}/{job}")


def read_heartbeat(project: str, job: str) -> dict:
    """The job's heartbeat; {} when missing or JSON that is not an object (a list or a number in the file would stop
    status and both feeds). A file that is there and cannot be read as JSON (a byte that is not UTF-8, say) reads as
    {"unreadable": why}: status shows that job unreadable and every other job as it is; the next write replaces it."""
    path = job_dir(project, job) / "heartbeat.json"
    data = read_json(path)
    if data is not None:
        return data
    try:
        json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        return {"unreadable": f"its heartbeat {path} cannot be read: {type(e).__name__}"}
    return {}


# heartbeat fields no code reads any more, dropped at the next write: channel and last_usage_delta (retired in
# 0.7.4); last_skip, current_log, current_trigger and last_tokens (0.7.27: the skip count, the run record and the logs
# folder say the same)
RETIRED_HEARTBEAT = ("channel", "last_usage_delta", "last_skip", "current_log", "current_trigger", "last_tokens")


def update_heartbeat(project: str, job: str, **fields) -> dict:
    hb = read_heartbeat(project, job)
    hb.pop("unreadable", None)  # a heartbeat that could not be read is replaced, not carried on
    hb.update(fields)
    for k in RETIRED_HEARTBEAT:
        hb.pop(k, None)
    hb["project"], hb["job"] = project, job
    write_json(job_dir(project, job) / "heartbeat.json", hb)
    return hb


def unclaimed_dirs() -> list[Path]:
    """Job directories that hold a run's traces (runs.jsonl or heartbeat.json) but no spec.json: no installed job
    claims them (a job that left its file, or moved to another project name). `cost` skips them and `status -v`
    names them; nothing deletes them, a person does."""
    root = state_root()
    if not root.is_dir():
        return []
    return sorted(j for p in root.iterdir() if p.is_dir() for j in p.iterdir()
                  if j.is_dir() and not (j / "spec.json").exists()
                  and ((j / "runs.jsonl").exists() or (j / "heartbeat.json").exists()))


def installed_specs(project: str | None = None, include_unreadable: bool = False) -> list[dict]:
    """Every installed spec. With include_unreadable, a spec.json that is not valid JSON, or not its job's
    (`_spec_is_its_own`), is returned too, as {"project", "job", "unreadable": why}, so a status can show it instead of
    hiding it; nothing removes or unloads such a one."""
    root = state_root()
    if not root.is_dir():
        return []
    out = []
    projects = [root / project] if project else sorted(p for p in root.iterdir() if p.is_dir())
    for pdir in projects:
        if not pdir.is_dir():
            continue
        for jdir in sorted(pdir.iterdir()):
            if not jdir.is_dir():
                continue
            spec = read_json(jdir / "spec.json")
            if spec and _spec_is_its_own(spec, pdir.name, jdir.name):
                out.append(spec)
            elif include_unreadable and (jdir / "spec.json").is_file():
                why = ("spec.json is not valid JSON" if not spec else
                       f"spec.json is not this job's (label {str(spec.get('label'))[:60]!r}, not vigil.{pdir.name}.{jdir.name})")
                out.append({"project": pdir.name, "job": jdir.name, "unreadable": why})
    return out


def answers_path() -> Path:
    return state_root() / "answers.jsonl"


def log_answer(shown: dt.datetime, command: str, folder: str | None, answer: str, jobs: int) -> None:
    """One row per y/N answer a person gave at a consent screen: when it was shown and answered, the command, the folder
    (None for several), yes or no and how many jobs it covered. No question text, nothing typed beyond y or n. A log
    that cannot be written never stops the answer."""
    row = {"shown": iso(shown), "answered": iso(now()), "command": command, "folder": folder, "answer": answer,
           "jobs": jobs}
    try:
        ensure_dir(state_root())
        with private_open(answers_path(), "a") as f:
            f.write(json.dumps(row, sort_keys=True) + "\n")
    except OSError:
        pass


def answers_summary(days: int = 7, at: dt.datetime | None = None) -> dict:
    """{"asked", "yes", "within_5s"} over the rows answered in the last `days` days."""
    at = at or now()
    out = {"asked": 0, "yes": 0, "within_5s": 0}
    try:
        lines = answers_path().read_text().splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            r = json.loads(line)
            done, shown = parse_iso(r["answered"]), parse_iso(r["shown"])
        except (ValueError, KeyError, TypeError):
            continue
        if done is None or shown is None or done < at - dt.timedelta(days=days):
            continue
        out["asked"] += 1
        out["yes"] += r.get("answer") == "yes"
        out["within_5s"] += (done - shown).total_seconds() <= 5
    return out
