"""`vigil init`: an annotated job file to start from, every field on a commented line and nothing active."""

from __future__ import annotations

from pathlib import Path

from vigil.jobfile import JOB_FILE, JobFileError

TEMPLATE = '''\
# vigil/jobs.toml: this project's background jobs. `vigil apply` installs them as launchd agents on this Mac;
# `vigil status` shows every job on the machine. Jobs run while the Mac is awake: launchd fires a missed time on
# wake, nothing runs while the Mac is off. Every field below is commented out; uncomment what you need.
# A job that leaves this file is uninstalled on the next apply.

# project = "{project}"            # optional; default: the name of the folder that holds vigil/

# ---- a script job --------------------------------------------------------------------------------------------
# [job.feed]
# kind    = "script"
# run     = "bin/feed.py --once"  # a string (split like a shell would; a path relative to the repo becomes absolute)
#                                 # or a list ["bin/feed.py", "--once"]; no shell runs it: a pipe goes in a script file
# every   = "5m"                  # one schedule: every (30s, 5m, 1h30m, 2d) | at = "02:30" (or a list of HH:MM) |
#                                 # calendar = {{ weekday = 1, hour = 9, minute = 0 }} (weekday 0-7, 0 and 7 are Sunday;
#                                 # also day, month) | keepalive = true (restarted when it exits) |
#                                 # once = true with at = "2026-12-24 18:00" (runs one time, then removes itself)
# host    = "mac"                 # required: mac, any, or a machine name (the job file is a commit: name none lightly); or a list
# owner   = "role:ann"            # required: free text for who answers for the job; an AXOS address (a role:, session:
#                                 # or human:) also gets a Tell button on the board when axos is installed
# why     = "the board stays current"   # required: one line a stranger understands
# timeout = "2m"                  # stops the run's whole process group; the heartbeat records "timeout"
# cwd     = "."                   # working directory, relative to the repo (default: the repo)
# precheck = "bin/changed-since-last-run.sh src"  # the run goes ahead only if this exits 0 ($VIGIL_LAST_RAN
#                                 # holds the last run's start); a command with $(...), a pipe or && goes in a script
# run_at_load = false             # also run when the agent is loaded
# priority = "background"         # "standard" for a job that builds or computes: full speed, performance cores
# restart_delay = "10s"           # keepalive jobs: launchd's minimum time between restarts

# ---- an agent job: a run is a Claude Code background session -------------------------------------------------
# [job.example]
# kind       = "agent"
# brief      = "docs/brief.md"    # required: a file in the repo the session reads, committed like this file
# profile    = "default"          # the Claude profile: "default" (~/.claude) or a name (~/.claude-<name>); the
#                                 # folder must be trusted by it: run `claude` there once under that profile
# model      = "sonnet"
# permission = "acceptEdits"      # required: acceptEdits, plan, manual; auto, bypassPermissions and dontAsk only
#                                 # for repos whose folder the local config lists in trusted_roots
# every      = "6h"
# timeout    = "90m"              # default 2h
# host       = "mac"
# owner      = "role:ann"
# why        = "read the brief and report what changed"
# max_usage  = 90                 # skip the run when the profile's 5-hour, 7-day or this model's 7-day window is above this percent
# linger     = "30m"              # keep the session open after its turn, so you can answer it (default: closed at once)
# role       = "ann"              # AXOS only: the role the session claims. AXOS is optional: agent jobs run without it
'''


def render(project: str) -> str:
    return TEMPLATE.format(project=project)


def write(root: Path, force: bool = False) -> Path:
    path = root / JOB_FILE
    if not any((d / ".git").exists() for d in [root.resolve(), *root.resolve().parents]):
        raise JobFileError(f"{root} is not inside a git repository; vigil init writes a project's job file "
                           f"({JOB_FILE}), so run it in the project's repository")
    if path.exists() and not force:
        raise JobFileError(f"{path} exists; edit it, or `vigil init --print` for the annotated example")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(root.resolve().name))
    return path
