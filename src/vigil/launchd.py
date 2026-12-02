"""Rendering job specs into launchd agents and loading them."""

from __future__ import annotations

import hashlib
import os
import plistlib
import re
import subprocess
import sys
import time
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


def package_root() -> str:
    """The folder this vigil is imported from (the one holding `vigil/`): what a launcher written now puts on its path."""
    return str(Path(__file__).resolve().parents[1])


def checkout_of(root: str) -> str | None:
    """The git working tree the folder is in (the nearest folder with a `.git`), or None: a vigil imported from there
    is a checkout's code, uncommitted and writable by every session working in it."""
    return next((str(d) for d in (Path(root), *Path(root).parents) if (d / ".git").exists()), None)


def source_note(root: str) -> str | None:
    """A sentence naming where a launcher imports vigil from when that is not an installed vigil (a `site-packages`
    folder), or None."""
    if Path(root).name == "site-packages":
        return None
    tree = checkout_of(root)
    return (f"imports vigil from {root}, " + (f"in the git working tree {tree}" if tree else "not an installed vigil")
            + ": every fire runs the code as it is there")


# a person's --from-checkout: write launchers that import the checkout vigil runs from
FROM_CHECKOUT = False


class CheckoutError(RuntimeError):
    pass


def launcher_script(spec: dict, root: str | None = None) -> str:
    """A tiny Python shim, like a console script: this very interpreter, so the installed vigil is used. `-I` keeps
    the script's own folder and PYTHON* variables out of the import path, so a `vigil/` planted beside it is not
    what runs; `-S` skips `site`, so no .pth or sitecustomize file in the interpreter's tree runs either (vigil has no
    dependencies: its own folder on the path is all it needs). `root`: the folder it imports vigil from, by default
    the one this vigil is imported from."""
    from vigil.interp import interpreter_for

    why = " ".join(str(spec.get("why", "")).split())
    return (
        f"#!{interpreter_for(spec)} -I -S\n"
        f"# vigil job {spec['project']}/{spec['job']}: {why}\n"
        "# Written by `vigil apply`; launchd starts it. Edit the job file, not this.\n"
        "import sys\n"
        f"sys.path.insert(0, {root or package_root()!r})\n"
        "from vigil.cli import main\n"
        f"sys.exit(main(['_run', {spec['project']!r}, {spec['job']!r}]))\n"
    )


def imported_root(text: str) -> str | None:
    """The folder a launcher's text imports vigil from, or None when it has no such line."""
    m = re.search(r"^sys\.path\.insert\(0, (['\"])(.*)\1\)$", text, re.M)
    return m.group(2) if m else None


def write_launcher(spec: dict) -> Path:
    tree = checkout_of(package_root())
    if tree and not FROM_CHECKOUT:
        raise CheckoutError(f"this vigil runs from the git working tree {tree}: a launcher written now would import its "
                            "code, uncommitted, at every fire; apply with the installed vigil, or pass --from-checkout "
                            "to `vigil apply` to mean it")
    path = launcher_path(spec["project"], spec["job"])
    state.ensure_dir(path.parent)
    tmp = path.with_name(path.name + ".tmp")
    with state.private_open(tmp, "w", fresh=True) as f:
        f.write(launcher_script(spec))
    tmp.chmod(0o700)
    os.replace(tmp, path)
    return path


def job_path() -> str:
    """The PATH a job runs with; apply resolves a bare program name on it once (jobfile.resolve_program)."""
    return f"{os.path.expanduser('~')}/.local/bin:{DEFAULT_PATH}"


# The names a process of the job's user keeps from the environment it was started in: a session's allowlist
# (runner._session_env) and, for a run vigil starts itself, what launchd would have supplied.
ENV_KEEP = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TZ", "TERM")


def fire_env(trigger: str | None = None) -> dict:
    """The environment a launchd fire gives a job's launcher: PATH and the state folder. The plist writes it, and a run
    vigil starts itself (a board's Run now) gets the same, not the environment of whoever ran the feed. Given a
    trigger, it also carries what launchd supplies to a process it starts, taken from the account record and the
    system, never from the feed's environment (a feed typed in a shell would hand over that shell's settings), and
    VIGIL_TRIGGER."""
    env = {"PATH": job_path(), "VIGIL_STATE_DIR": str(state.state_root())}
    if trigger:
        import pwd

        me = pwd.getpwuid(os.getuid())
        env.update({"HOME": me.pw_dir, "USER": me.pw_name, "LOGNAME": me.pw_name, "SHELL": me.pw_shell})
        try:
            env["TMPDIR"] = os.confstr(65537)  # _CS_DARWIN_USER_TEMP_DIR, the folder launchd gives as TMPDIR
        except (OSError, ValueError):
            pass
        env["VIGIL_TRIGGER"] = trigger
    return env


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
        "EnvironmentVariables": fire_env(),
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
    elif spec.get("run_at_load") or sched.get("once_at"):
        # a one-off: launchd fires a calendar time missed while asleep on wake, but not one missed while the Mac was
        # off, so the agent also runs at load (login); the wrapper then runs it only if its time has come
        plist["RunAtLoad"] = True
    return plistlib.dumps(plist, sort_keys=True)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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


def load(label: str, path: Path) -> None:
    """(Re)load an agent. bootout returns before a running job has exited (vigil's wrapper gives it up to 10 s), and a
    bootstrap in that window fails with "5: Input/output error", so wait until launchd has dropped the label and
    retry the bootstrap briefly."""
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


def kickstart(label: str, kill: bool = False) -> None:
    """Start a loaded agent now. With kill, a running instance is stopped first, so what runs is started again."""
    cmd = [_launchctl(), "kickstart", *(["-k"] if kill else []), f"{_domain()}/{label}"]
    subprocess.run(cmd, capture_output=True, text=True)
