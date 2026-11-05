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
#                                 # or a list ["bin/feed.py", "--once"]; with shell = true the string goes to /bin/sh -c
# every   = "5m"                  # one schedule: every (30s, 5m, 1h30m, 2d) | at = "02:30" (or a list of HH:MM) |
#                                 # calendar = {{ weekday = 1, hour = 9, minute = 0 }} (weekday 0-7, 0 and 7 are Sunday;
#                                 # also day, month) | keepalive = true (restarted when it exits) |
#                                 # once = true with at = "2026-12-24 18:00" (runs one time, then removes itself)
# host    = "mac"                 # required: mac, any, or a machine name (the job file is a commit: name none lightly); or a list
# owner   = "role:dev"            # required: a label for who answers for the job (a role:, session: or human: of
#                                 # AXOS, or any text); today vigil only shows it, failure messages to owners come later
# why     = "the board stays current"   # required: one line a stranger understands
# timeout = "2m"                  # stops the run's whole process group; the heartbeat records "timeout"
# grace   = "1m"                  # how long after the due time a missing run counts as late (default: see README)
# cwd     = "."                   # working directory, relative to the repo (default: the repo)
# env     = {{ RUST_LOG = "info" }}  # extra environment; HOME, PATH, CLAUDE_*, ANTHROPIC_* and such are refused
# precheck = "test -n \\"$(git log --since=\\"$VIGIL_LAST_RAN\\" -- src)\\""  # the run goes ahead only if this exits 0;
#                                 # a precheck like this one needs shell = true (it also applies to run)
# overlap = false                 # a run that finds the previous one still going is skipped (default)
# run_at_load = false             # also run when the agent is loaded
# restart_delay = "10s"           # keepalive jobs: launchd's minimum time between restarts

# ---- an agent job: a run is a Claude Code background session -------------------------------------------------
# [job.daily-round]
# kind       = "agent"
# brief      = "docs/ROUND.md"    # a file in the repo the session reads; or prompt = "..."
# profile    = "default"          # the Claude profile: "default" (~/.claude) or a name (~/.claude-<name>); the
#                                 # folder must be trusted by it: run `claude` there once under that profile
# model      = "sonnet"
# permission = "acceptEdits"      # required: acceptEdits, auto, plan, manual, dontAsk; bypassPermissions only
#                                 # for repos whose folder the local config lists in bypass_roots
# at         = "07:30"
# timeout    = "90m"              # default 2h
# host       = "mac"
# owner      = "role:maintainer"
# why        = "daily round: health, inbox, open questions"
# max_usage  = 90                 # skip the run when any rate-limit window of the profile is above this percent
# linger     = "30m"              # keep the session open after its turn for an answer (default: until the timeout)
# when_done  = "stop"             # or "keep": leave the session running after its turn
# role       = "maintainer"       # AXOS only: the role the session claims. AXOS is optional: without it agent jobs
# bell       = true               # run as well; bell lets an AXOS message wake the lingering session
# channel    = true               # load the AXOS plugin as a channel (default off: it does not wake a background
#                                 # session; bell does)
'''


def render(project: str) -> str:
    return TEMPLATE.format(project=project)


def write(root: Path, force: bool = False) -> Path:
    path = root / JOB_FILE
    if path.exists() and not force:
        raise JobFileError(f"{path} exists; edit it, or `vigil init --print` for the annotated example")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render(root.resolve().name))
    return path
