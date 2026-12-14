"""vigil's own interpreters: the programs macOS sees running its jobs.

A privacy grant (Full Disk Access, Calendars, …) attaches to the executable launchd starts, identified by its code
signature, and only a person in System Settings can give it. The launcher of a job is a script, so launchd starts
its interpreter: uv's shared Python by default, which every uv tool shares. `vigil python install` copies the
interpreter vigil runs with into vigil's state directory twice and re-signs each copy ad-hoc with an identifier of
vigil's own, so macOS sees two programs that are vigil's and nobody else's:

- plain (org.vigil.jobs): every job runs on it; it is never granted anything;
- granted (org.vigil.jobs.granted): only a job that says `protected = true` runs on it, never an agent job; this is
  the one program the person allows once in System Settings.

The plain copy's executable also sits in an app bundle, `vigil-jobs.app` (org.vigil.jobs, "vigil jobs"), and every
job that is not protected runs on that one: macOS charges a privacy prompt (a network volume, Documents, Desktop,
Downloads, a removable volume) to the program a job's processes descend from, and a bare program's dialog has no reason
line. The bundle's Info.plist carries one general reason per kind of access, naming `vigil status -v --around`, and
LSUIElement/LSBackgroundOnly keep it out of the Dock. Its layout: Contents/MacOS/vigil-jobs (the interpreter, which
loads @executable_path/../lib/libpython) and Contents/lib (the standard library, hard links to the plain copy's, so
Python finds its prefix at Contents); the bundle is signed as a whole, ad-hoc. A script job with `own_identity = true`
gets a bundle of its own, `own/<project>/vigil-<project>-<job>.app` (org.vigil.jobs.<project>.<job>), built the same
way when apply writes its launcher and removed with the job. vigil makes no signing identity and no keychain item.

The grant keeps protected data away from the shared interpreter only. `protected = true` versus any other script job
is no separation against a job: any
job, and anything else running as the user, can start the granted executable itself or rewrite its tree and the hash
recorded beside it, so the checks below catch an accident, not a job of the user's. Both copies start with -I -S, so nothing in their
tree runs at start, and a run refuses a copy whose tree holds a .pth, sitecustomize or usercustomize file. The granted copy is checked whole: `vigil python install`
records one hash over its file list and bytes in the config folder's record store, and a run on it refuses when the
tree differs.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

from vigil import state

KINDS = {"plain": "org.vigil.jobs", "granted": "org.vigil.jobs.granted"}
SETTINGS = "System Settings > Privacy & Security > Full Disk Access"
# the app bundle the plain copy's executable sits in: the one every job that is not protected runs on, named "vigil jobs"
# in a privacy dialog, which shows the reason below for the kind of access asked. The folder name has no space: a
# launcher's #! line cannot hold one
APP = "vigil-jobs.app"
APP_EXE = "vigil-jobs"
APP_NAME = "vigil jobs"
APP_IDENT = KINDS["plain"]
ALL = ("plain", "granted", "jobs")  # what `vigil python install` makes
_WHEN = "`vigil status -v --around <time>` shows which jobs were running."
REASONS = {
    "NSNetworkVolumesUsageDescription": f"A background job run by vigil wants to reach files on a network volume. {_WHEN}",
    "NSDocumentsFolderUsageDescription": f"A background job run by vigil wants to reach files in your Documents folder. {_WHEN}",
    "NSDesktopFolderUsageDescription": f"A background job run by vigil wants to reach files on your Desktop. {_WHEN}",
    "NSDownloadsFolderUsageDescription": f"A background job run by vigil wants to reach files in your Downloads folder. {_WHEN}",
    "NSRemovableVolumesUsageDescription": f"A background job run by vigil wants to reach files on a removable volume. {_WHEN}",
}


def home() -> Path:
    return state.state_root() / "python"  # a name no project may take (jobfile.INTERNAL_FOLDERS)


def source_tree() -> Path:
    """The interpreter vigil runs with, as a whole installation (bin/, lib/): the copies are made from it. A test may
    name another through VIGIL_INTERPRETER_SOURCE, only inside a test sandbox (config.sandboxed())."""
    from vigil import config

    env = os.environ.get("VIGIL_INTERPRETER_SOURCE") if config.sandboxed() else None
    if env:
        return Path(env)
    exe = Path(sys.executable).resolve()
    tree = exe.parents[1]
    if not (tree / "lib").is_dir():
        raise RuntimeError(f"{exe} is not inside an installation with a lib/ folder; vigil cannot copy it")
    return tree


def _codesign() -> str:
    from vigil.jobfile import resolve_tool

    return resolve_tool("codesign") or "/usr/bin/codesign"


def binary(kind: str) -> Path | None:
    """The real executable of a copy, when installed: bin/vigil-<kind>, so System Settings, which shows nothing but
    the file name, says what it is instead of python3.12; for `jobs`, the app bundle's Contents/MacOS/vigil-jobs."""
    if kind == "jobs":
        exe = app_path() / "Contents" / "MacOS" / APP_EXE
        return exe if exe.is_file() else None
    bindir = home() / kind / "bin"
    for name in (f"vigil-{kind}", "python3", "python"):
        p = bindir / name
        if p.exists():
            return p.resolve()
    return None


def installed() -> dict[str, Path]:
    return {k: b for k in ALL if (b := binary(k))}


def complete() -> bool:
    """Every program `vigil python install` makes is there."""
    return len(installed()) == len(ALL)


def app_path() -> Path:
    return home() / APP


def own_app(project: str, job: str) -> Path:
    """A job's own bundle (own_identity = true), in a folder per project: project a-b's job c and project a's job b-c
    share the file name, never the folder."""
    return home() / "own" / project / f"vigil-{project}-{job}.app"


def own_identifier(project: str, job: str) -> str:
    return f"{APP_IDENT}.{project}.{job}"


def own_binary(project: str, job: str) -> Path:
    return own_app(project, job) / "Contents" / "MacOS" / APP_EXE


def info_plist(identifier: str, name: str) -> bytes:
    """The bundle's Info.plist: what macOS shows in a privacy dialog (the name and the reason for the access asked).
    Nothing in it changes with vigil's version: a changed Info.plist is a new signature, and macOS asks again."""
    import plistlib

    return plistlib.dumps({
        "CFBundleIdentifier": identifier, "CFBundleName": name, "CFBundleDisplayName": name,
        "CFBundleExecutable": APP_EXE, "CFBundlePackageType": "APPL", "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleVersion": "1", "CFBundleShortVersionString": "1",
        "LSUIElement": True, "LSBackgroundOnly": True, **REASONS,
    })


def _link_or_copy(src: str, dst: str) -> None:
    try:
        os.link(src, dst)
    except OSError:  # another volume: a copy
        shutil.copy2(src, dst)


def build_app(dest: Path, identifier: str, name: str, lib: Path, exe: Path) -> Path:
    """An app bundle at `dest`: Contents/MacOS/vigil-jobs (a copy of `exe`), Contents/lib (hard links to `lib`'s
    files, so it costs no space beside the copy it comes from; a link out of the bundle fails `codesign --verify
    --strict`), Contents/Info.plist; signed as a whole, ad-hoc, with `identifier`. Built beside `dest` and moved into
    place signed, so a launcher never starts it half made."""
    tmp = dest.with_name(f".{dest.name}.tmp")
    if tmp.exists():
        shutil.rmtree(tmp)
    (tmp / "Contents" / "MacOS").mkdir(parents=True)
    shutil.copytree(lib, tmp / "Contents" / "lib", symlinks=True, copy_function=_link_or_copy)
    shutil.copy2(exe, tmp / "Contents" / "MacOS" / APP_EXE)
    (tmp / "Contents" / "Info.plist").write_bytes(info_plist(identifier, name))
    res = subprocess.run([_codesign(), "-s", "-", "-f", "--identifier", identifier, str(tmp)],
                         capture_output=True, text=True, timeout=300)
    if res.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError(f"codesign failed for {dest}: {(res.stderr or res.stdout).strip().splitlines()[-1:]}")
    if dest.exists():
        shutil.rmtree(dest)
    os.replace(tmp, dest)
    return dest / "Contents" / "MacOS" / APP_EXE


def wants_own(spec: dict) -> bool:
    """A script job with own_identity = true (a protected one runs on the granted copy, and the job file refuses both)."""
    return bool(spec.get("own_identity")) and spec.get("kind") == "script" and not spec.get("protected")


def _own_wanted(project: str, job: str) -> bool:
    return wants_own(state.read_spec(project, job) or {})


def ensure_own(spec: dict) -> Path | None:
    """The job's own bundle, built from vigil's jobs app when it is missing; None when the job has no own identity or
    vigil's jobs app is not built (its launcher then starts what `interpreter_for` names)."""
    if not wants_own(spec) or "jobs" not in installed():
        return None
    exe = own_binary(spec["project"], spec["job"])
    if exe.is_file():
        return exe
    state.ensure_dir(own_app(spec["project"], spec["job"]).parent)
    return build_app(own_app(spec["project"], spec["job"]), own_identifier(spec["project"], spec["job"]),
                     f"vigil {spec['project']}/{spec['job']}", app_path() / "Contents" / "lib", binary("jobs"))


def own_apps() -> list[tuple[str, str, Path]]:
    """(project, job, bundle) of every job's own bundle on disk."""
    top = home() / "own"
    out = []
    for proj in sorted(top.iterdir()) if top.is_dir() else []:
        prefix = f"vigil-{proj.name}-"
        for app in sorted(proj.glob("vigil-*.app")) if proj.is_dir() else []:
            job = app.name[len(prefix):-len(".app")] if app.name.startswith(prefix) else ""
            if job:
                out.append((proj.name, job, app))
    return out


def remove_own(project: str, job: str) -> bool:
    """Remove a job's own bundle (the job was removed, or no longer wants one); True when there was one."""
    app = own_app(project, job)
    if not app.exists():
        return False
    shutil.rmtree(app)
    with contextlib.suppress(OSError):
        app.parent.rmdir()  # the project's folder, when it was the last
    return True


def prune_own(running: set[tuple[str, str]] | frozenset = frozenset()) -> list[str]:
    """Remove the own bundles of jobs that are gone or no longer want one, but not one a running job may still be
    using (its library would vanish under it): that one goes at a later apply. Returns the jobs whose bundle went."""
    out = []
    for project, job, _app in own_apps():
        if (project, job) in running or _own_wanted(project, job):
            continue
        remove_own(project, job)
        out.append(f"{project}/{job}")
    return out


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
        if kind == "granted":
            from vigil import config

            # after the signature, which rewrites the binary; kept in the config folder's record store, never beside
            # the tree in the state folder, where a session could write the hash a run compares against
            config.record_interpreter_tree_sha(tree_sha(dest))
    exe = build_app(app_path(), APP_IDENT, APP_NAME, home() / "plain" / "lib", binary("plain"))
    out.append(f"jobs: {exe} in {APP}, signed as {APP_IDENT} (\"{APP_NAME}\"): every job without protected = true "
               "runs on it; a privacy dialog names it and gives the reason")
    for project, job, app in own_apps():  # built again from the new copy; one no job wants any more goes
        if not _own_wanted(project, job):
            remove_own(project, job)
            continue
        build_app(app, own_identifier(project, job), f"vigil {project}/{job}", app_path() / "Contents" / "lib",
                  binary("jobs"))
        out.append(f"own identity of {project}/{job}: {app.name}, signed as {own_identifier(project, job)}")
    out.append("run `vigil apply` in each project (or wait for the tick): the launchers then start these; a job that "
               "runs until it is restarted keeps the program it started with until then")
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
    from vigil import config

    config.record_interpreter_tree_sha(None)
    return "removed vigil's interpreters; run `vigil apply` in each project so the launchers fall back to the interpreter vigil runs with"


def interpreter_for(spec: dict) -> str:
    """What a job's launcher starts with: the granted copy for a protected job; the job's own bundle for a script job
    with own_identity = true (built when its launcher is written, `ensure_own`); vigil's jobs app for any other; the
    plain copy when the app is not built yet (an install before it); the interpreter vigil runs with when no copies
    are installed."""
    have = installed()
    if spec.get("protected") and "granted" in have:
        return str(have["granted"])
    if "jobs" in have and wants_own(spec):
        return str(own_binary(spec["project"], spec["job"]))
    if "jobs" in have:
        return str(have["jobs"])
    if "plain" in have:
        return str(have["plain"])
    return sys.executable


def kind_of(path: str) -> str | None:
    """plain, granted or jobs when the path is one of vigil's copies; own when it is a job's own bundle."""
    try:
        real = Path(path).resolve()
    except OSError:
        return None
    for kind, exe in installed().items():
        if exe == real:
            return kind
    own = home() / "own"
    if own.is_dir() and real.name == APP_EXE and real.parent.name == "MacOS" and len(real.parents) > 4 \
            and real.parents[4] == own.resolve() and real.parents[2].suffix == ".app":
        return "own"
    return None


def tree_of(executable: str) -> Path | None:
    """The folder of vigil's copy `executable`: a copy's tree, or a bundle; None for an interpreter vigil does not own."""
    kind = kind_of(executable)
    if kind in ("jobs", "own"):
        return Path(executable).resolve().parents[2]
    return home() / kind if kind else None


def tree_sha(tree: Path) -> str:
    """One sha over a tree's file list and bytes: each path, a link by its target, a file by its bytes (about 0.1 s
    for a Python of 2000 files and 60 MB)."""
    h = hashlib.sha256()
    for d, dirs, files in os.walk(tree):
        dirs.sort()
        for name in sorted(files + [x for x in dirs if os.path.islink(os.path.join(d, x))]):
            p = os.path.join(d, name)
            rel = os.path.relpath(p, tree).encode()
            if os.path.islink(p):
                h.update(b"L" + rel + b"\0" + os.readlink(p).encode() + b"\0")
                continue
            h.update(b"F" + rel + b"\0")
            with open(p, "rb") as f:
                while chunk := f.read(1 << 20):
                    h.update(chunk)
            h.update(b"\0")
    return h.hexdigest()


def tree_changed(executable: str) -> str | None:
    """Why a run on `executable` is refused for its interpreter's tree, or None. The granted copy is compared whole with
    the hash `vigil python install` recorded; the plain copy, and a granted
    one installed before that hash was recorded, by the files Python runs at start (`planted`)."""
    kind = kind_of(executable)
    if not kind:
        return None
    from vigil import config

    rec = config.interpreter_tree_sha() if kind == "granted" else None  # the config folder's record, never state's
    if rec:
        if tree_sha(home() / kind) != rec:
            return ("vigil's granted interpreter changed since `vigil python install` (a file in its tree was added, "
                    f"changed or removed under {home() / kind}): vigil does not run a protected job on it; "
                    "`vigil python install` copies it again and re-records it")
        return None
    bad = planted(executable)
    if bad:
        return (f"the interpreter's tree holds {bad}, a file Python runs at start: vigil does not run a job on it; "
                "remove the file, or run `vigil python install` again")
    return None


def unrecorded_granted() -> str | None:
    """A note for status when the granted copy has no recorded hash (installed by an older vigil)."""
    from vigil import config

    if "granted" in installed() and not config.interpreter_tree_sha():
        return ("vigil's granted interpreter has no recorded hash (an older `vigil python install`): its tree is "
                "checked by name only; `vigil python install` records it")
    return None


STARTUP_FILES = ("sitecustomize", "usercustomize")


def planted(executable: str) -> Path | None:
    """A file in the tree of vigil's copy `executable` that Python runs at start (a .pth, sitecustomize or
    usercustomize), or None. Not checked for an interpreter vigil does not own: a shared venv has its own .pth files."""
    tree = tree_of(executable)
    if not tree:
        return None
    for d, _dirs, files in os.walk(tree):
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
                f"{home()}, signed as {KINDS['plain']} (every job, in the app {APP}) and {KINDS['granted']} (jobs "
                "with protected = true)",
                f"until then launchd starts the jobs with {sys.executable}, shared with everything else that uses it"]
    out = []
    for kind, exe in have.items():
        if kind == "jobs":
            out.append(f"jobs: {exe} (the app {APP}, signed as {identity(app_path()) or 'unsigned?'}, \"{APP_NAME}\" "
                       "in a privacy dialog): every job without protected = true or own_identity = true; never "
                       "granted anything")
            continue
        ident = identity(exe) or "unsigned?"
        if kind == "plain":
            what = ("jobs whose launcher an older vigil wrote, until `vigil apply` (or the tick) moves them to the jobs "
                    "app" if "jobs" in have else "every job without protected = true") + "; never granted anything"
        else:
            what = f"jobs with protected = true; allow this one under {SETTINGS}"
        out.append(f"{kind}: {exe} (signed as {ident}): {what}")
    if "jobs" not in have:
        out.append(f"jobs: not built (an install before the app): `vigil python install` builds {APP}, so a privacy "
                   "dialog names vigil and gives the reason")
    for project, job, app in own_apps():
        out.append(f"own identity of {project}/{job}: {app} (signed as {identity(app) or 'unsigned?'})")
    note = unrecorded_granted()
    return out + ([note] if note else [])
