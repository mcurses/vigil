"""What every installed job on this machine is doing: the one source for list, status and feeders."""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import re
import shlex
import subprocess
from pathlib import Path

from vigil import config, backend, gitcmd, holds, state
from vigil.jobfile import JOB_FILE, RESERVED_PROJECT, acting, changed_program_files, this_host
from vigil.runner import ASLEEP, CAUSES, _int_or_zero, _same_process, healthy_life_s, known_cause, \
    known_needs, unconsented
from vigil.schedule import Schedule, format_duration

SCHEMA = 1


def _blank(project: str, job: str, st: str, **more) -> dict:
    """A status row with every field present, for a job whose spec or launchd listing cannot be read."""
    row = {k: None for k in _FIELDS}
    row.update(project=project, job=job, state=st, loaded=False, runs=0, consecutive_failures=0, skips=0,
               wrapper_crashed=False, reason=None, error=None)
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
        bad = state.read_heartbeat(project, job).get("unreadable")
        if bad:  # one job's heartbeat, which its own script can write, marks that job and no other
            return _blank(project, job, "unreadable", label=spec.get("label"), kind=spec.get("kind"), error=bad)
        row = _job_status(spec, loaded, now)
        row["interpreter"] = interpreter(project, job)
        row["add_dirs"] = (spec.get("agent") or {}).get("add_dirs") if isinstance(spec.get("agent"), dict) else None
        row["confinement"] = confinement(spec)
        # a kept session's development channels: servers that send it messages without a prompt
        row["channels"] = list((spec.get("agent") or {}).get("channels") or []) if isinstance(spec.get("agent"), dict) else []
        row["priority"] = spec.get("priority") or "background"
        row["leftovers"] = None  # collect(leftovers=True) fills it for a script job
        row["processes"] = None  # and this: its live processes vigil can see (stopping.count)
        return row
    except Exception as e:  # one spec of a shape vigil cannot read must not take the other jobs down
        from vigil.runner import spec_unreadable

        return _blank(project, job, "unreadable", label=spec.get("label"), kind=spec.get("kind"),
                      error=spec_unreadable(spec) or f"its spec or heartbeat could not be read: {type(e).__name__}: {e}")


def interpreter(project: str, job: str) -> dict | None:
    """The program macOS sees running the job: the launcher's interpreter (its shebang), and what that resolves to.
    Folder and disk access (TCC) is granted per program, so this is the one to allow when a job needs it."""
    try:
        first = backend.launcher_path(project, job).read_text().splitlines()[0]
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
    notes = _notes(spec, hb, now)
    trust_wait = notes.pop("unconsented")
    sched = Schedule.from_dict(spec["schedule"])
    applied_at = state.parse_iso(spec.get("applied_at")) or now
    last_start = state.parse_iso(hb.get("last_start"))
    # a refused fire is a fire; a run skipped in a background wake is none (last_fire_end keeps the fire before it), and
    # a heartbeat older than last_fire_end counts from last_end
    fire_end = hb["last_fire_end"] if "last_fire_end" in hb else hb.get("last_end")
    last_end = state.parse_iso(hb.get("refused_last_at")) or state.parse_iso(fire_end)
    is_loaded = loaded is not None and spec["label"] in loaded

    running = hb.get("state") == "running" and _same_process(hb.get("wrapper_pid"), hb.get("wrapper_start"))
    crashed = hb.get("state") == "running" and not running
    if not running and sched.long_lived and is_loaded and hb.get("wrapper_pid") and loaded[spec["label"]] == hb["wrapper_pid"]:
        running, crashed = True, False  # launchd runs the very wrapper the heartbeat recorded: running, whatever it says
    # late counts from the last fire's end, a skip too: a job held by its usage gate fires on time and reads "held"
    # late means launchd stopped firing it. Not a run skipped in a background wake: a job whose every run lands in
    # one gets nothing done, and late says so
    late = None if running else sched.late_since(now, last_end, applied_at, sched.default_grace(spec.get("timeout_s")))
    failures = hb.get("consecutive_failures", 0)
    healthy = healthy_life_s(spec)
    before_yes = False
    current = state.parse_iso(hb.get("current_start")) if running else None
    if healthy is not None and current and (now - current).total_seconds() >= healthy:
        failures = 0  # a keepalive run alive past its restart delay is healthy; the end of the run records it so

    no_consent = not crashed and hb.get("last_result") == "failed" and (
        hb.get("last_needs") == "trust" or str(hb.get("last_error") or "").startswith("no consent for"))
    if running:
        st = "running"
    elif loaded is None:
        st = "unknown"  # no launchd listing: whether the agent is loaded cannot be said
    elif spec.get("done_at"):
        # a one-off ran once and is unloaded; its one run's result says whether it got its work done (no retry)
        st = "failed" if hb.get("last_result") in ("failed", "timeout") else "done"
    elif not is_loaded:
        st = "unloaded"
    elif sched.long_lived:
        st = "down"
    elif notes["next_refused"] and hb.get("last_result") in ("failed", "timeout"):
        st = "refused"  # the next run waits for the person's yes, judged now: an old failed or timed-out record does not hide it
    elif no_consent and late:
        st = "late"  # launchd stopped firing it: the old refusal does not make that read as waiting for the next run
    elif no_consent:
        st = "ok"  # refused for lack of consent, and the folder has it now (the refused branch judged that): the next run starts, so not waiting and not failing
        before_yes = True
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

    # the text table's two result cells are built here, so a heartbeat value of the wrong type lands in the per-job
    # catch (one unreadable card) and not in the listing that prints every job
    slept = hb.get("last_result") == "skipped" and known_cause(hb.get("last_cause")) in ASLEEP
    result_text = shown_result(hb.get("last_result"), hb.get("last_held"), slept) if hb.get("last_result") else "-"
    if hb.get("last_result") and hb.get("last_exit") not in (None, 0):
        result_text += f" ({hb['last_exit']})"
    if running:
        result_text = "-"  # the previous run's result says nothing about the one going now
        started = state.parse_iso(hb.get("current_start"))
        took_text = (format_duration((now - started).total_seconds()) + " so far") if started else "-"
    else:
        took = hb["last_work_s"] if hb.get("last_work_s") is not None else hb.get("last_duration_s")
        took_text = format_duration(took)

    next_run = None if late or not is_loaded else sched.next_run(now, last_start, applied_at)
    if before_yes:  # only a run after the consent can make the job failing again
        result_text = "last run refused before your yes" + (f"; next run {_at(next_run, now)} will run" if next_run else "; the next run will run")

    reason = _unfinished_words(project, job, hb, now) if crashed else None
    if reason:
        result_text = "run did not finish"  # the last run's result (ok, a week ago) says nothing about the one that began and ended nowhere

    undone = _undone_words(spec)
    if undone:
        st = "held"  # `vigil undo` took it out of the scheduler: held for the person's apply, not merely unloaded
    from vigil.apply import stop_of, stopped_words

    stop = None if undone or running else stop_of(spec, loaded)
    stopped_by = stopped_words(stop, f"{project}/{job}") if stop else None
    if stop:  # `vigil stop` took it out of launchd: stopped, never failing or late
        st, next_run, late = "stopped", None, None

    return {
        "undone": undone,
        "stopped_by": stopped_by,  # "stopped by the person since 14:03", or by a session
        "project": project,
        "job": job,
        "label": spec["label"],
        "kind": spec["kind"],
        "schedule": spec["schedule"],
        "schedule_text": sched.describe(),
        "keepalive": bool((spec.get("schedule") or {}).get("keepalive")),
        # a kept session (an agent job with keepalive): the one command a person or another program joins it with
        "attach": _attach_command(spec),
        # a kept session in one object: where it runs, its conversation, and whether it runs, sleeps or stopped
        "kept": _kept_status(spec, hb, running),
        "oncall": _is_oncall(spec),  # kept by `vigil oncall add` in vigil's own job file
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
        "result_text": result_text,
        "took_text": took_text,
        "last_work_s": hb.get("last_work_s"),  # agent runs: start to the first done; the linger is not work
        "last_turns": hb.get("last_turns"),
        "brief_changed": _brief_changed(spec),  # the brief on disk differs from the one apply recorded
        # a protected job's script hash taken from the commit by its first run or tick after the upgrade, until a
        # person's `vigil status` has shown it once
        "recorded": (f"script recorded from the commit {rc['commit']} on {rc['at'][:10]}, without a person: the commit "
                     "was the gate" if (rc := spec.get("programs_from_commit")) and not rc.get("shown") else None),
        # an unattended job's files drifted since apply: what its next run does, and the approve command; next_refused
        # says, as a field, that the next run is refused until the person's `vigil apply`
        **notes,  # drift and launcher notes: shown when a run stops or changes, quiet when only an upgrade records
        "last_log": hb.get("last_log"),
        "last_ok": hb.get("last_ok"),
        "late_since": state.iso(late),
        # a late or unloaded job's launchd schedule is not firing, so a predicted next run would mislead
        "next_run": state.iso(next_run),
        "runs": hb.get("runs", 0),
        "consecutive_failures": failures,
        "last_error": hb.get("last_error"),  # why the last run failed or was skipped (precheck, usage gate)
        # what only the person clears the last refusal with (runner.NEEDS), set by vigil; a folder without consent
        # waits for his vigil trust before any run says so
        "needs": "trust" if trust_wait else known_needs(hb.get("last_needs")),
        # why the last run failed, or was skipped in a background wake, in vigil's fixed words (runner.CAUSES): the one
        # reason a note off the Mac may carry
        "cause": (CAUSES.get(known_cause(hb.get("last_cause"))) if hb.get("last_result") == "failed" or slept
                  else None),
        "skips": hb.get("skips", 0),
        "wrapper_crashed": bool(crashed),
        "reason": reason,  # why the state is what it is, in words, when the listing alone would read as a contradiction
        "session_id": hb.get("session_id"),
        "session_uuid": hb.get("session_uuid"),
        "agent_state": hb.get("agent_state"),
        # what the session does (or did), in words; a sleeping one whose last wake was refused says why
        "session_text": _session_words(hb.get("agent_state")) + (
            f"; its last wake was refused: {hb['wake_refused']}" if hb.get("agent_state") == "asleep"
            and isinstance(hb.get("wake_refused"), str) else "") if hb.get("agent_state") else None,
        "profile": hb.get("profile"),
        "transcript": hb.get("transcript"),
        "last_tokens_error": hb.get("last_tokens_error"),
        "claude_files": _claude_files(spec, hb),  # Claude's own files of a shape vigil does not read (claudefiles)
        "applied_at": spec.get("applied_at"),
        "done_at": spec.get("done_at"),
        "error": None,
    }


_STAMPED = re.compile(r"^# (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\S*) (.+)$")


def _unfinished_words(project: str, job: str, hb: dict, now: dt.datetime) -> str | None:
    """A run the heartbeat says is going whose wrapper process is gone: it began and never ended. Says since when, and
    the last thing the run's own log (vigil's stamped "# <time> <text>" lines only, never the job's output) says it
    waited on."""
    try:
        began = state.parse_iso(hb.get("current_start"))
    except (ValueError, TypeError):
        began = None
    if not began:
        return None
    text = f"its run since {_at(began, now)} did not finish: its process is gone"
    prefix = began.astimezone().strftime("%Y%m%dT%H%M%S")
    try:
        logs = sorted((state.job_dir(project, job) / "logs").glob(f"{prefix}*.log"))
        lines = logs[-1].read_text(errors="replace").splitlines()[-40:] if logs else []
    except OSError:
        lines = []
    for line in reversed(lines):
        m = _STAMPED.match(line)
        if m:
            try:
                at = _at(state.parse_iso(m.group(1)), now)
            except (ValueError, TypeError):
                continue
            last = m.group(2) if len(m.group(2)) <= 110 else m.group(2)[:109].rstrip() + "…"
            return text + f"; its log's last line, {at}: \"{last}\""
    return text


def _attach_command(spec: dict) -> str | None:
    from vigil import agent

    return agent.attach_command(spec) if agent.kept(spec) else None


def _is_oncall(spec: dict) -> bool:
    from vigil import oncall

    return oncall.is_oncall(spec)


def _kept_status(spec: dict, hb: dict, running: bool) -> dict | None:
    """A kept session's state: running (held open), asleep (ended after its sleep_after, waiting for a wake) or
    stopped; since when, and who started its life (keepalive: launchd's restart, mail: its wake check, person: a
    `vigil run`). A prompt waiting with nobody attached is not told apart: a held session's terminal is not read."""
    from vigil import agent, runner, wake

    if not agent.kept(spec):
        return None
    project, job = spec["project"], spec["job"]
    asleep = wake.asleep_since(project, job)
    if asleep:
        st, since = "asleep", asleep
    elif running and hb.get("agent_state") == "kept":
        st, since = "running", hb.get("since") or hb.get("current_start")
    else:
        st, since = "stopped", hb.get("last_end")
    sid = runner.kept_session_uuid(project, job)
    tpath = None
    if sid:
        from vigil import claudefiles

        with contextlib.suppress(Exception):
            tpath = str(claudefiles.transcript_path(spec["agent"].get("account", "default"), spec["cwd"], sid))
    return {"folder": spec.get("cwd"), "host": spec.get("host"), "session_id": sid,
            "transcript": hb.get("transcript") or tpath, "state": st, "since": since,
            "started_by": hb.get("started_by") if hb.get("started_by") in ("keepalive", "mail", "person", "session") else None,
            # the last wake the start's judges refused while it slept on: {"by", "at", "why"}; None once it started
            "wake_refused": (wake.read(project, job).get("wake_refused") if st == "asleep"
                             and isinstance(hb.get("wake_refused"), str) else None)}


def _undone_words(spec: dict) -> str | None:
    """A job `vigil undo` held, in one short phrase for its status line: "undone by you, Sun 14:03"; None else."""
    from vigil.apply import undone_reason

    if not undone_reason(spec):
        return None
    held = spec.get("held")
    t = state.parse_iso(held.get("at")) if isinstance(held, dict) and isinstance(held.get("at"), str) else None
    return "undone by you" + (f", {t.astimezone().strftime('%a %H:%M')}" if t else "")


_FIELDS = (
    "undone", "stopped_by", "project", "job", "label", "kind", "schedule", "schedule_text", "keepalive", "attach", "kept", "oncall", "host", "owner", "why", "root", "file", "state", "loaded",
    "running_pid", "current_start", "last_start", "last_end", "last_result", "last_exit", "last_duration_s",
    "result_text", "took_text",
    "last_work_s", "last_turns", "brief_changed", "recorded", "drift", "next_refused", "stopped", "quiet", "launcher", "launcher_source", "unhashed",
    "last_log", "last_ok", "late_since", "next_run", "runs", "consecutive_failures", "last_error", "needs", "cause", "skips", "wrapper_crashed", "reason",
    "session_id", "session_uuid", "agent_state", "session_text", "profile", "transcript", "last_tokens_error", "claude_files", "applied_at",
    "done_at", "error", "interpreter", "add_dirs", "confinement", "channels", "priority",
    "leftovers", "processes",
)


def _sync_health() -> dict:
    """The tick's own health for status --json: sync_healthy False after its last few runs failed or timed out, with
    sync_last_ok (ISO or None) and sync_failing_runs."""
    from vigil import sync

    h = sync.health()
    return {"sync_healthy": h["healthy"], "sync_last_ok": h["last_ok"], "sync_failing_runs": h["failing_runs"],
            "sync_last_result": h["last_result"]}


def collect(project: str | None = None, owner: str | None = None, leftovers: bool = False) -> dict:
    """Every installed job's status. owner keeps the jobs whose owner contains the text (case-insensitive), so
    `--owner human:ann` or `--owner ann` answers "which jobs are mine". leftovers (vigil status): each script job's
    processes from earlier runs, or that left its running run's group, in its row's `leftovers` (None when vigil
    cannot know them; the top-level `leftovers` says why), and in `processes` how many of its processes run now (its
    run's own and those its marker makes the job's, stopping.owned); one ps -E for all jobs."""
    now = state.now()
    loaded = backend.loaded_labels()
    jobs = [job_status(s, loaded, now) for s in state.installed_specs(project, include_unreadable=True)]
    if owner:
        jobs = [j for j in jobs if owner.lower() in (j.get("owner") or "").lower()]
    seen = None
    if leftovers:
        from vigil import leftovers as leftmod

        from vigil import stopping

        read = leftmod.read()
        found = leftmod.find(jobs, now, read)
        seen = {"known": found["known"], "why": found["why"]}
        mine = stopping.owned([(j["project"], j["job"]) for j in jobs if j.get("kind") == "script"], now, read)
        for j in jobs:
            j["leftovers"] = found["jobs"].get((j["project"], j["job"])) if found["known"] else None
            procs = mine["jobs"].get((j["project"], j["job"])) if mine["known"] else None
            j["processes"] = stopping.count(procs) if procs else None
    from vigil import sync

    return {"schema": SCHEMA, "host": this_host(), "generated_at": state.iso(now),
            "launchctl": "ok" if loaded is not None else "unavailable",
            "scheduler": {"name": backend.name(), "notes": backend.notes()}, "jobs": jobs,
            "sync": {"on": sync.connected() is not None, "report": sync.last_report(), **_sync_health()},
            "holds": holds.summary(), "trust_unrecorded": config.trust_unrecorded(),
            "not_adopted": config.not_adopted(), "rebuilt": config.rebuilt(), "answers_7d": state.answers_summary(7, now),
            **({"leftovers": seen} if seen else {})}


def mark_recorded_shown(project: str, job: str) -> None:
    """The once of "recorded from the commit": a person's `vigil status` showed it, so it is not shown again."""
    spec = state.read_spec(project, job)
    if spec and spec.get("programs_from_commit"):
        spec["programs_from_commit"]["shown"] = True
        state.write_spec(spec)


def _launcher(spec: dict) -> dict:
    """"launcher": a note when the job's launcher is not what this vigil writes for it today (written by an older vigil:
    the no-site flag of 0.7.14 reached only the jobs applied since), compared as if it imported from where it does, so a checkout's status does not mark every job;
    "launcher_source": where it imports vigil from when that is not an installed vigil; "unhashed": a job
    whose script behind an interpreter or a wrapper is not recorded."""
    from vigil.jobfile import unhashed_script

    out = {"launcher": None, "launcher_source": None, "unhashed": None if spec.get("builtin") else unhashed_script(spec)}
    try:
        text = backend.launcher_path(spec["project"], spec["job"]).read_text()
    except (OSError, UnicodeDecodeError):
        return out  # no launcher: the state says unloaded or the like
    root = backend.imported_root(text)
    if root:
        out["launcher_source"] = backend.source_note(root)
    try:
        today = backend.launcher_script(spec, root)
    except Exception:
        return out
    if text != today:
        where = "any folder" if spec.get("builtin") else spec.get("root") or "its folder"
        recorded = spec.get("launcher_sha")
        if recorded and backend.sha(text.encode()) != recorded:
            # not an upgrade: something other than vigil wrote what every fire runs; shown
            out["launcher"] = f"launcher edited by hand since vigil wrote it: `vigil apply --force` in {where} rewrites it"
        else:
            out["older_launcher"] = f"launcher from an older vigil: run `vigil apply` in {where}"
    return out


def _notes(spec: dict, hb: dict, now: dt.datetime) -> dict:
    """The row's drift, next_refused, stopped, launcher and quiet fields (`_shown`, `_launcher`): a launcher an
    older vigil wrote runs as before (it is quiet unless it names a date)."""
    shown, quiet = _shown(spec)
    lau = _launcher(spec)
    older = lau.pop("older_launcher", None)
    if older and dated(older):
        lau["launcher"] = older
    elif older:
        quiet.append({"what": "launcher from an older vigil", "text": older, "fix": "apply"})
    # a folder without consent for an unattended mode: the next run is refused until the person's vigil trust, a
    # wait for his yes like a drift's (`runner.unconsented`), not a failure of the job
    folders = unconsented(spec)
    reasons = ([f"its {acting(spec)[0]} runs in {', '.join(config.short(f) for f in folders)} wait for "
                "your consent on this Mac"] if folders else []) + [w for _t, _r, w in shown]
    refused = bool(folders) or any(r for _t, r, _w in shown)
    return {"drift": "; ".join(t for t, _r, _w in shown) or None, "next_refused": refused,
            "stopped": stopped_item(spec, hb, reasons, now, trust=bool(folders)) if refused else None,
            "quiet": quiet or None, "unconsented": bool(folders), **lau}


def _at(t: dt.datetime, now: dt.datetime) -> str:
    t = t.astimezone()
    return t.strftime("%H:%M") if t.date() == now.astimezone().date() else t.strftime("%a %d %b %H:%M")


def _first_refused(project: str, job: str, hb: dict) -> dt.datetime | None:
    """When the current spell of failed runs began: the first refusal of the spell while the heartbeat's `refused_error`
    marks the last run as refused (an earlier unrelated failure is not the spell), else its `failing_since` while no ok
    run came after it, else the first failed run after the last ok in the run records. None when the last run did not
    fail."""
    if hb.get("last_result") != "failed" or not hb.get("consecutive_failures"):
        return None
    if hb.get("refused_error"):
        try:
            return state.parse_iso(hb.get("last_start"))
        except (ValueError, TypeError):
            return None
    try:
        since, ok = state.parse_iso(hb.get("failing_since")), state.parse_iso(hb.get("last_ok"))
    except (ValueError, TypeError):
        since = ok = None
    if since and since.tzinfo and not (ok and ok > since):
        return since
    first = None
    try:
        lines = (state.job_dir(project, job) / "runs.jsonl").read_text().splitlines()[-200:]
    except (OSError, UnicodeDecodeError):
        lines = []
    for line in reversed(lines):
        try:
            r = json.loads(line)
            if r.get("result") == "ok":
                break
            if r.get("result") in ("failed", "timeout"):
                first = state.parse_iso(r.get("start")) or first
        except (ValueError, AttributeError, TypeError):
            continue
    return first


def _commit_words(root: str, f: str) -> str | None:
    """When a program file was committed, from git alone ("committed 2 hours ago"), "not committed" for a file whose
    change no commit holds; None when git cannot say (no repository, no git). The author's name is never read: it is
    free text and the sentence goes into a note that leaves the Mac."""
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}

    def git(*args: str) -> str | None:
        try:
            r = gitcmd.git(root, *args, "--", f, capture_output=True, text=True, timeout=5, env=env)
        except (OSError, subprocess.SubprocessError):
            return None
        return r.stdout.strip() if r.returncode == 0 else None

    dirty = git("status", "--porcelain")
    if dirty is None:
        return None
    if dirty:
        return "not committed"
    when = git("log", "-1", "--format=%cr") or ""
    clean = lambda t: "".join(c for c in t if c.isprintable())[:40].strip()  # git's text, not vigil's: bounded
    return f"committed {clean(when)}" if clean(when) else None


def _changed_words(spec: dict) -> str | None:
    """Which program file changed since apply, with when it was committed when git can say."""
    changed = changed_program_files(spec)
    if not changed:
        return None
    root = spec.get("root") or ""
    parts = []
    for f, now in changed:
        rel = os.path.relpath(f, root) if root and f.startswith(root.rstrip("/") + "/") else config.short(f)
        if now is None:
            parts.append(f"{rel} is gone since you approved it")
            continue
        by = _commit_words(root, f) if root and os.path.isdir(root) else None
        parts.append(f"its program {rel} changed since you approved it" + (f" ({by})" if by else ""))
    return "; ".join(parts)


def _refused_for(since: dt.datetime, now: dt.datetime) -> str:
    """" (refused for 3h)" once the refusal is a minute old; the first refused run's age."""
    secs = (now - since).total_seconds()
    return f" (refused for {format_duration(secs)})" if secs >= 60 else ""


def stopped_item(spec: dict, hb: dict, reasons: list[str], now: dt.datetime, trust: bool = False) -> str:
    """The one item for a job whose next run is refused until the person's `vigil apply` (`vigil trust` with trust: its
    folder lacks his consent, which trust gives and applies with): which job, since when (the
    first refused run, or that the next one will be), what changed, and the command. Built only from vigil's own
    fields and git; the job's output and error text never enter it. The board, `vigil status` and the owner's note
    all print this string."""
    name = f"{spec['project']}/{spec['job']}"
    since = _first_refused(spec["project"], spec["job"], hb)
    again = state.parse_iso(hb.get("refused_last_at"))
    lead = (f"{name} is stopped since {_at(since, now)}" + _refused_for(since, now)
            + (f", refused again at {_at(again, now)}" if again else "")
            if since else f"{name} is stopped, its next run will be refused")
    root = spec.get("root")
    cmd = (f"vigil trust {folder_arg(root)}" if trust and root else
           "vigil apply" if spec.get("builtin") or not root else f"cd {folder_arg(root)} && vigil apply")
    from vigil.consent import plain_text

    # a reason may carry text a Claude file wrote (a recording from an older vigil keeps the rules as written): one line
    return config.short_paths(f"{lead}: {plain_text('; '.join(reasons), 4000)}. Run: {cmd}")


# the result words as status and the boards show them; the heartbeat keeps "skipped", so old heartbeats read
SHOWN = {"skipped": "nothing to do"}
_ASLEEP_WORDS = frozenset(CAUSES[k] for k in ASLEEP)


def shown_result(result, held=False, asleep=False) -> str:
    """A run result as status and the boards show it: a precheck's skip reads "nothing to do", a usage hold "held",
    a run that failed in a background wake "skipped"."""
    if result == "skipped" and held:
        return "held"
    if result == "skipped" and asleep:
        return "skipped"
    return SHOWN.get(result, str(result))


def asleep(j: dict) -> bool:
    """A status row whose last run started in a background wake and failed, recorded as skipped."""
    return j.get("state") == "skipped" and j.get("cause") in _ASLEEP_WORDS


def shown_state(j: dict) -> str:
    """A row's state as status and the boards say it: "skipped" for a run skipped in a background wake, which had
    something to do."""
    return "skipped" if asleep(j) else SHOWN.get(j["state"], j["state"])


def folder_arg(root: str) -> str:
    """A folder for a command line: ~ kept readable where it is plain, quoted otherwise."""
    short = config.short(root)
    return "~/" + shlex.quote(short[2:]) if short.startswith("~/") else shlex.quote(root)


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


# a note that names a date ("before 1 Dec", "from 2026-12-01") is a deadline: something stops on that day, so it is
# never quiet, whatever its kind
_DATED = re.compile(r"\b(\d{4}-\d{2}-\d{2}|\d{1,2} (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*)\b")


def dated(text: str | None) -> bool:
    return bool(text and _DATED.search(text))


def _shown(spec: dict) -> tuple[list[tuple[str, bool, str]], list[dict]]:
    """([(sentence, refused, the reason as the stopped item says it)] for what stops or changes a run, the quiet
    notes); refused: the next run is refused until the person's `vigil apply`. Every note vigil makes about a job's record falls in one of two kinds:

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
    shown: list[tuple[str, bool, str]] = []
    unreadable = spec_unreadable(spec)  # a shape the wrapper does not run: the run's own sentence
    if unreadable:
        shown.append((unreadable, True, unreadable))
    moved = moved_folders(spec)
    if moved:
        shown.append((moved, True, moved))
    changed = changed_programs(spec)
    if changed:
        from vigil.sync import picks

        shown.append((changed, not (spec.get("root") and picks(spec["root"])), _changed_words(spec) or changed))
    if spec.get("protected"):
        text = unrecorded_granted()
        if text:
            quiet.append({"what": "vigil's granted interpreter without a recorded hash", "text": text, "fix": "python"})
    out: dict = {}
    text = drift_note(spec, out) if spec.get("kind") == "agent" else None
    if text:  # an agent folder an older vigil recorded too: a check switched off is shown, never quiet
        shown.append((text, bool(out.get("refused")), out.get("reason", text)))
    text = unresolved_programs(spec)
    if text:
        quiet.append({"what": "bare program name looked up at each run", "text": text, "fix": "apply"})
    for q in [q for q in quiet if dated(q["text"])]:
        quiet.remove(q)
        shown.append((q["text"], False, q["text"]))
    return shown, quiet


def _session_words(agent_state: str | None) -> str | None:
    """Claude's status/state pair in words: working, idle after its turn, blocked on a prompt."""
    if not agent_state:
        return None
    if agent_state == "kept":
        return "held open; join it with vigil attach"
    if agent_state == "asleep":
        return "asleep; its wake check or vigil run starts it"
    if agent_state == "kept-waiting":
        return "waiting after failed starts"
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


def confinement(spec: dict) -> dict | None:
    """Whether an agent job's session is held to its folder by what vigil starts it with, for `vigil status -v`; None
    for a script job. `confined` is False only when vigil can tell (bypassPermissions lets every tool run on any path
    without asking) and None ("not known") otherwise: vigil passes Claude no allowed or denied tools and no folder limit
    of its own, so the mode and the allow and deny rules in the profile's, the folder's and any managed Claude
    settings decide, and vigil does not read those rules. `passes` is what vigil does pass."""
    a = spec.get("agent") if spec.get("kind") == "agent" else None
    if not isinstance(a, dict):
        return None
    mode = a.get("permission")
    passes = [f"--permission-mode {mode}" if mode else "no --permission-mode (the profile's default mode)"]
    if mode == "bypassPermissions":
        return {"confined": False, "passes": passes,
                "words": "no: bypassPermissions runs every tool without asking, on any path"}
    return {"confined": None, "passes": passes,
            "words": "not known: vigil passes no allowed or denied tools and no folder limit of its own; the mode and "
                     "the allow and deny rules in the profile's and the folder's Claude settings decide what the "
                     "session reaches outside its folder, and vigil does not read those rules"}


_HHMM = re.compile(r"(\d{1,2}):(\d{2})")


def parse_around(text: str, now: dt.datetime | None = None) -> dt.datetime:
    """`--around`: HH:MM today, or an ISO time (one without a zone is this Mac's), cut to its minute."""
    now = now or state.now()
    m = _HHMM.fullmatch(text.strip())
    try:
        if m:
            t = now.replace(hour=int(m.group(1)), minute=int(m.group(2)))
        else:
            t = dt.datetime.fromisoformat(text.strip())
            t = t if t.tzinfo else t.astimezone()
    except ValueError:
        raise ValueError(f"--around {text!r}: say HH:MM (today) or an ISO time such as 2026-12-13T14:05") from None
    return t.replace(second=0, microsecond=0)


def around(when: dt.datetime, project: str | None = None) -> dict:
    """The jobs that were running during the minute from `when`: each run record whose start and end take in some of
    that minute, and each job running now that started before its end (a keepalive job or a kept session that is up).
    An agent job or a kept session is a Claude session: the likeliest of them to search the disk. A job that keeps no
    record of an ok run (vigil's board and fleet feeds) is named apart, since a run of it cannot be told."""
    from vigil import agent, cost
    from vigil.runner import QUIET_OK

    start = when.replace(second=0, microsecond=0)
    end = start + dt.timedelta(minutes=1)
    specs = {(s["project"], s["job"]): s for s in state.installed_specs(project)}
    rows = []
    for r in cost.read_runs(dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc), project):
        try:
            s, e = state.parse_iso(r.get("start")), state.parse_iso(r.get("end"))
        except (TypeError, ValueError):
            continue
        if s and e and s < end and e >= start:
            rows.append({"project": r.get("project"), "job": r.get("job"), "start": r.get("start"),
                         "end": r.get("end"), "result": r.get("result"), "trigger": r.get("trigger")})
    for (p, j), spec in specs.items():
        hb = state.read_heartbeat(p, j)
        try:
            cur = state.parse_iso(hb.get("current_start"))
        except (TypeError, ValueError):
            continue
        if (hb.get("state") == "running" and cur and cur < end
                and _same_process(hb.get("wrapper_pid"), hb.get("wrapper_start"))):
            rows.append({"project": p, "job": j, "start": hb.get("current_start"), "end": None, "result": "running",
                         "trigger": None})
    for row in rows:
        spec = specs.get((row["project"], row["job"])) or {}
        row["kind"] = spec.get("kind")
        row["what"] = "kept session" if agent.kept(spec) else "agent" if spec.get("kind") == "agent" else "script"
    rows.sort(key=lambda x: (x["start"] or "", x["project"] or "", x["job"] or ""))
    return {"schema": 1, "around": state.iso(start), "until": state.iso(end), "jobs": rows,
            "unrecorded": sorted(f"{p}/{j}" for p, j in specs if (p, j) in QUIET_OK)}
