"""What every installed job on this machine is doing: the one source for list, status and feeders."""

from __future__ import annotations

import datetime as dt
import os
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
    except (KeyError, TypeError, ValueError) as e:
        return _blank(project, job, "unreadable", label=spec.get("label"), kind=spec.get("kind"),
                      error=f"spec.json: {type(e).__name__}: {e}")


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
    late = None if running else sched.late_since(now, last_end, applied_at, int(spec["grace_s"]))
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
        **dict(zip(("drift", "next_refused"), _drift_and_refused(spec))),
        **_launcher(spec),  # a launcher an older vigil wrote, and where it imports vigil from when not an installed one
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
        "applied_at": spec.get("applied_at"),
        "done_at": spec.get("done_at"),
        "error": None,
    }


_FIELDS = (
    "project", "job", "label", "kind", "schedule", "schedule_text", "host", "owner", "why", "root", "file", "state", "loaded",
    "running_pid", "current_start", "last_start", "last_end", "last_result", "last_exit", "last_duration_s",
    "last_work_s", "last_turns", "brief_changed", "recorded", "drift", "next_refused", "launcher", "launcher_source", "unhashed",
    "last_log", "last_ok", "late_since", "next_run", "runs", "consecutive_failures", "last_error", "needs", "skips", "wrapper_crashed",
    "session_id", "session_uuid", "agent_state", "session_text", "profile", "transcript", "last_tokens_error", "applied_at",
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
        out["launcher"] = (f"launcher edited by hand since vigil wrote it: `vigil apply --force` in {where} rewrites it"
                           if recorded and launchd.sha(text.encode()) != recorded
                           else f"launcher from an older vigil: run `vigil apply` in {where}")
    return out


def _brief_changed(spec: dict) -> bool | None:
    if spec.get("kind") != "agent":
        return None
    from vigil.agent import brief_changed

    return brief_changed(spec)


def _drift(spec: dict) -> str | None:
    return _drift_and_refused(spec)[0]


def _drift_and_refused(spec: dict) -> tuple[str | None, bool]:
    """(the drift sentence, whether the next run is refused until the person's `vigil apply`): a moved folder, or an
    agent job's drift the apply gate refuses. A changed program is not counted: a commit clears it."""
    from vigil.agent import drift_note
    from vigil.jobfile import changed_programs, moved_folders, unresolved_programs

    from vigil.interp import unrecorded_granted

    moved = moved_folders(spec)
    if moved:
        return moved, True
    text = (unrecorded_granted() if spec.get("protected") else None) or changed_programs(spec)
    if text:
        return text, False
    out: dict = {}
    text = (drift_note(spec, out) if spec.get("kind") == "agent" else None) or unresolved_programs(spec)
    return text, bool(out.get("refused"))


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
