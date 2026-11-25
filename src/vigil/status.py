"""What every installed job on this machine is doing: the one source for list, status and feeders."""

from __future__ import annotations

import datetime as dt
import os
import re
from pathlib import Path

from vigil import launchd, state
from vigil.jobfile import JOB_FILE, RESERVED_PROJECT, this_host
from vigil.runner import _same_process, healthy_life_s, known_needs
from vigil.schedule import Schedule

SCHEMA = 1


def _blank(project: str, job: str, st: str, **more) -> dict:
    """A status row with every field present, for a job whose spec or launchd listing cannot be read."""
    row = {k: None for k in _FIELDS}
    row.update(project=project, job=job, state=st, loaded=False, runs=0, consecutive_failures=0, skips=0,
               wrapper_crashed=False, error=None)
    row.update(more)
    return row


_SYNC = (RESERVED_PROJECT, "sync")


def _sync_waits() -> bool:
    """The tick's last report names a folder whose job file nobody consented to: nothing failed, a person is due."""
    from vigil import sync

    return any(f.get("state") in ("new", "held") for f in (sync.last_report() or {}).get("folders") or [])


def job_status(spec: dict, loaded: dict[str, int | None] | None, now: dt.datetime) -> dict:
    """One job's row. A spec vigil cannot make sense of gives state `unreadable` with the reason, and launchd's
    listing being unavailable gives `unknown`: one bad file or a missing launchctl must not hide the other jobs."""
    project, job = spec.get("project", "?"), spec.get("job", "?")
    if spec.get("unreadable"):
        return _blank(project, job, "unreadable", error=spec["unreadable"])
    try:
        row = _job_status(spec, loaded, now)
        row["interpreter"] = interpreter(project, job)
        row["add_dirs"] = (spec.get("agent") or {}).get("add_dirs") if isinstance(spec.get("agent"), dict) else None
        return row
    except Exception as e:  # one spec of a shape vigil cannot read must not take the other jobs down
        from vigil.runner import spec_unreadable

        return _blank(project, job, "unreadable", label=spec.get("label"), kind=spec.get("kind"),
                      error=spec_unreadable(spec) or f"spec.json: {type(e).__name__}: {e}")


def interpreter(project: str, job: str) -> dict | None:
    """The program macOS sees running the job: the launcher's interpreter (its shebang), and what that resolves to.
    Folder and disk access (TCC) is granted per program, so this is the one to allow when a job needs it."""
    try:
        first = launchd.launcher_path(project, job).read_text().splitlines()[0]
    except (OSError, IndexError):
        return None
    if not first.startswith("#!"):
        return None
    path = first[2:].split()[0]
    try:
        real = os.path.realpath(path)
    except OSError:
        real = path
    return {"path": path, "real": real}


def _job_status(spec: dict, loaded: dict[str, int | None] | None, now: dt.datetime) -> dict:
    project, job = spec["project"], spec["job"]
    hb = state.read_heartbeat(project, job)
    sched = Schedule.from_dict(spec["schedule"])
    applied_at = state.parse_iso(spec.get("applied_at")) or now
    last_start = state.parse_iso(hb.get("last_start"))
    last_end = state.parse_iso(hb.get("last_end"))
    is_loaded = loaded is not None and spec["label"] in loaded

    running = hb.get("state") == "running" and _same_process(hb.get("wrapper_pid"), hb.get("wrapper_start"))
    crashed = hb.get("state") == "running" and not running
    if not running and sched.keepalive and is_loaded and hb.get("wrapper_pid") and loaded[spec["label"]] == hb["wrapper_pid"]:
        running, crashed = True, False  # launchd runs the very wrapper the heartbeat recorded: running, whatever it says
    # late counts from the last fire's end, a skip too: a job held by its usage gate fires on time and reads "held"
    # (the owner's verdict on the leanness critic, 2026-11-16); late means launchd stopped firing it
    late = None if running else sched.late_since(now, last_end, applied_at, sched.default_grace(spec.get("timeout_s")))
    failures = hb.get("consecutive_failures", 0)
    healthy = healthy_life_s(spec)
    current = state.parse_iso(hb.get("current_start")) if running else None
    if healthy is not None and current and (now - current).total_seconds() >= healthy:
        failures = 0  # a keepalive run alive past its restart delay is healthy; the end of the run records it so

    if running:
        st = "running"
    elif loaded is None:
        st = "unknown"  # no launchd listing: whether the agent is loaded cannot be said
    elif spec.get("done_at"):
        st = "done"
    elif not is_loaded:
        st = "unloaded"
    elif sched.keepalive:
        st = "down"
    elif crashed or hb.get("last_result") in ("failed", "timeout"):
        st = "failing"
    elif late:
        st = "late"
    elif hb.get("last_result") == "skipped" and hb.get("last_held"):
        st = "held"  # due, but the profile's usage was over the job's limit
    elif spec.get("builtin") and (project, job) == _SYNC and hb.get("last_result") == "ok" and _sync_waits():
        st = "held"  # the tick ran fine; a folder with a job file waits for the person's consent (vigil trust), first or again
    elif hb.get("last_result") in ("stopped", "skipped"):
        st = hb["last_result"]
    elif not hb.get("last_end"):
        st = "waiting"
    else:
        st = "ok"

    return {
        "project": project,
        "job": job,
        "label": spec["label"],
        "kind": spec["kind"],
        "schedule": spec["schedule"],
        "schedule_text": sched.describe(),
        "host": spec["host"],
        "owner": spec["owner"],
        "why": spec["why"],
        # where the job is defined, so "where do my jobs live" reads off the listing; a builtin job (the board
        # feed) comes from a vigil command, not from a file
        "root": spec.get("root"),
        "file": None if spec.get("builtin") else str(Path(spec["root"]) / JOB_FILE) if spec.get("root") else None,
        "state": st,
        "loaded": is_loaded,
        "running_pid": hb.get("pid") if running else None,
        "current_start": hb.get("current_start") if running else None,
        "last_start": hb.get("last_start"),
        "last_end": hb.get("last_end"),
        "last_result": hb.get("last_result"),
        "last_exit": hb.get("last_exit"),
        "last_duration_s": hb.get("last_duration_s"),
        "last_work_s": hb.get("last_work_s"),  # agent runs: start to the first done; the linger is not work
        "last_turns": hb.get("last_turns"),
        "brief_changed": _brief_changed(spec),  # the brief on disk differs from the one apply recorded
        # a protected job's script hash taken from the commit by its first run or tick after the upgrade, until a
        # person's `vigil status` has shown it once (the security critic's third run, 2026-11-17, finding 2)
        "recorded": (f"script recorded from the commit {rc['commit']} on {rc['at'][:10]}, without a person: the commit "
                     "was the gate" if (rc := spec.get("programs_from_commit")) and not rc.get("shown") else None),
        # an unattended job's files drifted since apply: what its next run does, and the approve command; next_refused
        # says, as a field, that the next run is refused until the person's `vigil apply`
        **_notes(spec),  # drift and launcher notes: shown when a run stops or changes, quiet when only an upgrade records
        "last_log": hb.get("last_log"),
        "last_ok": hb.get("last_ok"),
        "late_since": state.iso(late),
        # a late or unloaded job's launchd schedule is not firing, so a predicted next run would mislead
        "next_run": None if late or not is_loaded else state.iso(sched.next_run(now, last_start, applied_at)),
        "runs": hb.get("runs", 0),
        "consecutive_failures": failures,
        "last_error": hb.get("last_error"),  # why the last run failed or was skipped (precheck, usage gate)
        "needs": known_needs(hb.get("last_needs")),  # what only the person clears the last refusal with (runner.NEEDS), set by vigil
        "skips": hb.get("skips", 0),
        "wrapper_crashed": bool(crashed),
        "session_id": hb.get("session_id"),
        "session_uuid": hb.get("session_uuid"),
        "agent_state": hb.get("agent_state"),
        "session_text": _session_words(hb.get("agent_state")),  # what the session does (or did), in words
        "profile": hb.get("profile"),
        "transcript": hb.get("transcript"),
        "last_tokens_error": hb.get("last_tokens_error"),
        "claude_files": _claude_files(spec, hb),  # Claude's own files of a shape vigil does not read (claudefiles)
        "applied_at": spec.get("applied_at"),
        "done_at": spec.get("done_at"),
        "error": None,
    }


_FIELDS = (
    "project", "job", "label", "kind", "schedule", "schedule_text", "host", "owner", "why", "root", "file", "state", "loaded",
    "running_pid", "current_start", "last_start", "last_end", "last_result", "last_exit", "last_duration_s",
    "last_work_s", "last_turns", "brief_changed", "recorded", "drift", "next_refused", "quiet", "launcher", "launcher_source", "unhashed",
    "last_log", "last_ok", "late_since", "next_run", "runs", "consecutive_failures", "last_error", "needs", "skips", "wrapper_crashed",
    "session_id", "session_uuid", "agent_state", "session_text", "profile", "transcript", "last_tokens_error", "claude_files", "applied_at",
    "done_at", "error", "interpreter", "add_dirs",
)


def collect(project: str | None = None, owner: str | None = None) -> dict:
    """Every installed job's status. owner keeps the jobs whose owner contains the text (case-insensitive), so
    `--owner human:ann` or `--owner ann` answers "which jobs are mine"."""
    now = state.now()
    loaded = launchd.loaded_labels()
    jobs = [job_status(s, loaded, now) for s in state.installed_specs(project, include_unreadable=True)]
    if owner:
        jobs = [j for j in jobs if owner.lower() in (j.get("owner") or "").lower()]
    from vigil import sync

    return {"schema": SCHEMA, "host": this_host(), "generated_at": state.iso(now),
            "launchctl": "ok" if loaded is not None else "unavailable", "jobs": jobs,
            "sync": {"on": sync.connected() is not None, "report": sync.last_report()}}


def mark_recorded_shown(project: str, job: str) -> None:
    """The once of "recorded from the commit": a person's `vigil status` showed it, so it is not shown again."""
    spec = state.read_spec(project, job)
    if spec and spec.get("programs_from_commit"):
        spec["programs_from_commit"]["shown"] = True
        state.write_spec(spec)


def _launcher(spec: dict) -> dict:
    """"launcher": a note when the job's launcher is not what this vigil writes for it today (written by an older vigil:
    the no-site flag of 0.7.14 reached only the jobs applied since, the security review of 2026-11-17, fourth run,
    finding 4), compared as if it imported from where it does, so a checkout's status does not mark every job;
    "launcher_source": where it imports vigil from when that is not an installed vigil (finding 2); "unhashed": a job
    whose script behind an interpreter or a wrapper is not recorded (finding 6)."""
    from vigil.jobfile import unhashed_script

    out = {"launcher": None, "launcher_source": None, "unhashed": None if spec.get("builtin") else unhashed_script(spec)}
    try:
        text = launchd.launcher_path(spec["project"], spec["job"]).read_text()
    except (OSError, UnicodeDecodeError):
        return out  # no launcher: the state says unloaded or the like
    root = launchd.imported_root(text)
    if root:
        out["launcher_source"] = launchd.source_note(root)
    try:
        today = launchd.launcher_script(spec, root)
    except Exception:
        return out
    if text != today:
        where = "any folder" if spec.get("builtin") else spec.get("root") or "its folder"
        recorded = spec.get("launcher_sha")
        if recorded and launchd.sha(text.encode()) != recorded:
            # not an upgrade: something other than vigil wrote what every fire runs; shown
            out["launcher"] = f"launcher edited by hand since vigil wrote it: `vigil apply --force` in {where} rewrites it"
        else:
            out["older_launcher"] = f"launcher from an older vigil: run `vigil apply` in {where}"
    return out


def _notes(spec: dict) -> dict:
    """The row's drift, next_refused, launcher and quiet fields (`_drift_and_refused`, `_launcher`): a launcher an
    older vigil wrote runs as before (it is quiet unless it names a date)."""
    drift, refused, quiet = _drift_and_refused(spec)
    lau = _launcher(spec)
    older = lau.pop("older_launcher", None)
    if older and dated(older):
        lau["launcher"] = older
    elif older:
        quiet.append({"what": "launcher from an older vigil", "text": older, "fix": "apply"})
    return {"drift": drift, "next_refused": refused, "quiet": quiet or None, **lau}


def _claude_files(spec: dict, hb: dict) -> list[str] | None:
    """An agent job's "Claude's files changed shape" notes: what its last run recorded of the transcript, and the
    profile's files read now (trust of each folder, plugins, settings). None when there is nothing to say."""
    if spec.get("kind") != "agent":
        return None
    from vigil.claudefiles import SHAPE, profile_notes

    a = spec.get("agent") if isinstance(spec.get("agent"), dict) else {}
    notes = profile_notes(a.get("account") or "default", [spec.get("cwd") or spec.get("root"), *(a.get("add_dirs") or [])])
    last = hb.get("last_claude_shape")
    if isinstance(last, str) and last.startswith(SHAPE):
        notes.insert(0, last)
    return notes or None


def _brief_changed(spec: dict) -> bool | None:
    if spec.get("kind") != "agent":
        return None
    from vigil.agent import brief_changed

    return brief_changed(spec)


def _drift(spec: dict) -> str | None:
    return _drift_and_refused(spec)[0]


# a note that names a date ("before 1 Dec", "from 2026-12-01") is a deadline: something stops on that day, so it is
# never quiet, whatever its kind
_DATED = re.compile(r"\b(\d{4}-\d{2}-\d{2}|\d{1,2} (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*)\b")


def dated(text: str | None) -> bool:
    return bool(text and _DATED.search(text))


def _drift_and_refused(spec: dict) -> tuple[str | None, bool, list[dict]]:
    """(the drift sentence that stops or changes a run, whether the next run is refused until the person's `vigil
    apply`, the quiet notes). Every note vigil makes about a job's record falls in one of two kinds:

    shown: what stops or refuses a run, or changes what it does, and every note that names a date. A spec of a shape
    the wrapper does not run (`runner.spec_unreadable`: the run refuses), a moved folder (refused), a changed program (refused
    until it is recorded; counted for the person only where the tick does not pick the folder, since a commit clears
    it there), an agent job's drift (refused, or going ahead without what changed), and an agent job whose folders an
    older vigil recorded (not compared: a check that is off, shown though its runs go on).

    quiet (`vigil status -v`, one line per folder): an older vigil's record that changes nothing a run does. A bare
    program name looked up at each run, a command whose path apply did not record, the granted interpreter without a recorded hash (checked by name). Each
    as {"what", "text", "fix"}: fix is "apply" (in the folder), or "python" (`vigil python install`, once)."""
    from vigil.agent import drift_note
    from vigil.interp import unrecorded_granted
    from vigil.jobfile import changed_programs, moved_folders, unresolved_programs
    from vigil.runner import spec_unreadable

    quiet: list[dict] = []
    shown: list[tuple[str, bool]] = []
    unreadable = spec_unreadable(spec)  # a shape the wrapper does not run: the run's own sentence
    if unreadable:
        shown.append((unreadable, True))
    moved = moved_folders(spec)
    if moved:
        shown.append((moved, True))
    changed = changed_programs(spec)
    if changed:
        from vigil.sync import picks

        shown.append((changed, not (spec.get("root") and picks(spec["root"]))))
    if spec.get("protected"):
        text = unrecorded_granted()
        if text:
            quiet.append({"what": "vigil's granted interpreter without a recorded hash", "text": text, "fix": "python"})
    out: dict = {}
    text = drift_note(spec, out) if spec.get("kind") == "agent" else None
    if text:  # an agent folder an older vigil recorded too: a check switched off is shown, never quiet
        shown.append((text, bool(out.get("refused"))))
    text = unresolved_programs(spec)
    if text:
        quiet.append({"what": "bare program name looked up at each run", "text": text, "fix": "apply"})
    for q in [q for q in quiet if dated(q["text"])]:
        quiet.remove(q)
        shown.append((q["text"], False))
    if not shown:
        return None, False, quiet
    return "; ".join(t for t, _ in shown), any(r for _, r in shown), quiet


def _session_words(agent_state: str | None) -> str | None:
    """Claude's status/state pair in words: working, idle after its turn, blocked on a prompt."""
    if not agent_state:
        return None
    status, _, st = agent_state.partition("/")
    if status == "waiting" or st == "blocked":
        return "blocked on a prompt"
    if status == "busy" or st == "working":
        return "working"
    if st == "done" or status == "idle":
        return "idle, its turn done"
    if st == "stopped":
        return "stopped"
    return agent_state


def quiet_lines(jobs: list[dict]) -> list[str]:
    """`vigil status -v`: the quiet notes, one line per folder ("~/x: launcher from an older vigil (2 jobs), bare
    program name looked up at each run (1 job): `vigil apply --all` records them"), and the machine-wide one once."""
    from vigil import config
    from vigil.sync import picks

    folders: dict[str, dict[str, int]] = {}
    machine: list[str] = []
    for j in jobs:
        for q in j.get("quiet") or []:
            if q["fix"] == "python":
                if q["what"] not in machine:
                    machine.append(q["what"])
                continue
            where = "vigil's own jobs" if j.get("root") and not j.get("file") else j.get("root") or "?"
            kinds = folders.setdefault(where, {})
            kinds[q["what"]] = kinds.get(q["what"], 0) + 1
    out = []
    for where in sorted(folders):
        kinds = ", ".join(f"{w} ({n} job{'s' if n != 1 else ''})" for w, n in folders[where].items())
        fix = ("the tick records them" if where != "vigil's own jobs" and picks(where)
               else "`vigil apply --all` records them")
        out.append(f"quiet: {config.short(where)}: {kinds}; the jobs run as they are; {fix}")
    out += [f"quiet: this Mac: {w}; the runs go on; `vigil python install` records it" for w in machine]
    return out
