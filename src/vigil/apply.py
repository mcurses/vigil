"""apply and diff: bring this machine's launchd agents in line with a project's job file."""

from __future__ import annotations

import difflib
import json
import os
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path

from vigil import __version__, config, backend, state
from vigil.jobfile import Project, host_matches, this_host
from vigil.schedule import long_lived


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
    runs_new_code: bool = False  # an add, or an update that changes what runs: the gate asks about these
    held: str = ""  # a conflict that is the person's yes on a terminal: the reason (`_held`), not something to resolve
    local: bool = False  # held for the folder's untracked CLAUDE.local.md or local settings only (`_local_held`)
    scope: str = ""  # "folder" when this hold stops every job of the folder, not only this one (sync._one_folder)
    prompt_keys: list = field(default_factory=list)  # runs_new_code for owner and/or why alone: no command, program, tool or schedule
    kept: str = ""  # held for a kept session's own yes (`kept_wait`): "session" or "remote", asked one job at a time
    # what --force let through that the folder's consent does not cover: a job recorded for another folder (or one whose
    # folder vigil's record cannot tell), a cwd outside the repo. Only a terminal's --force takes it (`cli.cmd_apply`)
    forced: str = ""


@dataclass
class Plan:
    changes: list[Change] = field(default_factory=list)

    @property
    def conflicts(self) -> list[Change]:
        return [c for c in self.changes if c.action == "conflict"]


_GONE_AGENT_KEYS = ("channel", "when_done")  # retired in 0.6.0; never a settings change


# retired in 0.6.0 and no longer written; an installed spec still carries them, which is no change
_RETIRED_KEYS = ("grace_s", "env", "overlap")


def _comparable(spec: dict | None) -> dict | None:
    if spec is None:
        return None
    out = {k: v for k, v in spec.items()
           if k not in ("applied_at", "installed_sha", "launcher_sha", "done_at", "applied_by", "programs_from_commit",
                         "vigil_version", "spec_shape", "held", *_RETIRED_KEYS)}
    out["protected"] = bool(out.get("protected"))  # a spec from before 0.6.6 has no key: not a change
    if not out.get("shell"):
        out.pop("shell", None)  # retired in 0.7.4; an installed spec still says false, which is no change
    if isinstance(out.get("agent"), dict):  # a spec installed before the cleanup still carries the retired keys
        out["agent"] = {k: v for k, v in out["agent"].items() if k not in _GONE_AGENT_KEYS}
    return out


def _resolved(spec: dict) -> dict:
    """A spec with the bare program names an older vigil recorded made absolute as apply resolves them now: recording
    the path is a quiet settings change, not new code."""
    from vigil.jobfile import resolve_program

    return {**spec, **{k: resolve_program(spec[k]) for k in ("run", "precheck", "wake_check") if spec.get(k)}}


def _as_recorded(old, new):
    """`new` with each full sha that an older vigil's 12-character record matches by its prefix written as that
    record, and a tree's sha as recorded when its files are: storing the full sha is no change."""
    if isinstance(old, dict) and isinstance(new, dict):
        out = {k: _as_recorded(old[k], v) if k in old else v for k, v in new.items()}
        if "tree" in out and "each" in out and out["each"] == old.get("each"):
            out["tree"] = old.get("tree")
        return out
    if isinstance(old, str) and isinstance(new, str) and len(old) == 12 and len(new) == 64 and new.startswith(old):
        return old
    return new


def changed_keys(old_spec: dict | None, spec: dict) -> list[str]:
    old = _comparable(old_spec) or {}
    new = _as_recorded(old, _comparable(spec) or {})
    return sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))


def changed_fields(old_spec: dict | None, spec: dict) -> str:
    """The spec fields a commit changes, old -> new, for every action that writes a spec: a schedule change must not
    hide a new command, permission, cwd, env or precheck behind "launchd agent changes". The agent table is shown
    field by field, so no change hides behind a cut or an identical summary."""
    old = _comparable(old_spec) or {}
    spec = _as_recorded(old, spec)
    parts, programs = [], []
    for k in changed_keys(old_spec, spec):
        if k == "programs":
            programs = program_changes(old.get("programs"), spec.get("programs"), spec.get("root"))
            continue
        if k != "agent":
            parts.append(f"{k}: {describe(old, k)} -> {describe(spec, k)}")
            continue
        oa, na = old.get("agent") or {}, spec.get("agent") or {}
        for sub in sorted(set(oa) | set(na)):
            if oa.get(sub) == na.get(sub) or sub in ("brief_sha", "brief_lines", "files_hash"):
                continue  # the brief's sha and length show with the brief itself; files_hash marked 0.7.9's recordings
            parts.append(f"agent {sub}: {_agent_field(oa, sub)} -> {_agent_field(na, sub)}")
        if (oa.get("brief") == na.get("brief") and oa.get("brief") and oa.get("brief_sha") != na.get("brief_sha")):
            parts.append(f"agent brief: {_agent_field(oa, 'brief')} -> {_agent_field(na, 'brief')}")
    return "; ".join(([f"changed {'; '.join(parts)}"] if parts else []) + programs)


def program_changes(old: dict | None, new: dict | None, root: str | None) -> list[str]:
    """The recorded programs a change touches, one part each, a path inside the folder relative to it and each sha cut
    to 8: "program changed: bin/feed.py (sha e3fa9c5a → cd35bdc6)"."""
    old, new = old or {}, new or {}
    top = os.path.realpath(root) if root else None

    def name(f: str) -> str:
        return os.path.relpath(f, top) if top and (f + os.sep).startswith(top.rstrip(os.sep) + os.sep) else f

    out = []
    for f in sorted(set(old) | set(new)):
        a, b = old.get(f), new.get(f)
        if a == b:
            continue
        if a is None:
            out.append(f"program recorded: {name(f)} (sha {(b or '-')[:8]})")
        elif b is None:
            out.append(f"program no longer recorded: {name(f)}")
        else:
            out.append(f"program changed: {name(f)} (sha {a[:8]} → {b[:8]})")
    return out


def channel_words(channels) -> str:
    """A kept session's development channels in words, for every place a person reads about the job."""
    return (f"development channels {', '.join(channels)} (servers that send it messages without a prompt)"
            if channels else "no development channels")


def _agent_field(a: dict, sub: str) -> str:
    """One field of the agent table in words: the brief with the sha and length recorded."""
    v = a.get(sub)
    if v in (None, "", False, {"tree": None}) and sub != "channels":  # {"tree": None}: a folder without Claude files
        return "-"
    if sub == "channels":
        return channel_words(v)
    if sub == "brief":
        if a.get("brief_sha"):
            return f"brief {v} (sha {a['brief_sha'][:12]}, {a.get('brief_lines')} lines)"
        return f"brief {v} (content not recorded; apply records it)"
    if sub == "add_dirs":
        return "also works in " + ", ".join(v)
    if sub == "dir_settings":
        return "; ".join(f"in the added folder {d}: " + (_agent_field({"folder_settings": fs}, "folder_settings")
                                                          if fs not in (None, {}, {"tree": None}) else "no Claude files") for d, fs in v.items())
    if sub == "folder_settings":
        if "tree" not in v:
            return "recorded by an older vigil"
        n, carry = len(v.get("each") or {}), v.get("carry") or {}
        parts = [f"the folder's Claude files (.claude/, CLAUDE.md, .mcp.json): {n} file{'s' if n != 1 else ''} (sha "
                 f"{(v['tree'] or '-')[:12]})" + (f", {len(carry)} carrying a command: " + "; ".join(f"{k} {w}" for k, w in
                                                                                         list(carry.items())[:4]) if carry else "")]
        if v.get("hook_files"):
            k = len(v["hook_files"])
            parts.append(f"the hooks run {k} file{'s' if k != 1 else ''} outside them: "
                         + ", ".join(f"{f} (sha {(sha or '-')[:12]})" for f, sha in list(v["hook_files"].items())[:4])
                         + (f" and {k - 4} more" if k > 4 else ""))
        if v.get("local"):
            hold = v["local"].get("hold") or []
            files = f"{', '.join(v['local']['files'])}, " if v["local"].get("files") else ""
            parts.append(f"the folder's local Claude settings ({files}sha {(v['local']['sha'] or '-')[:12]})" + (": " + "; ".join(hold) if hold else ""))
        from vigil.consent import plain_text

        return plain_text("; ".join(parts), 4000)  # a recorded reason may hold a rule an older vigil kept as written
    return str(v)


def plan(project: Project, force: bool = False, by_hand: bool = True, check_owner: bool = False,
         follows: bool = False) -> Plan:
    """What apply would do. `by_hand` is True only for a person at a terminal without --yes; otherwise (the tick, an
    apply without a terminal or with --yes, `vigil trust --yes`) it holds, as a conflict marked `held`, what needs the
    person's word (`_held`), and a terminal `vigil apply` loads it. `follows`: the tick's plan of a fully trusted
    folder (`sync.tick_plan`), which follows what arrived there and holds only the fixed list (`_held`). `check_owner`
    asks axos whether each changed job's owner resolves; only `vigil apply` and `vigil diff` set it, so the tick starts
    no other tool."""
    backend.require_supported()
    p = Plan()
    wanted: set[str] = set()
    owners: dict | None = {} if check_owner else None  # (owner, folder) -> the warning or None: one question each
    try:
        loaded = backend.require_loaded_labels()
    except RuntimeError as e:
        raise SystemExit(f"vigil: {e}") from None
    for job in project.jobs:
        if not host_matches(job.host):
            p.changes.append(Change("skip", job.project, job.name, job.label,
                                    f"host {', '.join(job.host)} is not this machine ({this_host()}; 'mac' and 'any' match it too)"))
            continue
        warnings = list(job.warnings)
        if job.kind == "agent":
            from vigil.agent import check_profile, profile_dir
            from vigil.claudefiles import trust

            problem = check_profile(job.agent["account"])
            if problem and not profile_dir(job.agent["account"]).is_dir():
                if state.read_spec(job.project, job.name) is None:
                    # a profile this Mac does not have, for a job not installed here: another person's (or another
                    # Mac's) profile, like a host that is not this machine
                    p.changes.append(Change("skip", job.project, job.name, job.label,
                                            f"profile {job.agent['account']} is not this person's profile: none on this Mac"))
                    continue
                # installed here, and its profile's folder is gone: loud, and the job stays
                problem = f"profile {job.agent['account']} not found on this Mac ({profile_dir(job.agent['account'])} is gone)"
            if problem:
                p.changes.append(Change("conflict", job.project, job.name, job.label, problem))
                wanted.add(job.name)  # still in the file: an installed job stays, it is not removed for this
                continue
            trusted, shape = trust(job.agent["account"], job.cwd or job.root)
            if shape:
                warnings.append(f"{shape}: whether profile {job.agent['account']} trusted {job.cwd or job.root} cannot "
                                "be told")
            if trusted is False:
                warnings.append(f"profile {job.agent['account']} has not trusted {job.cwd or job.root}: run claude there "
                                "once under that profile, or the run fails")
        wanted.add(job.name)
        old_spec = state.read_spec(job.project, job.name)
        if old_spec and old_spec.get("done_at") and not changed_keys(old_spec, job.to_spec()):
            # a one-off that has had its run: the entry may stay in the file; a changed entry is a new one-off
            p.changes.append(Change("done", job.project, job.name, job.label, f"ran once, {old_spec['done_at']}"))
            continue
        p.changes.append(_plan_job(job, old_spec, loaded, force, warnings, by_hand, owners, follows))

    from vigil.board import OLD_PROJECT, PROJECT as BUILTIN_PROJECT

    own = state.installed_specs(project.name)
    feeds = [sp for sp in state.installed_specs(BUILTIN_PROJECT) + state.installed_specs(OLD_PROJECT)
             if sp.get("builtin") and sp not in own]
    for spec in own + feeds:
        if spec["job"] in wanted and spec in own:
            continue
        if spec.get("builtin"):
            # the board feed: no job file lists it, so it is never removed here, but it gets the same checks (plist,
            # launcher, settings) as any job, built from the same builder it was installed with
            import dataclasses

            from vigil.board import feed_job, kind_of_job

            if spec["project"] == OLD_PROJECT and state.read_spec(BUILTIN_PROJECT, spec["job"]):
                # the feed from before 0.6.0, and its successor under this-mac is installed: retire the old one
                p.changes.append(Change("remove", spec["project"], spec["job"], spec["label"],
                                        f"builtin, retired: the feed now lives under {BUILTIN_PROJECT}"))
                continue
            try:
                # one installed without --every follows the default (fleet-feed's moved from 1m to 5m in 0.7.8); one
                # set by hand, or recorded before the mark (0.7.11), which cannot be told apart, keeps its interval
                every = None if spec.get("default_every") else spec["schedule"]["every_s"]
                # fleet-feed was recorded at 60s before the mark existed (0.7.8 moved the default to 5m); without
                # either mark that 60 is the old default, not a choice
                moved = spec["job"] == "fleet-feed" and spec["schedule"].get("every_s") == 60 and not spec.get("every_set")
                if moved:
                    every = None
                if spec["job"] == "sync":
                    from vigil.sync import tick_job

                    job = tick_job(every)
                else:
                    job = feed_job(spec["board"], every, kind_of_job(spec["job"]) or "board")
                if spec["project"] != job.project:  # an old feed is checked as itself; a connect moves it
                    job = dataclasses.replace(job, project=spec["project"], root=spec["root"], cwd=spec["cwd"])
            except (KeyError, TypeError):
                p.changes.append(Change("conflict", spec["project"], spec["job"], spec.get("label", "-"),
                                        "builtin job with an unreadable spec; `vigil board connect`, `vigil fleet connect` or `vigil sync on` rewrites it"))
                continue
            c = _plan_job(job, spec, loaded, force, [])
            c.detail = ("builtin" + (f", {c.detail}" if c.detail else "")) if c.action != "unchanged" else "builtin"
            if moved and c.action != "unchanged":
                c.detail = "builtin, every 1m → 5m, the default since 0.7.8"
            p.changes.append(c)  # the feeds are checked on every apply; the CLI prints their rows only when something is to do
            continue
        path, on_disk = backend.unit_path(spec["label"]), backend.read_installed(spec["label"])
        if on_disk is not None and backend.sha(on_disk) != spec.get("installed_sha") and not force:
            p.changes.append(Change("conflict", spec["project"], spec["job"], spec["label"],
                                    f"job left the file, but {path} was edited by hand; not removing it"))
            continue
        # whose job it is, by the record store, never by the spec.json a session can write (`installed_root`)
        was = installed_root(f"{spec['project']}/{spec['job']}", spec, by_hand)
        if was is None:
            why = unrecorded_words(spec.get("root"))
            p.changes.append(Change("conflict", spec["project"], spec["job"], spec["label"],
                                    f"{why}: not removing it; `vigil apply` on a terminal in its folder", held=why))
            continue
        if was != str(project.root) and not force:
            words = f"not in this file, but installed from {was}"
            p.changes.append(Change("conflict", spec["project"], spec["job"], spec["label"],
                                    f"{words}; not removing it (--force would)" if by_hand else
                                    f"{words}; not removing it: that folder's job, and its consent", held="" if by_hand else words))
            continue
        undone = None if by_hand else _undone_hold(spec, spec["project"], spec["job"], spec["label"], str(project.root))
        gone = undone or Change("remove", spec["project"], spec["job"], spec["label"], "no longer in the job file")
        if was != str(project.root):
            gone.forced = f"{spec['project']}/{spec['job']}, installed from {was}"
        p.changes.append(gone)
    if by_hand:
        return p
    from vigil import sync

    return sync.scoped(p, project.root)  # what the folder's consent holds for a terminal apply: shared by every path without one


def _recorded_axos() -> str | None:
    """The axos command a connected feed recorded (the one that tells owners); None when no feed has one."""
    from vigil.board import KINDS, connected
    from vigil.jobfile import recorded_tool

    for kind in KINDS:
        found = recorded_tool(connected(kind), "axos")
        if found:
            return found
    return None


def _owner_unresolved(job) -> str | None:
    """A warning when the job's AXOS owner does not resolve from the job's folder (`axos send --check`). The check is
    a help, not a gate: when it cannot run or answers anything but 0 or 1, nothing is said."""
    import json
    import subprocess

    from vigil import config
    from vigil.press import axos_address

    owner = job.owner
    if not owner or not axos_address(owner):
        return None
    axos = _recorded_axos()
    if not axos:
        return None
    try:
        res = subprocess.run([axos, "send", "--check", "--name", "vigil", "--to", owner, "--json"], cwd=str(job.root),
                             capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 1:
        return None
    reason = None
    try:
        data = json.loads(res.stdout)
        reason = data.get("reason") if isinstance(data, dict) else None
    except ValueError:
        pass
    if not isinstance(reason, str) or not reason.strip():
        lines = (res.stderr or "").strip().splitlines()
        reason = lines[-1] if lines else f"exit {res.returncode}"
    # the hub's words may carry other people's names and bytes: one line of printable characters, so they cannot draw
    # a plan line or move the cursor
    reason = "".join(ch for ch in (reason.strip().splitlines() or [""])[0] if ch.isprintable()).strip()
    if len(reason) > 200:
        reason = reason[:199].rstrip() + "…"
    return f"owner {owner} does not resolve from {config.short_paths(str(job.root))}: {reason}"


def installed_root(name: str, spec: dict | None, by_hand: bool) -> str | None:
    """The folder the installed job `name` (project/job) is from: the root vigil's own write of its spec recorded in the
    record store (`config.installed_record`; the upgrade's one-time move records it from a spec it adopted, which
    launchd and the launch agent on disk had to match). Never the state folder's spec.json, which any session can write:
    a job the store has no record of has no folder off a terminal and in the tick (None, held for a terminal). By hand,
    a person reads the plan, and the spec.json's own word is shown."""
    rec = config.installed_record(name)
    root = rec.get("root") if rec is not None else None
    if isinstance(root, str) and root:
        return root
    return (spec or {}).get("root") if by_hand else None


def unrecorded_words(claimed) -> str:
    """Why a job with no store record is held for a terminal (`installed_root` None)."""
    return ("vigil has no record of installing it" + (f" (its spec.json alone says from {claimed})" if claimed else ""))


def _plan_job(job, old_spec: dict | None, loaded: dict, force: bool, warnings: list[str], by_hand: bool = True,
              owners: dict | None = None, follows: bool = False) -> Change:
    """What apply would do for one job: add, update, settings, unchanged, or a conflict it refuses."""
    spec = job.to_spec()
    for key in ("run", "precheck", "wake_check"):
        if spec.get(key) and "/" not in spec[key][0]:
            from vigil.backend import job_path

            return Change("conflict", job.project, job.name, job.label,
                          f"{key}: no program {spec[key][0]} on the PATH a job runs with ({job_path()}); name it by its path")
    # what the consent rules compare the job file with: the installed spec only when it is the one vigil wrote, by the
    # config folder's record (`config.spec_unrecorded`). A spec.json without a record, or changed outside vigil, was
    # installed by nobody: the job file is judged as new, and everything only the person's yes loads waits
    judged = old_spec if old_spec is not None and config.spec_unrecorded(old_spec) is None else None
    kept = kept_wait(spec)
    if kept:  # by hand too: a terminal apply asks this one job's yes before its plan (cli.cmd_apply)
        what, why = kept
        return Change("conflict", job.project, job.name, job.label, f"{why}: {KEPT_SUFFIX}", held=why, kept=what)
    if not by_hand:  # --force resolves conflicts; it never stands in for the person's yes
        undone = _undone_hold(old_spec, job.project, job.name, job.label, spec["root"])
        if undone:
            return undone
        stop = stop_of(old_spec, loaded)
        if stop:  # the tick never reloads a stopped job; its own start or the person's terminal apply does
            name = f"{job.project}/{job.name}"
            words = stopped_words(stop, name)
            return Change("conflict", job.project, job.name, job.label,
                          f"{words}: {start_words(stop, name)} loads it again, or `vigil apply` in {spec['root']} on a "
                          "terminal", held=words)
        held = _held(spec, judged, follows)
        if held:
            return Change("conflict", job.project, job.name, job.label, f"{held}: {HELD_SUFFIX}", held=held)
        local = _local_held(spec, judged)
        if local:
            return Change("conflict", job.project, job.name, job.label,
                          f"{local}: run `vigil apply` in {spec['root']}", held=local, local=True)
    new = backend.render(spec)
    path = backend.unit_path(job.label)
    recorded = (old_spec or {}).get("installed_sha")
    for unit in backend.unit_paths(job.label):
        if unit.is_symlink():  # vigil writes unit files, never links: a link there points the scheduler elsewhere
            return Change("conflict", job.project, job.name, job.label,
                          f"{unit} is a symbolic link, not a file vigil wrote; remove it, then apply again")
    existing = backend.read_installed(job.label)
    name = f"{job.project}/{job.name}"
    forced = ""  # what --force lets through here that only a terminal's --force takes (`Change.forced`)
    # the installed job is this folder's only by the record store: a spec.json vigil wrote, from this folder. Its
    # launch agent or launcher, edited by hand, is rewritten from the job file by --force anywhere; any other's only by
    # a terminal's
    # whose job is installed under this name, by the record store (`installed_root`): the spec.json in the state
    # folder, which any session can write, never says it
    installed = old_spec is not None or config.installed_record(name) is not None
    was = installed_root(name, old_spec, by_hand) if installed else spec["root"]
    own_job = old_spec is not None and was == spec["root"] and config.spec_unrecorded(old_spec) is None

    if was is None:  # off a terminal and in the tick: a job vigil has no record of is a terminal's to rewrite
        why = unrecorded_words((old_spec or {}).get("root"))
        return Change("conflict", job.project, job.name, job.label,
                      f"{why}: `vigil apply` in {spec['root']} on a terminal", held=why)
    if was != spec["root"]:
        # the same project name from another folder (a second clone, or a repo that borrows the name) must not
        # silently take a job over
        if not by_hand and not force:  # that folder's consent covers it: held for the person, not resolved here
            words = f"installed from {was}, not from {spec['root']}"
            return Change("conflict", job.project, job.name, job.label,
                          f"{words}: `vigil apply --force` in {spec['root']} on a terminal takes it over", held=words)
        if not force:
            return Change("conflict", job.project, job.name, job.label,
                          f"installed from {was}, not from {spec['root']}; pass --force to take it over")
        forced = f"{name}, installed from {was}"
    from vigil import oncall

    if spec.get("cwd") and not _within(spec["cwd"], spec["root"]) and not oncall.is_root(spec["root"]) \
            and (old_spec is None or old_spec.get("cwd") != spec["cwd"]
                 or (old_spec.get("real_dirs") or {}).get(spec["cwd"], spec["real_dirs"][spec["cwd"]]) != spec["real_dirs"][spec["cwd"]]):
        # the session edits and runs under cwd, and acceptEdits auto-accepts edits there; a script's relative run
        # resolves there, outside what the commit gate sees: a repo may not point a job at another folder without the
        # person at this machine saying so once
        what = "its session would work in" if spec["kind"] == "agent" else "it would run in"
        if not force:
            return Change("conflict", job.project, job.name, job.label,
                          f"{what} {spec['cwd']}, outside the repo {spec['root']}; pass --force if that is meant")
        forced = forced or f"{name}: {what} {spec['cwd']}, outside the repo {spec['root']}"
    once_at = state.parse_iso(spec["schedule"].get("once_at"))
    if once_at and once_at <= state.now() and not force:
        return Change("conflict", job.project, job.name, job.label,
                      f"its time {spec['schedule']['once_at']} has passed; it would run right now (pass --force for that)")
    if existing is not None and backend.sha(existing) != recorded and existing != new:
        why = "edited by hand since vigil installed it" if recorded else "exists and was not installed by vigil"
        c = Change("conflict" if not force else "update", job.project, job.name, job.label, f"{path} {why}")
        c.plist_diff = _diff(existing, new, path)
        c.spec, c.new_plist = spec, new
        if force and not own_job:
            c.forced = forced or (f"{name}: its launch agent {path} {why}, and vigil's record does not say it is this "
                                  "folder's job")
        return c
    launcher = backend.launcher_path(job.project, job.name)
    launcher_recorded = (old_spec or {}).get("launcher_sha")
    launcher_edited = (launcher_recorded and launcher.exists()
                       and backend.sha(launcher.read_bytes()) != launcher_recorded)
    if launcher_edited and not force:
        # the plist only names the launcher; whoever rewrites the launcher changes what every fire runs
        return Change("conflict", job.project, job.name, job.label,
                      f"{launcher} edited by hand since vigil wrote it; pass --force to rewrite it")
    changed = changed_fields(old_spec, spec) if old_spec else ""
    undone = undone_reason(old_spec)
    if undone:  # only a person at a terminal gets here (see above): their apply lifts the undo
        changed = (changed + "; " if changed else "") + f"lifts `vigil undo` ({undone})"
    also = f"; {changed}" if changed else ""
    runs_new = judged is None or changes_what_runs(judged, spec)
    if existing is None:
        c = Change("add", job.project, job.name, job.label, spec_summary(spec))
    elif existing != new:
        c = Change("update", job.project, job.name, job.label, ("launchd agent" if backend.name() == "launchd" else "systemd unit") + " changes" + also)
        c.plist_diff = _diff(existing, new, path)
    elif launcher_edited:
        c = Change("update", job.project, job.name, job.label, "its launcher was edited by hand; rewriting it" + also)
    elif not launcher.exists():
        c = Change("update", job.project, job.name, job.label, "its launcher is missing; will write it and reload" + also)
    elif job.label not in loaded:
        c = Change("update", job.project, job.name, job.label, "installed but not loaded; will load" + also)
    elif changed:
        c = Change("settings", job.project, job.name, job.label, changed)
    else:
        c = Change("unchanged", job.project, job.name, job.label)
    c.spec, c.new_plist = spec, new
    if launcher_edited and not own_job:
        forced = forced or (f"{name}: its launcher {launcher} was edited by hand, and vigil's record does not say it is "
                            "this folder's job")
    c.forced = forced if c.action not in ("unchanged", "conflict") else ""
    c.runs_new_code = c.action in ("add", "update", "settings") and runs_new
    if c.runs_new_code and judged:
        c.prompt_keys = prompt_only_keys(judged, spec)
    if c.action != "unchanged" and owners is not None:  # an unchanged job is not checked
        key = (job.owner, str(job.root))
        if key not in owners:
            owners[key] = _owner_unresolved(job)
        unresolved = owners[key]
        if unresolved:
            warnings = [*warnings, unresolved]
    if warnings and c.action != "unchanged":
        c.detail = (c.detail + "; " if c.detail else "") + "WARNING " + "; ".join(warnings)
    return c


# the one rule for what only the person's yes on a terminal loads: the tick, an apply without a terminal, `vigil apply
# --yes` and `vigil trust --yes` all hold it
HELD_SUFFIX = ("the tick does not load that on a commit, nor an apply without a terminal or with --yes; `vigil apply` on "
               "a terminal does (a `!` command in Claude Code is not a terminal: run it in a terminal tab)")


# a kept session (an agent job with keepalive = true) and its Remote Control load only on the person's yes for that one
# job, asked by a terminal `vigil apply` (or `vigil oncall add`, on a terminal too); the tick, --yes and `vigil trust`
# never give it, a folder's consent included; Remote Control is a terminal's second yes
KEPT_SUFFIX = ("a kept session loads only on its own yes, which `vigil apply` on a terminal asks for this job alone; the "
               "tick, --yes and `vigil trust` never give it")

def kept_covers(spec: dict | None) -> dict:
    """What a kept session's yes was given for, as the yes screen showed it: its mode, its profile, its brief (the file
    and the sha of its content), its development channels, Remote Control and its wake check. A commit that changes
    any of them is a session the person never saw, and waits for a terminal yes as a new one would (`kept_wait`)."""
    a = (spec or {}).get("agent") or {}
    return {"mode": a.get("permission") or "default", "profile": a.get("account") or "default",
            "brief": [a.get("brief"), a.get("brief_sha")], "channels": list(a.get("channels") or []),
            "remote": bool(a.get("remote")), "wake_check": list((spec or {}).get("wake_check") or [])}


def covers_sha(covers: dict) -> str:
    import hashlib

    return hashlib.sha256(json.dumps(covers, sort_keys=True).encode()).hexdigest()


def _covers_changed(then: dict, now: dict) -> list[str]:
    """What differs between what a kept yes covered and the job as it is now, in words, one entry per field."""
    import shlex

    out = []
    for key, word in (("mode", "mode"), ("profile", "profile")):
        if then.get(key) != now.get(key):
            out.append(f"{word} {then.get(key)} \u2192 {now.get(key)}")
    if then.get("brief") != now.get("brief"):
        out.append("its brief " + ("changed" if (then.get("brief") or [None])[0] == now["brief"][0]
                                   else f"{(then.get('brief') or [None])[0]} \u2192 {now['brief'][0]}"))
    if then.get("channels") != now.get("channels"):
        out.append(f"development channels {', '.join(then.get('channels') or []) or 'none'} \u2192 "
                   f"{', '.join(now['channels']) or 'none'}")
    if then.get("remote") != now.get("remote"):
        out.append(f"Remote Control {'on' if then.get('remote') else 'off'} \u2192 {'on' if now['remote'] else 'off'}")
    if then.get("wake_check") != now.get("wake_check"):
        out.append(f"wake check {shlex.join(then.get('wake_check') or []) or 'none'} \u2192 "
                   f"{shlex.join(now['wake_check']) or 'none'}")
    return out


def kept_wait(spec: dict) -> tuple[str, str] | None:
    """(what, why) a kept session waits for, or None: "session" until the person said yes to keeping this job's session
    open from this folder, as it is now (`kept_covers`: a yes given for another mode, profile, brief, channels, Remote
    Control or wake check covers nothing), then "remote" while it has `remote = true` and that yes did not cover Remote
    Control. A yes that names nothing it covered, or one the upgrade carried from the state folder, covers nothing
    until a terminal `vigil apply` asks again."""
    from vigil import agent

    if not agent.kept(spec):
        return None
    name = f"{spec['project']}/{spec['job']}"
    rec = config.kept_yes_given(name)
    rec = rec if isinstance(rec, dict) and rec.get("root") == spec.get("root") else None
    a = spec.get("agent") or {}
    asked = (f"a kept session: one Claude session as you (profile {a.get('account', 'default')}, "
             f"{a.get('permission') or 'default'} mode), started again whenever it exits, "
             f"that you join with `{agent.attach_command(spec)}`"
             + (f"; it loads {channel_words(a['channels'])}" if a.get("channels") else ""))
    if rec is None:
        return "session", asked
    if rec.get("carried"):  # moved from an older vigil's state folder, where any session could have written it
        return "session", f"its yes was carried over from an older vigil, which did not record how it was given: {asked}"
    now = kept_covers(spec)
    then = rec.get("covers")
    then = then if isinstance(then, dict) else None
    if then is None or covers_sha(then) != covers_sha(now):
        changed = _covers_changed(then, now) if then is not None else ["its yes named nothing it covered"]
        return "session", f"its yes covered another session ({'; '.join(changed)}): {asked}"
    if a.get("remote") and rec.get("remote") is not True:
        return "remote", (f"Remote Control for the kept session {name}: it can also be reached and driven from claude.ai "
                          "and the Claude app, signed in as the profile's account")
    return None


def record_kept_yes(spec: dict, what: str, by: str = "apply", terminal: bool = True) -> None:
    """The person's yes to one kept session ("session") or to its Remote Control ("remote"), for this folder only and
    for the session as it was shown (`kept_covers`, stored with its sha), and how it was given (on a terminal or not,
    when, by which command): one entry in vigil's record store under the config folder (`config.record_kept_yes_how`),
    which `vigil protect` covers."""
    name = f"{spec['project']}/{spec['job']}"
    old = config.kept_yes_given(name)
    rec = dict(old) if isinstance(old, dict) and old.get("root") == spec.get("root") else {"root": spec.get("root"),
                                                                                          "remote": False}
    rec.pop("carried", None)  # the person's own yes now; one for Remote Control alone still names no session it covers
    if what == "remote":
        rec["remote"] = True
    else:
        rec["covers"] = kept_covers(spec)
        rec["covers_sha"] = covers_sha(rec["covers"])
        if not (spec.get("agent") or {}).get("remote"):
            rec["remote"] = False  # a later commit that turns Remote Control on asks for it again
    rec["at"] = state.iso(state.now())
    config.record_kept_yes_how(name, spec.get("root"), what, by, terminal,
                               (spec.get("agent") or {}).get("channels") if what == "session" else None, given=rec)


def forget_kept_yes(project: str, job: str) -> None:
    config.drop_kept_yes_how(f"{project}/{job}")


def _unrecordable(spec: dict, old_spec: dict | None) -> str | None:
    """The first reason vigil cannot record what the job's run, precheck or wake check runs, when the job is new or
    that argv differs from the installed one's; None when each such argv is recordable or unchanged. The tick runs a
    kept session's wake check itself while the session sleeps, so it waits as a precheck does. One exception: an
    on-call job's wake check whose whole command a person allowed on a terminal (`vigil oncall allow`, a record of the
    argv with the program's sha and those of the files among its arguments) and whose files are unchanged since: that
    record covers that exact argv, and no other."""
    from vigil import oncall
    from vigil.jobfile import unrecordable

    old = _resolved(old_spec) if old_spec else None
    for key in ("run", "precheck", "wake_check"):
        if old is not None and old.get(key) == spec.get(key):
            continue
        if (key == "wake_check" and oncall.is_root(spec.get("root"))
                and config.wake_allow_verdict(spec.get(key), spec.get("cwd")) is None):
            continue
        why = unrecordable(spec, key)
        if why:
            return why
    return None


def _held(spec: dict, old_spec: dict | None, follows: bool = False) -> str | None:
    """Why only the person's yes on a terminal loads a job, or None: a job that turns protected (it would run on the
    Full Disk Access interpreter), an agent turning unattended, an installed agent turning bypassPermissions from any
    other mode, an installed unattended agent changing its profile, a new or changed run, precheck or wake check that vigil cannot
    record (anything but a program of the folder, or an interpreter with plain flags and then a script of the folder),
    and a folder's Claude files that run commands (hooks, `also` keys, MCP servers) when they are new or changed. A
    terminal `vigil apply` without --yes loads them: the person reads the plan there. A job already protected, or
    settings already consented and unchanged, pass. The yes guards how freely a job acts and as which account; what
    the job is told (brief, why, the folder's CLAUDE.md) is the folder's commits.

    `follows`: the tick in a fully trusted folder, which follows whatever arrives there. It holds only the fixed list:
    a job turning protected, an agent turning unattended or bypassPermissions, and what
    no commit of the folder carries (a run vigil cannot record, a file a hook runs outside the Claude files' tree, the
    local settings). Another profile and Claude files of the tree that carry new commands are applied and recorded as
    unusual (`followed_kinds`)."""
    if spec.get("protected") and not (old_spec or {}).get("protected"):
        return "reads protected data (Full Disk Access)"
    # an agent job's session: the three holds
    agent, old_agent = _acting_table(spec), _acting_table(old_spec)
    mode = agent.get("permission")
    old_mode = old_agent.get("permission")
    acts, spends = (("wake a session that acts", "spends") if spec.get("kind") == "script" else ("act", "spend"))
    if mode in config.UNATTENDED_MODES and old_mode not in config.UNATTENDED_MODES:
        # consent is the folder, and the folder's yes may have been given when no job there acted without a prompt
        return f"would {acts} as you without a prompt ({mode})"
    if mode == "bypassPermissions" and old_spec is not None and old_mode != mode:
        # auto and dontAsk keep a classifier or rules between the brief and the act; bypassPermissions has none, and a
        # folder consented for the lesser mode never named it
        return f"would {acts} as you with no check at all (bypassPermissions)"
    chans = agent.get("channels") or []
    if not follows and chans and chans != (old_agent.get("channels") or []):
        from vigil import oncall

        # an on-call job's channels: `oncall add` names each in full on its terminal screen, and that yes covers them
        if not oncall.is_root(spec.get("root")):
            return (f"its kept session would load development channels ({', '.join(chans)}), servers that run "
                    "without a prompt")
    old_account, account = old_agent.get("account"), agent.get("account")
    if (not follows and mode in config.UNATTENDED_MODES and old_spec is not None and old_account
            and account != old_account):
        # the profile is the account a session acts and spends as; the folder's yes never named another one
        return f"would {acts} and {spends} as another account (profile {old_account} \u2192 {account})"
    # in a trusted folder these wait because no commit carries them, so `vigil undo` could not take them back; the
    # line says so, so it does not read as the hold a trusted folder no longer has
    beyond = "; no commit carries it, so it waits for your yes" if follows else ""
    cannot = _unrecordable(spec, old_spec)
    if cannot:
        return f"vigil cannot record what this runs ({cannot}){beyond}"
    reasons = [where + r for where, r in _claude_reasons(spec, old_spec) if not follows or not _arrives(r)]
    if reasons:
        if follows:
            return "a file outside the folder's commits carries commands (" + "; ".join(reasons) + ")" + beyond
        return "its folder's Claude files carry commands (" + "; ".join(reasons) + ")"
    return None


def _claude_reasons(spec: dict, old_spec: dict | None) -> list[tuple[str, str]]:
    """(where, reason) of each new or changed Claude file that carries a command, of every folder the session loads
    Claude files from, by the same reading a run refuses on; a folder the old spec did not record (new, or an older
    vigil's) gives only what carries a reason."""
    from vigil.jobfile import changed_holds, recorded_folders

    old = recorded_folders((old_spec or {}).get("agent")) if old_spec is not None else {}
    return [(where, r) for where, fs in recorded_folders(spec.get("agent")).items()
            for r in changed_holds(old.get(where), fs, known=old.get(where) is not None)]


def _arrives(reason: str) -> bool:
    """A Claude-files reason a commit of the folder carries (a file of the tree the commit gate covers), not a file a
    hook runs outside the tree or the untracked local settings, which the tick holds in a trusted folder too."""
    return not (reason.endswith(" is run by a hook") or reason.split(" ", 1)[0].rstrip(",").endswith(".claude/settings.local.json"))


def followed_kinds(spec: dict | None, old_spec: dict | None) -> list[str]:
    """What the tick applied in a fully trusted folder that the tick held before it followed (`_held` without
    `follows`), in words for the look-back: Claude files with new or changed commands, another profile or model, a new
    agent job in an attended mode, a kept session's new or changed development channels. [] for anything else."""
    if not spec:
        return []
    out = []
    files = list(dict.fromkeys(where + r.split(" ", 1)[0] for where, r in _claude_reasons(spec, old_spec)
                               if _arrives(r)))
    if files:
        out.append("new commands in its Claude files (" + ", ".join(files[:3])
                   + (f" and {len(files) - 3} more" if len(files) > 3 else "") + ")")
    agent, old_agent = _acting_table(spec), _acting_table(old_spec)
    if old_spec is not None and agent:
        if old_agent.get("account") and agent.get("account") != old_agent.get("account"):
            out.append(f"another profile ({old_agent.get('account')} \u2192 {agent.get('account')})")
        if agent.get("model") != old_agent.get("model"):
            out.append(f"another model ({old_agent.get('model') or 'default'} \u2192 {agent.get('model') or 'default'})")
    if old_spec is None and spec.get("kind") == "agent":
        out.append(f"a new agent job ({agent.get('permission') or 'default'} mode)")
    chans = agent.get("channels") or []
    if chans and chans != (old_agent.get("channels") or []):  # a server that feeds the session, as the person
        out.append(f"new {channel_words(chans)}")
    return out


def brief_kinds(spec: dict | None, old_spec: dict | None) -> list[str]:
    """A changed brief of an agent job that runs unattended, in words for the look-back: a trusted folder follows it
    (as it follows a changed program), and it is worth a look afterwards. [] for anything else."""
    a, old = (spec or {}).get("agent") or {}, (old_spec or {}).get("agent") or {}
    if (spec or {}).get("kind") != "agent" or a.get("permission") not in config.UNATTENDED_MODES:
        return []
    if not old.get("brief_sha") or not a.get("brief_sha") or a.get("brief_sha") == old.get("brief_sha"):
        return []
    return [f"its brief {a.get('brief')} changed, and it runs unattended ({a.get('permission')})"]


def _undone_hold(old_spec: dict | None, project: str, job: str, label: str, root: str) -> Change | None:
    """The held conflict of a job `vigil undo` stopped, for every plan without a terminal: the person stopped this
    state, and only their terminal apply brings the job back, in the file (`_plan_job`) or gone from it. The hold is
    the folder's: the tick cannot tell which jobs a change touches, and an undone job's code can move to any job (a
    new job, one more argument, a sibling switched to the script, a job renamed)."""
    undone = undone_reason(old_spec)
    if not undone:
        return None
    return Change("conflict", project, job, label,
                  f"{undone}: an undone job's code can run from any job of the folder, so every job waits until your "
                  f"`vigil apply` on a terminal in {root}", held=undone, scope="folder")


def undone_reason(spec: dict | None) -> str | None:
    """The reason `vigil undo` held an installed job with ("undone by the person: …"), or None."""
    held = (spec or {}).get("held")
    if not held:
        return None
    reason = held.get("reason") if isinstance(held, dict) else None
    return reason if isinstance(reason, str) and reason else "undone by the person"


def stop_of(spec: dict | None, loaded: dict | None = None) -> dict | None:
    """The job's stop ({by, at}: `config.stopped`), or None. A long-lived job that an older vigil's `vigil stop` took
    out of launchd has no record: when it is not loaded (`loaded`, launchd's listing; read when None), not undone, and
    its heartbeat or its newest log says a `vigil stop` ended it, it is taken as stopped by a session, recorded so, and
    a session may start it again (`vigil start`)."""
    if not spec or spec.get("builtin"):
        return None
    name = f"{spec['project']}/{spec['job']}"
    rec = config.stopped(name)
    if rec is not None:
        return rec
    from vigil.runner import long_lived

    try:
        if not long_lived(spec["schedule"]) or undone_reason(spec):
            return None
    except Exception:
        return None
    loaded = backend.loaded_labels() if loaded is None else loaded
    if loaded is None or spec.get("label") in loaded or not _stopped_before(spec):
        return None
    return config.record_stopped(name, spec.get("root"), "session", legacy=True)


def _stopped_before(spec: dict) -> bool:
    """Whether the heartbeat or the newest log of the job says a `vigil stop` ended it (an older vigil's stop)."""
    hb = state.read_heartbeat(spec["project"], spec["job"])
    if hb.get("last_result") == "stopped":
        return True
    logs = state.job_dir(spec["project"], spec["job"]) / "logs"
    try:
        newest = max(logs.glob("*.log"), key=lambda p: p.name, default=None)
        return bool(newest) and "-stop" in newest.name and "vigil stop" in newest.read_text(errors="replace")[:400]
    except OSError:
        return False


def stopped_words(rec: dict, name: str) -> str:
    """"stopped by the person since 14:03" (or "by a session"), for status and the plan."""
    t = state.parse_iso(rec.get("at")) if isinstance(rec.get("at"), str) else None
    who = "the person" if rec.get("by") == "person" else "a session"
    return f"stopped by {who}" + (f" since {t.astimezone().strftime('%H:%M')}" if t else "")


def start_words(rec: dict, name: str) -> str:
    """How a stopped job comes back: `vigil start` (on a terminal, for a person's stop)."""
    return f"`vigil start {name}`" + (" on a terminal" if rec.get("by") == "person" else "")


def _acting_table(spec: dict | None) -> dict:
    """The table that names a job's session mode and profile: an agent job's `agent`; empty for a script job."""
    spec = spec or {}
    t = spec.get("agent") if spec.get("kind") == "agent" else None
    return t if isinstance(t, dict) else {}


def _local_held(spec: dict, old_spec: dict | None) -> str | None:
    """The folder's CLAUDE.local.md or local settings file changed since apply, in words; None when neither did. No
    commit gates them, so the tick never records them, in any mode, and an apply without a terminal holds them; the
    person's `vigil apply` on a terminal does."""
    from vigil.jobfile import local_files_changed, recorded_folders

    if spec.get("kind") != "agent":
        return None
    old = recorded_folders((old_spec or {}).get("agent")) if old_spec is not None else {}
    parts = [where + " and ".join(names) + " changed since apply"
             for where, fs in recorded_folders(spec.get("agent")).items()
             if (names := local_files_changed(old.get(where), fs))]
    return "; ".join(parts) or None


def _within(path: str, root: str) -> bool:
    real, top = os.path.realpath(path), os.path.realpath(root)
    return real == top or real.startswith(top.rstrip(os.sep) + os.sep)


# what a fire runs, whose word it takes, and when or how often it fires: a weekly job turning into every minute, or
# firing at load, is asked about like a new command
_WHAT_RUNS = {"run", "cwd", "precheck", "wake_check", "agent", "why", "owner", "protected", "schedule", "run_at_load",
              "timeout_s", "own_identity"}


def changes_what_runs(old_spec: dict, spec: dict) -> bool:
    """Whether going from the recorded spec to this one changes what a fire executes or how it fires: a key in
    _WHAT_RUNS, or any difference in the recorded `programs` or `tools` (a script added, dropped, swapped or changed,
    a tool moved or gone). Quiet only when the old record has no such key at all: an older vigil wrote it before they
    existed. The tick's own re-record of those never reaches this test (it uses `upgrade_only`)."""
    if _WHAT_RUNS & set(changed_keys(_resolved(old_spec), spec)):
        return True
    old = _comparable(old_spec) or {}
    new = _as_recorded(old, _comparable(spec) or {})
    return any(old.get(key) is not None and old[key] != (new.get(key) or {}) for key in ("programs", "tools"))


_PROMPT_KEYS = {"owner", "why"}


def prompt_only_keys(old_spec: dict, spec: dict) -> list[str]:
    """The keys (owner, why) when they are all that makes `changes_what_runs` true: no command, program, tool, schedule
    or other key changed. Else []. Words only: it decides nothing about what asks."""
    if not changes_what_runs(old_spec, spec):
        return []
    keys = set(changed_keys(_resolved(old_spec), spec))
    if (keys & _WHAT_RUNS) - _PROMPT_KEYS or not keys & _PROMPT_KEYS:
        return []
    old = _comparable(old_spec) or {}
    new = _as_recorded(old, _comparable(spec) or {})
    if any(old.get(k) is not None and old[k] != (new.get(k) or {}) for k in ("programs", "tools")):
        return []
    return sorted(keys & _PROMPT_KEYS)


def ask_words(changes, prompt: bool = False) -> str:
    """What the gate asks about, in words: "N jobs would run new code" for a change of what runs, "N job's agent prompt
    would change (owner)" when owner or why alone changed. `prompt` is the wording after "load": "that would", "whose"."""
    code = [c for c in changes if not c.prompt_keys]
    said = [c for c in changes if c.prompt_keys]
    parts = []
    if code:
        n = len(code)
        parts.append(f"{n} job{'s' if n != 1 else ''} {'that ' if prompt else ''}would run new code")
    if said:
        n = len(said)
        keys = ", ".join(sorted({k for c in said for k in c.prompt_keys}))
        agent = all((c.spec or {}).get("kind") == "agent" for c in said)
        noun = "agent prompt" if agent else "owner and why"
        if prompt:
            parts.append(f"{n} job{'s' if n != 1 else ''} whose {noun}{'s' if n != 1 and agent else ''} would change ({keys})")
        elif n == 1:
            parts.append(f"1 job's {noun} would change ({keys})")
        else:
            parts.append(f"{n} jobs' {noun}{'s' if agent else ''} would change ({keys})")
    return " and ".join(parts)


def _launcher_sha(spec: dict) -> str:
    return backend.sha(backend.launcher_script(spec).encode())


def _stamped(spec: dict, **more) -> dict:
    """A spec as this vigil records it: its version and the spec's shape (runner.SPEC_SHAPE) written in."""
    from vigil.runner import SPEC_SHAPE

    return dict(spec, **more, vigil_version=__version__, spec_shape=SPEC_SHAPE)


def install(spec: dict, plist: bytes | None = None) -> None:
    """Write a job's launcher, plist and spec, and load the agent. The sha of both the plist and the launcher is
    recorded: a later diff treats a hand edit of either as a conflict."""
    jdir = state.ensure_dir(state.job_dir(spec["project"], spec["job"]))
    # launchd creates its log with the default umask (0644); create it first so it stays private
    state.private_open(jdir / "launchd.log", "a").close()
    backend.write_launcher(spec)
    plist = plist if plist is not None else backend.render(spec)
    # it names the project's folder and command; the scheduler reads it as this user: private from the first byte
    backend.write_installed(spec["label"], plist)
    state.write_spec(_stamped(spec, installed_sha=backend.sha(plist), launcher_sha=_launcher_sha(spec),
                              applied_at=state.iso(state.now())), fresh=True)
    backend.load(spec["label"])


def tighten_plists() -> int:
    """Make every installed plist private (0600): vigil before 0.4.0 wrote them world-readable, and they name the
    project's folder and command. Returns how many were changed."""
    n = 0
    for spec in state.installed_specs():
        if not spec.get("label"):
            continue
        for path in backend.unit_paths(spec["label"]):
            try:
                mode = stat.S_IMODE(path.stat().st_mode)
            except OSError:
                continue
            if mode & 0o077:
                path.chmod(0o600)
                n += 1
    return n


def execute(p: Plan, ended_by: str = "apply", person: bool = False, judged: dict | None = None) -> list[str]:
    """Carries out a plan. A job it records or removes ends the job's open hold (holds.py), and a folder it records
    ends that folder's hold; `ended_by` says who applied: "apply" at a terminal, "tick" by the tick, "trust" by
    `vigil trust`. `person`: a person at a terminal said yes (no --yes); only then is the head of a folder whose
    pulls wait recorded past a pull (`sync.remember_heads`); `judged` is the commit per folder the person was shown."""
    from vigil import holds, sync

    roots = [(c.spec or state.read_spec(c.project, c.job) or {}) for c in p.changes if c.action != "skip"]
    roots = [r.get("root") for r in roots if r.get("root") and not r.get("builtin")]
    done = _execute(p, [])
    try:
        sync.remember_heads(roots, person=person, judged=judged)  # the commit each folder is at now: the tick reads git's reflog from there
        if person:
            sync.release_folders(roots)  # the person's apply ends a `vigil undo <folder>` hold
    except OSError:
        pass
    for c in p.changes:
        if c.action == "remove" or (person and c.action in ("add", "update", "settings")):
            config.clear_stopped(f"{c.project}/{c.job}")  # the person's terminal apply loads it: the stop ends
        if c.action in ("add", "update", "settings", "remove"):
            holds.close(c.project, c.job, ended_by)
            holds.close(c.project, c.job, ended_by, holds.TICK)
        if c.action in ("add", "update", "settings") and (c.spec or {}).get("root"):
            holds.close_folder(c.spec["root"], ended_by)
    return done


def _execute(p: Plan, done: list[str]) -> list[str]:
    # the run marker (stopping.py) only ends and counts processes here, after the plan and its gate decided: nothing
    # that decides what is applied reads it (MarkerReadersTests)
    from vigil import stopping

    begun = state.now()
    replaced = {}  # (project, job) -> the pid of the run going before the apply (its group is ended by the run's stop)
    for c in p.changes:
        if c.action in ("update", "settings"):
            hb = state.read_heartbeat(c.project, c.job)
            replaced[(c.project, c.job)] = hb.get("pid") if hb.get("state") == "running" else None
    for c in p.changes:
        if c.action in ("add", "update"):
            install(c.spec, c.new_plist)
            done.append(f"{c.action:9} {c.project}/{c.job}  {c.detail}")
        elif c.action == "settings":
            backend.write_launcher(c.spec)
            old = state.read_spec(c.project, c.job) or {}
            # the launch agent on disk is the one this plan renders (a settings change leaves it as it is): its sha
            # is taken from those bytes, never from the spec in the state folder
            spec = _stamped(c.spec, installed_sha=backend.sha(c.new_plist), launcher_sha=_launcher_sha(c.spec),
                            applied_at=old.get("applied_at") or state.iso(state.now()))
            if old.get("applied_by"):
                spec["applied_by"] = old["applied_by"]  # a settings change keeps who applied the job
            state.write_spec(spec, fresh=True)
            done.append(f"{c.action:9} {c.project}/{c.job}  {c.detail}")
            # the plist only names the launcher, so launchd sees no change: a process that runs all the time keeps
            # the old command until it is restarted; owner or why alone change words, not the command. The restart
            # is the stop vigil already has: SIGTERM to the wrapper, which ends its script's process group, and
            # KeepAlive starts the launcher again. A launchd kill could end the wrapper alone and leave the old
            # script running, which the new `run` would no longer recognise as the job's. The spec given is the one
            # installed before this change, since the check of whose process it is compares with its `run`.
            if (c.runs_new_code and not c.prompt_keys and long_lived(c.spec["schedule"])
                    and c.label in (backend.loaded_labels() or {})):
                from vigil.runner import _stop_wrapper

                said = _stop_wrapper(old) if old.get("project") else "not running"
                done.append(f"{'restarted':9} {c.project}/{c.job}  it runs all the time, so the new command starts now"
                            + ("" if said in ("stopped", "not running") else f": {said}"))
        elif c.action == "unchanged":
            # the launcher is rewritten on every apply (it is deterministic and the write is atomic) and its sha
            # recorded, so an install from before 0.4.1 gets the hand-edit check too
            old = state.read_spec(c.project, c.job) or {}
            launcher = backend.launcher_path(c.project, c.job)
            text = backend.launcher_script(c.spec)
            differed = launcher.exists() and launcher.read_text() != text
            # unchanged but for a sha an older vigil cut to 12 characters: the full one is stored now
            full = {k: c.spec[k] for k in ("agent", "programs") if k in c.spec and old.get(k) != c.spec[k]}
            # and a spec of a shape this vigil does not run (another vigil's): recorded again as this vigil writes it
            from vigil.runner import spec_unreadable

            if spec_unreadable(old):
                full.update(c.spec)
            if old and config.spec_unrecorded(old):
                # changed outside vigil, or never recorded in the config folder: written again from the job file, as
                # the plan judged it, with the hashes of what is installed; only an undo or a one-off's run carries
                # over, which can only hold the job
                old = _stamped(c.spec, installed_sha=backend.sha(c.new_plist), launcher_sha=_launcher_sha(c.spec),
                               applied_at=old.get("applied_at") or state.iso(state.now()),
                               **{k: old[k] for k in ("held", "done_at", "applied_by") if old.get(k)})
                backend.write_launcher(c.spec)
                state.write_spec(old, fresh=True)
                full = {}
            if full:
                old = _stamped(old, **full)
                state.write_spec(old)
            if differed or not launcher.exists() or old.get("launcher_sha") != _launcher_sha(c.spec):
                backend.write_launcher(c.spec)
                state.write_spec(_stamped(old, launcher_sha=_launcher_sha(c.spec)))
                if differed:
                    done.append(f"{'launcher':9} {c.project}/{c.job}  rewritten: it differed from what vigil writes")
        elif c.action == "remove":
            old = state.read_spec(c.project, c.job) or {"project": c.project, "job": c.job}
            # the job's processes as they are before the unload ends its run, so the log names every one it ends
            found = stopping.owned([(c.project, c.job)])["jobs"][(c.project, c.job)]
            if not backend.unload(c.label):  # keep the files: launchd would fire a launcher that is gone
                done.append(f"{'not removed':9} {c.project}/{c.job}  launchd still holds it; its files are kept")
                continue
            for path in (*backend.unit_paths(c.label), backend.launcher_path(c.project, c.job)):
                if path.exists():
                    path.unlink()
            state.remove_spec(c.project, c.job)
            forget_kept_yes(c.project, c.job)  # a job of the name added again is asked again
            from vigil import interp

            interp.remove_own(c.project, c.job)  # unloaded, so nothing runs on its own bundle any more
            done.append(f"{c.action:9} {c.project}/{c.job}  {c.detail}")
            said = stopping.remove(old, found)  # its runs' processes outside the run's own tree: named, never ended
            if said:
                done.append(f"{'processes':9} {c.project}/{c.job}  {said}")
    if replaced:
        done += _kept_running(replaced, begun)
    _prune_own(p)
    return done


def _kept_running(replaced: dict, begun) -> list[str]:
    """A job apply replaced keeps the processes its earlier runs started outside the run's own group: nothing beyond
    what is stopped today is ended, and one line says how many keep running and how to end them."""
    from vigil import stopping

    out = []
    for key, found in stopping.owned(list(replaced)).get("jobs", {}).items():
        before = [p for p in found["procs"] if state.parse_iso(p["started"]) < begun
                  and p["pgid"] != replaced[key] and p["pid"] != found["own"]]
        if not before:
            continue
        n, runs = len(before), {p["run"] for p in before}
        spec = state.read_spec(*key) or {}
        how = ("leaves_running = true: `vigil stop` lists them" if spec.get("leaves_running")
               else f"`vigil stop {key[0]}/{key[1]} --with-leftovers` on a terminal ends them")
        out.append(f"{'processes':9} {key[0]}/{key[1]}  {n} process{'es' if n != 1 else ''} from its earlier "
                   f"run{'s' if len(runs) > 1 else ''} keep{'s' if n == 1 else ''} running; {how}")
    return out


def _prune_own(p: Plan) -> None:
    """A job of this plan that turned own_identity off leaves its bundle behind while it runs; it goes at an apply
    that finds the job not running."""
    from vigil import interp

    mine = {(c.project, c.job) for c in p.changes}
    apps = {(pr, jb) for pr, jb, _a in interp.own_apps()}
    if not apps & mine:
        return
    keep = {pj for pj in apps if pj not in mine or state.read_heartbeat(*pj).get("state") == "running"}
    interp.prune_own(keep)


def version_newer(recorded, running: str = __version__) -> bool:
    """Whether a record names a vigil newer than the running one; a record without one is older, and one that does
    not read as a version counts as newer (it is never rewritten without a person)."""
    if not recorded:
        return False
    try:
        return tuple(int(x) for x in str(recorded).split(".")) > tuple(int(x) for x in running.split("."))
    except ValueError:
        return True


def upgrade_only(old: dict, c: Change) -> list[tuple[str, str, str | None]] | None:
    """What a `settings` or `unchanged` change re-records when only an older vigil's record differs from what today's
    vigil writes, and nothing about what runs: [("launcher", ...), ("spec", ...), ("program", bare name, path),
    ("tool", name, path)]; [] when it writes nothing; None when something a run uses changes (the command, schedule,
    profile, permission mode, brief, env, a program's sha): that is the tick's ordinary apply, or drift.

    Allowed to differ: a bare program name an older vigil recorded against the path it resolves to, a tool path it did
    not record (only when the old record has no `tools` key at all, as in `changes_what_runs`; a new name beside a
    recorded `tools` map is new code), a sha cut to 12 characters, a key it did not write, and the launcher."""
    if c.action not in ("settings", "unchanged") or not c.spec:
        return None
    new = c.spec
    what: list[tuple[str, str, str | None]] = []
    if c.action == "settings":
        if set(changed_keys(_resolved(old), new)) - {"tools"}:
            return None
        if set(changed_keys(old, new)) - {"run", "precheck", "wake_check", "tools"}:
            return None
        for k in ("run", "precheck", "wake_check"):
            o, n = old.get(k) or [], new.get(k) or []
            if o[1:] != n[1:]:
                return None
            if o and n and o[0] != n[0]:
                if "/" in o[0]:
                    return None  # a path that moved is not a bare name being recorded
                what.append(("program", o[0], n[0]))
        olds, news = old.get("tools") or {}, new.get("tools") or {}
        for name in sorted(set(olds) | set(news)):
            if olds.get(name) == news.get(name):
                continue
            if olds.get(name) is not None:
                return None  # a recorded tool that now resolves elsewhere: not an upgrade
            if old.get("tools") is not None:
                return None  # a name the old record's tools map did not have: new code, waits for a terminal apply
            what.append(("tool", name, news.get(name)))
        what.append(("spec", "", None))
    from vigil.runner import spec_unreadable

    if c.action == "unchanged":
        if any(k in new and old.get(k) != new[k] for k in ("agent", "programs")) or spec_unreadable(old):
            what.append(("spec", "", None))
    launcher = backend.launcher_path(c.project, c.job)
    if (not launcher.exists() or launcher.read_text() != backend.launcher_script(new)
            or old.get("launcher_sha") != _launcher_sha(new)):
        what.append(("launcher", "", None))
    return what


def spec_summary(spec: dict) -> str:
    """What apply is about to install, so the one human gate between a commit and launchd shows what will run."""
    parts = [describe(spec, "schedule"), f"owner {spec['owner']}"]
    if spec.get("run_at_load") or long_lived(spec["schedule"]):
        parts.append("RUNS AT LOAD")  # the first fire comes with the apply, not at the next scheduled time
    if spec.get("protected"):
        parts.append("PROTECTED DATA (runs on vigil's granted interpreter)" if backend.name() == "launchd" else
                     "protected = true: not needed on Linux (no Full Disk Access to grant; runs like every job)")
    if spec.get("own_identity"):
        parts.append(describe(spec, "own_identity"))
    if spec.get("priority") == "standard":
        parts.append(describe(spec, "priority"))
    if spec.get("leaves_running"):
        parts.append(describe(spec, "leaves_running"))
    if spec["kind"] == "script":
        parts.append("runs " + describe(spec, "run"))
    else:
        parts.append("agent " + describe(spec, "agent"))
        if (spec.get("tools") or {}).get("claude"):
            parts.append(f"claude {spec['tools']['claude']}")  # which program runs the session
        parts.append(f"why {spec.get('why', '')!r}")  # it goes into the session's prompt verbatim
    if spec.get("cwd") and spec["cwd"] != spec.get("root"):
        parts.append(f"in {spec['cwd']}")
    if spec.get("precheck"):
        parts.append("precheck " + describe(spec, "precheck"))
    if spec.get("wake_check"):
        parts.append("wake check " + describe(spec, "wake_check"))
    return ", ".join(parts)


LEAVES_RUNNING_WORDS = ("LEAVES ITS PROCESSES RUNNING (leaves_running = true: vigil stop and its removal list the "
                        "processes its runs started, and end none)")
_MODE_TAGS = {"bypassPermissions": "BYPASSES PERMISSIONS", "auto": "AUTO-APPROVES", "dontAsk": "NEVER ASKS"}


def describe(spec: dict, key: str) -> str:
    """One field of a spec in words; the ones a reviewer should notice are marked."""
    import shlex

    v = spec.get(key)
    if key == "schedule":
        from vigil.schedule import Schedule

        return Schedule.from_dict(v).describe() if v else "-"
    if key in ("run", "precheck", "wake_check"):
        if not v:
            return "-"
        return shlex.join(v)
    if key == "agent":
        if not v:
            return "-"
        a = v
        out = [f"profile {a.get('account', 'default')}"]
        perm = a.get("permission")
        # every mode that acts as you without a person carries a tag, dontAsk too; a mode added to UNATTENDED_MODES without its own words still gets one
        tag = (f" ({_MODE_TAGS.get(perm, 'ACTS WITHOUT A PROMPT')})" if perm in config.UNATTENDED_MODES else "")
        out.append(f"permission {perm}{tag}" if perm else "permission from the profile's default")
        if a.get("brief"):
            out.append(_agent_field(a, "brief"))
        if a.get("folder_settings") not in (None, {"tree": None}):
            out.append(_agent_field(a, "folder_settings"))
        if a.get("add_dirs"):
            out.append(_agent_field(a, "add_dirs"))
            for d, fs in (a.get("dir_settings") or {}).items():
                if fs not in (None, {}, {"tree": None}):
                    out.append(f"in the added folder {d}: " + _agent_field({"folder_settings": fs}, "folder_settings"))
        for k in ("model", "role"):
            if a.get(k):
                out.append(f"{k} {a[k]}")
        if a.get("channels"):
            out.append("LOADS " + channel_words(a["channels"]))
        if a.get("remote"):
            out.append("Remote Control (reachable from claude.ai and the Claude app)")
        if a.get("sleep_after_s"):
            from vigil.schedule import format_duration

            out.append(f"sleeps after {format_duration(a['sleep_after_s'])} without a new turn")
        return ", ".join(out)
    if key == "protected":
        return "PROTECTED DATA (runs on vigil's granted interpreter)" if v else "no protected data"
    if key == "own_identity":
        if backend.name() != "launchd":
            return "own identity: not needed on Linux (no privacy prompts; runs like every job)" if v else "no own identity"
        from vigil import interp

        # a change either way is a new program to macOS: its earlier privacy grants stay with the old one
        return (f"OWN IDENTITY (runs as {interp.own_identifier(spec['project'], spec['job'])}; macOS asks again for "
                "each kind of access)" if v else "runs as vigil jobs (org.vigil.jobs)")
    if key == "leaves_running":
        return (LEAVES_RUNNING_WORDS if v else "vigil stop and its removal end the processes its runs started")
    if key == "priority":
        if v == "standard":
            return ("STANDARD PRIORITY (full CPU and disk speed, performance cores)" if backend.name() == "launchd"
                    else "priority standard (the units set no background priority either way)")
        return "background priority (the default)"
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


def undo(spec: dict, reason: str | None = None) -> list[str]:
    """`vigil undo <job>`: the person stops and holds an installed job. The spec is marked held first ("undone by the
    person: <change>"), so no fire runs it and neither the tick nor an apply without a terminal loads it again; then the
    job is taken out of launchd and a run that is going is stopped. The repository and the job's files are not
    touched, and no older version runs: a terminal `vigil apply` in the folder lifts it. The hold history records it
    (held_change; it ends when that apply records the job)."""
    from vigil import holds
    from vigil.runner import _stop_wrapper

    project, job = spec["project"], spec["job"]
    if spec.get("builtin"):
        raise RuntimeError(f"{project}/{job} is vigil's own job: `vigil sync off`, `vigil board disconnect` or "
                           "`vigil fleet disconnect` removes it")
    reason = reason or f"undone by the person: {last_change_words(spec)}"
    stored = state.read_spec(project, job) or spec
    state.write_spec(dict(stored, held={"reason": reason, "at": state.iso(state.now())}))
    holds.refused(project, job, "held_change", reason, run=False)
    out = [f"{project}/{job}: held, {reason}"]
    out.append(f"taken out of {backend.name()}" if backend.unload(spec["label"]) else
               f"{backend.name()} still holds it; each run it starts is refused while the job is held")
    said = _stop_wrapper(spec)
    if said != "not running":
        out.append(f"its run: {said}")
    out.append(f"the repository and the job's files are as they were; `vigil apply` in {spec.get('root')} on a terminal "
               "lifts it")
    return out


def undo_folder(root) -> list[str]:
    """`vigil undo <folder>`: the person holds the folder and stops every installed job whose root it is (`undo` on
    each). The folder hold comes first: from then the tick follows nothing there, no apply without a terminal loads
    its jobs and no job of it fires (`sync.folder_hold`), until the person's `vigil apply` in it on a terminal. Every
    job, not those of one change: a pulled helper a script sources changes no job record, so which jobs a change
    touched cannot be told. Nothing in the repository changes."""
    from vigil import sync

    root = Path(config.expand(str(root))).resolve()
    reason = f"undone by the person: `vigil undo {config.short(root)}`"
    sync.hold_folder(root, reason)
    out = [f"{config.short(root)}: held, {reason}; the tick follows nothing here and none of its jobs runs until your "
           "`vigil apply` in it on a terminal"]
    stopped = 0
    for spec in state.installed_specs():
        if spec.get("builtin") or not spec.get("root") or Path(config.expand(str(spec["root"]))).resolve() != root:
            continue
        stopped += 1
        if undone_reason(spec):
            out.append(f"{spec['project']}/{spec['job']}: already held, {undone_reason(spec)}")
            continue
        out += undo(spec, reason)[:-1]
    if not stopped:
        out.append("no job installed from here to stop")
    return out


def last_change_words(spec: dict) -> str:
    """The change the person undoes, in words: the tick's last applied change of this job (applied.jsonl), else the
    state the job was applied in."""
    import json

    from vigil import sync

    name = f"{spec['project']}/{spec['job']}"
    last = None
    try:
        for line in sync.applied_path().read_text().splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict) and rec.get("job") == name and rec.get("action") != "stop":  # a stop is no change
                last = rec
    except OSError:
        pass
    if last is None:
        by = spec.get("applied_by") or "apply"
        return f"the state applied {spec.get('applied_at') or '(time not recorded)'} by {by}"
    changed = last.get("changed") if isinstance(last.get("changed"), dict) else {}
    what = ", ".join(("new job" if k == "new" else k) for k in changed)[:120] or "a change"
    commit = str(last.get("commit") or "")[:12]
    act = {"add": "addition", "remove": "removal"}.get(str(last.get("action")), "change")
    return (f"the tick's {act} of {last.get('at')} ({what})" + (f", commit {commit}" if commit else "")
            + (f", arrived by {last.get('arrived')}" if last.get("arrived") not in (None, "commit") else ""))
