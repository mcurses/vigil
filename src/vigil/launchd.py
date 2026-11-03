"""Rendering job specs into launchd agents and loading them."""

from __future__ import annotations

import hashlib
import os
import plistlib
import subprocess
import sys
from pathlib import Path

from vigil import state

DEFAULT_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def agents_dir() -> Path:
    return Path(os.environ.get("VIGIL_LAUNCH_AGENTS_DIR") or os.path.expanduser("~/Library/LaunchAgents"))


def plist_path(label: str) -> Path:
    return agents_dir() / f"{label}.plist"


def _launchctl() -> str:
    return os.environ.get("VIGIL_LAUNCHCTL") or "launchctl"


def _domain() -> str:
    return f"gui/{os.getuid()}"


def launcher_path(project: str, job: str) -> Path:
    """The per-job program launchd starts. macOS names a background item after its program's file name (in the
    "App Background Activity" notice and in Login Items), so the name says what runs: vigil-<project>-<job>."""
    return state.job_dir(project, job) / f"vigil-{project}-{job}"


def launcher_script(spec: dict) -> str:
    """A tiny Python shim, like a console script: this very interpreter, so the installed vigil is used."""
    why = " ".join(str(spec.get("why", "")).split())
    return (
        f"#!{sys.executable}\n"
        f"# vigil job {spec['project']}/{spec['job']}: {why}\n"
        "# Written by `vigil apply`; launchd starts it. Edit the job file, not this.\n"
        "import sys\n"
        "from vigil.cli import main\n"
        f"sys.exit(main(['_run', {spec['project']!r}, {spec['job']!r}]))\n"
    )


def write_launcher(spec: dict) -> Path:
    path = launcher_path(spec["project"], spec["job"])
    state.ensure_dir(path.parent)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(launcher_script(spec))
    tmp.chmod(0o700)
    os.replace(tmp, path)
    return path


def wrapper_argv(project: str, job: str) -> list[str]:
    return [str(launcher_path(project, job))]


def render(spec: dict) -> bytes:
    sched = spec["schedule"]
    jdir = state.job_dir(spec["project"], spec["job"])
    home = os.path.expanduser("~")
    plist: dict = {
        "Label": spec["label"],
        "ProgramArguments": wrapper_argv(spec["project"], spec["job"]),
        "WorkingDirectory": spec["cwd"],
        "EnvironmentVariables": {
            "PATH": f"{home}/.local/bin:{DEFAULT_PATH}",
            "VIGIL_STATE_DIR": str(state.state_root()),
        },
        "StandardOutPath": str(jdir / "launchd.log"),
        "StandardErrorPath": str(jdir / "launchd.log"),
        "ProcessType": "Background",
    }
    if sched.get("every_s"):
        plist["StartInterval"] = int(sched["every_s"])
    elif sched.get("calendar"):
        cal = sched["calendar"]
        plist["StartCalendarInterval"] = cal[0] if len(cal) == 1 else cal
    if sched.get("keepalive"):
        plist["KeepAlive"] = True
        plist["RunAtLoad"] = True
        plist["ThrottleInterval"] = int(spec.get("restart_delay_s") or 10)
    elif spec.get("run_at_load"):
        plist["RunAtLoad"] = True
    return plistlib.dumps(plist, sort_keys=True)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def loaded_labels() -> dict[str, int | None]:
    """Labels known to launchd in this login session, with their pid when running."""
    try:
        out = subprocess.run([_launchctl(), "list"], capture_output=True, text=True, check=False).stdout
    except FileNotFoundError:
        return {}
    labels: dict[str, int | None] = {}
    for line in out.splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) == 3:
            pid = parts[0].strip()
            labels[parts[2].strip()] = int(pid) if pid.isdigit() else None
    return labels


def load(label: str, path: Path) -> None:
    unload(label)
    res = subprocess.run([_launchctl(), "bootstrap", _domain(), str(path)], capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"launchctl bootstrap {label} failed: {res.stderr.strip() or res.stdout.strip()}")


def unload(label: str) -> None:
    subprocess.run([_launchctl(), "bootout", f"{_domain()}/{label}"], capture_output=True, text=True)


def kickstart(label: str) -> None:
    subprocess.run([_launchctl(), "kickstart", f"{_domain()}/{label}"], capture_output=True, text=True)
