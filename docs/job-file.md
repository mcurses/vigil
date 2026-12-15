# The job file

Back to the [README](../README.md).

`vigil init` writes an annotated `vigil/jobs.toml` to start from: every field on a commented line, nothing active
(`vigil init --print` prints it). The shape:

```toml
# vigil/jobs.toml
project = "shop"                 # optional; defaults to the repo directory's name

[job.board-feed]
kind    = "script"
run     = "bin/feed.py --once"   # a path relative to the repo becomes absolute
every   = "5m"
host    = "mac"                  # mac, linux, any, or a host name; or a list
owner   = "role:ann"
why     = "the shop dashboard stays current"
timeout = "2m"

[job.nightly-backup]
kind    = "script"
run     = ["tar", "czf", "~/backups/shop.tgz", "data"]   # no shell runs it: a pipe goes in a script file
at      = "02:30"                # or a list: ["02:30", "14:30"]
host    = "mac"
owner   = "session:ops"
why     = "a copy of the data off the working tree"

[job.example]
kind       = "agent"                # a run is a Claude Code background session
brief      = "docs/brief.md"        # required: a file in the repo the session reads
profile    = "default"              # the Claude profile: "default" (~/.claude) or a name (~/.claude-<name>)
model      = "sonnet"
permission = "acceptEdits"
role       = "ann"                  # the AXOS role the session claims
every      = "6h"
timeout    = "90m"
host       = "mac"
owner      = "role:ann"
why        = "read the brief and report what changed"

[job.bridge]
kind      = "script"
run       = ["bin/bridge", "--serve"]
keepalive = true                 # launchd restarts it when it exits
host      = "mac"
owner     = "role:ann"
why       = "keeps the bridge to the app running"
```

## Fields

| Field | Meaning |
|---|---|
| `[job.<name>]` | The job's name: [name rules](#job-names). |
| `kind` | `script` or `agent` (see [agent jobs](agent-jobs.md)). |
| one schedule | `every`, `at`, `calendar` or `keepalive = true`: [schedule](#schedule). |
| `once` | `true` with `at = "YYYY-MM-DD HH:MM"` (local time): a one-off, see [One-off jobs](#one-off-jobs). |
| `host`, `owner`, `why` | Required: [host, owner, why](#host-owner-why). |
| `run` | The command: [run](#run). |
| `protected` | `true` for a job that reads macOS-protected data: [protected](#protected). |
| `own_identity` | `true` gives a script job an app of its own: [own_identity](#own_identity). |
| `leaves_running` | `true` on a script job: stop lists, and does not end, the processes its runs started: [leaves_running](#leaves_running). |
| `cwd` | The working directory: [cwd](#cwd). |
| `timeout` | Stops the run's whole process group: [timeout](#timeout). |
| retired | Fields that were removed and are refused: [retired fields](#retired-fields). |
| `precheck` | A command that must exit 0 before each scheduled run: [precheck](#precheck). |
| `priority` | `"background"` (default) or `"standard"`: [priority](#priority). |
| `run_at_load` | Also run when the agent is loaded. |
| `restart_delay` | For keepalive jobs, the minimum time between restarts: [restart_delay](#restart_delay). |

Agent jobs have more fields (`brief`, `profile`, `model`, `permission`, `role`, `linger`, `max_usage`, ...). They are in
[agent jobs](agent-jobs.md).

### Job names

- A name is made of lowercase letters, digits, `-` and `_`.
- launchd tells `Feed` from `feed`, the file system does not, and a case rename would leave an agent loaded that vigil no longer sees.
- `vigil run`, `stop`, `logs` and `once` hold a typed `project/job` to the same rule and refuse anything else ("not a job name").

### Schedule

A job has one schedule:

- `every`: a duration.
- `at`: `HH:MM`, or a list of them.
- `calendar`: a table, or a list of tables, with `minute`, `hour`, `day`, `weekday` and `month`. `weekday` is 0–7, where 0 and 7 are Sunday.
- `keepalive = true`: launchd restarts the job when it exits.

Durations look like `30s`, `5m`, `1h30m` or `2d`.

### host, owner, why

All three are required.

- `host`: `mac`, `linux`, `any`, or a host name; or a list.
- `why`: at most 300 characters. It goes into the prompt whole.
- `owner`, like `role`, `profile` and `model`: a name of 1 to 80 letters, digits and `: / _ . @ -` (`role:ann/team/owner`), not a sentence.
- The owner is free text. The board's Tell button appears only when it is an AXOS address (`role:`, `human:` or `session:`) and the `axos` command is installed.
- `vigil apply` warns when an AXOS owner address does not resolve from the job's folder.

### run

- A string (split like a shell would split it), or a list.
- No shell runs it: a pipe, `&&` or `$(...)` goes in a script file.
- A path relative to the repo becomes absolute.
- A bare program name (`python3`, `bun`) is looked up once, at apply, on the PATH a job runs with (`~/.local/bin`, then Homebrew and the system folders), and the spec records its full path.
- A name not found there refuses at apply.
- A job recorded before 0.7.13 with a bare name still runs, looked up as before. `vigil status` names it until the tick or `vigil apply` records the path.
- The same holds for `precheck`.

### protected

- `true` when the job reads macOS-protected data (the Calendar, Mail or Messages databases, Desktop, Documents, Downloads, ...).
- The job then runs on vigil's granted interpreter, the one program you allow once under System Settings > Privacy & Security (see [macOS privacy grants](macos-privacy.md)).
- Refused for an agent job: vigil never starts a Claude session on the granted interpreter.
- Shown on the apply line as PROTECTED DATA.
- The mark says which job the grant is for. It keeps nothing from the folder's other jobs, since any job can start the granted interpreter itself.

### own_identity

- `true` gives a script job an app of its own, `vigil-<project>-<job>.app` (`org.vigil.jobs.<project>.<job>`), so a macOS privacy dialog names the job instead of "vigil jobs" (see [The vigil jobs app](macos-privacy.md#the-vigil-jobs-app-own_identity-and---around)).
- Built by `vigil apply`, removed with the job.
- Refused for an agent job, with `protected = true` and on a job name with `_`.
- A change of it is shown on the apply screen and asked like a change of what runs: macOS asks again for each kind of access.
- On Linux it changes nothing.

### leaves_running

- `true` on a script job: `vigil stop --with-leftovers` and the job's removal list the processes its runs started and end none of them (see [Ending what a job's runs started](commands.md#ending-what-a-jobs-runs-started)).
- Default `false`.
- Refused for an agent job.
- Shown on the apply screen.

### cwd

- The working directory, relative to the job file's root, or absolute (default: the root).
- An agent job whose `cwd` leaves its repo is a conflict at apply until `--force` says once that it is meant: the session edits and runs there, and `acceptEdits` accepts edits under it unasked.
- Such a session gets the job's own root as an additional working directory (`--add-dir`; the spec records it as `add_dirs`, the plan and `status -v` show it), because its brief, settings and reports live there and a session that must ask about every read and write in its own repo is half a job. Only the root, nothing else.

### timeout

- Stops the run's whole process group: SIGTERM, then SIGKILL after 10 s.
- The heartbeat records `timeout`.

### Retired fields

- `grace`, `env`, `overlap` (and for agent jobs `account`, `channel`, `when_done`) were retired in 0.6.0.
- `shell`, `prompt` and `bell` were retired in 0.7.4.
- `tell_on_failure` was retired in 0.7.40.
- They were retired because no job used them and they carried most of the security risk.
- A file that names one is refused with the reason.

What replaces them:

- Late is the timeout plus the interval.
- A run that finds the previous one going is skipped.
- A script reads its settings itself.
- A command with a pipe is a script file.
- A job's instructions live in a brief file, committed and gated like the job.
- To turn the failure note off for every job, set `tell_owner_on_failure = false` in vigil's [config](config.md).

### precheck

- A command (string or list, like `run`) that runs before every scheduled run.
- The run goes ahead only if it exits 0. Otherwise it is recorded as `skipped` with the command's last output line.
- It gets `VIGIL_LAST_RAN`, the start of the last run that wasn't skipped (`1970-01-01T00:00:00+00:00` before the first, together with `VIGIL_FIRST_RUN=1`), so "only when something changed" is a short script, e.g. one running `test -n "$(git log --since="$VIGIL_LAST_RAN" -- src)"`.
- A string with `$(...)`, a pipe, `&&`, `;` or `$VAR` is refused: no shell runs it, and as one literal argument such a test would always pass.
- A manual `vigil run` skips the precheck.
- Not for keepalive jobs.

### priority

- `"background"` (the default) or `"standard"`, for script and agent jobs. Anything else is refused.
- On macOS it is launchd's `ProcessType`. Background throttles CPU and disk to the efficiency cores, which is right for timers and feeds.
- `"standard"` is for a job that builds or computes (a compiler, a test run) and should use the performance cores, where a background job can run about ten times slower.
- A job without the key keeps its plist byte for byte.
- Shown on `vigil diff`, the apply screen (a change is a plist change like any other, listed as `priority: ...`) and `vigil status -v` (and `status --json`) when it is standard.
- On systemd it changes nothing: the units set no priority either way.

### restart_delay

- For keepalive jobs: launchd's minimum time between restarts (default 10 s).
- A keepalive run never ends ok. A run that lived past its restart delay, and at least a minute, counts as healthy: its end clears the failure streak (a failure then counts as the first), and `status` shows a streak of 0 while such a run is going.

## Job file root

The job file's root is the folder that holds `vigil/`. It usually is the project's repo, but needn't be: a file kept
elsewhere (for a project whose repo is published whole, say) points `cwd` at the repo. Its project name then comes
from the folder above `vigil/` (or `project = "…"`), and `brief` is relative to that root.

## Failure notes

vigil tells a job's owner on its own when the job keeps failing (or a keepalive job is down), from the jobs board's feed and only over AXOS.

- Who hears: a job whose `owner` is an AXOS address (`role:`, `human:` or `session:`) that is not you, with the `axos` command recorded. That is your statement of who hears.
- When:
  - a drift refusal is told at the first feed that sees it;
  - a job that runs every 30 minutes or oftener, after its second failed run in a row;
  - any other job, after the feed has seen it failing for 30 minutes (counted in feed runs, so a sleeping Mac never counts).
- At most one note per 24 hours per job. A job still failing after that is told again, and each note says when the next can come.
- The note names the job, its state, since when and the fixing command where vigil knows one.
- The job's error output stays on the Mac (`vigil logs <job>`), since it can hold a secret.
- A late job is never told.
- Turn it off with `tell_owner_on_failure = false` in the [config](config.md).

## One-off jobs

```toml
[job.resume-plan]
kind  = "agent"
brief = "docs/plan.md"
role  = "ann"
once  = true
at    = "2026-11-04 18:00"
host  = "mac"
owner = "role:ann"
why   = "pick the plan up again tomorrow evening"
```

A job with `once = true` runs one time, at the date and time `at` names, and is then over: the wrapper records the
job as done, takes its agent out of launchd and deletes the plist, with no edit to the job file and no `vigil apply`.
`vigil status` shows it as `done`; `vigil apply` leaves a done entry alone (it reports `done`) until its entry
changes, when it is a new one-off, or it leaves the file, when its record goes. A time missed while the Mac slept
fires on wake (launchd does that); one missed while it was off fires at the next login, because the agent also runs
at load and the wrapper runs the job whenever its time has come. Before its time, a start at load does nothing. Any
run counts, a manual `vigil run` too, and a run the precheck or the usage gate skipped as well: the result column
says what happened.

`vigil once` writes such an entry into the job file and applies it:

```sh
vigil once "2026-11-04 18:00" --agent --brief docs/plan.md --role ann
vigil once "2026-11-04 18:00" --run "bin/report.py" --owner role:ann --why "the monthly numbers"
```

An agent one-off takes `--brief`, and the agent fields as options (`--profile`, `--model`,
`--permission`, `--role`, `--timeout`). `--role` also owns the job unless `--owner` says otherwise;
`--why` defaults to the brief or command, `--host` to `mac`, and `--name` to `once-<date>-<time>`. The entry is
printed before it is written, since it lands in a tracked file.
`--no-apply` only writes the entry. Applying installs a launch agent, like any `vigil apply`.
