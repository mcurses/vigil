"""apply and diff: bring this machine's launchd agents in line with a project's job file."""

from __future__ import annotations

import difflib
import os
import stat
import sys
from dataclasses import dataclass, field

from vigil import config, launchd, state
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
    runs_new_code: bool = False  # an add, or an update that changes what runs: the gate asks about these


@dataclass
class Plan:
    changes: list[Change] = field(default_factory=list)

    @property
    def conflicts(self) -> list[Change]:
        return [c for c in self.changes if c.action == "conflict"]


_GONE_AGENT_KEYS = ("channel", "when_done")  # retired in 0.6.0; never a settings change


def _comparable(spec: dict | None) -> dict | None:
    if spec is None:
        return None
    out = {k: v for k, v in spec.items() if k not in ("applied_at", "installed_sha", "launcher_sha", "done_at", "applied_by")}
    out["protected"] = bool(out.get("protected"))  # a spec from before 0.6.6 has no key: not a change
    if not out.get("shell"):
        out.pop("shell", None)  # retired in 0.7.4; an installed spec still says false, which is no change
    if isinstance(out.get("agent"), dict):  # a spec installed before the cleanup still carries the retired keys
        out["agent"] = {k: v for k, v in out["agent"].items() if k not in _GONE_AGENT_KEYS}
    return out


def changed_keys(old_spec: dict | None, spec: dict) -> list[str]:
    old = _comparable(old_spec) or {}
    new = _comparable(spec) or {}
    return sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))


def changed_fields(old_spec: dict | None, spec: dict) -> str:
    """The spec fields a commit changes, old -> new, for every action that writes a spec: a schedule change must not
    hide a new command, permission, cwd, env or precheck behind "launchd agent changes". The agent table is shown
    field by field, so no change hides behind a cut or an identical summary."""
    old = _comparable(old_spec) or {}
    parts = []
    for k in changed_keys(old_spec, spec):
        if k != "agent":
            parts.append(f"{k}: {describe(old, k)} -> {describe(spec, k)}")
            continue
        oa, na = old.get("agent") or {}, spec.get("agent") or {}
        for sub in sorted(set(oa) | set(na)):
            if oa.get(sub) == na.get(sub) or sub in ("brief_sha", "brief_lines"):
                continue  # the brief's sha and length show with the brief itself
            if sub == "files_hash":
                parts.append("agent: records the folder's Claude files by the current hashing (.claude/, CLAUDE.md)")
                continue
            parts.append(f"agent {sub}: {_agent_field(oa, sub)} -> {_agent_field(na, sub)}")
        if (oa.get("brief") == na.get("brief") and oa.get("brief") and oa.get("brief_sha") != na.get("brief_sha")):
            parts.append(f"agent brief: {_agent_field(oa, 'brief')} -> {_agent_field(na, 'brief')}")
    return "; ".join(parts)


def _agent_field(a: dict, sub: str) -> str:
    """One field of the agent table in words: the brief with the sha and length recorded."""
    v = a.get(sub)
    if v in (None, "", False):
        return "-"
    if sub == "brief":
        if a.get("brief_sha"):
            return f"brief {v} (sha {a['brief_sha']}, {a.get('brief_lines')} lines)"
        return f"brief {v} (content not recorded; apply records it)"
    if sub == "add_dirs":
        return "also works in " + ", ".join(v)
    if sub == "dir_settings":
        return "; ".join(f"in the added folder {d}: " + (_agent_field({"folder_settings": fs}, "folder_settings")
                                                          if fs else "no Claude files") for d, fs in v.items())
    if sub == "folder_settings":
        parts = []
        if "sha" in v:
            parts.append(_settings_words("the folder's own Claude settings", v))
        if v.get("local"):
            parts.append(_settings_words("the folder's local Claude settings", v["local"]))
        if v.get("files"):
            f = v["files"]
            if "carry" in f:
                c = len(f["carry"])
                parts.append(f"the folder's other Claude files (.claude/, CLAUDE.md): {f['n']} file{'s' if f['n'] != 1 else ''}, "
                             f"{c} carrying a command (sha {f['sha']})")
            else:  # recorded by an older vigil
                parts.append(f"the folder's Claude skills, agents and commands: {f['n']} file{'s' if f['n'] != 1 else ''}, "
                             f"{f['hooks']} hook{'s' if f['hooks'] != 1 else ''} or shell line{'s' if f['hooks'] != 1 else ''} (sha {f['sha']})")
        for where, d in (("the folder's Claude settings", v), ("the folder's local Claude settings", v.get("local") or {})):
            if d.get("hook_files"):
                k = len(d["hook_files"])
                parts.append(f"the hooks in {where} run {k} file{'s' if k != 1 else ''} (sha {d['hook_sha']}): "
                             + ", ".join(list(d["hook_files"])[:4]) + (f" and {k - 4} more" if k > 4 else ""))
            if d.get("unresolved"):
                parts.append(f"a hook in {where} runs what vigil cannot follow to a file, which no recorded sha covers: "
                             + "; ".join(d["unresolved"][:3]))
        if v.get("mcp_sha"):
            parts.append(f"the folder's .mcp.json starts {v['mcp']} MCP server{'s' if v.get('mcp') != 1 else ''} (sha {v['mcp_sha']})")
        return "; ".join(parts)
    return str(v)


def plan(project: Project, force: bool = False, by_hand: bool = True) -> Plan:
    """What apply would do. `by_hand` is False for the tick: it then holds, as a conflict, what consent by folder does
    not cover without a person's word (a job turning protected, a folder's Claude files that run commands), and a
    terminal `vigil apply` loads it."""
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
            if folder_trusted(job.agent["account"], job.cwd or job.root) is False:
                warnings.append(f"profile {job.agent['account']} has not trusted {job.cwd or job.root}: run claude there "
                                "once under that profile, or the run fails")
        wanted.add(job.name)
        old_spec = state.read_spec(job.project, job.name)
        if old_spec and old_spec.get("done_at") and _comparable(old_spec) == _comparable(job.to_spec()):
            # a one-off that has had its run: the entry may stay in the file; a changed entry is a new one-off
            p.changes.append(Change("done", job.project, job.name, job.label, f"ran once, {old_spec['done_at']}"))
            continue
        p.changes.append(_plan_job(job, old_spec, loaded, force, warnings, by_hand))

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
                if spec["job"] == "sync":
                    from vigil.sync import tick_job

                    job = tick_job(spec["schedule"]["every_s"])
                else:
                    job = feed_job(spec["board"], spec["schedule"]["every_s"], kind_of_job(spec["job"]) or "board")
                if spec["project"] != job.project:  # an old feed is checked as itself; a connect moves it
                    job = dataclasses.replace(job, project=spec["project"], root=spec["root"], cwd=spec["cwd"])
            except (KeyError, TypeError):
                p.changes.append(Change("conflict", spec["project"], spec["job"], spec.get("label", "-"),
                                        "builtin job with an unreadable spec; `vigil board connect`, `vigil fleet connect` or `vigil sync on` rewrites it"))
                continue
            c = _plan_job(job, spec, loaded, force, [])
            c.detail = ("builtin" + (f", {c.detail}" if c.detail else "")) if c.action != "unchanged" else "builtin"
            p.changes.append(c)  # the feeds are checked on every apply; the CLI prints their rows only when something is to do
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


def _plan_job(job, old_spec: dict | None, loaded: dict, force: bool, warnings: list[str], by_hand: bool = True) -> Change:
    """What apply would do for one job: add, update, settings, unchanged, or a conflict it refuses."""
    spec = job.to_spec()
    if not by_hand and not force:
        held = _held_from_the_tick(spec, old_spec)
        if held:
            return Change("conflict", job.project, job.name, job.label, held)
    new = launchd.render(spec)
    path = launchd.plist_path(job.label)
    recorded = (old_spec or {}).get("installed_sha")
    if path.is_symlink():  # vigil writes plists, never links: a link there points launchd elsewhere
        return Change("conflict", job.project, job.name, job.label,
                      f"{path} is a symbolic link, not a file vigil wrote; remove it, then apply again")
    existing = path.read_bytes() if path.exists() else None

    if old_spec and old_spec.get("root") != spec["root"] and not force:
        # the same project name from another folder (a second clone, or a repo that borrows the name) must not
        # silently take a job over
        return Change("conflict", job.project, job.name, job.label,
                      f"installed from {old_spec.get('root')}, not from {spec['root']}; pass --force to take it over")
    if spec.get("cwd") and not _within(spec["cwd"], spec["root"]) and not force \
            and (old_spec is None or old_spec.get("cwd") != spec["cwd"]):
        # the session edits and runs under cwd, and acceptEdits auto-accepts edits there; a script's relative run
        # resolves there, outside what the commit gate sees: a repo may not point a job at another folder without the
        # person at this machine saying so once
        what = "its session would work in" if spec["kind"] == "agent" else "it would run in"
        return Change("conflict", job.project, job.name, job.label,
                      f"{what} {spec['cwd']}, outside the repo {spec['root']}; pass --force if that is meant")
    once_at = state.parse_iso(spec["schedule"].get("once_at"))
    if once_at and once_at <= state.now() and not force:
        return Change("conflict", job.project, job.name, job.label,
                      f"its time {spec['schedule']['once_at']} has passed; it would run right now (pass --force for that)")
    if existing is not None and launchd.sha(existing) != recorded and existing != new:
        why = "edited by hand since vigil installed it" if recorded else "exists and was not installed by vigil"
        c = Change("conflict" if not force else "update", job.project, job.name, job.label, f"{path} {why}")
        c.plist_diff = _diff(existing, new, path)
        c.spec, c.new_plist = spec, new
        return c
    launcher = launchd.launcher_path(job.project, job.name)
    launcher_recorded = (old_spec or {}).get("launcher_sha")
    launcher_edited = (launcher_recorded and launcher.exists()
                       and launchd.sha(launcher.read_bytes()) != launcher_recorded)
    if launcher_edited and not force:
        # the plist only names the launcher; whoever rewrites the launcher changes what every fire runs
        return Change("conflict", job.project, job.name, job.label,
                      f"{launcher} edited by hand since vigil wrote it; pass --force to rewrite it")
    changed = changed_fields(old_spec, spec) if old_spec else ""
    also = f"; changed {changed}" if changed else ""
    runs_new = old_spec is None or bool(_WHAT_RUNS & set(changed_keys(old_spec, spec)))
    if existing is None:
        c = Change("add", job.project, job.name, job.label, spec_summary(spec))
    elif existing != new:
        c = Change("update", job.project, job.name, job.label, "launchd agent changes" + also)
        c.plist_diff = _diff(existing, new, path)
    elif launcher_edited:
        c = Change("update", job.project, job.name, job.label, "its launcher was edited by hand; rewriting it" + also)
    elif not launcher.exists():
        c = Change("update", job.project, job.name, job.label, "its launcher is missing; will write it and reload" + also)
    elif job.label not in loaded:
        c = Change("update", job.project, job.name, job.label, "installed but not loaded; will load" + also)
    elif changed:
        c = Change("settings", job.project, job.name, job.label, "changed " + changed)
    else:
        c = Change("unchanged", job.project, job.name, job.label)
    c.spec, c.new_plist = spec, new
    c.runs_new_code = c.action in ("add", "update", "settings") and runs_new
    if warnings and c.action != "unchanged":
        c.detail = (c.detail + "; " if c.detail else "") + "WARNING " + "; ".join(warnings)
    return c


def _settings_words(what: str, v: dict) -> str:
    if v.get("unreadable"):
        return f"{what} cannot be read (not valid JSON, or hooks of unknown shape; sha {v['sha']})"
    n, m = v.get("allow", 0), v.get("hooks", 0)
    mode = f", defaultMode {v['default_mode']}" if v.get("default_mode") else ""
    also = f" and set {', '.join(v['also'])}" if v.get("also") else ""
    return f"{what} add {n} allow rule{'s' if n != 1 else ''} and {m} hook{'s' if m != 1 else ''}{mode}{also} (sha {v['sha']})"


def _held_from_the_tick(spec: dict, old_spec: dict | None) -> str | None:
    """What the tick does not load on a commit alone (the security critic's findings 1 and 2, 2026-11-08): a job that
    turns protected (it would run on the Full Disk Access interpreter), and a folder's Claude files that run commands
    (hooks, `also` keys, MCP servers) when they are new or changed. A terminal `vigil apply` loads them: the person
    reads the plan there. A job already protected, or settings already consented and unchanged, pass."""
    from vigil.jobfile import changed_holds, recorded_folders

    if spec.get("protected") and not (old_spec or {}).get("protected"):
        return ("reads protected data (Full Disk Access): the tick does not load that on a commit; `vigil apply` on a "
                "terminal does")
    mode = (spec.get("agent") or {}).get("permission")
    if mode in config.UNATTENDED_MODES and ((old_spec or {}).get("agent") or {}).get("permission") not in config.UNATTENDED_MODES:
        # consent is the folder, and the folder's yes may have been given when no job there acted without a prompt
        # (the security critic's third run, 2026-11-08): a mode turning unattended is the person's apply
        return (f"would act as you without a prompt ({mode}): the tick does not load that on a commit; `vigil apply` on a "
                "terminal does")
    # every folder the session loads Claude files from, by the same reading a run refuses on; a folder the old spec
    # did not record (new, or an older vigil's) holds only for what gives a reason
    old = recorded_folders((old_spec or {}).get("agent")) if old_spec is not None else {}
    reasons = [where + r for where, fs in recorded_folders(spec.get("agent")).items()
               for r in changed_holds(old.get(where), fs, known=old.get(where) is not None)]
    if reasons:
        return ("its folder's Claude files " + "; ".join(reasons) + ": the tick does not load that on a commit; "
                "`vigil apply` on a terminal does")
    return None


def _within(path: str, root: str) -> bool:
    real, top = os.path.realpath(path), os.path.realpath(root)
    return real == top or real.startswith(top.rstrip(os.sep) + os.sep)


# what a fire runs, whose word it takes, and when or how often it fires: a weekly job turning into every minute, or
# firing at load, is asked about like a new command (the security critic's third run, 2026-11-08)
_WHAT_RUNS = {"run", "env", "cwd", "precheck", "agent", "why", "owner", "protected", "schedule", "run_at_load", "timeout_s"}


def _launcher_sha(spec: dict) -> str:
    return launchd.sha(launchd.launcher_script(spec).encode())


def install(spec: dict, plist: bytes | None = None) -> None:
    """Write a job's launcher, plist and spec, and load the agent. The sha of both the plist and the launcher is
    recorded: a later diff treats a hand edit of either as a conflict."""
    path = launchd.plist_path(spec["label"])
    path.parent.mkdir(parents=True, exist_ok=True)
    jdir = state.ensure_dir(state.job_dir(spec["project"], spec["job"]))
    # launchd creates its log with the default umask (0644); create it first so it stays private
    state.private_open(jdir / "launchd.log", "a").close()
    launchd.write_launcher(spec)
    plist = plist if plist is not None else launchd.render(spec)
    # it names the project's folder and command; launchd reads it as this user: private from the first byte
    tmp = path.with_name(path.name + ".tmp")
    with state.private_open(tmp, "w", fresh=True) as f:
        f.write(plist.decode())
    os.replace(tmp, path)
    state.write_spec(dict(spec, installed_sha=launchd.sha(plist), launcher_sha=_launcher_sha(spec),
                          applied_at=state.iso(state.now())))
    launchd.load(spec["label"], path)


def tighten_plists() -> int:
    """Make every installed plist private (0600): vigil before 0.4.0 wrote them world-readable, and they name the
    project's folder and command. Returns how many were changed."""
    n = 0
    for spec in state.installed_specs():
        if not spec.get("label"):
            continue
        path = launchd.plist_path(spec["label"])
        try:
            mode = stat.S_IMODE(path.stat().st_mode)
        except OSError:
            continue
        if mode & 0o077:
            path.chmod(0o600)
            n += 1
    return n


def execute(p: Plan) -> list[str]:
    done = []
    for c in p.changes:
        if c.action in ("add", "update"):
            install(c.spec, c.new_plist)
            done.append(f"{c.action:9} {c.project}/{c.job}  {c.detail}")
        elif c.action == "settings":
            launchd.write_launcher(c.spec)
            old = state.read_spec(c.project, c.job) or {}
            spec = dict(c.spec, installed_sha=old.get("installed_sha"), launcher_sha=_launcher_sha(c.spec),
                        applied_at=old.get("applied_at") or state.iso(state.now()))
            state.write_spec(spec)
            done.append(f"{c.action:9} {c.project}/{c.job}  {c.detail}")
        elif c.action == "unchanged":
            # the launcher is rewritten on every apply (it is deterministic and the write is atomic) and its sha
            # recorded, so an install from before 0.4.1 gets the hand-edit check too
            old = state.read_spec(c.project, c.job) or {}
            launcher = launchd.launcher_path(c.project, c.job)
            text = launchd.launcher_script(c.spec)
            differed = launcher.exists() and launcher.read_text() != text
            if differed or not launcher.exists() or old.get("launcher_sha") != _launcher_sha(c.spec):
                launchd.write_launcher(c.spec)
                state.write_spec(dict(old, launcher_sha=_launcher_sha(c.spec)))
                if differed:
                    done.append(f"{'launcher':9} {c.project}/{c.job}  rewritten: it differed from what vigil writes")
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
    if spec.get("run_at_load") or spec["schedule"].get("keepalive"):
        parts.append("RUNS AT LOAD")  # the first fire comes with the apply, not at the next scheduled time
    if spec.get("protected"):
        parts.append("PROTECTED DATA (runs on vigil's granted interpreter)")
    if spec["kind"] == "script":
        parts.append("runs " + describe(spec, "run"))
    else:
        parts.append("agent " + describe(spec, "agent"))
        parts.append(f"why {spec.get('why', '')!r}")  # it goes into the session's prompt verbatim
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
        return shlex.join(v)
    if key == "env":
        return "{" + ", ".join(sorted(v)) + "}" if v else "-"
    if key == "agent":
        if not v:
            return "-"
        a = v
        out = [f"profile {a.get('account', 'default')}"]
        perm = a.get("permission")
        tag = {"bypassPermissions": " (BYPASSES PERMISSIONS)", "auto": " (AUTO-APPROVES)"}.get(perm, "")
        out.append(f"permission {perm}{tag}" if perm else "permission from the profile's default")
        if a.get("brief"):
            out.append(_agent_field(a, "brief"))
        if a.get("folder_settings"):
            out.append(_agent_field(a, "folder_settings"))
        if a.get("add_dirs"):
            out.append(_agent_field(a, "add_dirs"))
            for d, fs in (a.get("dir_settings") or {}).items():
                if fs:
                    out.append(f"in the added folder {d}: " + _agent_field({"folder_settings": fs}, "folder_settings"))
        for k in ("model", "role"):
            if a.get(k):
                out.append(f"{k} {a[k]}")
        return ", ".join(out)
    if key == "protected":
        return "PROTECTED DATA (runs on vigil's granted interpreter)" if v else "no protected data"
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
