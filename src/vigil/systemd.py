"""The Linux backend: job specs rendered into systemd user units, loaded with `systemctl --user`.

Callers reach it through vigil.backend, which picks it on Linux. A job is a service, vigil-<project>-<job>.service,
that starts the job's launcher; a scheduled job also gets a timer of the same name. What maps to what:

- every       a timer with OnActiveSec and OnUnitActiveSec: the first fire one interval after load, then one interval
              after each start (launchd's StartInterval). Not OnBootSec: a boot time already passed at load fires at
              once, which StartInterval does not.
- calendar    a timer with one OnCalendar per entry, Persistent=true.
- once        the calendar entry of its moment, Persistent=true, and the service enabled for login (RunAtLoad): the
              wrapper runs it only once its time has come, and vigil unloads it after its run.
- keepalive   the service alone, enabled for login and started at load, Restart=always with RestartSec the job's
              restart_delay (10 s by default) and no start limit (launchd's KeepAlive and ThrottleInterval).
- run_at_load the service enabled for login and started at load, beside its timer.

"Loaded" is the timer active for a scheduled job, the service not inactive for any other. The wrapper's output goes to
the job folder's launchd.log, the name the state folder has on both platforms."""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

from vigil import state
from vigil.backend import fire_env, private_write, wrapper_argv

# a test sandbox: the unit folder and systemctl named by these, outside the folders the user manager reads under the
# home, and not the system's systemctl
SANDBOX = ("VIGIL_SYSTEMD_USER_DIR", "VIGIL_SYSTEMCTL", (".config/systemd", ".local/share/systemd"),
           ("/usr/bin/systemctl", "/bin/systemctl"))

# where logind records a user whose manager runs without a login (`loginctl enable-linger`)
LINGER_DIR = Path("/var/lib/systemd/linger")

# the first line of every unit file vigil writes: it also joins the two files of a job into the one text render() gives
_HEADER = "# vigil unit file "
_DESCRIPTION = re.compile(r"^vigil job ([a-z0-9][a-z0-9-]*)/([a-z0-9][a-z0-9_-]*)$")
_WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def units_dir() -> Path:
    from vigil import config

    return Path(os.environ.get("VIGIL_SYSTEMD_USER_DIR") or config._account_home() / ".config" / "systemd" / "user")


def _systemctl() -> str:
    from vigil import config

    return (os.environ.get("VIGIL_SYSTEMCTL") if config.sandboxed() else None) or "/usr/bin/systemctl"


def _parts(label: str) -> tuple[str, str]:
    """A label vigil.<project>.<job> as its project and job (neither holds a dot)."""
    _, project, job = label.split(".", 2)
    return project, job


def unit_base(label: str) -> str:
    project, job = _parts(label)
    return f"vigil-{project}-{job}"


def unit_paths(label: str) -> list[Path]:
    base = unit_base(label)
    return [units_dir() / f"{base}.service", units_dir() / f"{base}.timer"]


def _esc(text: str) -> str:
    """A value with systemd's specifier character escaped."""
    return str(text).replace("%", "%%")


def _quoted(text: str) -> str:
    """One word of ExecStart= or Environment=, quoted: a path may hold a space."""
    return '"' + _esc(text).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _on_calendar(e: dict) -> str:
    """A calendar entry (Minute, Hour, Day, Weekday, Month; a missing key is every value) as OnCalendar. Day and weekday
    together must both match, as vigil's own reading of the entry has it (schedule._day_matches)."""
    two = lambda k: f"{e[k]:02d}" if k in e else "*"
    dow = f"{_WEEKDAYS[e['Weekday']]} " if "Weekday" in e else ""
    return f"{dow}*-{two('Month')}-{two('Day')} {two('Hour')}:{two('Minute')}:00"


def render(spec: dict) -> bytes:
    """The job's .service, and its .timer when it has one, as one text: each file begins with its _HEADER line."""
    sched = spec["schedule"]
    project, job = spec["project"], spec["job"]
    base = unit_base(spec["label"])
    log = state.job_dir(project, job) / "launchd.log"
    long_lived = bool(sched.get("keepalive"))
    at_load = long_lived or bool(spec.get("run_at_load") or sched.get("once_at"))
    env = " ".join(_quoted(f"{k}={v}") for k, v in fire_env().items())
    service = [f"{_HEADER}{base}.service", "[Unit]", f"Description=vigil job {project}/{job}"]
    if long_lived:
        service.append("StartLimitIntervalSec=0")  # launchd never gives up restarting a KeepAlive job
    service += [
        "", "[Service]", "Type=simple",
        "ExecStart=" + " ".join(_quoted(a) for a in wrapper_argv(project, job)),
        f"WorkingDirectory={_esc(spec['cwd'])}",
        f"Environment={env}",
        f"StandardOutput=append:{_esc(log)}",
        f"StandardError=append:{_esc(log)}",
        # SIGTERM to the wrapper alone, which stops its script's process group, as launchd's bootout does; the rest of
        # the group is killed only after the timeout
        "KillMode=mixed",
        "TimeoutStopSec=20",
    ]
    if long_lived:
        service += ["Restart=always", f"RestartSec={int(spec.get('restart_delay_s') or 10)}"]
    if at_load:
        service += ["", "[Install]", "WantedBy=default.target"]
    text = "\n".join(service) + "\n"
    timer: list[str] = []
    if sched.get("every_s"):
        every = int(sched["every_s"])
        timer = [f"OnActiveSec={every}", f"OnUnitActiveSec={every}"]
    elif sched.get("calendar") and not long_lived:
        timer = [f"OnCalendar={_on_calendar(e)}" for e in sched["calendar"]] + ["Persistent=true"]
    if timer:
        text += "\n".join([
            f"{_HEADER}{base}.timer", "[Unit]", f"Description=vigil job {project}/{job}",
            "", "[Timer]", f"Unit={base}.service", *timer, "AccuracySec=1s",
            "", "[Install]", "WantedBy=timers.target",
        ]) + "\n"
    return text.encode()


def _split(data: bytes) -> dict[str, bytes]:
    """render()'s text as {file name: its bytes}."""
    files: dict[str, list[str]] = {}
    current = None
    for line in data.decode().splitlines(keepends=True):
        if line.startswith(_HEADER):
            current = line[len(_HEADER):].strip()
            files[current] = []
        if current is None:
            raise ValueError("a systemd unit text that does not begin with vigil's header line")
        files[current].append(line)
    return {k: "".join(v).encode() for k, v in files.items()}


def read_installed(label: str) -> bytes | None:
    service, timer = unit_paths(label)
    if not service.exists():
        return None
    return service.read_bytes() + (timer.read_bytes() if timer.exists() else b"")


def _description(path: Path) -> str | None:
    try:
        m = re.search(r"^Description=(.*)$", path.read_text(errors="replace"), re.M)
    except OSError:
        return None
    return m.group(1) if m else None


def write_installed(label: str, data: bytes) -> None:
    """Write the job's unit files. vigil-<project>-<job> can name two jobs (project a-b's c, project a's b-c): a
    service file of another job is refused, not overwritten. A timer the job no longer has is stopped and removed."""
    files = _split(data)
    service, timer = unit_paths(label)
    project, job = _parts(label)
    theirs = _description(service) if service.exists() else None
    if theirs is not None and theirs != f"vigil job {project}/{job}":
        raise RuntimeError(f"{service} belongs to {theirs!r}, not to {project}/{job}: two jobs share the unit name "
                           f"{unit_base(label)}; rename one of them")
    if timer.name not in files and timer.exists():
        _ctl("disable", "--now", timer.name)
        timer.unlink()
    for path in (service, timer):
        if path.name in files:
            private_write(path, files[path.name])


def _ctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([_systemctl(), "--user", *args], capture_output=True, text=True, check=False)


def loaded_labels() -> dict[str, int | None] | None:
    """Labels of vigil's units the user manager has loaded, with the service's main pid while it runs. None when there
    is no listing: systemctl is missing, cannot reach the user manager (no login session, no lingering), or prints
    something that is not the unit list vigil knows."""
    try:
        res = _ctl("list-units", "--all", "--plain", "--no-legend", "--full", "vigil-*")
    except OSError:
        return None
    if res.returncode != 0:
        return None
    units: dict[str, dict[str, tuple[str, str]]] = {}  # label -> {"service"|"timer": (active, sub)}
    for line in res.stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split(None, 4)
        if len(parts) < 5 or "." not in parts[0]:
            return None  # not "UNIT LOAD ACTIVE SUB DESCRIPTION"
        unit, load, active, sub, desc = parts
        m = _DESCRIPTION.match(desc.strip())
        kind = unit.rsplit(".", 1)[1]
        if not m or kind not in ("service", "timer") or load != "loaded":
            continue  # not a unit vigil wrote, or one whose file is gone
        units.setdefault(f"vigil.{m.group(1)}.{m.group(2)}", {})[kind] = (active, sub)
    labels: dict[str, int | None] = {}
    running: dict[str, str] = {}
    for label, kinds in units.items():
        main = kinds.get("timer") or kinds.get("service")
        if main[0] == "inactive":
            continue
        labels[label] = None
        if kinds.get("service", ("", ""))[1] == "running":
            running[f"{unit_base(label)}.service"] = label
    if running:
        res = _ctl("show", "--property=Id,MainPID", *running)
        if res.returncode == 0:
            props: dict[str, str] = {}
            for line in res.stdout.splitlines() + [""]:
                if "=" in line:
                    k, _, v = line.partition("=")
                    props[k] = v.strip()
                elif props:
                    label = running.get(props.get("Id", ""))
                    if label and props.get("MainPID", "").isdigit() and int(props["MainPID"]) > 0:
                        labels[label] = int(props["MainPID"])
                    props = {}
    return labels


def require_loaded_labels() -> dict[str, int | None]:
    loaded = loaded_labels()
    if loaded is None:
        raise RuntimeError("systemctl --user gave no listing (is there a user manager for this account: a login "
                           "session, or lingering on, and is systemctl on PATH?)")
    return loaded


def _enabled_units(label: str) -> list[str]:
    """What load enables and starts: the timer when the job has one, and the service when it runs at load."""
    service, timer = unit_paths(label)
    names = [timer.name] if timer.exists() else []
    try:
        if re.search(r"^\[Install\]$", service.read_text(), re.M):
            names.append(service.name)
    except OSError:
        pass
    return names


UNLOAD_WAIT_S = 20


def load(label: str, path: Path | None = None) -> None:
    """(Re)load a job: the manager reads the unit files again, a loaded job is taken out first and waited for (the
    stop does not block, as launchd's bootout does not), then the timer, and the service when it runs at load, are
    enabled and started."""
    res = _ctl("daemon-reload")
    if res.returncode != 0:
        raise RuntimeError(f"systemctl --user daemon-reload failed: {res.stderr.strip() or res.stdout.strip()}")
    if label in require_loaded_labels():
        unload(label)
        deadline = time.monotonic() + UNLOAD_WAIT_S
        while label in (loaded_labels() or {}) and time.monotonic() < deadline:
            time.sleep(0.25)
    names = _enabled_units(label)
    if not names:
        raise RuntimeError(f"{label}: no unit to enable in {units_dir()}")
    res = _ctl("enable", "--now", *names)
    if res.returncode != 0:
        raise RuntimeError(f"systemctl --user enable --now {' '.join(names)} failed: "
                           f"{res.stderr.strip() or res.stdout.strip()}")


def unload(label: str) -> bool:
    """Take a job out of the user manager: disable its units and queue their stop. Returns whether it is gone:
    disable's status, or else one look at the listing. False when the manager still holds it or cannot be asked.
    The stop does not block, like launchd's bootout: a one-off unloads itself from its own run (runner._complete_once),
    and a stop that waited for the very process asking would wait out its timeout."""
    service, timer = unit_paths(label)
    names = [p.name for p in (timer, service) if p.exists()] or [service.name]
    try:
        res = _ctl("disable", "--now", "--no-block", *names)
    except OSError:
        return False
    if res.returncode == 0:
        return True
    loaded = loaded_labels()
    return loaded is not None and label not in loaded


def linger_on() -> bool:
    import pwd

    return (LINGER_DIR / pwd.getpwuid(os.getuid()).pw_name).exists()


def notes() -> list[str]:
    if linger_on():
        return []
    return ["lingering is off for this account: systemd stops its jobs at logout and starts them at the next login. "
            "`loginctl enable-linger` (your own step; vigil never runs it) keeps them running without a login"]
