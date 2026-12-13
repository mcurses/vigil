"""The macOS backend: job specs rendered into launchd agents (one plist each), loaded with launchctl.

Callers reach it through vigil.backend, which picks it on macOS."""

from __future__ import annotations

import os
import plistlib
import subprocess
import time
from pathlib import Path

from vigil import state
from vigil.backend import fire_env, private_write, wrapper_argv

# a test sandbox: the agents folder and launchctl named by these, outside ~/Library and not /bin/launchctl
SANDBOX = ("VIGIL_LAUNCH_AGENTS_DIR", "VIGIL_LAUNCHCTL", ("Library",), ("/bin/launchctl",))


def agents_dir() -> Path:
    from vigil import config

    return Path(os.environ.get("VIGIL_LAUNCH_AGENTS_DIR") or config._account_home() / "Library" / "LaunchAgents")


def plist_path(label: str) -> Path:
    return agents_dir() / f"{label}.plist"


def unit_paths(label: str) -> list[Path]:
    return [plist_path(label)]


def read_installed(label: str) -> bytes | None:
    path = plist_path(label)
    return path.read_bytes() if path.exists() else None


def write_installed(label: str, data: bytes) -> None:
    private_write(plist_path(label), data)


def notes() -> list[str]:
    return []


def _launchctl() -> str:
    from vigil import config

    # never a launchctl from the caller's PATH or environment; a test sandbox names its stand-in
    return (os.environ.get("VIGIL_LAUNCHCTL") if config.sandboxed() else None) or "/bin/launchctl"


# kIOPMSystemCapabilityCPU and kIOPMSystemCapabilityGraphics (IOKit/pwr_mgt/IOPMPrivate.h)
_CAP_CPU, _CAP_GRAPHICS = 0x1, 0x2


def _ioreg() -> str:
    from vigil import config

    # never an ioreg from the caller's PATH or environment; a test sandbox names its stand-in
    return (os.environ.get("VIGIL_IOREG") if config.sandboxed() else None) or "/usr/sbin/ioreg"


def dark_wake() -> bool:
    """Whether the Mac is in a dark wake now: awake in the background (Power Nap, a maintenance or network wake) with
    the display and the user session asleep, the wake in which launchd fires interval jobs, often before the network
    is up. The read is the power manager's own: the "System Capabilities" property of IOPMrootDomain in the I/O
    Registry (`ioreg -a -r -n IOPMrootDomain -d 1`), a bit mask in which a full wake sets CPU and graphics and a dark
    wake sets CPU without graphics. It is False when the read fails or gives no number: a run is then judged as
    awake, as before this existed."""
    try:
        out = subprocess.run([_ioreg(), "-a", "-r", "-n", "IOPMrootDomain", "-d", "1"], capture_output=True,
                             timeout=5, stdin=subprocess.DEVNULL).stdout
        entries = plistlib.loads(out)
        caps = entries[0]["System Capabilities"]
    except (OSError, subprocess.SubprocessError, ValueError, plistlib.InvalidFileException, IndexError, KeyError,
            TypeError, AttributeError):
        return False
    if not isinstance(caps, int) or isinstance(caps, bool):
        return False
    return bool(caps & _CAP_CPU) and not caps & _CAP_GRAPHICS


def _domain() -> str:
    return f"gui/{os.getuid()}"


def render(spec: dict) -> bytes:
    sched = spec["schedule"]
    jdir = state.job_dir(spec["project"], spec["job"])
    plist: dict = {
        "Label": spec["label"],
        "ProgramArguments": wrapper_argv(spec["project"], spec["job"]),
        "WorkingDirectory": spec["cwd"],
        "EnvironmentVariables": fire_env(),
        "StandardOutPath": str(jdir / "launchd.log"),
        "StandardErrorPath": str(jdir / "launchd.log"),
        "ProcessType": "Standard" if spec.get("priority") == "standard" else "Background",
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
    elif spec.get("run_at_load") or sched.get("once_at"):
        # a one-off: launchd fires a calendar time missed while asleep on wake, but not one missed while the Mac was
        # off, so the agent also runs at load (login); the wrapper then runs it only if its time has come
        plist["RunAtLoad"] = True
    return plistlib.dumps(plist, sort_keys=True)


def loaded_labels() -> dict[str, int | None] | None:
    """Labels known to launchd in this login session, with their pid when running. None when there is no listing:
    launchctl is missing, fails, or prints something that is not the three-column list vigil knows. That is a
    different thing from "nothing is loaded", and callers say so instead of calling every job unloaded."""
    try:
        res = subprocess.run([_launchctl(), "list"], capture_output=True, text=True, check=False)
    except OSError:
        return None
    if res.returncode != 0:
        return None
    lines = res.stdout.splitlines()
    labels: dict[str, int | None] = {}
    for line in lines[1:]:
        parts = line.split("\t")
        if len(parts) == 3:
            pid = parts[0].strip()
            labels[parts[2].strip()] = int(pid) if pid.isdigit() else None
    if not lines or "Label" not in lines[0] or (len(lines) > 1 and not labels):
        return None  # not launchctl's "PID\tStatus\tLabel" listing
    return labels


def require_loaded_labels() -> dict[str, int | None]:
    loaded = loaded_labels()
    if loaded is None:
        raise RuntimeError("launchctl gave no listing (is this a login session, and is launchctl on PATH?)")
    return loaded


UNLOAD_WAIT_S = 20


def load(label: str, path: Path | None = None) -> None:
    """(Re)load an agent. bootout returns before a running job has exited (vigil's wrapper gives it up to 10 s), and a
    bootstrap in that window fails with "5: Input/output error", so wait until launchd has dropped the label and
    retry the bootstrap briefly."""
    path = path or plist_path(label)
    if label in require_loaded_labels():
        unload(label)
        deadline = time.monotonic() + UNLOAD_WAIT_S
        while label in (loaded_labels() or {}) and time.monotonic() < deadline:
            time.sleep(0.25)
    err = ""
    for attempt in range(8):
        res = subprocess.run([_launchctl(), "bootstrap", _domain(), str(path)], capture_output=True, text=True)
        if res.returncode == 0:
            return
        err = res.stderr.strip() or res.stdout.strip()
        time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"launchctl bootstrap {label} failed: {err}")


def unload(label: str) -> bool:
    """Take a label out of launchd. Returns whether it is gone: bootout's status, or else one look at the listing
    (bootout also fails for a label that was not loaded). False when launchd still holds it or cannot be asked."""
    res = subprocess.run([_launchctl(), "bootout", f"{_domain()}/{label}"], capture_output=True, text=True)
    if res.returncode == 0:
        return True
    loaded = loaded_labels()
    return loaded is not None and label not in loaded
