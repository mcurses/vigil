"""`vigil paths <folder>`: the files a folder's jobs run, for a tool that syncs the folder and holds incoming changes to
these for a person's look. Read-only: it loads the job file as the tick does and writes no state, config or log."""

from __future__ import annotations

import os
from pathlib import Path

from vigil import __version__, config, consent
from vigil.jobfile import JOB_FILE, Job, folder_settings, host_matches, load, program_files

GLOBS = ["vigil/**"]  # the job file itself is covered by this glob, never listed
UNLISTED = "files a script sources or imports are not listed: vigil does not record them"


class PathsError(Exception):
    pass


def _claude_files(folder: Path) -> list[str]:
    """The Claude files a session in `folder` loads that apply records (`folder_settings`), as absolute paths: its tree
    (settings, skills, hook scripts, CLAUDE.md and the parents'), the hook scripts outside it, the local settings."""
    fs = folder_settings(folder) or {}
    home = str(config._account_home())
    out = [os.path.normpath(os.path.join(folder, rel)) for rel in fs.get("each") or {}]
    for key in fs.get("hook_files") or {}:
        out.append(os.path.normpath(os.path.join(home, key[2:]) if key.startswith("~/") else os.path.join(folder, key)))
    if fs.get("local"):
        out.append(str(folder / ".claude" / "settings.local.json"))
    return out


def _job_files(job: Job) -> list[str]:
    """Every file one job runs or reads that vigil knows: absolute paths."""
    cwd = job.cwd or job.root
    keep, more, outside = program_files(job.run, job.precheck, cwd, job.root, job.wake_check)
    files = [*keep, *outside]
    if job.kind == "agent":
        if job.agent.get("brief"):
            files.append(os.path.realpath(Path(job.root) / job.agent["brief"]))
        folders = [Path(cwd)]
        if Path(cwd).resolve() != Path(job.root).resolve():  # the session gets the job's own folder as an added one
            folders.append(Path(job.root))
        for f in folders:
            files += _claude_files(f)
    return files


def folder_paths(folder: Path) -> dict:
    """What the folder's job file says its jobs for this machine run: {folder, globs, paths, outside, unlisted, jobs,
    vigil}. `paths`: relative to the folder, sorted; `outside`: absolute, sorted. Raises PathsError when the folder is
    not there or its job file does not load. The folder needs no consent: the file is loaded as if it had it."""
    folder = Path(config.expand(str(folder)))
    if not folder.is_dir():
        raise PathsError("not a folder")
    real = Path(os.path.realpath(folder))
    out = {"folder": str(real), "globs": GLOBS, "paths": [], "outside": [], "unlisted": UNLISTED, "jobs": 0,
           "vigil": __version__}
    if not (real / JOB_FILE).is_file():
        return out
    try:
        with config.provisional(real):
            project = load(real / JOB_FILE)
    except Exception as e:  # whatever the file's text does: a refusal of the caller, never a trace
        raise PathsError(" ".join(str(e).split())[:300]) from None
    jobs = [j for j in project.jobs if host_matches(j.host)]
    out["jobs"] = len(jobs)
    inside, outside = set(), set()
    for j in jobs:
        for f in _job_files(j):
            rel = os.path.relpath(f, real)
            if rel == os.pardir or rel.startswith(os.pardir + os.sep) or os.path.isabs(rel):
                outside.add(f)
            elif rel != JOB_FILE:
                inside.add(rel)
    out["paths"], out["outside"] = sorted(inside), sorted(outside)
    return out


def screen(found: dict) -> consent.Screen:
    """The readable form of `folder_paths`: the paths as rows, the outside ones marked, the unlisted sentence."""
    s = consent.Screen()
    s.title("vigil", f"paths {config.short(found['folder'])}")
    rows = [("ok", [p, ""]) for p in found["paths"]] + [("needs_you", [p, "outside the folder"]) for p in found["outside"]]
    if rows:
        s.table([k for k, _ in rows], [r for _, r in rows])
    else:
        s.note("No file of its jobs: " + ("no job runs on this machine." if not found["jobs"] else "its jobs run nothing vigil records."))
    s.line()
    s.note(f"{found['jobs']} job{'s' if found['jobs'] != 1 else ''} for this machine; {found['globs'][0]} is covered too.",
           found["unlisted"][0].upper() + found["unlisted"][1:] + ".")
    return s
