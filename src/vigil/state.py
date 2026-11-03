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
import tempfile
from pathlib import Path


def state_root() -> Path:
    env = os.environ.get("VIGIL_STATE_DIR")
    if env:
        return Path(env).expanduser()
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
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
    path.parent.mkdir(parents=True, exist_ok=True)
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
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except json.JSONDecodeError:
        return None


def read_spec(project: str, job: str) -> dict | None:
    return read_json(job_dir(project, job) / "spec.json")


def write_spec(spec: dict) -> None:
    write_json(job_dir(spec["project"], spec["job"]) / "spec.json", spec)


def remove_spec(project: str, job: str) -> None:
    try:
        (job_dir(project, job) / "spec.json").unlink()
    except FileNotFoundError:
        pass


def read_heartbeat(project: str, job: str) -> dict:
    return read_json(job_dir(project, job) / "heartbeat.json") or {}


def update_heartbeat(project: str, job: str, **fields) -> dict:
    hb = read_heartbeat(project, job)
    hb.update(fields)
    hb["project"], hb["job"] = project, job
    write_json(job_dir(project, job) / "heartbeat.json", hb)
    return hb


def installed_specs(project: str | None = None) -> list[dict]:
    root = state_root()
    if not root.is_dir():
        return []
    out = []
    projects = [root / project] if project else sorted(p for p in root.iterdir() if p.is_dir())
    for pdir in projects:
        if not pdir.is_dir():
            continue
        for jdir in sorted(pdir.iterdir()):
            spec = read_json(jdir / "spec.json")
            if spec:
                out.append(spec)
    return out
