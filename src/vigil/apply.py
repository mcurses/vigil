"""apply and diff: bring this machine's launchd agents in line with a project's job file."""

from __future__ import annotations

import difflib
import sys
from dataclasses import dataclass, field

from vigil import launchd, state
from vigil.jobfile import Project, host_matches, this_host


@dataclass
class Change:
    action: str  # add | update | settings | unchanged | done | remove | conflict | skip
    project: str
    job: str
    label: str
    detail: str = ""
    plist_diff: str = ""
    spec: dict | None = None
    new_plist: bytes | None = None


@dataclass
class Plan:
    changes: list[Change] = field(default_factory=list)

    @property
    def conflicts(self) -> list[Change]:
        return [c for c in self.changes if c.action == "conflict"]


def _comparable(spec: dict | None) -> dict | None:
    if spec is None:
        return None
    return {k: v for k, v in spec.items() if k not in ("applied_at", "installed_sha", "done_at")}


def plan(project: Project, force: bool = False) -> Plan:
    if sys.platform != "darwin":
        raise SystemExit("vigil: only launchd (macOS) is supported so far; systemd comes later")
    p = Plan()
    wanted: set[str] = set()
    try:
        loaded = launchd.require_loaded_labels()
    except RuntimeError as e:
        raise SystemExit(f"vigil: {e}") from None
    for job in project.jobs:
        if not host_matches(job.host):
            p.changes.append(Change("skip", job.project, job.name, job.label,
                                    f"host {', '.join(job.host)} is not this machine ({this_host()}; 'mac' and 'any' match it too)"))
            continue
        warnings = list(job.warnings)
        if job.kind == "agent":
            from vigil.agent import check_profile, folder_trusted

            problem = check_profile(job.agent["account"])
            if problem:
                p.changes.append(Change("conflict", job.project, job.name, job.label, problem))
                continue
            if job.env:
                warnings.append("env reaches the precheck but not the Claude session (Claude Code hands a background "
                                "session its daemon's environment, not the caller's)")
            if folder_trusted(job.agent["account"], job.cwd or job.root) is False:
                warnings.append(f"profile {job.agent['account']} has not trusted {job.cwd or job.root}: run claude there "
                                "once under that profile, or the run fails")
        wanted.add(job.name)
        spec = job.to_spec()
        new = launchd.render(spec)
        path = launchd.plist_path(job.label)
        old_spec = state.read_spec(job.project, job.name)
        recorded = (old_spec or {}).get("installed_sha")
        existing = path.read_bytes() if path.exists() else None

        if old_spec and old_spec.get("done_at") and _comparable(old_spec) == _comparable(spec):
            # a one-off that has had its run: the entry may stay in the file; a changed entry is a new one-off
            p.changes.append(Change("done", job.project, job.name, job.label, f"ran once, {old_spec['done_at']}"))
            continue
        if old_spec and old_spec.get("root") != spec["root"] and not force:
            # the same project name from another folder (a second clone, or a repo that borrows the name) must not
            # silently take a job over
            p.changes.append(Change("conflict", job.project, job.name, job.label,
                                    f"installed from {old_spec.get('root')}, not from {spec['root']}; pass --force to take it over"))
            continue
        once_at = state.parse_iso(spec["schedule"].get("once_at"))
        if once_at and once_at <= state.now() and not force:
            p.changes.append(Change("conflict", job.project, job.name, job.label,
                                    f"its time {spec['schedule']['once_at']} has passed; it would run right now (pass --force for that)"))
            continue

        if existing is not None and launchd.sha(existing) != recorded and existing != new:
            why = "edited by hand since vigil installed it" if recorded else "exists and was not installed by vigil"
            c = Change("conflict" if not force else "update", job.project, job.name, job.label, f"{path} {why}")
            c.plist_diff = _diff(existing, new, path)
            c.spec, c.new_plist = spec, new
            p.changes.append(c)
            continue
        if existing is None:
            c = Change("add", job.project, job.name, job.label, spec_summary(spec))
        elif existing != new:
            c = Change("update", job.project, job.name, job.label, "launchd agent changes")
            c.plist_diff = _diff(existing, new, path)
        elif not launchd.launcher_path(job.project, job.name).exists():
            c = Change("update", job.project, job.name, job.label, "its launcher is missing; will write it and reload")
        elif job.label not in loaded:
            c = Change("update", job.project, job.name, job.label, "installed but not loaded; will load")
        elif _comparable(old_spec) != _comparable(spec):
            changed = sorted(k for k in spec if (old_spec or {}).get(k) != spec[k])
            c = Change("settings", job.project, job.name, job.label,
                       "changed " + "; ".join(f"{k}: {describe(old_spec or {}, k)} -> {describe(spec, k)}" for k in changed))
        else:
            c = Change("unchanged", job.project, job.name, job.label)
        c.spec, c.new_plist = spec, new
        if warnings and c.action != "unchanged":
            c.detail = (c.detail + "; " if c.detail else "") + "WARNING " + "; ".join(warnings)
        p.changes.append(c)

    for spec in state.installed_specs(project.name):
        if spec["job"] in wanted or spec.get("builtin"):
            continue
        path = launchd.plist_path(spec["label"])
        if path.exists() and launchd.sha(path.read_bytes()) != spec.get("installed_sha") and not force:
            p.changes.append(Change("conflict", spec["project"], spec["job"], spec["label"],
                                    f"job left the file, but {path} was edited by hand; not removing it"))
            continue
        if spec.get("root") != str(project.root) and not force:
            p.changes.append(Change("conflict", spec["project"], spec["job"], spec["label"],
                                    f"not in this file, but installed from {spec.get('root')}; not removing it (--force would)"))
            continue
        p.changes.append(Change("remove", spec["project"], spec["job"], spec["label"], "no longer in the job file"))
    return p


def install(spec: dict, plist: bytes | None = None) -> None:
    """Write a job's launcher, plist and spec, and load the agent."""
    path = launchd.plist_path(spec["label"])
    path.parent.mkdir(parents=True, exist_ok=True)
    jdir = state.ensure_dir(state.job_dir(spec["project"], spec["job"]))
    # launchd creates its log with the default umask (0644); create it first so it stays private
    state.private_open(jdir / "launchd.log", "a").close()
    launchd.write_launcher(spec)
    plist = plist if plist is not None else launchd.render(spec)
    path.write_bytes(plist)
    path.chmod(0o600)  # it names the project's folder and command; launchd reads it as this user
    state.write_spec(dict(spec, installed_sha=launchd.sha(plist), applied_at=state.iso(state.now())))
    launchd.load(spec["label"], path)


def execute(p: Plan) -> list[str]:
    done = []
    for c in p.changes:
        if c.action in ("add", "update"):
            install(c.spec, c.new_plist)
            done.append(f"{c.action:9} {c.project}/{c.job}  {c.detail}")
        elif c.action == "settings":
            launchd.write_launcher(c.spec)
            old = state.read_spec(c.project, c.job) or {}
            spec = dict(c.spec, installed_sha=old.get("installed_sha"), applied_at=old.get("applied_at") or state.iso(state.now()))
            state.write_spec(spec)
            done.append(f"{c.action:9} {c.project}/{c.job}  {c.detail}")
        elif c.action == "remove":
            launchd.unload(c.label)
            for path in (launchd.plist_path(c.label), launchd.launcher_path(c.project, c.job)):
                if path.exists():
                    path.unlink()
            state.remove_spec(c.project, c.job)
            done.append(f"{c.action:9} {c.project}/{c.job}  {c.detail}")
    return done


def spec_summary(spec: dict) -> str:
    """What apply is about to install, so the one human gate between a commit and launchd shows what will run."""
    parts = [describe(spec, "schedule"), f"owner {spec['owner']}"]
    if spec["kind"] == "script":
        parts.append("runs " + describe(spec, "run"))
    else:
        parts.append("agent " + ", ".join(describe(spec, "agent").split(", ")))
    if spec.get("cwd") and spec["cwd"] != spec.get("root"):
        parts.append(f"in {spec['cwd']}")
    if spec.get("precheck"):
        parts.append("precheck " + describe(spec, "precheck"))
    if spec.get("env"):
        parts.append("env " + describe(spec, "env"))
    return ", ".join(parts)


def describe(spec: dict, key: str) -> str:
    """One field of a spec in words; the ones a reviewer should notice are marked."""
    import shlex

    v = spec.get(key)
    if key == "schedule":
        from vigil.schedule import Schedule

        return Schedule.from_dict(v).describe() if v else "-"
    if key in ("run", "precheck"):
        if not v:
            return "-"
        if spec.get("shell") and key == "run":
            return f"SHELL {v[-1]!r}"
        return shlex.join(v)
    if key == "env":
        return "{" + ", ".join(sorted(v)) + "}" if v else "-"
    if key == "agent":
        if not v:
            return "-"
        a = v
        out = [f"profile {a.get('account', 'default')}"]
        perm = a.get("permission")
        out.append(f"permission {perm}" + (" (BYPASSES PERMISSIONS)" if perm == "bypassPermissions" else "")
                   if perm else "permission from the profile's default")
        if a.get("brief"):
            out.append(f"brief {a['brief']}")
        if a.get("prompt"):
            out.append(f"prompt {a['prompt'][:60]!r}" + ("…" if len(a["prompt"]) > 60 else ""))
        for k in ("model", "role"):
            if a.get(k):
                out.append(f"{k} {a[k]}")
        if a.get("bell"):
            out.append("bell")
        return ", ".join(out)
    if key == "shell":
        return "SHELL" if v else "no shell"
    if v is None:
        return "-"
    return str(v)


def _diff(old: bytes, new: bytes, path) -> str:
    return "".join(
        difflib.unified_diff(
            old.decode(errors="replace").splitlines(True),
            new.decode(errors="replace").splitlines(True),
            fromfile=f"{path} (installed)",
            tofile=f"{path} (from job file)",
        )
    )
