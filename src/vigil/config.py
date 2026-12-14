"""Machine-local settings, outside any repo: $VIGIL_CONFIG, else ~/.config/vigil/config.toml.

    usage_command       = ["<your usage reader>", "--json"]                   # refreshes <profile>/usage/last-usage.json
    trusted_roots       = ["<folder of repos you trust>"]                     # folders whose agent jobs may run unattended (auto, bypassPermissions, dontAsk)
    follow_scripts      = ["<folder>"]                                        # folders whose commits the tick follows for script jobs only (`vigil trust --scripts`)
    follow_pulls        = ["<folder>"]                                        # read, no longer written: a listed folder follows a pull, merge or rebase (`vigil trust --widen` replaces it)
    code_root           = "<folder that holds your repos>"                    # the person's code folder: the tick reports a new repository with a job file there
    board_ask_to        = "role:ann/shop/lead"                                # who answers questions typed on vigil's boards (connect's default)
    tell_owner_on_failure = true                                              # vigil tells a failing job's AXOS owner on its own (default true; false: never)

`vigil setup` and `vigil trust` write trusted_roots, follow_scripts and code_root, one line each (follow_pulls is only read), and leave
every other line as it is.

Everything here is optional; without the file vigil reads no usage and refuses auto, bypassPermissions and dontAsk
everywhere.
"""

from __future__ import annotations

import contextlib
import json
import os
import pwd
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

_KNOWN = {"usage_command", "trusted_roots", "follow_scripts", "follow_pulls", "bypass_roots", "code_root", "board_ask_to",
          "tell_owner_on_failure"}
_RETIRED = {"bypass_roots": "renamed in 0.6.0: consent for auto and bypassPermissions goes by folder, list it in trusted_roots"}
UNATTENDED_MODES = ("auto", "bypassPermissions", "dontAsk")  # the modes that act as the user without a person


class ConfigError(ValueError):
    pass


def path() -> Path:
    env = os.environ.get("VIGIL_CONFIG")
    if env:
        return Path(expand(env))
    base = os.environ.get("XDG_CONFIG_HOME") or _account_home() / ".config"
    return Path(base) / "vigil" / "config.toml"


def load() -> dict:
    """The config. A file others may read (one written by hand) is made the owner's alone as it is read: it names every
    consented folder."""
    return _load_file(path())


def _load_file(p: Path) -> dict:
    try:
        with open(p, "rb") as f:
            if os.fstat(f.fileno()).st_mode & 0o077:
                try:
                    os.fchmod(f.fileno(), 0o600)
                except OSError:
                    pass  # not the owner's file: read as before
            text = f.read().decode()
    except FileNotFoundError:
        return {}
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{p}: {e}") from None
    unknown = set(data) - _KNOWN
    if unknown:
        raise ConfigError(f"{p}: unknown settings: {', '.join(sorted(unknown))}")
    return data


def board_ask_to() -> str | None:
    """The AXOS address that answers questions typed on vigil's boards (and that vinea tells of a stale headline),
    when `--ask-to` names none; unset: the boards take no questions."""
    v = load().get("board_ask_to")
    if v is None or v == "":
        return None
    if not isinstance(v, str) or len(v) > 200 or any(c.isspace() or ord(c) < 32 for c in v):
        raise ConfigError(f"{path()}: board_ask_to must be one address such as role:ann/shop/lead")
    return v


def tell_owner_on_failure() -> bool:
    """Whether the jobs board's feed tells a failing job's AXOS owner on its own; true unless the config says false."""
    v = load().get("tell_owner_on_failure", True)
    if not isinstance(v, bool):
        raise ConfigError(f"{path()}: tell_owner_on_failure must be true or false")
    return v


def usage_command() -> list[str] | None:
    env = os.environ.get("VIGIL_USAGE_COMMAND") if sandboxed() else None  # the caller's choice: a test sandbox only
    if env is not None:
        return shlex.split(env) or None
    cmd = load().get("usage_command")
    if not cmd:
        return None
    argv = shlex.split(cmd) if isinstance(cmd, str) else [str(a) for a in cmd]
    return [expand(argv[0]), *argv[1:]] if argv else None


def retired_settings() -> list[str]:
    """Settings in the file that vigil no longer reads, each with what replaces it; apply and diff say so."""
    return [f"{k} is retired and ignored; delete the line ({why})" for k, why in _RETIRED.items() if k in load()]


def _real(p) -> str:
    return os.path.realpath(expand(p))


# Claude Code runs a `!` command without a terminal on stdin: the person typed it, but vigil cannot ask there 
NOT_A_TERMINAL = "a `!` command in Claude Code is not a terminal: run it in a terminal tab"

_provisional: list[str] = []  # folders consented in this process only, while `vigil trust` applies before it writes


def sandboxed() -> bool:
    """Whether vigil writes its state and its scheduler's unit files into folders the caller named, and drives a
    stand-in for the scheduler's control program (a test): only then may $VIGIL_CONFIG choose the trusted folders.
    Otherwise one variable would move consent for an apply that writes launchers into the person's scheduler. The
    variables are this platform's: VIGIL_LAUNCH_AGENTS_DIR and VIGIL_LAUNCHCTL on macOS, VIGIL_SYSTEMD_USER_DIR and
    VIGIL_SYSTEMCTL on Linux."""
    from vigil import backend

    try:
        dir_var, ctl_var, read_dirs, real_ctls = backend.sandbox_vars()
    except RuntimeError:
        return False
    state, units = os.environ.get("VIGIL_STATE_DIR"), os.environ.get(dir_var)
    ctl = os.environ.get(ctl_var)
    if not (state and units and ctl):
        return False
    home = _account_home()
    ctl_path = shutil.which(ctl) or ctl
    xdg = [Path(e) / "systemd" / "user" for e in (os.environ.get("XDG_RUNTIME_DIR"),) if e]
    xdg.append(Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "systemd" / "user")
    return (not _within(state, home / ".local" / "state") and not any(_within(units, home / d) for d in read_dirs)
            and not (backend.name() == "systemd" and any(_within(units, d) for d in xdg))
            and all(_real(ctl_path) != _real(c) for c in real_ctls))


def _within(path, folder) -> bool:
    """Whether path is folder or lies under it, by real paths. The sandbox test cannot prove a launchctl stand-in does
    not forward to the real one. The plist vigil writes carries VIGIL_STATE_DIR, so one sandbox variable is always set
    at a fire; the others (and VIGIL_CONFIG) hold only while nothing sets them for the login session. With all of them
    set, a fire counts as sandboxed and reads its consent from VIGIL_CONFIG instead of the account's home."""
    real, top = Path(_real(path)), Path(_real(folder))
    return real == top or top in real.parents


def _account_home() -> Path:
    """The home folder the password database names for this account: $HOME does not move it. The one home vigil
    knows: the job PATH, the state folder, the scheduler's unit folder, consent and every `~` in a path take it from
    here, so `HOME=<folder> vigil apply` cannot choose a tool, a launcher or a consented folder."""
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def expand(p) -> str:
    """A path as written, with a leading `~` meaning the account's home (_account_home), never $HOME."""
    s = str(p)
    if s == "~" or s.startswith("~/"):
        return str(_account_home()) + s[1:]
    return os.path.expanduser(s)  # ~name: the password database's entry for that account


def consent_path() -> Path:
    """The one config whose trusted_roots count outside a test sandbox, and the one `vigil trust` writes: the file
    under the account's home, whatever $VIGIL_CONFIG, $XDG_CONFIG_HOME or $HOME say. In a sandbox it is the config path() names."""
    return path() if sandboxed() else _account_home() / ".config" / "vigil" / "config.toml"


def _trusted_roots() -> list:
    return _consent_list("trusted_roots")


def _consent_list(key: str) -> list:
    """One of the consent lists (trusted_roots, follow_scripts, follow_pulls), from the one file consent is read from."""
    v = _load_file(consent_path()).get(key) or []
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ConfigError(f"{consent_path()}: {key} must be a list of folders")
    return v


def follows_scripts(folder, standing: bool = False) -> bool:
    """Whether the folder has the narrower consent of `vigil trust --scripts`: the tick follows its commits for script
    jobs, and nothing in it acts as you without a prompt. A folder in trusted_roots needs no entry, and is not one.
    `standing`: as the config file says, without the consent `vigil trust` holds in this process only (`provisional`),
    so a `vigil trust --yes` that widens a `--scripts` folder is still judged by the consent the folder had."""
    want = _real(folder)
    full = any(_real(p) == want for p in _trusted_roots()) if standing else consented(folder)
    return not full and any(_real(p) == want for p in _consent_list("follow_scripts"))


def follows_pulls(folder) -> bool:
    """Whether the tick follows a change that reached the folder by pull, merge or rebase: a folder listed in follow_pulls (read, no longer written)."""
    want = _real(folder)
    return any(_real(p) == want for p in _consent_list("follow_pulls"))


def follow_scripts() -> list[str]:
    return [str(p) for p in _consent_list("follow_scripts")]


def consented(folder) -> bool:
    """Whether this machine lets agent jobs of the repo at folder, or working in folder, run unattended (auto or
    bypassPermissions): a job file is a repo commit, and a commit must not become actions as the user without a
    person unless the user said so here. Consent goes by the folder, which the machine knows, not by the name a repo
    gives itself."""
    want = _real(folder)
    return want in _provisional or any(_real(p) == want for p in _trusted_roots())


def _system_ps() -> str:
    from vigil import backend

    return backend.system_tool("ps")


def under_claude() -> bool:
    """Whether this process runs inside a Claude Code session: CLAUDECODE in the environment, or a process named
    claude among its ancestors (a `!` command and the Bash tool are its children). A process that leaves both behind
    still passes: a reminder, not a wall."""
    if os.environ.get("CLAUDECODE"):
        return True
    pid, seen = os.getppid(), set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        try:
            out = subprocess.run([_system_ps(), "-o", "ppid=,comm=", "-p", str(pid)], capture_output=True, text=True,
                                 timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return False
        ppid, _, comm = out.partition(" ")
        if not out or not ppid.strip().isdigit():
            return False
        if os.path.basename(comm.strip()).lower().startswith("claude"):
            return True
        pid = int(ppid)
    return False


def person_at_terminal() -> bool:
    """The one test for "a person typed this on a terminal": a terminal on stdin, and not inside a Claude Code session
    (a pseudo-terminal from `script` gives the first; the second is what a session cannot shed by asking for a pty)."""
    return sys.stdin.isatty() and not under_claude()


class provisional:
    """Consent for one folder inside this process only: `vigil trust` applies the file under it and writes the
    folder into trusted_roots afterwards, so a failed apply consents nothing."""

    def __init__(self, folder):
        self.real = _real(folder)

    def __enter__(self):
        _provisional.append(self.real)
        return self

    def __exit__(self, *exc):
        _provisional.remove(self.real)
        return False


def code_root() -> Path | None:
    v = load().get("code_root")
    return Path(expand(v)).resolve() if v else None


def trusted() -> list[str]:
    return [str(p) for p in _trusted_roots()]


def short(folder) -> str:
    """A folder as the config writes it: under the home folder as ~/…, so the file reads the same on any Mac."""
    real = _real(folder)
    home = str(_account_home())
    return "~" + real[len(home):] if real.startswith(home + "/") else real


def short_paths(text: str) -> str:
    """Every path under the home folder in a sentence as ~/…: a board item names folders without the account's name."""
    home = str(_account_home())
    return text.replace(home + "/", "~/") if home not in ("", "/") else text


_CODE_ROOT_LINE = re.compile(r"^(code_root\s*=\s*).*$", re.M)


def _list_line(key: str) -> re.Pattern:
    return re.compile(r"^(" + key + r"\s*=\s*)\[[^\]\n]*\](\s*#.*)?$", re.M)


def _add_to_list(key: str, folder) -> str:
    """Put a folder into one consent list, editing that one line of the config (the person's other lines and comments
    stay). The list must be on one line; one that is not is left for the person's editor."""
    p = consent_path()
    _load_file(p)  # a config that does not parse is not edited blind
    entry = short(folder)
    want = _real(folder)
    have = _consent_list(key)
    if any(_real(r) == want for r in have):
        return f"{entry} is already in {key}"
    text = p.read_text() if p.exists() else ""
    line = f"{key} = [" + ", ".join(_toml_str(r) for r in [*have, entry]) + "]"
    if re.search(r"^" + key + r"\s*=", text, re.M):
        pattern = _list_line(key)
        if not pattern.search(text):
            raise ConfigError(f"{p}: {key} spans more than one line; add {entry!r} to it by hand")
        text = pattern.sub(lambda m: line + (m.group(2) or ""), text, count=1)
    else:
        text = text.rstrip("\n") + ("\n" if text.strip() else "") + line + "\n"
    _write(p, text)
    return f"{entry} added to {key} in {p}"


def _remove_from_list(key: str, folder) -> str | None:
    """Take a folder out of one consent list, editing that one line (see `_add_to_list`); None when it was not there."""
    p = consent_path()
    _load_file(p)
    want = _real(folder)
    have = _consent_list(key)
    keep = [r for r in have if _real(r) != want]
    if len(keep) == len(have):
        return None
    text = p.read_text()
    pattern = _list_line(key)
    if not pattern.search(text):
        raise ConfigError(f"{p}: {key} spans more than one line; take {short(folder)!r} out of it by hand")
    line = f"{key} = [" + ", ".join(_toml_str(r) for r in keep) + "]"
    _write(p, pattern.sub(lambda m: line + (m.group(2) or ""), text, count=1))
    _drop_record(key, folder)
    return f"{short(folder)} taken out of {key} in {p}"


_RECORDED = ("trusted_roots", "follow_scripts")
# the record store's other lists: the wake commands a person allowed on a terminal (`vigil oncall allow`), and each
# kept session's yes (what it covered, and how it was given), and for a folder without a repository the files `vigil
# trust` showed (their shas: the tick applies those bytes and no others)
# and each stop of a long-lived job (`vigil stop`: by person or session, and when), which only `vigil start` or a
# terminal `vigil apply` ends: kept here so a session cannot rewrite a person's stop as its own
# and the references every start compares against (`installed`, `interpreter`): for each installed job the digest of
# the spec vigil wrote and the hashes of its launch agent, launcher and programs, and the hash `vigil python install`
# recorded over the granted interpreter's tree. A session that rewrites a file in the state folder changes what is
# compared, never what it is compared against.
# and what the one-time move found in the state folder and did not take as the person's (`not_adopted`), which `vigil
# status` names once
# and when the store was found missing and written again from the state folder (`rebuilt`: when, what was adopted and
# what held), which `vigil status` says once and the board shows until then
_STORE = _RECORDED + ("oncall_allow", "kept_yes", "trusted_files", "stopped", "installed", "interpreter", "not_adopted",
                      "rebuilt")
RECORDS_FILE = "trust-records.json"
# where an older vigil kept the records, in the state folder, which `vigil protect` does not cover: read once, at the
# move (`_move_records`), never again
_OLD_RECORDS = ("trust-records.json", "kept-yes.json", "trusted-files.json")


def trust_records_path() -> Path:
    """The one file of records that stand for a person's yes: how each consent entry was given, each kept session's
    yes, the allowed wake commands. It lies beside the config consent is read from (`consent_path`), in the folder
    `vigil protect` denies sessions' edits to; the state folder holds nothing that grants. Its own file, so the
    person's config keeps plain path strings and stays theirs to read and edit."""
    return consent_path().parent / RECORDS_FILE


def _move_records() -> None:
    """Once, at the first read after the upgrade to a vigil that keeps the records in the config folder, when that
    store is not there yet. The state folder an older vigil kept them in is writable by any session running as the
    person, so the move grants nothing new: a stop is carried (it can only hold a job); a kept session's yes is carried
    as given before vigil recorded how, which grants no session and no Remote Control until a terminal `vigil apply`
    asks again (`apply.kept_wait`); an allowed wake command and the files `vigil trust` showed are not carried. Each
    thing not taken is named once by `vigil status` (`not_adopted`). The old files are deleted, and the store is
    written also when there was nothing to move, so from then on the state folder is never read for a record."""
    from vigil.state import state_root

    if trust_records_path().exists():
        return
    old = state_root()
    records: dict = {}
    missed: dict = {}

    def _read(name: str):
        try:
            data = json.loads((old / name).read_text())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    data, kept, files = (_read(n) for n in _OLD_RECORDS)
    stops = data.get("stopped")
    if isinstance(stops, dict):
        records["stopped"] = {k: v for k, v in stops.items() if isinstance(v, dict)}
    olds = [(n, g) for src in (data.get("kept_yes"), kept) if isinstance(src, dict) for n, g in src.items()]
    for name, given in olds:
        if not isinstance(given, dict) or not isinstance(given.get("root"), str):
            continue
        g = given.get("given") if isinstance(given.get("given"), dict) else given
        entry = {"root": given["root"], "given": {**{k: g[k] for k in ("root", "remote", "covers", "covers_sha", "at")
                                                      if k in g}, "root": given["root"], "carried": True}}
        records.setdefault("kept_yes", {})[name] = entry
        missed[f"kept yes {name}"] = (f"{name}'s kept-session yes (how it was given is not recorded); `vigil apply` in "
                                      f"{short(given['root'])} on a terminal asks again")
    allows = data.get("oncall_allow")
    for command in (allows if isinstance(allows, dict) else {}):
        missed[f"oncall allow {command}"] = f"the allowed wake command {command}; `vigil oncall allow` on a terminal"
    shown = {**(files if isinstance(files, dict) else {}),
             **(data.get("trusted_files") if isinstance(data.get("trusted_files"), dict) else {})}
    for root in shown:
        missed[f"trusted files {root}"] = (f"the files `vigil trust` showed for {short(root)}; `vigil trust "
                                           f"{short(root)}` on a terminal")
    if missed:
        records["not_adopted"] = missed
    _tighten_folders()
    _write_records(records)
    for name in _OLD_RECORDS:
        try:
            (old / name).unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass  # left where it is; it is never read again


def _tighten_folders() -> None:
    """At the upgrade: vigil's config folder and state folder, when the person's own and readable by other accounts,
    are made theirs alone (0700), and one line says so. Their listings name the consented folders, projects and jobs."""
    import stat
    import sys

    from vigil.state import state_root

    done = []
    for d in dict.fromkeys((trust_records_path().parent, state_root())):
        try:
            st = d.lstat()
            if stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and stat.S_IMODE(st.st_mode) & 0o077:
                d.chmod(0o700)
                done.append(f"{short(d)} (was {oct(stat.S_IMODE(st.st_mode))[2:]})")
        except OSError:
            continue
    if done:
        print(f"vigil: {' and '.join(done)} now readable by you alone (700)", file=sys.stderr)


_lock_depth = [0]


@contextlib.contextmanager
def _records_lock():
    """The record store's one writer at a time, across processes (a fire records its spec while the tick writes
    others): an exclusive flock on a file beside the store, held by the outermost caller in this process."""
    if _lock_depth[0]:
        _lock_depth[0] += 1
        try:
            yield
        finally:
            _lock_depth[0] -= 1
        return
    import fcntl

    from vigil.state import ensure_dir, private_open

    p = trust_records_path()
    ensure_dir(p.parent)
    with private_open(p.with_name("." + p.name + ".lock"), "a") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        _lock_depth[0] = 1
        try:
            yield
        finally:
            _lock_depth[0] = 0
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def _locked(fn):
    """A writer of the record store: its read, change and write under `_records_lock`."""
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _records_lock():
            return fn(*args, **kwargs)

    return wrapper


def _load_records() -> dict | None:
    try:
        data = json.loads(trust_records_path().read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _read_records() -> dict:
    """{list name: {key: record}}; a file that is missing or unreadable reads as no records."""
    _move_records()
    data = _load_records()
    if data is None:
        return {}
    if "installed" not in data and not _moving[0]:  # once, after the upgrade or a lost store: the references move here
        with _records_lock():
            data = _load_records()
            if data is None:
                return {}
            if "installed" not in data:
                data = _move_references(data)
    return {k: v for k, v in data.items() if k in _STORE and isinstance(v, dict)}


_moving = [False]  # set while `_move_references` judges the specs
_OLD_TREE_SHA = ("python", "granted.tree-sha")  # where an older vigil kept the granted interpreter's hash


def _move_references(records: dict) -> dict:
    """Once, at the first read of a store that has no `installed` list (the upgrade to the vigil that keeps them
    here): the references an older vigil kept only in the state folder are recorded in the store, but only where the
    machine shows them installed, never because a file there says so. A job's spec is adopted when launchd (or
    systemd) has its launch agent loaded under the job's label, and the launch agent and launcher on disk have the
    shas the spec records (`_adoptable`); the granted interpreter's old tree hash when it is the hash of the tree as it
    is. What is not adopted starts nothing until `vigil apply` writes it again, and `vigil status` names it once
    (`not_adopted`). When the scheduler gives no listing, nothing is moved and the next read tries again. The store is
    written also when there was nothing to move, so from then on a spec without a record here starts nothing."""
    from vigil import state

    records = {k: v for k, v in records.items() if isinstance(v, dict)}
    specs = state.installed_specs()
    loaded = None
    if specs:
        from vigil import backend

        loaded = backend.loaded_labels()
        if loaded is None:
            return records
    missed = records.setdefault("not_adopted", {})
    records["installed"] = {}
    held = []
    _moving[0] = True  # a read of the store while the specs are judged (a job file's load) does not start the move again
    try:
        for sp in specs:
            name = f"{sp['project']}/{sp['job']}"
            why = _not_adoptable(sp, loaded or {})
            if why is None:
                records["installed"][name] = _installed_entry(sp)
                continue
            held.append(name)
            fix = ("`vigil sync on`, `vigil board connect` or `vigil fleet connect`" if sp.get("builtin")
                   else f"`vigil apply` in {short(sp.get('root') or '?')} on a terminal")
            missed[f"spec {name}"] = f"{name} ({why}); {fix}"
    finally:
        _moving[0] = False
    from vigil.state import iso, now

    # said once by `vigil status`, and on the board until then: the store was missing and was written again
    if specs:
        records["rebuilt"] = {"at": iso(now()), "adopted": sorted(records["installed"]), "held": sorted(held)}
    old = state.state_root().joinpath(*_OLD_TREE_SHA)
    try:
        sha = old.read_text().strip()
    except OSError:
        sha = ""
    if sha and not isinstance(records.get("interpreter"), dict):
        from vigil import interp

        granted = interp.home() / "granted"
        if granted.is_dir() and interp.tree_sha(granted) == sha:
            records["interpreter"] = {"granted_tree_sha": sha}
        else:
            missed["interpreter"] = "the granted interpreter's hash (its tree is not the one hashed); `vigil python install`"
    if not missed:
        records.pop("not_adopted")
    _write_records(records)
    try:
        old.unlink()
    except OSError:
        pass  # missing, or left where it is: it is never read again
    return records


def _not_adoptable(spec: dict, loaded: dict) -> str | None:
    """Why the rebuild does not take a spec in the state folder as the one vigil wrote, None when it does: its launch
    agent is loaded under the job's label, the launch agent and the launcher on disk are the ones the spec records (by
    sha), and the spec is what its source renders now (`rendered_differs`). Neither file carries the job's command, so
    without the last check a spec whose run was rewritten would be adopted and fired."""
    from vigil import backend

    label = spec.get("label")
    if label != f"vigil.{spec.get('project')}.{spec.get('job')}" or label not in loaded:
        return "its launch agent is not loaded"
    plist = backend.read_installed(label)
    if plist is None or not spec.get("installed_sha") or backend.sha(plist) != spec["installed_sha"]:
        return "its launch agent is not the one it records"
    try:
        launcher = backend.launcher_path(spec["project"], spec["job"]).read_bytes()
    except OSError:
        return "its launcher is missing"
    if not spec.get("launcher_sha") or backend.sha(launcher) != spec["launcher_sha"]:
        return "its launcher is not the one it records"
    # an undone job and a one-off that ran are taken out of launchd; one still loaded (an unload that failed) is not
    # vigil's to judge without the store, and neither is a one-off past its time whose spec says nothing of its run
    if spec.get("held"):
        return "it is held (`vigil undo`)"
    if spec.get("done_at"):
        return "it is a one-off that already ran"
    once = (spec.get("schedule") or {}).get("once_at")
    if once:
        from vigil.state import now, parse_iso

        try:
            past = parse_iso(once) <= now()
        except (TypeError, ValueError):
            past = True
        if past:
            return "it is a one-off past its time"
    return rendered_differs(spec)


def rendered_differs(spec: dict) -> str | None:
    """Why a spec in the state folder is not what its source renders now, None when it is, field for field as an
    apply compares specs (`apply.changed_keys`). A builtin job of vigil's own (the tick, the feeds) is rendered from
    vigil's own template; any other from its folder's job file, and only when that file is the one committed at the
    folder's HEAD (an uncommitted edit, or a folder outside git, renders nothing)."""
    from vigil import apply as applymod

    try:
        now = _render_now(spec)
    except Exception as e:  # a job file that no longer loads, a git that fails: nothing to compare with
        return f"its source does not render: {str(e).splitlines()[0][:160] if str(e) else type(e).__name__}"
    if isinstance(now, str):
        return now
    keys = applymod.changed_keys(spec, now)
    return f"differs from what its source renders now in: {', '.join(keys)}" if keys else None


def _render_now(spec: dict) -> dict | str:
    """The spec the job's source gives now, or why there is none."""
    import subprocess

    from vigil.gitcmd import git
    from vigil.jobfile import RESERVED_PROJECT, load

    project, job = spec.get("project"), spec.get("job")
    if spec.get("builtin"):
        if project != RESERVED_PROJECT:
            return "a builtin job outside vigil's own project"
        every = None if spec.get("default_every") else (spec.get("schedule") or {}).get("every_s")
        from vigil import board, sync

        if job == sync.JOB:
            return sync.tick_job(every).to_spec()
        kind = next((k for k, v in board.KINDS.items() if v["job"] == job), None)
        if kind is None or not isinstance(spec.get("board"), str):
            return "a builtin job vigil has no template for"
        return board.feed_job(spec["board"], every, kind).to_spec()
    root = spec.get("root")
    if not isinstance(root, str) or not root:
        return "no folder recorded"
    path = Path(root) / "vigil" / "jobs.toml"
    try:
        top = git(root, "rev-parse", "--show-toplevel", capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"git failed: {e}"
    if top.returncode != 0 or not top.stdout.strip():
        return "its folder is not in a git repository"
    repo = Path(top.stdout.strip()).resolve()
    real = path.resolve()
    if not real.is_relative_to(repo):
        return "its job file lies outside its folder's repository"
    try:
        blob = git(repo, "cat-file", "blob", f"HEAD:{real.relative_to(repo)}", capture_output=True, timeout=30)
        on_disk = real.read_bytes()
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"its job file cannot be read: {e}"
    if blob.returncode != 0:
        return "its job file is not in the folder's last commit"
    if blob.stdout != on_disk:
        return "its job file has uncommitted changes"
    found = [j for j in load(path, blob.stdout.decode()).jobs if j.name == job]
    if not found:
        return "its folder's committed job file has no such job"
    return found[0].to_spec()


def not_adopted() -> list[str]:
    """What the upgrade's move found in the state folder and did not take as the person's, one line each."""
    return sorted(v for v in _read_records().get("not_adopted", {}).values() if isinstance(v, str))


@_locked
def clear_not_adopted() -> None:
    """`vigil status` named them once."""
    records = _read_records()
    if records.pop("not_adopted", None) is not None:
        _write_records(records)


def rebuilt() -> dict | None:
    """When the record store was found missing and written again from the state folder, until `vigil status` said so:
    {"at": ISO, "adopted": [project/job], "held": [project/job]}, or None."""
    rec = _read_records().get("rebuilt")
    if not isinstance(rec, dict) or not isinstance(rec.get("at"), str):
        return None
    lists = {k: [n for n in rec.get(k) or [] if isinstance(n, str)] if isinstance(rec.get(k), list) else []
             for k in ("adopted", "held")}
    return {"at": rec["at"], **lists}


def rebuilt_words(rec: dict) -> str:
    """The one sentence for a rebuild, for `vigil status` and the board."""
    from vigil.state import parse_iso

    t = parse_iso(rec.get("at"))
    when = t.astimezone().strftime("%a %d %b %H:%M") if t else rec.get("at") or "?"
    held = rec.get("held") or []
    return (f"the record store ({short(trust_records_path())}) was missing and was rebuilt from the state folder on "
            f"{when}: {len(rec.get('adopted') or [])} job{'s' if len(rec.get('adopted') or []) != 1 else ''} adopted, "
            f"{len(held)} held until `vigil apply` on a terminal" + (f": {', '.join(held)}" if held else ""))


@_locked
def clear_rebuilt() -> None:
    """`vigil status` said it once."""
    records = _read_records()
    if records.pop("rebuilt", None) is not None:
        _write_records(records)


def spec_digest(spec: dict) -> str:
    """One sha over a spec as vigil writes it (its JSON, keys sorted): what the store records for it."""
    import hashlib

    return hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()


def _installed_entry(spec: dict) -> dict:
    from vigil.state import iso, now

    return {"spec_sha": spec_digest(spec), "installed_sha": spec.get("installed_sha"),
            "launcher_sha": spec.get("launcher_sha"), "programs": spec.get("programs"), "root": spec.get("root"),
            "at": iso(now())}


@_locked
def record_installed(spec: dict) -> None:
    """What vigil wrote for a job: its spec's digest, and the hashes of its launch agent, launcher and programs, which
    `vigil start`, `vigil restart` and every fire compare against (`installed_record`). Written by vigil's own write
    of the spec (`state.write_spec`), never from a spec read back that differs from its record."""
    records = _read_records()
    records.setdefault("installed", {})[f"{spec['project']}/{spec['job']}"] = _installed_entry(spec)
    _write_records(records)


def installed_record(name: str) -> dict | None:
    """The record of what vigil wrote for project/job (`record_installed`), or None."""
    rec = _read_records().get("installed", {}).get(name)
    return rec if isinstance(rec, dict) else None


@_locked
def drop_installed(name: str) -> None:
    records = _read_records()
    if records.get("installed", {}).pop(name, None) is not None:
        _write_records(records)


def spec_unrecorded(spec: dict) -> str | None:
    """Why a spec read from the state folder is not the one vigil wrote, None when it is: no record of the job in the
    store, or a spec whose digest differs from the recorded one (a file changed outside vigil)."""
    rec = installed_record(f"{spec.get('project')}/{spec.get('job')}")
    if rec is None:
        return "vigil has no record of installing it (its spec.json was not written by vigil)"
    if rec.get("spec_sha") != spec_digest(spec):
        return "its spec.json is not the one vigil wrote (changed outside vigil since)"
    return None


def interpreter_tree_sha() -> str | None:
    """The hash `vigil python install` recorded over the granted interpreter's tree, or None."""
    sha = _read_records().get("interpreter", {}).get("granted_tree_sha")
    return sha if isinstance(sha, str) and sha else None


@_locked
def record_interpreter_tree_sha(sha: str | None) -> None:
    """`vigil python install` records the granted tree's hash; `vigil python remove` drops it (None)."""
    records = _read_records()
    if sha:
        records["interpreter"] = {"granted_tree_sha": sha}
    else:
        records.pop("interpreter", None)
    _write_records(records)


def trust_record(key: str, folder) -> dict | None:
    """How the entry for folder in `trusted_roots` or `follow_scripts` was given: {terminal, at (ISO), by (the command)};
    None for an entry written before vigil recorded it."""
    rec = _read_records().get(key, {}).get(_real(folder))
    return rec if isinstance(rec, dict) else None


def _write_records(records: dict) -> None:
    from vigil.state import ensure_dir, private_open

    p = trust_records_path()
    ensure_dir(p.parent)
    tmp = p.with_name(p.name + ".tmp")
    with private_open(tmp, "w", fresh=True) as f:
        json.dump(records, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, p)


@_locked
def record_trust(key: str, folder, by: str, terminal: bool) -> None:
    """Record how an entry of `trusted_roots` or `follow_scripts` was given: on a terminal or not, when, by which
    command (trust, setup, apply, widen). Full trust is a person's yes on a terminal, so that entry may only say so."""
    if key not in _RECORDED:
        raise ValueError(f"no trust record for {key}")
    if key == "trusted_roots" and terminal is not True:
        raise AssertionError("a trusted_roots entry is given on a terminal only")
    from vigil.state import iso, now

    records = _read_records()
    records.setdefault(key, {})[_real(folder)] = {"terminal": bool(terminal), "at": iso(now()), "by": by}
    _write_records(records)


@_locked
def _drop_record(key: str, folder) -> None:
    records = _read_records()
    if records.get(key, {}).pop(_real(folder), None) is not None:
        _write_records(records)


def trust_unrecorded() -> list[str]:
    """The folders of `trusted_roots` that no record says how they were given: trusted before vigil recorded it. They
    keep their trust; a terminal `vigil trust` or `vigil apply` there gives them a record."""
    try:
        folders = _trusted_roots()
    except ConfigError:
        return []
    return [short(f) for f in folders if trust_record("trusted_roots", f) is None]


def _program_path(program: str, cwd: str | None = None) -> str | None:
    """A program as a wake check names it, as the absolute path a job would start: a bare name on the PATH launchd
    gives a job, any other path against `cwd` (the caller's folder when None). None when no file is there."""
    from vigil.backend import job_path

    p = expand(str(program))
    if "/" not in p:
        p = shutil.which(p, path=job_path()) or ""
    elif not os.path.isabs(p):
        p = os.path.join(cwd or os.getcwd(), p)
    p = os.path.normpath(p) if p else ""
    return p if p and os.path.isfile(os.path.realpath(p)) else None


def _program_sha(path: str) -> str | None:
    import hashlib

    try:
        return hashlib.sha256(Path(os.path.realpath(path)).read_bytes()).hexdigest()
    except OSError:
        return None


def _arg_files(args: list[str], cwd: str | None) -> dict[str, dict]:
    """{index: {"real", "sha"}} for each argument that names a file (a relative one against `cwd`, the caller's folder
    when None): the script an interpreter is told to run is code as much as the interpreter, so an allow binds it."""
    out = {}
    for i, a in enumerate(args):
        p = a if os.path.isabs(a) else os.path.join(cwd or os.getcwd(), a)
        real = os.path.realpath(p)
        if a and os.path.isfile(real):
            out[str(i)] = {"real": real, "sha": _program_sha(real)}
    return out


def allowed_command(rec: dict) -> str:
    """The command an allow record covers, as one shell line; a record of the program alone (made before an allow
    bound the whole command) names the program only."""
    return shlex.join([rec.get("path", "?"), *rec["args"]]) if isinstance(rec.get("args"), list) else rec.get("path", "?")


def _allow_line(command: str, cwd: str) -> str:
    """The command a person types to allow `command` for a wake check that runs in `cwd`."""
    return f"vigil oncall allow --in {shlex.quote(short(cwd))} {command}"


def allow_changed(rec: dict) -> bool:
    """Whether the program or a file named among the arguments of an allow record differs from what was allowed."""
    if _program_sha(rec.get("path", "")) != rec.get("sha"):
        return True
    return any(_program_sha(f.get("real", "")) != f.get("sha") for f in (rec.get("files") or {}).values())


@_locked
def allow_program(argv: list[str], cwd: str | None = None) -> dict:
    """`vigil oncall allow [--in <folder>] <program> [args...]`: a person on a terminal says an on-call wake check
    added off a terminal may run exactly this command in this folder (`cwd`, the current one when None): the program
    as the file it is now, these arguments in this order, and every file among them (a relative one in the folder) as
    it is now. Another argument, another folder (`python3 -m x` and `make` take their code from it), or a changed file
    is not covered. The caller has made sure of the terminal; the record says so. Returns the record; raises
    ConfigError for a program or folder that is not there."""
    program, *args = list(argv) or [""]
    folder = os.path.realpath(expand(cwd) if cwd else os.getcwd())
    if not os.path.isdir(folder):
        raise ConfigError(f"{cwd}: no such folder")
    path = _program_path(program, folder)
    sha = _program_sha(path) if path else None
    if not path or not sha:
        raise ConfigError(f"{program}: no such program (a path, or a name on the PATH a job runs with)")
    from vigil.state import iso, now

    records = _read_records()
    rec = {"path": path, "real": os.path.realpath(path), "sha": sha, "args": list(args), "cwd": folder,
           "files": _arg_files(args, folder), "at": iso(now()), "terminal": True, "by": "oncall allow"}
    have = records.setdefault("oncall_allow", {})
    key = f"{shlex.join([path, *args])} (in {folder})"
    if not args and isinstance(have.get(path), dict) and not isinstance(have[path].get("args"), list):
        have.pop(path)  # the program-only record of an earlier vigil is replaced by the one it now covers
    have[key] = rec
    _write_records(records)
    return rec


def allowed_programs() -> dict:
    """{command: record} of the commands `vigil oncall allow` allowed; a record without "args" was made before an allow
    bound the whole command and covers nothing (`allow_covers`)."""
    return {k: v for k, v in _read_records().get("oncall_allow", {}).items() if isinstance(v, dict)}


@_locked
def remove_allowed(command: str) -> list[str]:
    """Take allowed commands off the list: a program alone takes every command of that program, a whole command (one
    shell line) that one only. The commands taken off, empty when none was there."""
    try:
        argv = shlex.split(command)
    except ValueError:
        argv = [command]
    if not argv:
        return []
    records = _read_records()
    have = records.get("oncall_allow", {})
    path = _program_path(argv[0]) or os.path.normpath(expand(argv[0]))
    real = os.path.realpath(path)
    gone = [k for k, r in have.items() if isinstance(r, dict) and (r.get("path") == path or r.get("real") == real)
            and (len(argv) == 1 or r.get("args") == argv[1:])]  # in every folder it was allowed for
    gone += [k for k in (command, expand(command)) if k in have and k not in gone]
    for k in gone:
        have.pop(k)
    if gone:
        _write_records(records)
    return gone


def wake_allow_verdict(argv: list[str] | None, cwd: str | None = None) -> tuple[str, str] | None:
    """Whether a record made on a terminal covers the command a wake check runs in `cwd`: None when `vigil oncall
    allow` allowed exactly this argv (the program's path, every argument in order) in this folder, and neither the
    program's file nor a file among the arguments changed since; else (the command, why) in words."""
    if not argv:
        return None
    folder = os.path.realpath(cwd or os.getcwd())
    path = _program_path(argv[0], folder) or os.path.normpath(argv[0])
    args = list(argv[1:])
    command = shlex.join([path, *args])
    again = f"run `{_allow_line(command, folder)}` on a terminal"
    real = os.path.realpath(path)
    mine = [r for r in allowed_programs().values() if r.get("path") == path or r.get("real") == real]
    same = [r for r in mine if r.get("args") == args]
    rec = next((r for r in same if r.get("cwd") == folder), None)
    if rec is None:
        if any(not isinstance(r.get("args"), list) for r in mine):
            return command, (f"{path} was allowed as a program alone, which no longer covers a wake check: {again} "
                             "to allow this whole command")
        if same:
            where = ", ".join(sorted(short(r["cwd"]) for r in same if r.get("cwd"))) or "no folder named"
            return command, (f"its wake command `{command}` was allowed in another folder ({where}), not in "
                             f"{short(folder)}, where it runs: {again}")
        return command, f"its wake command `{command}` was never allowed on a terminal: {again}"
    if _program_sha(path) != rec.get("sha"):
        return command, f"the wake program changed since it was allowed: {again}"
    now_files = _arg_files(args, folder)
    then = rec.get("files") or {}
    for i in sorted(set(now_files) | set(then), key=int):
        if now_files.get(i) != then.get(i):
            return command, (f"the wake program changed since it was allowed (its argument {args[int(i)]} is not the "
                             f"file it was): {again}")
    return None


@_locked
def record_kept_yes_how(name: str, root, what: str, by: str, terminal: bool, channels: list[str] | None = None,
                        given: dict | None = None) -> None:
    """How a kept session's yes (`what`: "session" or "remote") was given: on a terminal or not, when, by which
    command, and the development channels it loads; read by the wake pass and named by the look-back. `given`: what
    the yes covers (`apply.record_kept_yes`), kept in the same entry, so both are one write to the one store."""
    from vigil.state import iso, now

    records = _read_records()
    old = records.get("kept_yes", {}).get(name)
    rec = dict(old) if isinstance(old, dict) and old.get("root") == str(root) else {}
    rec[what] = {"terminal": bool(terminal), "at": iso(now()), "by": by,
                 **({"how": "one press"} if by.endswith("--yes") else {}),
                 **({"channels": list(channels)} if channels else {})}
    rec["root"] = str(root)
    if given is not None:
        rec["given"] = given
    records.setdefault("kept_yes", {})[name] = rec
    _write_records(records)


def kept_yes_how(name: str, what: str = "session") -> dict | None:
    """How the kept session's yes was given (`record_kept_yes_how`); None for one given before vigil recorded it."""
    rec = _read_records().get("kept_yes", {}).get(name)
    rec = rec.get(what) if isinstance(rec, dict) else None
    return rec if isinstance(rec, dict) else None


def trusted_files(root) -> dict | None:
    """For a folder without a repository: {path: sha} of the files `vigil trust` showed; None when none is recorded."""
    rec = _read_records().get("trusted_files", {}).get(str(root))
    return rec if isinstance(rec, dict) else None


@_locked
def record_trusted_files(root, shas: dict) -> None:
    records = _read_records()
    records.setdefault("trusted_files", {})[str(root)] = dict(shas)
    _write_records(records)


@_locked
def record_stopped(name: str, root, by: str, legacy: bool = False) -> dict:
    """`vigil stop` of a long-lived job: who stopped it ("person": the gate's person-at-terminal answer at the stop;
    "session" otherwise) and when. `legacy`: inferred for a job an older vigil's stop left out of launchd."""
    from vigil.state import iso, now

    if by not in ("person", "session"):
        raise ValueError(by)
    records = _read_records()
    rec = {"by": by, "at": iso(now()), "root": str(root) if root else None, **({"legacy": True} if legacy else {})}
    records.setdefault("stopped", {})[name] = rec
    _write_records(records)
    return rec


def stopped(name: str) -> dict | None:
    """The stop record of project/job ({by, at, root}), or None when it is not stopped."""
    rec = _read_records().get("stopped", {}).get(name)
    return rec if isinstance(rec, dict) and rec.get("by") in ("person", "session") else None


@_locked
def clear_stopped(name: str) -> bool:
    records = _read_records()
    if records.get("stopped", {}).pop(name, None) is None:
        return False
    _write_records(records)
    return True


def kept_yes_given(name: str) -> dict | None:
    """What a kept session's yes covers ({root, remote, covers, covers_sha, at}), from the record store; None when no
    yes was given for it."""
    rec = _read_records().get("kept_yes", {}).get(name)
    given = rec.get("given") if isinstance(rec, dict) else None
    return given if isinstance(given, dict) else None


@_locked
def drop_kept_yes_how(name: str) -> None:
    records = _read_records()
    if records.get("kept_yes", {}).pop(name, None) is not None:
        _write_records(records)


def backfill_trust(folder, by: str) -> bool:
    """A person on a terminal ran a command in a folder of `trusted_roots` that has no record: it gets one now.
    Whether it was in the list is read from the file, not from this process's provisional consent."""
    want = _real(folder)
    if not any(_real(p) == want for p in _trusted_roots()) or trust_record("trusted_roots", folder):
        return False
    record_trust("trusted_roots", folder, by, True)
    return True


def widen(folder) -> list[str]:
    """Move a `--scripts` folder to full trust: into trusted_roots, out of follow_scripts and follow_pulls (full trust
    follows pulls). trusted_roots is written first, so a failure in between leaves more consent written, never less
    than the person had."""
    out = [add_trusted(folder, "widen", True)]
    for key in ("follow_scripts", "follow_pulls"):
        gone = _remove_from_list(key, folder)
        if gone:
            out.append(gone)
    return out


def add_trusted(folder, by: str, terminal: bool) -> str:
    """Put a folder into trusted_roots (see `_add_to_list`) and record how it was given (`record_trust`). Only a person
    on a terminal gives full trust: with `terminal` False this refuses before it writes anything."""
    if terminal is not True:
        raise AssertionError("a trusted_roots entry is given on a terminal only")
    if consented(folder):
        backfill_trust(folder, by)
        return f"{short(folder)} is already in trusted_roots"
    out = _add_to_list("trusted_roots", folder)
    record_trust("trusted_roots", folder, by, True)
    return out


def add_follow_scripts(folder, by: str, terminal: bool) -> str:
    """Put a folder into follow_scripts, the consent of `vigil trust --scripts`, and record how it was given."""
    out = _add_to_list("follow_scripts", folder)
    if trust_record("follow_scripts", folder) is None:
        record_trust("follow_scripts", folder, by, terminal)
    return out


def set_code_root(folder) -> str:
    load()
    p = path()
    text = p.read_text() if p.exists() else ""
    entry = short(folder)
    line = "code_root = " + _toml_str(entry)
    if _CODE_ROOT_LINE.search(text):
        if (code_root() or "") == Path(_real(folder)):
            return f"code_root is {entry} in {p}"
        text = _CODE_ROOT_LINE.sub(lambda m: line, text, count=1)
    else:
        text = text.rstrip("\n") + ("\n" if text.strip() else "") + line + "\n"
    _write(p, text)
    return f"code_root = {entry} in {p}"


def _toml_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _write(p: Path, text: str) -> None:
    from vigil.state import ensure_dir, private_open

    # the folder is created the owner's alone (0700): its listing shows the config and any copy beside it; one that is
    # there already keeps its mode (`chmod 700 ~/.config/vigil` tightens it)
    ensure_dir(p.parent)
    tomllib.loads(text)  # never leave a file vigil cannot read back
    with private_open(p, "w") as f:  # the consent list: the owner's to read, like the rest of vigil's files
        f.write(text)
    os.chmod(p, 0o600)  # a file that existed before keeps its mode otherwise
