"""The scheduler vigil installs a job into, chosen by platform, and the launcher every job starts from.

launchd (vigil.launchd) on macOS, systemd user units (vigil.systemd) on Linux: both take a job's spec and answer the
same questions (its unit files, install, uninstall, which labels are loaded). What does not depend on the scheduler
lives here: the per-job launcher, the PATH and environment a fire gives, and the sha of what was written. Callers
import this module, never a backend directly."""

from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path

from vigil import state

DEFAULT_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def _platform() -> str:
    return sys.platform


def name() -> str | None:
    """launchd on macOS, systemd on Linux, None on any other platform."""
    plat = _platform()
    if plat == "darwin":
        return "launchd"
    if plat.startswith("linux"):
        return "systemd"
    return None


def _module():
    which = name()
    if which == "launchd":
        from vigil import launchd

        return launchd
    if which == "systemd":
        from vigil import systemd

        return systemd
    raise RuntimeError(f"vigil runs jobs on launchd (macOS) and systemd (Linux), not on {_platform()}")


def require_supported() -> None:
    if name() is None:
        raise SystemExit(f"vigil: jobs run on launchd (macOS) or systemd user units (Linux); {_platform()} has neither")


def sandbox_vars() -> tuple[str, str, tuple[str, ...], tuple[str, ...]]:
    """What a test sandbox sets for this platform's scheduler: the variable naming the unit folder, the one naming the
    control program, the folders under the account's home the real scheduler reads (a sandbox folder lies outside
    them), and the real control program's paths (a sandbox one is not one of them)."""
    return _module().SANDBOX


def unit_path(label: str) -> Path:
    """The job's main unit file (the plist, or the .service): the one a message names."""
    return _module().unit_paths(label)[0]


def unit_paths(label: str) -> list[Path]:
    """Every file the scheduler may hold for the job (the plist; the .service and .timer): uninstall removes them."""
    return _module().unit_paths(label)


def read_installed(label: str) -> bytes | None:
    """The job's unit files on disk as one text, in the form render() gives, or None when it has none: what the
    recorded installed_sha is compared with, so a hand edit of any of them is seen."""
    return _module().read_installed(label)


def write_installed(label: str, data: bytes) -> None:
    """Write what render() gave into the job's unit files, each private (0600) from the first byte and replaced whole."""
    _module().write_installed(label, data)


def render(spec: dict) -> bytes:
    return _module().render(spec)


def load(label: str) -> None:
    """(Re)load the job from its unit files. A loaded job is unloaded first, which ends a running fire."""
    _module().load(label)


def unload(label: str) -> bool:
    """Take the job out of the scheduler. Returns whether it is gone; False when the scheduler still holds it or cannot
    be asked, and the caller then keeps its files."""
    return _module().unload(label)


def loaded_labels() -> dict[str, int | None] | None:
    """Labels the scheduler has loaded, with the running wrapper's pid when it names one. None when there is no
    listing: that is a different thing from "nothing is loaded", and callers say so."""
    return _module().loaded_labels()


def require_loaded_labels() -> dict[str, int | None]:
    return _module().require_loaded_labels()


def dark_wake() -> bool:
    """Whether the machine is in a background wake now (a macOS dark wake), read from the operating system as a run
    starts. Only launchd has one; on Linux, and whenever the read fails, the answer is no."""
    if name() != "launchd":
        return False
    from vigil import launchd

    return launchd.dark_wake()


def notes() -> list[str]:
    """What the person should know about the scheduler on this machine (systemd: lingering is off), for status."""
    return _module().notes()


def private_write(path: Path, data: bytes) -> None:
    """Write a unit file readable by its owner only from the first byte, replacing what was there in one step: it names
    the project's folder and command."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with state.private_open(tmp, "w", fresh=True) as f:
        f.write(data.decode())
    os.replace(tmp, path)


def launcher_path(project: str, job: str) -> Path:
    """The per-job program the scheduler starts. macOS names a background item after its program's file name (in the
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
        f"# Written by `vigil apply`; {name() or 'launchd'} starts it. Edit the job file, not this.\n"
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
    from vigil.interp import ensure_own

    ensure_own(spec)  # a job with own_identity = true: its own bundle, before the launcher names it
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
    from vigil import config

    return f"{config._account_home()}/.local/bin:{DEFAULT_PATH}"


_SYSTEM_PLACES = {"git": ("/usr/bin/git",), "ps": ("/bin/ps", "/usr/bin/ps")}


def system_tool(name: str) -> str:
    """The absolute path of a system command vigil starts (git, ps): the job PATH, else where the system keeps it.
    Never the caller's PATH, which may reach into the repository (`.`, a direnv bin folder)."""
    import shutil

    found = shutil.which(name, path=job_path())
    if found:
        return os.path.abspath(found)
    places = _SYSTEM_PLACES[name]
    return next((c for c in places if os.access(c, os.X_OK)), places[0])


# The names a process of the job's user keeps from the environment it was started in: a session's allowlist
# (runner._session_env) and, for a run vigil starts itself, what the scheduler would have supplied.
ENV_KEEP = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TZ", "TERM")


def fire_env(trigger: str | None = None) -> dict:
    """The environment a scheduled fire gives a job's launcher: PATH and the state folder. The unit writes it, and a
    run vigil starts itself (a board's Run now) gets the same, not the environment of whoever ran the feed. Given a
    trigger, it also carries what the scheduler supplies to a process it starts, taken from the account record and the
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


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
