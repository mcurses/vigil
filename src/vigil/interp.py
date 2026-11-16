"""vigil's own interpreters: the programs macOS sees running its jobs.

A privacy grant (Full Disk Access, Calendars, …) attaches to the executable launchd starts, identified by its code
signature, and only a person in System Settings can give it. The launcher of a job is a script, so launchd starts
its interpreter: uv's shared Python by default, which every uv tool shares. `vigil python install` copies the
interpreter vigil runs with into vigil's state directory twice and re-signs each copy ad-hoc with an identifier of
vigil's own, so macOS sees two programs that are vigil's and nobody else's:

- plain (org.vigil.jobs): every job runs on it; it is never granted anything;
- granted (org.vigil.jobs.granted): only a job that says `protected = true` runs on it, never an agent job; this is
  the one program the person allows once in System Settings.

The grant separates protected jobs from the shared interpreter, not from other code running as the user: anything
that runs as the user can start the granted executable itself. Both copies start with -I -S, so nothing in their
tree runs at start, and a run refuses a copy whose tree holds a .pth, sitecustomize or usercustomize file.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from vigil import state

KINDS = {"plain": "org.vigil.jobs", "granted": "org.vigil.jobs.granted"}
SETTINGS = "System Settings > Privacy & Security > Full Disk Access"


def home() -> Path:
    return state.state_root() / "python"  # a name no project may take (jobfile.INTERNAL_FOLDERS)


def source_tree() -> Path:
    """The interpreter vigil runs with, as a whole installation (bin/, lib/): the copies are made from it."""
    env = os.environ.get("VIGIL_INTERPRETER_SOURCE")
    if env:
        return Path(env)
    exe = Path(sys.executable).resolve()
    tree = exe.parents[1]
    if not (tree / "lib").is_dir():
        raise RuntimeError(f"{exe} is not inside an installation with a lib/ folder; vigil cannot copy it")
    return tree


def _codesign() -> str:
    return os.environ.get("VIGIL_CODESIGN") or shutil.which("codesign") or "/usr/bin/codesign"


def binary(kind: str) -> Path | None:
    """The real executable of a copy, when installed: bin/vigil-<kind>, so System Settings, which shows nothing but
    the file name, says what it is instead of python3.12 (the word from the privacy list, 2026-11-07: "100 pythons with full disk access")."""
    bindir = home() / kind / "bin"
    for name in (f"vigil-{kind}", "python3", "python"):
        p = bindir / name
        if p.exists():
            return p.resolve()
    return None


def installed() -> dict[str, Path]:
    return {k: b for k in KINDS if (b := binary(k))}


def identity(path: Path) -> str | None:
    """The identifier the copy is signed with, from codesign."""
    try:
        res = subprocess.run([_codesign(), "-d", "--verbose=2", str(path)], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    for line in (res.stderr + res.stdout).splitlines():
        if line.startswith("Identifier="):
            return line.split("=", 1)[1].strip()
    return None


def install() -> list[str]:
    """Both copies, from the interpreter vigil runs with, each re-signed with its identifier; idempotent."""
    src = source_tree()
    out = []
    state.ensure_dir(home())
    for kind, ident in KINDS.items():
        dest = home() / kind
        tmp = home() / f".{kind}.tmp"
        if tmp.exists():
            shutil.rmtree(tmp)
        shutil.copytree(src, tmp, symlinks=True)
        if dest.exists():
            shutil.rmtree(dest)
        os.replace(tmp, dest)
        exe = _rename(dest / "bin", f"vigil-{kind}")
        if not exe:
            raise RuntimeError(f"the copy at {dest} has no bin/python3")
        res = subprocess.run([_codesign(), "-s", "-", "-f", "--identifier", ident, str(exe)],
                             capture_output=True, text=True, timeout=120)
        if res.returncode != 0:
            raise RuntimeError(f"codesign failed for {exe}: {(res.stderr or res.stdout).strip().splitlines()[-1:]}")
        out.append(f"{kind}: {exe} signed as {ident}")
    out.append("run `vigil apply` in each project (or wait for the tick): the launchers then start these")
    out.append(f"grant: add {binary('granted')} under {SETTINGS} (it shows there as vigil-granted); the jobs with "
               "protected = true run on it, and anything else running as you can start it too")
    return out


def _rename(bindir: Path, name: str) -> Path | None:
    """The copy's real interpreter becomes bin/<name>; python3 and its versioned name stay as links to it, so the
    copy is still a whole Python for anything that looks for one."""
    real = None
    for cand in ("python3", "python"):
        p = bindir / cand
        if p.exists():
            real = p.resolve()
            break
    if real is None or not real.is_file():
        return None
    target = bindir / name
    if real != target:
        os.replace(real, target)
        for link in (real, bindir / "python3", bindir / "python"):
            if link.is_symlink() or link.exists():
                link.unlink()
            link.symlink_to(name)
    return target


def remove() -> str:
    if not home().exists():
        return "no interpreters of vigil's installed"
    shutil.rmtree(home())
    return "removed vigil's interpreters; run `vigil apply` in each project so the launchers fall back to the interpreter vigil runs with"


def interpreter_for(spec: dict) -> str:
    """What a job's launcher starts with: the granted copy for a protected job, the plain copy for any other, the
    interpreter vigil runs with when no copies are installed."""
    have = installed()
    if spec.get("protected") and "granted" in have:
        return str(have["granted"])
    if "plain" in have:
        return str(have["plain"])
    return sys.executable


def kind_of(path: str) -> str | None:
    """plain or granted when the path is one of vigil's copies."""
    try:
        real = Path(path).resolve()
    except OSError:
        return None
    for kind, exe in installed().items():
        if exe == real:
            return kind
    return None


STARTUP_FILES = ("sitecustomize", "usercustomize")


def planted(executable: str) -> Path | None:
    """A file in the tree of vigil's copy `executable` that Python runs at start (a .pth, sitecustomize or
    usercustomize), or None. Not checked for an interpreter vigil does not own: a shared venv has its own .pth files."""
    kind = kind_of(executable)
    if not kind:
        return None
    for d, _dirs, files in os.walk(home() / kind):
        for name in files:
            if name.endswith(".pth") or name.split(".")[0] in STARTUP_FILES:
                return Path(d) / name
        for name in _dirs:
            if name in STARTUP_FILES:
                return Path(d) / name
    return None


def blocked_hint(log_text: str, spec: dict) -> str | None:
    """When a failed run was refused a protected folder by macOS, the one line that says what to do."""
    if "Operation not permitted" not in log_text:
        return None
    granted = binary("granted")
    if not spec.get("protected"):
        return ("macOS blocked a protected folder (Operation not permitted): set protected = true on the job so it "
                f"runs on vigil's granted interpreter, and allow that one under {SETTINGS}")
    if not granted:
        return ("macOS blocked a protected folder (Operation not permitted): `vigil python install` makes vigil's "
                f"granted interpreter, then allow it under {SETTINGS}")
    return f"macOS blocked a protected folder (Operation not permitted): allow {granted} under {SETTINGS}"


def lines() -> list[str]:
    have = installed()
    if not have:
        return [f"none: `vigil python install` copies the interpreter vigil runs with ({sys.executable}) twice into "
                f"{home()}, signed as {KINDS['plain']} (every job) and {KINDS['granted']} (jobs with protected = true)",
                f"until then launchd starts the jobs with {sys.executable}, shared with everything else that uses it"]
    out = []
    for kind, exe in have.items():
        ident = identity(exe) or "unsigned?"
        what = "every job without protected = true; never granted anything" if kind == "plain" \
            else f"jobs with protected = true; allow this one under {SETTINGS}"
        out.append(f"{kind}: {exe} (signed as {ident}): {what}")
    return out
