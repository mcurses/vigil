"""Agent jobs: a run is a Claude Code background session (`claude --bg`) under a fixed profile.

Facts this relies on, checked against Claude Code 2.1.317 (docs/claude-background-sessions.md):
- `claude --bg ... <prompt>` returns at once and prints "backgrounded · <id> · <name>".
- The session inherits the starting process's environment, so CLAUDE_CONFIG_DIR picks the profile.
- `claude agents --json --all` lists the profile's sessions; a session whose turn has ended shows
  state "done". `claude stop <id>` ends it and keeps the conversation (`claude attach <id>` resumes it).
- A folder that was never trusted refuses: "Workspace not trusted".
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from vigil import config, state

CHANNEL_ARGS = ["--dangerously-load-development-channels", "plugin:axos@axos"]
DEFAULT_TIMEOUT_S = 2 * 3600
_ID_RE = re.compile(r"backgrounded\s*·\s*([0-9a-f]{6,})", re.I)
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


class AgentError(RuntimeError):
    pass


def claude_bin() -> str:
    env = os.environ.get("VIGIL_CLAUDE")
    if env:
        return env
    found = shutil.which("claude")
    if found:
        return found
    for cand in ("/opt/homebrew/bin/claude", "/usr/local/bin/claude", os.path.expanduser("~/.local/bin/claude")):
        if os.access(cand, os.X_OK):
            return cand
    raise AgentError("claude not found on PATH")


def profile_dir(account: str) -> Path:
    home = Path(os.environ.get("CLAUDE_PROFILE_HOME") or os.path.expanduser("~"))
    return home / ".claude" if account == "default" else home / f".claude-{account}"


def profile_env(account: str, base: dict) -> dict:
    """The environment for a session under this profile: Claude Code keeps a profile's login and settings in the
    directory CLAUDE_CONFIG_DIR names."""
    env = dict(base)
    if account == "default":
        env.pop("CLAUDE_CONFIG_DIR", None)
    else:
        env["CLAUDE_CONFIG_DIR"] = str(profile_dir(account))
    return env


def check_profile(account: str) -> str | None:
    """None when usable, else the reason it is not."""
    d = profile_dir(account)
    # the default profile keeps its config next to ~/.claude, a named one inside its directory
    marker = d.parent / ".claude.json" if account == "default" else d / ".claude.json"
    if not d.is_dir():
        return f"profile {account!r}: {d} does not exist"
    if not marker.exists():
        return f"profile {account!r} was never logged in ({marker} missing)"
    return None


def wants_channel(account: str, spec_agent: dict) -> bool:
    """The AXOS channel, unless the job switches it off or the local config excludes the profile (no_channel_profiles,
    e.g. a team account whose admin hasn't allowed channels)."""
    if spec_agent.get("channel") is False:
        return False
    if not config.channel_allowed(account):
        return False
    plugins = profile_dir(account) / "plugins" / "installed_plugins.json"
    try:
        return '"axos@axos"' in plugins.read_text()
    except OSError:
        return False


def build_prompt(spec: dict, trigger: str) -> str:
    a = spec["agent"]
    lines = [
        f'You are running unattended as the background job "{spec["project"]}/{spec["job"]}", '
        f"started by vigil ({trigger}) at {state.iso(state.now())}.",
        f"Why this job exists: {spec['why']}",
    ]
    if a.get("role"):
        lines.append(
            f'First claim the AXOS role "{a["role"]}" (claim_role). If another session that is online holds it, '
            "do not force it: say so in one AXOS message to that role and end."
        )
    if a.get("brief"):
        brief = Path(spec["root"]) / a["brief"]
        where = a["brief"] if os.path.realpath(spec["root"]) == os.path.realpath(spec["cwd"]) else str(brief)
        lines.append(f"Your brief is the file {where}. Read it and do what it asks for this run.")
    if a.get("prompt"):
        lines.append(a["prompt"])
    lines.append(
        "Nobody is watching this terminal. Questions for your human go through AXOS. "
        "When the work for this run is finished, end your turn; vigil then closes this session."
    )
    return "\n\n".join(lines)


def start_argv(spec: dict, prompt: str, channel: bool) -> list[str]:
    a = spec["agent"]
    argv = [claude_bin()]
    if channel:
        argv += CHANNEL_ARGS
    argv += ["--bg", "-n", f"vigil {spec['project']}/{spec['job']}"]
    if a.get("model"):
        argv += ["--model", a["model"]]
    if a.get("permission"):
        argv += ["--permission-mode", a["permission"]]
    argv.append(prompt)
    return argv


def start(spec: dict, env: dict, log, trigger: str) -> dict:
    account = spec["agent"].get("account", "default")
    problem = check_profile(account)
    if problem:
        raise AgentError(problem)
    channel = wants_channel(account, spec["agent"])
    prompt = build_prompt(spec, trigger)
    argv = start_argv(spec, prompt, channel)
    log.write(f"# profile={account} channel={'axos' if channel else 'off'}\n# prompt:\n")
    log.write("".join(f"#   {line}\n" for line in prompt.splitlines()))
    log.flush()
    try:
        res = subprocess.run(argv, cwd=spec["cwd"], env=env, capture_output=True, text=True, timeout=120,
                             stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise AgentError("claude --bg did not return within 120 s") from None
    out = _ANSI_RE.sub("", (res.stdout or "") + (res.stderr or ""))
    log.write(out if out.endswith("\n") else out + "\n")
    m = _ID_RE.search(out)
    if res.returncode != 0 or not m:
        reason = out.strip().splitlines()[0] if out.strip() else f"exit {res.returncode}"
        raise AgentError(f"claude --bg failed: {reason}")
    return {"claude_id": m.group(1), "profile": account, "channel": channel}


def find_session(claude_id: str, cwd: str, env: dict) -> dict | None:
    try:
        res = subprocess.run([claude_bin(), "agents", "--json", "--all", "--cwd", cwd], env=env,
                             capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        items = json.loads(res.stdout or "[]")
    except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError):
        return None
    for item in items:
        if item.get("id") == claude_id:
            return item
    return None


def stop_session(claude_id: str, env: dict) -> None:
    subprocess.run([claude_bin(), "stop", claude_id], env=env, capture_output=True, text=True, timeout=60,
                   stdin=subprocess.DEVNULL)


def transcript_path(account: str, cwd: str, session_uuid: str) -> Path:
    slug = re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(cwd))
    return profile_dir(account) / "projects" / slug / f"{session_uuid}.jsonl"


def last_reply(path: Path, limit: int = 4000) -> str | None:
    """The session's last assistant text, for the run log."""
    text = None
    try:
        with open(path) as f:
            for line in f:
                try:
                    e = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if e.get("type") != "assistant":
                    continue
                parts = e.get("message", {}).get("content") or []
                if isinstance(parts, str):
                    parts = [{"type": "text", "text": parts}]
                got = "\n".join(p.get("text", "") for p in parts if p.get("type") == "text").strip()
                if got:
                    text = got
    except OSError:
        return None
    return text[-limit:] if text else None


USAGE_FRESH_S = 15 * 60


def usage_command() -> list[str] | None:
    """The command that refreshes a profile's usage cache (run under the profile's CLAUDE_CONFIG_DIR)."""
    return config.usage_command()


def read_usage(account: str, env: dict) -> tuple[dict | None, str]:
    """The profile's live rate-limit windows {window: {used_percentage, resets_at}}, freshly read, or (None, why).

    Reads <profile dir>/usage/last-usage.json ({"rate_limits": {...}}) after asking the usage command for a fresh
    reading. A reading older than 15 minutes counts as none.
    """
    cmd = usage_command()
    if cmd:
        try:
            subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            pass
    cache = profile_dir(account) / "usage" / "last-usage.json"
    try:
        age = time.time() - cache.stat().st_mtime
        limits = json.loads(cache.read_text()).get("rate_limits") or {}
    except (OSError, json.JSONDecodeError):
        return None, f"usage unknown for profile {account} (no reading)"
    if age > USAGE_FRESH_S:
        return None, f"usage unknown for profile {account} (last reading {int(age // 60)} min old)"
    now = time.time()
    live = {k: {"used_percentage": w["used_percentage"], "resets_at": w.get("resets_at")}
            for k, w in limits.items()
            if isinstance(w, dict) and w.get("used_percentage") is not None and (w.get("resets_at") or now + 1) > now}
    return live, ""


def describe_usage(live: dict) -> str:
    return ", ".join(f"{k} {w['used_percentage']:g}%" for k, w in sorted(live.items())) or "no windows"


def usage_gate(account: str, limit: float, env: dict, reading: tuple[dict | None, str] | None = None) -> tuple[bool, str]:
    """(run?, reason). Skips when any live rate-limit window of the profile is above `limit` percent.
    Without a fresh reading the run goes ahead, and says so."""
    live, why = reading if reading is not None else read_usage(account, env)
    if live is None:
        return True, f"{why}; ran anyway"
    over = [k for k, w in live.items() if w["used_percentage"] > limit]
    if over:
        return False, f"profile {account} is above {limit:g}% ({describe_usage(live)}); run skipped"
    return True, f"profile {account} usage {describe_usage(live)}; limit {limit:g}%"


def poll_interval() -> float:
    return float(os.environ.get("VIGIL_AGENT_POLL_S") or 10)


def wait(spec: dict, info: dict, env: dict, timeout: int, log, should_stop) -> tuple[str, int, str | None]:
    """Wait until the session's turn is done, it vanishes, or the timeout. Returns (result, exit code, error)."""
    project, job = spec["project"], spec["job"]
    deadline = time.monotonic() + timeout
    last_state, misses, seen = None, 0, False
    while True:
        if should_stop():
            return "stopped", 143, None
        item = find_session(info["claude_id"], spec["cwd"], env)
        if item is None:
            misses += 1
            if misses >= 3:
                return "failed", 1, "the background session disappeared from `claude agents`"
        else:
            misses = 0
            st = f"{item.get('status') or '-'}/{item.get('state') or '-'}"
            if not seen and item.get("sessionId"):
                seen = True
                info["session_uuid"] = item["sessionId"]
                tp = transcript_path(info["profile"], spec["cwd"], item["sessionId"])
                state.update_heartbeat(project, job, session_uuid=item["sessionId"], transcript=str(tp))
            if st != last_state:
                log.write(f"# {state.iso(state.now())} session {st}\n")
                log.flush()
                state.update_heartbeat(project, job, agent_state=st)
                last_state = st
            if item.get("state") == "done":
                return "ok", 0, None
            if "pid" not in item and item.get("state") not in (None, "working"):
                return "failed", 1, f"the background session ended in state {item.get('state')!r}"
        if time.monotonic() >= deadline:
            return "timeout", 124, None
        _sleep_until(min(deadline, time.monotonic() + poll_interval()), should_stop)


def _sleep_until(t: float, should_stop) -> None:
    while time.monotonic() < t and not should_stop():
        time.sleep(min(0.5, max(0.0, t - time.monotonic())))
