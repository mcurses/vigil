"""What every installed job on this machine is doing: the one source for list, status and feeders."""

from __future__ import annotations

import datetime as dt

from vigil import launchd, state
from vigil.jobfile import this_host
from vigil.runner import _alive
from vigil.schedule import Schedule

SCHEMA = 1


def job_status(spec: dict, loaded: dict[str, int | None], now: dt.datetime) -> dict:
    project, job = spec["project"], spec["job"]
    hb = state.read_heartbeat(project, job)
    sched = Schedule.from_dict(spec["schedule"])
    applied_at = state.parse_iso(spec.get("applied_at")) or now
    last_start = state.parse_iso(hb.get("last_start"))
    last_end = state.parse_iso(hb.get("last_end"))
    is_loaded = spec["label"] in loaded

    running = hb.get("state") == "running" and hb.get("wrapper_pid") and _alive(hb["wrapper_pid"])
    crashed = hb.get("state") == "running" and not running
    late = None if running else sched.late_since(now, last_end, applied_at, int(spec["grace_s"]))

    if running:
        st = "running"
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
        "state": st,
        "loaded": is_loaded,
        "running_pid": hb.get("pid") if running else None,
        "current_start": hb.get("current_start") if running else None,
        "last_start": hb.get("last_start"),
        "last_end": hb.get("last_end"),
        "last_result": hb.get("last_result"),
        "last_exit": hb.get("last_exit"),
        "last_duration_s": hb.get("last_duration_s"),
        "last_log": hb.get("last_log"),
        "last_ok": hb.get("last_ok"),
        "late_since": state.iso(late),
        # a late or unloaded job's launchd schedule is not firing, so a predicted next run would mislead
        "next_run": None if late or not is_loaded else state.iso(sched.next_run(now, last_start, applied_at)),
        "runs": hb.get("runs", 0),
        "consecutive_failures": hb.get("consecutive_failures", 0),
        "skips": hb.get("skips", 0),
        "wrapper_crashed": bool(crashed),
        "session_id": hb.get("session_id"),
        "session_uuid": hb.get("session_uuid"),
        "agent_state": hb.get("agent_state"),
        "profile": hb.get("profile"),
        "transcript": hb.get("transcript"),
        "last_tokens_error": hb.get("last_tokens_error"),
        "applied_at": spec.get("applied_at"),
        "done_at": spec.get("done_at"),
    }


def collect(project: str | None = None) -> dict:
    now = state.now()
    loaded = launchd.loaded_labels()
    jobs = [job_status(s, loaded, now) for s in state.installed_specs(project)]
    return {"schema": SCHEMA, "host": this_host(), "generated_at": state.iso(now), "jobs": jobs}
