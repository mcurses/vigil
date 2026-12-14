"""The one consent gate: every command and every tick path that loads, reloads, removes, starts or stops a job, or
writes a record that stands for a yes, asks `check`. It answers either "a person is at a terminal" or "this record
covers it", or refuses with the words that say whose step it is. No path decides by its own flags.

The records it reads are the ones a person's terminal made, kept in the config folder `vigil protect` covers
(`config.trust_records_path`): `trusted_roots`, a kept session's yes, an allowed wake command. Three narrower grants
are made off a terminal by design, and are named here: scripts-only trust (`vigil trust --yes`, `vigil setup --yes
--trust`), and the yes `vigil oncall add --yes` records for the one on-call session it adds in default or plan mode;
each record says `terminal: false`. vigil's own jobs (the tick, the board feeds, its interpreters) are vigil's code, not
a folder's: their commands install them anywhere, but `vigil sync off` and `vigil python remove` are the person's, on a
terminal. `vigil stop` is a brake (recorded by person or session), and
`vigil start` and `vigil restart` bring back only the installed job vigil recorded (`approved`, against the record
store's references, never the state folder's spec): none grants anything new. docs/consent-gate.md is the table of every path; ConsentGateTests
checks it line by line.
"""

from __future__ import annotations

import dataclasses

from vigil import config

TERMINAL = "terminal"  # a person typed it on a terminal, without --yes
TERMINAL_YES = "terminal --yes"  # a person on a terminal who passed --yes: their word, without the question
TRUSTED = "trusted_roots"  # the folder's full trust, given on a terminal
SCRIPTS = "follow_scripts"  # the folder's scripts-only trust: committed script jobs only
KEPT_YES = "kept yes"  # the kept session's own yes, for this session as it is now
ALLOWED = "oncall allow"  # the exact wake command, allowed on a terminal in its folder
OWN = "vigil's own job"  # the tick, the board feeds, vigil's interpreters: vigil's code, not a folder's
NARROW_SCRIPTS = "scripts-only trust off a terminal"  # named grant: `vigil trust --yes`, `vigil setup --yes --trust`
NARROW_ONCALL = "oncall add --yes"  # named grant: the on-call session it adds, default or plan mode
NARROWS = "narrows"  # takes a grant away: never needs one
SESSION_STOP = "a session's stop"  # recorded by: session; ends the run's own tree only; `vigil start` undoes it anywhere
APPROVED = "the approved job"  # the installed launch agent and launcher are the ones vigil recorded: nothing new runs

ACTS = {
    "apply": "load, reload or remove a folder's jobs (vigil apply, --yes, --all, once, the tick)",
    "run": "start an installed job now (vigil run)",
    "stop": "end a job's run; unload a long-lived job and record it stopped (vigil stop)",
    "start": "clear a stop and load the installed job again (vigil start)",
    "restart": "end a keepalive job's own process tree; launchd starts the installed job again (vigil restart)",
    "undo": "hold a job or a folder and unload it (vigil undo)",
    "trust": "write a folder's consent (vigil trust, vigil setup --trust)",
    "widen": "move scripts-only folders to full trust (vigil trust --widen)",
    "kept": "load or start a kept session (apply, the tick, its fire)",
    "wake": "run an on-call session's wake check (the tick's wake pass, its start)",
    "allow": "record an allowed wake command (vigil oncall allow)",
    "oncall add": "add and load an on-call session, recording its yes (vigil oncall add)",
    "oncall remove": "unload an on-call session and drop its yes (vigil oncall remove)",
    "own": "install or remove vigil's own jobs and files (board, fleet, sync on, python install)",
    "sync off": "remove the tick, which applies committed job files by itself (vigil sync off)",
    "python remove": "remove vigil's interpreters, which every job runs on (vigil python remove)",
    "protect": "write or remove the managed-settings drop-in (vigil protect)",
}

YES_MODES = ("default", "plan")  # the modes `vigil oncall add --yes` may record a yes for


@dataclasses.dataclass(frozen=True)
class Verdict:
    ok: bool
    by: str = ""  # TERMINAL, TERMINAL_YES, or the record or named grant that covers it
    why: str = ""  # when refused: why, with the person's command
    what: str = ""  # a refused kept session: what waits for its yes, "session" or "remote" (`apply.kept_wait`)

    def __bool__(self) -> bool:
        return self.ok

    @property
    def person(self) -> bool:
        """Whether the person's own word stands behind it: typed on a terminal without --yes. Only then is anything
        asked, and only then does a held job (a kept session, an undone or stopped one, new agent code) load."""
        return self.ok and self.by == TERMINAL


def at_terminal(tty: bool | None = None) -> bool:
    """A person on a terminal (`config.person_at_terminal`); `tty` is a test's stand-in for the answer."""
    return config.person_at_terminal() if tty is None else bool(tty)


def person(yes: bool = False, tty: bool | None = None) -> bool:
    """The person's own word: typed on a terminal, without --yes (`Verdict.person`, for a command that changes nothing
    a record must cover before it asks)."""
    return at_terminal(tty) and not yes


def _refused(why: str) -> Verdict:
    return Verdict(False, "", why)


def _consent(folder) -> str | None:
    """TRUSTED or SCRIPTS for a folder whose consent record covers it, else None (an unreadable config covers nothing)."""
    if folder is None:
        return None
    try:
        if config.consented(folder):
            return TRUSTED
        if config.follows_scripts(folder):
            return SCRIPTS
    except config.ConfigError:
        return None
    return None


def _job_consent(spec: dict) -> str | None:
    """What covers an installed job off a terminal: vigil's own job; its folder's full trust; scripts-only trust for a
    script job; the kept session's own yes for the session as it is now."""
    if spec.get("builtin"):
        return OWN
    folders = [f for f in dict.fromkeys((spec.get("root"), spec.get("cwd"))) if f]
    kinds = [_consent(f) for f in folders]
    if folders and all(k == TRUSTED for k in kinds):
        return TRUSTED
    if folders and all(k in (TRUSTED, SCRIPTS) for k in kinds) and spec.get("kind") != "agent":
        return SCRIPTS
    from vigil import agent, apply as applymod

    if agent.kept(spec) and applymod.kept_wait(spec) is None:
        return KEPT_YES
    return None


def _oncall_off_terminal(name: str) -> bool:
    how = config.kept_yes_how(name)
    return bool(how) and how.get("terminal") is False


def approved(spec: dict) -> str | None:
    """Why the installed job is not the one vigil recorded, None when it is: starting it again grants nothing new.
    Every reference is the config folder's record of what vigil wrote (`config.installed_record`), never the spec in
    the state folder: the spec's own digest, then the launch agent's and the launcher's sha."""
    from vigil import backend

    why = config.spec_unrecorded(spec)
    if why:
        return why
    rec = config.installed_record(f"{spec['project']}/{spec['job']}") or {}
    installed = backend.read_installed(spec.get("label") or "")
    if installed is None:
        return "no launch agent of it is installed"
    if not rec.get("installed_sha") or backend.sha(installed) != rec["installed_sha"]:
        return "its launch agent is not the one vigil installed (edited since)"
    launcher = backend.launcher_path(spec["project"], spec["job"])
    try:
        if not rec.get("launcher_sha") or backend.sha(launcher.read_bytes()) != rec["launcher_sha"]:
            return "its launcher is not the one vigil wrote (edited since)"
    except OSError:
        return "its launcher is missing"
    return None


def check(act: str, *, folder=None, spec: dict | None = None, yes: bool = False, tty: bool | None = None,
          scripts: bool = False, mode: str | None = None, leftovers: bool = False) -> Verdict:
    """The gate. `act` is one of ACTS; `folder` the folder whose jobs change, `spec` the installed job, `yes` the
    command's --yes, `scripts` a request for scripts-only trust, `mode` an on-call session's permission mode,
    `leftovers` a stop that also ends processes outside the run's own tree."""
    if act not in ACTS:
        raise ValueError(f"no such act: {act}")
    term = at_terminal(tty)
    person = term and not yes
    where = config.short(folder) if folder is not None else (spec or {}).get("root") or "its folder"
    if act == "own":
        return Verdict(True, TERMINAL if person else OWN)
    if act == "restart":  # grants nothing new: the approved job, as installed, anywhere
        why = approved(spec or {})
        if why:
            return _refused(f"{why}: `vigil apply` in {where} records the job as it is")
        return Verdict(True, TERMINAL if term else APPROVED)
    if act == "start":
        from vigil import apply as applymod

        name = f"{(spec or {}).get('project')}/{(spec or {}).get('job')}"
        stop = applymod.stop_of(spec)
        if stop is None:
            return _refused(f"{name} is not stopped")
        why = approved(spec or {})
        if why:
            return _refused(f"{why}: `vigil apply` in {where} records the job as it is")
        if term:
            return Verdict(True, TERMINAL)
        if stop.get("by") == "session":
            return Verdict(True, SESSION_STOP)
        return _refused(f"the person stopped it on a terminal, so its start is theirs too: run `vigil start {name}` "
                        f"on a terminal ({config.NOT_A_TERMINAL})")
    if act == "stop" and leftovers and not term:
        return _refused("ending processes outside the run's own tree (--with-leftovers) is the person's: run it on a "
                        f"terminal ({config.NOT_A_TERMINAL})")
    if act in ("undo", "protect", "allow", "widen", "sync off", "python remove"):
        if term:
            return Verdict(True, TERMINAL)
        return _refused(f"{ACTS[act]} is the person's command: run it on a terminal ({config.NOT_A_TERMINAL})")
    if person:
        return Verdict(True, TERMINAL)
    if act == "apply":
        if term:
            return Verdict(True, TERMINAL_YES)  # the person's word without the question: the plan holds what it needs
        covered = _consent(folder)
        if covered:
            return Verdict(True, covered)
        return _refused(f"off a terminal vigil applies only in a folder you trusted, removals and reloads included: "
                        f"`vigil trust {where} --yes` gives scripts-only trust off a terminal; committed script jobs "
                        "then follow")
    if act == "stop":  # a brake: it grants nothing, ends the run's own tree only, and is recorded as a session's
        return Verdict(True, TERMINAL_YES if term else SESSION_STOP)
    if act == "run":
        if term:
            return Verdict(True, TERMINAL_YES)
        covered = _job_consent(spec or {})
        if covered:
            return Verdict(True, covered)
        return _refused("off a terminal vigil starts only a job its folder's trust or its own yes covers; run "
                        f"`vigil run` on a terminal ({config.NOT_A_TERMINAL})")
    if act == "kept":
        from vigil import apply as applymod

        wait = applymod.kept_wait(spec or {})
        if wait is None:
            return Verdict(True, KEPT_YES)
        return Verdict(False, "", wait[1], wait[0])
    if act == "wake":
        name = f"{(spec or {}).get('project')}/{(spec or {}).get('job')}"
        if not _oncall_off_terminal(name):
            return Verdict(True, KEPT_YES)  # its yes was given on a terminal, which saw the wake check
        verdict = config.wake_allow_verdict((spec or {}).get("wake_check"), (spec or {}).get("cwd"))
        return Verdict(True, ALLOWED) if verdict is None else _refused(verdict[1])
    if act == "trust":
        if term:
            return Verdict(True, TERMINAL_YES)
        if scripts and yes:  # the named grant: scripts-only trust, given off a terminal with --yes
            return Verdict(True, NARROW_SCRIPTS)
        return _refused(f"full trust is the person's yes on a terminal: `vigil trust {where}`; nothing changed; "
                        f"{config.NOT_A_TERMINAL}")
    if act == "oncall add":
        if yes and (mode or "default") in YES_MODES:
            return Verdict(True, NARROW_ONCALL)
        if yes:
            return _refused(f"--mode {mode} changes files in {where} without asking; that yes is the person's on a "
                            "terminal: run the same `vigil oncall add` without --yes and answer its question; --yes "
                            f"covers {' and '.join(YES_MODES)} only")
        return _refused("no terminal to ask on; `vigil oncall add ... --print` shows what a yes keeps, and --yes gives "
                        "it where a yes without a terminal may")
    if act == "oncall remove":
        name = f"{(spec or {}).get('project')}/{(spec or {}).get('job')}"
        if term or _oncall_off_terminal(name):
            return Verdict(True, TERMINAL_YES if term else NARROW_ONCALL)
        return _refused("its yes was given on a terminal, so its removal is the person's too: run `vigil oncall "
                        f"remove` on a terminal ({config.NOT_A_TERMINAL})")
    raise AssertionError(act)

