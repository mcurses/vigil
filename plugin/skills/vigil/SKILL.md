---
name: vigil
description: Give this Mac a background job through vigil instead of writing it by hand. Use whenever something must run on a schedule or stay running after the session ends - a daemon, listener, watcher, bridge, sync, daily or weekly run, a Claude session on a timer - or when the words launchd, plist, LaunchAgent, cron, crontab, nohup, "keep running", "always on", "every N minutes" or "in the background" come up. Also for seeing what runs (vigil status), why a job failed, or what it cost.
---

# Background jobs on this Mac go through vigil

vigil is the one place this Mac's background work is declared, installed and watched. It renders launchd agents
from a job file in the repo, keeps every run's record and log, shows what is late or failing, and sums what agent
runs cost. A plist, a crontab line or a `nohup … &` written by hand is invisible to it and to the person who owns
the machine: do not write one. `vigil --help` and the README (the vigil repo) are the reference; this page is the
short form.

## Give it a job

1. In the repo that owns the work: `vigil init` writes an annotated `vigil/jobs.toml` once. Add an entry:

   ```toml
   project = "myrepo"

   [job.listener]                      # always on: launchd restarts it when it exits
   kind = "script"
   run = ["uv", "run", "python", "-m", "myrepo.listen"]
   keepalive = true
   host = "mac"
   owner = "role:ann"                  # who answers for it: free text; an AXOS address (role:, human:, session:) is also told on failure
   why = "takes the app's events while nobody is at the keyboard"

   [job.nightly]                       # on a schedule
   kind = "script"
   run = ["uv", "run", "python", "-m", "myrepo.rebuild"]
   at = "02:30"                        # or every = "10m", or calendar = { weekday = 1, hour = 9, minute = 0 }
   host = "mac"
   owner = "role:ann"
   why = "the index is fresh every morning"

   [job.example]                       # a Claude session on a timer
   kind = "agent"
   brief = "docs/brief.md"            # a file in the repo: the session's instructions
   calendar = { weekday = 1, hour = 9, minute = 0 }   # Mondays 09:00
   model = "sonnet"
   permission = "acceptEdits"          # auto, bypassPermissions or dontAsk need the folder in trusted_roots
   max_usage = 90                      # skip when the profile's 7-day window is above this
   host = "mac"
   owner = "role:ann"
   why = "a weekly report on what changed in the repo"
   ```

   `kind`, `host`, `owner` and `why` are required: a job without a reason and an owner is refused.

   A Claude session that should always be open, for a person to join, is a kept session: `kind = "agent"` with
   `keepalive = true` (and its `brief`, `permission`), plus `remote = true` for Remote Control. vigil resumes the same
   conversation after every exit; `vigil attach <project>/<job>` joins it (Ctrl-\ detaches; exit 0 on a detach, 1 with
   one stderr line when there is no such job, it is not kept, or it is not running). It loads only on the person's yes
   for that one job at a terminal `vigil apply`: `--yes` and the tick never load it, so name the command to them. Never
   point a terminal app's own session at the kept session's conversation. `sleep_after = "3d"` ends it after that
   long without a new turn, and `wake_check = "CMD"` (exit 0: messages wait) lets the tick wake it again.

   A kept session in a folder the person does not want a job file in is an on-call session: `vigil oncall add
   <folder> --name N --brief TEXT [--mode default|plan|acceptEdits] [--wake-check CMD] [--channel SPEC]` keeps it in
   vigil's own job file and writes nothing into the folder. `--print` shows what a yes keeps; `--yes` loads it only
   in `default` or `plan` mode and where a yes without a terminal may (`acceptEdits` is the person's yes on a
   terminal), else it exits 1 and names the terminal command for the person.

2. `vigil diff` shows what apply would do; `vigil apply` installs it. Apply prints the plan first and, on a
   terminal, asks before loading a job that would run new code. Installing a job is persistence on the person's
   machine: your Bash tool has no terminal, so apply refuses a new or changed job until you say what it installs and
   why. On their yes, run `vigil trust <folder> --yes`: off a terminal it gives scripts-only trust, recorded as given
   off a terminal, and committed script jobs then follow; `vigil apply --yes` off a terminal loads only in a folder
   trusted that way or fully, and refuses elsewhere. A job with `protected = true`, an unattended mode or Claude files
   that run commands loads only when the person types `vigil apply` on a terminal: name the command to them.

3. Commit the job file. In a folder listed in `trusted_roots` (the machine's config) the tick, `vigil sync`, applies
   the committed file by itself within five minutes; elsewhere someone types apply.

## A tool that ships its own job

A tool installed on this Mac (an app, a CLI) that needs a job kept alive or run on a timer keeps a `vigil/jobs.toml`
in a folder of its own that the person can read (its state folder, say), and in its own setup step runs
`vigil trust <that folder>`: on a terminal vigil asks the person once with the jobs named; an app without a terminal
asks in its own window with the words `vigil trust <folder> --print` gives, then runs `vigil trust <folder> --yes`
and says so. Off a terminal `--yes` trusts the folder for script jobs only (as `--scripts`): an agent job, one with
`protected = true` (the Full Disk Access interpreter) or a folder whose Claude files run commands (a hook, an MCP
server) is the person's yes on a terminal, and so is full trust. The tool never writes under vigil's config or state.

`vigil setup` is the person's command, once per machine (it trusts folders, turns the tick on, makes vigil's
interpreters): do not run it for them; name it.

## See what runs

- `vigil status` (`-v` for the why, the last error, the agent session, the interpreter macOS grants access to).
- `vigil run <project>/<job>` runs one by hand now; `vigil logs <project>/<job>` shows the last run's output.
- `vigil cost` sums the tokens the agent runs used; `vigil board` shows the jobs board in vinea.
- `vigil stop <project>/<job>` stops a running one; `vigil apply` after removing the entry uninstalls it.
- `vigil attach <project>/<job>` joins a kept session; `vigil status --json` gives such a job `"keepalive": true`
  and its `"attach"` command, plus a `"kept"` object with its state (`running`, `asleep`, `stopped`) and who started
  it. `vigil oncall list` and `vigil oncall remove <name>` show and remove on-call sessions.

## The guard

The plugin carries a hook on Bash that refuses a command loading or writing a launchd agent (`launchctl load`,
`bootstrap`, `kickstart` and the like; a plist written into `~/Library/LaunchAgents`) or editing a crontab, with
the sentence that background jobs go through vigil. Reading (`launchctl list`, `crontab -l`, `ls`) passes. It is
a pattern match on the command text: no network, no state; a reminder, not a wall (a quoted or variable spelling
passes it). A person who means the raw command types it in their own terminal. Off for one install: `VIGIL_GUARD=off` in that profile's environment (the `env` block of its
`settings.json`, or the shell that starts Claude).

## What not to do

- No `launchctl load`, no plist under `~/Library/LaunchAgents`, no crontab, no `nohup` loop, no `while true; do
  …; sleep` in a terminal that must survive the session. All of it is a job entry.
- No secrets in the job file: it is in the repo. A job reads its token from the tool's own config, as the tool
  does when a person runs it.
- No job without an owner who will see it fail.
