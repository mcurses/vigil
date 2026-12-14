# vigil

Background jobs for a project, declared once in the repo, run only with your consent, and watched.

A project lists its jobs in `vigil/jobs.toml`: plain scripts, always-on daemons, and Claude sessions on a timer, in one
file. `vigil apply` turns them into launchd agents on a Mac or systemd user units on Linux. What sets vigil apart:

- **Consent per folder.** Nothing in a folder runs as you until that folder has a yes vigil recorded: full trust,
  and anything that acts without a prompt, only on a terminal; off a terminal (a session's `--yes`), scripts-only
  trust that lets committed script jobs follow. The question names each job, and each thing a job may do without
  asking.
- **A hold on a changed script.** When code arrives that you did not make (a pull, a merge), the jobs it touches wait,
  with the files named, until you look.
- **Undo.** `vigil undo <job>` takes a job out and holds its folder until you apply again.
- **Failures reach you.** A job that keeps failing is reported to its owner, at most once a day per job.
- **Plain scripts first.** A shell script needs no agent, no cloud and no app left open.
- **macOS and Linux, one model.** The same job file runs under launchd and systemd.

Every run goes through one wrapper. It holds a lock so runs don't overlap, enforces the timeout on the whole process
group, writes a log per run and keeps a heartbeat file. `vigil status` then says for each job whether it is ok,
failing, running, waiting for you, or **late**. Late means no run finished within its interval plus a margin; that is
how a dead job becomes visible.

Claude sessions on a timer are one kind of job among these. Claude's own desktop and cloud scheduled tasks cover much
of that on their own; vigil adds consent, the hold and the look-back around such sessions, and keeps them next to the
scripts they work with.

vigil has no daemon of its own: launchd or systemd does the scheduling, and vigil does the bookkeeping.

## Install

```sh
uv tool install .                # what launchd runs; after a version bump: uv tool install --reinstall .
```

Then, once per machine, `vigil setup` (see "Commands"): it trusts the repositories under your code folder that hold a
job file, turns the tick on, makes vigil's two interpreters and offers the plugin, each step saying what it did.

A release is `scripts/release.sh <version>` on a clean main with `docs/releases/<version>.md` committed: it checks those
and reinstalls; `scripts/release.sh <version> --check` checks the version, the notes file and a clean main without installing. A `v<version>` tag pushed to GitHub builds the wheel in Actions and attaches it to the release; a
second Mac installs with `uv tool install git+https://github.com/<owner>/vigil@v<version>`.

Python 3.11 or newer; no dependencies outside the standard library. launchd runs the installed copy, never a
checkout, so a `git pull` changes no job until you reinstall; `vigil --version` says when the checkout you stand in
is not what runs. Install jobs with the installed `vigil` only: a launcher imports the vigil that wrote it, so
`vigil apply` from a checkout refuses (a launcher from there would run the working tree's uncommitted code at every
fire) unless you pass `--from-checkout`; the plan and `vigil status -v` name a launcher that imports anything but an
installed vigil, and `vigil status -v` lists, one line per folder, launchers an older vigil wrote (see "Notes that
stop a run, and notes that do not" below). Reading
commands (`status`, `diff`, `--version`) are fine from the checkout, and the tests use a state folder of their own.

The repo is also a Claude Code plugin: one line at session start saying that this Mac's background jobs go through
vigil, a skill (`plugin/skills/vigil/SKILL.md`) on how to give it one instead of writing a launchd plist, a cron
line or a nohup loop by hand, and a guard (`plugin/hooks/guard.sh`, a hook on Bash) that refuses a command loading or
writing a launchd agent (`launchctl load`, a plist copied, written, `plutil`ed or `defaults write`n into
`~/Library/LaunchAgents`) or editing a crontab with that sentence at the moment of the act; reading commands pass, and
`VIGIL_GUARD=off` in a profile's environment turns the guard off for that install (opt-out per install). The guard is a reminder, not a wall: it matches the plain spelling of the command, and a quoted or
variable one passes it; what keeps a session from a hand-made job is the sentence, not the regex. No MCP server, no token, no state. Once per machine (per Claude profile):

```sh
claude plugin marketplace add <path to this repo> && claude plugin install vigil@vigil
```

## The job file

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

| Field | |
|---|---|
| `[job.<name>]` | lowercase letters, digits, `-` and `_`: launchd tells `Feed` from `feed`, the file system does not, and a case rename would leave an agent loaded that vigil no longer sees. `vigil run`, `stop`, `logs` and `once` hold a typed `project/job` to the same rule and refuse anything else ("not a job name") |
| `kind` | `script` or `agent` (see Agent jobs) |
| one schedule | `every` (a duration), `at` (`HH:MM`, or a list of them), `calendar` (a table, or a list of tables, with `minute`, `hour`, `day`, `weekday` 0–7 where 0 and 7 are Sunday, and `month`) or `keepalive = true` |
| `once` | `true` with `at = "YYYY-MM-DD HH:MM"` (local time): a one-off, see below |
| `host`, `owner`, `why` | required; `why` at most 300 characters (it goes into the prompt whole); `owner`, like `role`, `profile` and `model`, a name of 1 to 80 letters, digits and `: / _ . @ -` (`role:ann/team/owner`), not a sentence. The owner is free text: the board's Tell button appears only when it is an AXOS address (`role:`, `human:` or `session:`) and the `axos` command is installed; `vigil apply` warns when an AXOS owner address does not resolve from the job's folder |
| `run` | a string (split like a shell would split it), or a list. No shell runs it: a pipe, `&&` or `$(...)` goes in a script file. A bare program name (`python3`, `bun`) is looked up once, at apply, on the PATH a job runs with (`~/.local/bin`, then Homebrew and the system folders), and the spec records its full path; a name not found there refuses at apply. A job recorded before 0.7.13 with a bare name still runs, looked up as before; `vigil status` names it until the tick or `vigil apply` records the path. The same holds for `precheck`. |
| `protected` | `true` when the job reads macOS-protected data (the Calendar, Mail or Messages databases, Desktop, Documents, Downloads, …): it then runs on vigil's granted interpreter, the one program you allow once under System Settings > Privacy & Security (see "macOS privacy grants"). Refused for an agent job: vigil never starts a Claude session on the granted interpreter. Shown on the apply line as PROTECTED DATA. The mark says which job the grant is for; it keeps nothing from the folder's other jobs, since any job can start the granted interpreter itself. |
| `own_identity` | `true` gives a script job an app of its own, `vigil-<project>-<job>.app` (`org.vigil.jobs.<project>.<job>`), so a macOS privacy dialog names the job instead of "vigil jobs" (see "The vigil jobs app"). Built by `vigil apply`, removed with the job; refused for an agent job, with `protected = true` and on a job name with `_`. A change of it is shown on the apply screen and asked like a change of what runs: macOS asks again for each kind of access. On Linux it changes nothing. |
| `leaves_running` | `true` on a script job: `vigil stop --with-leftovers` and the job's removal list the processes its runs started and end none of them (see "Ending what a job's runs started"). Default `false`. Refused for an agent job. Shown on the apply screen. |
| `cwd` | the working directory, relative to the job file's root, or absolute (default: the root). An agent job whose `cwd` leaves its repo is a conflict at apply until `--force` says once that it is meant: the session edits and runs there, and `acceptEdits` accepts edits under it unasked. Such a session gets the job's own root as an additional working directory (`--add-dir`; the spec records it as `add_dirs`, the plan and `status -v` show it), because its brief, settings and reports live there and a session that must ask about every read and write in its own repo is half a job. Only the root, nothing else. |
| `timeout` | stops the run's whole process group: SIGTERM, then SIGKILL after 10 s. The heartbeat records `timeout`. |
| retired | `grace`, `env`, `overlap` (and for agent jobs `account`, `channel`, `when_done`) were retired in 0.6.0, and `shell`, `prompt` and `bell` in 0.7.4, and `tell_on_failure` in 0.7.40, because no job used them and they carried most of the security risk; a file that names one is refused with the reason. Late is the timeout plus the interval; a run that finds the previous one going is skipped; a script reads its settings itself; a command with a pipe is a script file; a job's instructions live in a brief file, committed and gated like the job; turn the failure note off for every job with `tell_owner_on_failure = false` in vigil's config. |
| `precheck` | A command (string or list, like `run`) that runs before every scheduled run. The run goes ahead only if it exits 0; otherwise it is recorded as `skipped` with the command's last output line. It gets `VIGIL_LAST_RAN`, the start of the last run that wasn't skipped (`1970-01-01T00:00:00+00:00` before the first, together with `VIGIL_FIRST_RUN=1`), so "only when something changed" is a short script, e.g. one running `test -n "$(git log --since="$VIGIL_LAST_RAN" -- src)"` (a string with `$(...)`, a pipe, `&&`, `;` or `$VAR` is refused: no shell runs it, and as one literal argument such a test would always pass). A manual `vigil run` skips the precheck. Not for keepalive jobs. |
| `priority` | `"background"` (the default) or `"standard"`, for script and agent jobs; anything else is refused. On macOS it is launchd's `ProcessType`: background throttles CPU and disk to the efficiency cores, which is right for timers and feeds; `"standard"` is for a job that builds or computes (a compiler, a test run) and should use the performance cores, where a background job can run about ten times slower. A job without the key keeps its plist byte for byte. Shown on `vigil diff`, the apply screen (a change is a plist change like any other, listed as `priority: ...`) and `vigil status -v` (and `status --json`) when it is standard. On systemd it changes nothing: the units set no priority either way. |
| `run_at_load` | also run when the agent is loaded |
| `restart_delay` | for keepalive jobs: launchd's minimum time between restarts (default 10 s). A keepalive run never ends ok, so a run that lived past its restart delay, and at least a minute, counts as healthy: its end clears the failure streak (a failure then counts as the first), and `status` shows a streak of 0 while such a run is going. |

The job file's root is the folder that holds `vigil/`. It usually is the project's repo, but needn't be: a file kept
elsewhere (for a project whose repo is published whole, say) points `cwd` at the repo. Its project name then comes
from the folder above `vigil/` (or `project = "…"`), and `brief` is relative to that root.

Durations look like `30s`, `5m`, `1h30m` or `2d`.

vigil tells a job's owner on its own when the job keeps failing (or a keepalive job is down), from the jobs board's feed and only over AXOS: a job whose `owner` is an AXOS address (`role:`, `human:` or `session:`) that is not you, with the `axos` command recorded, is your statement of who hears. A drift refusal is told at the first feed that sees it; a job that runs every 30 minutes or oftener after its second failed run in a row; any other job after the feed has seen it failing for 30 minutes (counted in feed runs, so a sleeping Mac never counts). A job gets at most one note per 24 hours; a job still failing after that is told again, and each note says when the next can come. The note names the job, its state, since when and the fixing command where vigil knows one; the job's error output stays on the Mac (`vigil logs <job>`), since it can hold a secret. A late job is never told. Turn it off with `tell_owner_on_failure = false` in the config.

### One-off jobs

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

## Agent jobs

An agent job's run is a Claude Code background session (`claude --bg`). The wrapper:

1. checks that the profile exists and has logged in once;
2. starts the session in the job's folder:
   - under that profile (`CLAUDE_CONFIG_DIR`);
   - with the model and permission mode;
   - with a prompt that names the job and its reason, the AXOS role to claim, and the brief;
3. records the session id in the heartbeat;
4. waits until the session's turn is done, then keeps it open for its linger time (default: none), so a session
   waiting for an answer can still get one;
5. stops the session.

A stopped session keeps its conversation: `claude attach <id>` opens it, and `vigil status -v` shows the id. The run
log ends with the session's last reply.

| Field | |
|---|---|
| `brief` | Required: a path inside the repo. The prompt names the file; the session reads it. |
| `profile` | The profile name. Default: `default`. Choosing by usage left isn't supported yet. |
| `model`, `permission` | Passed through. `permission` is required (`acceptEdits`, `auto`, `plan`, `manual`, `dontAsk`); `auto` (a classifier decides), `bypassPermissions` (nobody does) and `dontAsk` (what the rules allow runs, nothing is asked) are refused unless the local config lists the repo's folder in `trusted_roots` (and the job's `cwd` too, when it is another folder), because a job file is a repo commit and a commit must not act as you without a prompt; consent goes by the folder the machine knows, not by the name a repo gives itself. `model` may not start with a dash. The mode is a floor, not a ceiling: a committed `.claude/settings.json` in the job's folder adds its own allow rules and hooks to any session there once the folder is trusted. vigil reads that file and the folder's `.mcp.json` (servers started at session start) and says so on the apply line ("the folder's own Claude settings add N allow rules and M hooks"; "the folder's .mcp.json starts N MCP servers"), and records, for the folder the session works in and each added folder, one sha over exactly these files: every file under the folder's `.claude/` except `settings.local.json` (settings, skills with their scripts, agents, commands, rules, hook scripts), the folder's `CLAUDE.md`, `CLAUDE.local.md` and `.mcp.json`, of each parent folder up to the filesystem's root its `CLAUDE.md` and `CLAUDE.local.md` (Claude Code loads them from every folder above, also outside a repository), and of each parent up to the repository's top every file under its `.claude/skills/`, `.claude/agents/`, `.claude/commands/` and `.claude/rules/` (Claude Code loads skills and subagents from every folder up to the top; a parent's `.claude/settings.json` and `.mcp.json` it does not read); a parent's file that no commit holds (above the repository's top, or a `CLAUDE.local.md`) is held like the folder's local files: only your `vigil apply` at a terminal records it, the tick waits for that, and while it differs a `bypassPermissions` or `dontAsk` run refuses, and every other mode runs and says "changed since apply (<when>): run `vigil apply` in <dir>"; `CLAUDE.md` files in folders below are not covered, nor any other file a session reads because its brief sends it there; apart from it, `.claude/settings.local.json` (the one at the repository's top, in a worktree the main checkout's, which Claude Code reads and writes even when a session starts in a subfolder, and the folder's own beside it) and each file a hook runs outside those. A change shows as a settings change. A hook, an MCP server, or any settings key not known to be inert (`statusLine`, `env`, `apiKeyHelper`, `otelHeadersHelper`, `enabledPlugins`, … : Claude Code runs a command from more keys than any list of them knows, so the list vigil keeps is of the inert ones, `permissions`, `model`, `theme`, `language` and the like) is a command Claude Code runs without a prompt in any mode, so for consent they count as unattended: the trust question names them ("sets statusLine"), `vigil trust --yes` refuses them, and the tick holds a change in them until a terminal `vigil apply`; a hooks value of a shape vigil cannot read holds too. Any allow rule holds like a hook when it is new or changed, in the project file as in the local one ("allows Bash(git log:*) without a prompt"): a session acts on it without asking, and no list of tools tells a harmless rule from one that runs commands (`Bash(python3:*)`, an MCP tool) or writes outside the folder (`Edit(~/**)`, a shell profile). A run refuses on a changed allow rule in the committed `.claude/settings.json`; a changed `.claude/settings.local.json` (Claude Code writes it at every "always allow") is only left out of the run, which goes on and says so, until a terminal `vigil apply` records it. Hooks in the frontmatter of `.claude/skills/*/SKILL.md` and `.claude/agents/**/*.md`, and shell lines in `.claude/commands/**/*.md` (a line that starts with `!`, or holds the inline form `` !`command` ``), are commands too: counted on the apply line ("the folder's Claude skills, agents and commands: 3 files, 1 hook or shell line"), gated by the commit, and a reason to hold like a hook. `.claude/settings.local.json` and `CLAUDE.local.md` are untracked, so the commit gate cannot see them: vigil reports the first on the apply line ("the folder's local Claude settings add N hooks"), and the tick never records a change to either, in any mode: it leaves the spec as applied and the folder reads `held` ("CLAUDE.local.md changed since apply: run `vigil apply` in <dir>"); an apply off a terminal holds them too, and only `vigil apply` on a terminal records them. A scheduled run (launchd's fire, not a typed `vigil run`) reads committed instructions only, in every mode: when the brief, a `CLAUDE.md` or a `.claude/rules/` file in the repository differs from the recording and the change is not committed, it refuses with the commit that clears it; a commit clears it: the run records what the tick would record quietly for the folder, judged by the tick's own gate and plan, logs "recorded from commit <sha>", and goes on; a change the tick holds for a person (a script a hook runs, wherever it lies and whatever it is named) refuses the run with the tick's reason and the `vigil apply` that clears it, and a refused run records nothing; `vigil status` and the fleet strip judge such a committed change as the run will, cleared, not "next run refused". A typed `vigil run` in an attended mode reads them as they are and its log names what changed; in `auto`, `bypassPermissions` or `dontAsk` it refuses on a changed brief as well. At run time an unattended job also refuses when the folder's `.claude/settings.json` or `.mcp.json` differs from what apply recorded, or when new or changed skills, agents or commands hold a hook or a shell line. A changed `CLAUDE.local.md` (the folder's own, or a `CLAUDE.md` / `CLAUDE.local.md` above the repository's top) refuses a `bypassPermissions` or `dontAsk` run, which reads failed with the reason and the `vigil apply` that clears it (in `vigil status`, the fleet strip and the board); every other mode runs with it, and status and the fleet strip say "CLAUDE.local.md changed since apply (<when>): run `vigil apply` in <dir>" until an apply. In every mode a new or changed `.claude/settings.local.json` is left out (claude starts with `--setting-sources user,project`), so none of its allow rules or env reach a run before an apply. Two drifts let an unattended job run: that one, and new or changed skills, agents or commands without hooks or shell lines run as they are; the run log and the result line name both and the `vigil apply` that approves them, and a run that then fails on a tool the left-out file allows says it may have needed the folder's unapproved local settings. An attended job's log names what appeared. The prompt is the last argument of `claude --bg`, so `ps` shows it to every user of the Mac while the session starts: it holds the job's name, owner, why and brief path, all repo commits, nothing secret. |
| `role` | The AXOS role the session is told to claim. It doesn't force a role that an online session holds. It is a request to the session, not an identity vigil enforces: AXOS records who claimed what. The run record and heartbeat hold the role the session was asked for. Without the AXOS plugin in the profile the session is told nothing about roles, questions or an inbox (the run log says so). |
| (stalled) | A session that Claude lists as working but whose transcript has not grown for 20 minutes (no message, no tool result: held API calls, a stuck shell) is stopped and the run fails with "stalled", instead of sitting until the timeout. Long thinking writes nothing for minutes, so 20 is the floor. A session that ended its turn to wait for its own background task (a shell command moved to the background, a subagent launched async) is not stalled while that task has not reported back: the log says so once, and the timeout is the cap. A session listed as working without a process whose transcript never appears in those 20 minutes fails as "never started". A session Claude lists as idle but still working, whose transcript shows the turn ended with no background task open, is done. A session whose last reply is an API connection error that Claude Code itself wrote (marked as its own API error in the transcript, naming an unreachable server: ENOTFOUND, ECONNREFUSED, ETIMEDOUT and the like; a reply the model wrote never counts, whatever it says) and that has been quiet for a minute since, or whose turn ended on it, is stopped at once and the run fails with "the session could not reach the API (ENOTFOUND)": only the error's code, never the reply's text. |
| (blocked) | A session that sits on a permission prompt or another dialog (Claude lists it as waiting) is stopped after 3 minutes and the run fails with "blocked on a prompt": nobody answers an unattended session, and waiting until the timeout only holds the lock and the allowance. Give the job a permission mode that does not ask, or an allow rule in the folder's own Claude settings. |
| `linger` | How long the session stays open after its turn is done, in case it is waiting for an answer. Default: closed at once, because nobody attaches to an unattended session. The timeout and the linger are wall-clock times, the same the session is told ("stays open until about HH:MM"): a sleep of the Mac eats into them. If it starts working again, vigil waits for that turn too. Answer it with `claude attach <id>`. |
| `max_usage` | A percentage. The run is skipped (state `skipped`, the reason in the log) when the profile's `five_hour` or `seven_day` (all models) window is above it, or the `seven_day_<model>` window of the job's model, which is its `model` or else the `model` in the profile's Claude `settings.json`; with no model known, per-model windows never gate. Other windows (`extra_usage`, a name vigil does not know) are named in the log and passed through, but never gate: their number may mean something else. Without a fresh reading the run goes ahead and says so. |

**The usage gate** reads `<profile dir>/usage/last-usage.json`
(`{"rate_limits": {"<window>": {"used_percentage", "resets_at"}}}`). Before reading, it runs a command that
refreshes that file, under the job's profile: `usage_command` in the local config (below). `VIGIL_USAGE_COMMAND`
overrides it, and an empty value means no refresh. Expired windows don't count. If no reading is
younger than 15 minutes, the run goes ahead and the log says "usage unknown".

**Cost.** Every run of every job appends a record to `runs.jsonl` in its state directory. For an agent run the
record holds:

- the profile and model;
- the session id;
- the tokens (input, output, cache read, cache write, in total and per model), summed from the session's transcript
  and its subagents' transcripts, one count per API message.

Tokens are exact and are the cost figure; a run whose transcript gives no count is recorded with `tokens: null` and a
`tokens_error`, and `vigil cost` then marks the sums as a floor. `vigil cost` adds the records up per job. Records
from before 0.7.4 also carry a `usage_delta` (the profile's usage after the run minus before, an upper bound because
other sessions share the windows); it is read past. `vigil cost` counts only the state directories an installed job
claims (they hold a `spec.json`); `vigil status -v` names the others, which a person removes by hand.

`vigil cost --json` is the contract for anything that shows cost elsewhere. Its shape is `{"schema": 2, "since",
"until", "jobs": [...], "total", "note"}`; a job has `runs`, `skipped`, `failed`, `stopped`, `duration_s`, `work_s`,
`tokens` (input, output, cache_read, cache_write), `tokens_unknown` and `by_model`. Schema 2 (0.7.4) dropped
`usage_delta` and `usage_delta_by_profile`. Run results are `ok`, `failed`, `timeout`, `stopped` and `skipped`. With `--runs`
the JSON also carries `runs`: one row per run in the period (oldest first; a skipped run, which ran nothing, is left out) with `start`, `end`, `trigger`, `result`,
`duration_s`, `work_s`, `turns`, `profile`, `model`, `session_id`, `tokens` and `tokens_unknown`.
`work_s` is the work: an agent run's time to its first done (the linger after it is waiting, not work); a run without
one (a script, a timeout, a record from before 0.5.0) counts its whole duration, and the rows add up to the job's
`work_s`.

The job's folder must be trusted by that profile: run `claude` there once and accept the prompt. Otherwise the run
fails with that reason. What vigil relies on in the Claude CLI is written down in
`docs/claude-background-sessions.md`.

### Kept sessions

An agent job with `keepalive = true` is a kept session: one interactive Claude Code session, with the job's profile,
model, permission mode and folder settings (so its own hooks), that vigil keeps open and that a person joins.

```toml
[job.desk]
kind = "agent"
keepalive = true
brief = "docs/desk.md"
profile = "work"
permission = "acceptEdits"
remote = true                     # optional: also Remote Control (claude.ai and the Claude app)
host = "mac"
owner = "role:ann"
why = "a desk that is always open for the team's questions"
```

- **One conversation.** The first start gives the session its id (`claude --session-id <uuid>`, chosen by vigil and
  kept in the job's state folder) and the prompt; every later start resumes that conversation (`claude --resume
  <uuid>`). The session is named `vigil <project>/<job>`.
- **Held, not watched.** vigil runs it on a terminal of its own (a pseudo-terminal held by the job's wrapper, see
  `src/vigil/holder.py`) and starts it again when it exits, like any keepalive job. vigil never types into it, never
  sends it keys and never reads its screen: what it decides comes from data only, the process's exit and the
  conversation's transcript.
- **Joining it.** `vigil attach <project>/<job>` (a bare `<job>` when only one installed project has that name) joins
  this terminal to the session; Ctrl-\ detaches and leaves it running. A newer attach takes the session over from the
  one before. Only your own user can attach: the socket is `0600` in the job's `0700` state folder and the holder
  checks the connecting process's user. `vigil attach` is the one interface for other programs: it exits 0 on a
  detach, 3 when the session ended while attached, and 1 with one line on stderr when there is no such job, the job
  is not a kept session, or it is not running.
- **One starter.** A vigil-kept session and a terminal app's own sessions must not point at the same session: do not
  `claude --resume` the kept session's id elsewhere, and do not give a terminal app's session this conversation.
  Two programs writing one conversation corrupt it.
- **Failed starts.** A start that exits non-zero, or exits with nothing new in its conversation (an empty start),
  counts as failed; a life longer than the restart delay (at least a minute) clears the count. After five failed or
  empty starts in a row, the next start waits until 30 minutes have passed since the last one (`vigil run` does not
  wait).
- **Its own yes.** A kept session loads only on your yes for that one job, which `vigil apply` on a terminal asks
  before the folder's plan; `remote = true` is a second question of its own. `--yes`, the tick and `vigil trust` never
  give either, also in a trusted folder (one exception: `vigil oncall add --yes` gives the session's yes for the
  on-call job it adds, in `default` or `plan` mode only); removing the job forgets the yes. The yes covers the session
  as it was asked: its mode, profile, brief (the file's content), development channels, Remote Control and wake check.
  A commit that changes any of them, also in a fully trusted folder, leaves the job waiting for your yes on a terminal
  as a new kept session would, and the tick's line names what changed ("its yes covered another session (mode plan →
  manual; its brief changed; ...)"); the installed session keeps running as it was. A run without a recorded yes, or
  whose yes covered another session, does not start.
- `linger` and `max_usage` are refused for a kept session; `remote` is refused for any other job.
- `vigil status --json` marks such a job `"keepalive": true` with `"attach": "vigil attach <project>/<job>"`, and
  gives it a `"kept"` object: `folder`, `host`, `session_id` (its conversation), `transcript`, `state` (`running`,
  `asleep` or `stopped`), `since` and `started_by` (`keepalive`: launchd's restart, `mail`: its wake check,
  `person`: `vigil run`). A prompt waiting with nobody attached is not told apart: vigil never reads a held
  session's terminal.
- `channels = ["SPEC", ...]` loads each as a development channel (`--dangerously-load-development-channels`).
- `sleep_after = "3d"` ends the session cleanly once its transcript has not grown for that long (`0` or no line:
  never). It is then asleep: launchd's restart waits without starting it until a wake. `wake_check = "CMD"` is run by
  the tick, once per distinct command, while the job sleeps (20 s at most, its output is never read): exit 0 means
  messages wait and wakes the job into the same conversation, 1 means none, anything else is an error. A wake needs
  10 minutes since the last one, at most 6 in a day, and the usage below 90%; each check is one line in the job's
  `wake.log`. `vigil run <job>` wakes it at once.

### On-call agents

`vigil oncall add <folder> --name N --brief TEXT` keeps a session on call in a folder of yours without writing
anything into it: the job goes into vigil's own job file `~/.config/vigil/oncall/vigil/jobs.toml` (project `oncall`,
`cwd` your folder), its brief next to it, and the command loads it itself. Your yes to the command is the job's own
yes; Remote Control is not offered. The folder's Claude files still count as for any agent job: a folder whose
settings run commands (hooks, a status line) is held for `--yes`, which then exits 1 with the reason and the
terminal command; on a terminal the command asks. `--mode` is `default`, `plan` or `acceptEdits` (which changes files
in that folder without asking, also while nobody is attached); unattended modes are refused. `--yes` covers `default`
and `plan` only: `acceptEdits` is your yes on a terminal, and `--yes` with it exits 1 and says so. `--channel SPEC`
(repeatable), `--wake-check CMD` and `--sleep-after` (default `3d`) are the fields above. `--print` shows what a yes
keeps and changes nothing; to share a job, move its entry into the repository's `vigil/jobs.toml` by hand. The tick
does not follow vigil's on-call folder.

A wake check is a command the tick runs as you. Off a terminal (`--yes` from a session), `oncall add` keeps one only
when its whole command is one you allowed on a terminal for its folder: `vigil oncall allow [--in <folder>] <program>
[args...]` (or `vigil oncall allow [--in <folder>] -- <program> [args...]`) resolves the program (a path, or a name on
the PATH a job runs with), hashes its file, and records the folder the check runs in (`--in`, the current folder by
default), the path and sha, the exact arguments in order, and the sha of every file among the arguments, in
`trust-records.json` in vigil's config folder. A wake check passes only when it runs in that folder and its argv equals
an allowed one exactly (`python3 -m mailcheck` or `make check` take their code from the folder, so an allow for one
folder covers no other):
allowing `python3 ~/bin/has-mail.py` does not allow `python3 -c ...`, and each command with other arguments needs its
own allow. An allow recorded by the first 0.7.60 builds (the program alone) covers no wake check; `--list` names it
and says to allow the whole command again. Any other wake check is left out, and the job is added without one: it
wakes only by hand (`vigil run`) until `vigil oncall allow <the command>` was run once on a terminal and the job added
again with its wake check; `--print` and the command's last line say so, and the look-back row of an `oncall add
--yes` names the wake command in full. Before every run of such a job's wake check the tick checks the record again,
the arguments included: a changed program or argument file is not run ("the wake program changed since it was allowed:
run `vigil oncall allow <command>` on a terminal"). `vigil oncall allow` refuses off a terminal; `--list` shows the
allowed commands and whether each changed, `--remove <program>` takes every command of a program off and `--remove
'<command>'` that one. On a terminal, without `--yes`, `oncall add` keeps the wake check you read on its screen.

`--channel` is allowed under `--yes` in `default` and `plan` mode: one press off a terminal adds a kept session that
loads those development channels. That yes records how it was given (one press, off a terminal, by `oncall add --yes`,
when, and the channels) in `trust-records.json`, and the look-back names it once, in `vigil status` and on the board
("a kept session added off a terminal by one `vigil oncall add --yes` (default mode, loading development channels
...)"). `--print` names each development channel in full.

## vigil's board in vinea

vigil can show itself on a vinea board; the board feature requires vinea, and the fleet feed also needs the `claude` command. axos and meum are optional: without them the board only loses its Tell and Open in terminal buttons. The board shows what needs a look; the week as a calendar grid (runs to come
at their time with the job's last duration, runs that happened as long as they took, every run that failed or was
skipped; always-on jobs and frequent ones, scheduled under six hours apart or more than six runs on one day, as one
line on top with the week's counts, their ok runs not drawn); every job on this Mac as a
small card (four to a row, a project's cards together: state, last and next run, why when something is wrong; the
same as one table, folded, as the fallback view); and what the runs cost over seven days. The board belongs to the installed vigil on this machine, not
to any repo, so its id names the machine: `<owner>/<machine>/vigil`.

The headline (the board's Summary) speaks only when something waits for you, in state `waiting` and with what to do in
a few words: "1 needs your vigil apply" ("3 folders need your approval: run `vigil apply --all`" when more than
one folder waits for your apply; the attention list still names each folder) (a run refused with a command for you, a job whose next run is refused for a
change since apply or that launchd does not have, a folder the tick holds for your terminal), "1 keepalive down"
(yours), "2 of yours failed last run" (your own jobs, owner `human:<your login name>` or none, whose last run failed
or timed out; they retry on schedule); the line names each. Nothing waiting is state `ok`: a failure of a job a role
or another person owns (its maintainers hear of it) is only the muted figure "others' failing", and a late job, one
held back by usage, a change a commit clears and an older vigil's note are no alarm. The attention list, the cards and
the table keep showing every job. The fleet strip counts the same way. Which refusal waits for you comes from what
vigil records where it refuses, never from a run's error text or a job's output (one of five known kinds; any other value counts as none); a macOS grant, read from the output,
counts for your own jobs only.

```sh
vigil board connect --board ann/mac/vigil     # default id: <user>/<host>/vigil; --every 5m
vigil board connect --ask-to role:ann/shop/lead   # the board takes typed questions; that AXOS address answers on its Answers tab
                                                         # (or set board_ask_to in the config: both boards take it)
vigil board                                   # connected? which board, last feed, and how to open it
vigil board feed                              # push once, by hand
vigil board disconnect                        # remove the feed job; the board stays in vinea
```

"Needs a look", on this board and on the fleet strip, is a list with one item per job or folder that needs a look: what
happened, then whose fix it is ("Yours to fix", "Its owner role:… fixes it", or "Yours, on the terminal: …" when it
waits for your yes), with the exact command where the fix needs a terminal (`cd <folder> && vigil apply`, `vigil trust
<folder>`, `vigil python install`, or `cd <folder> && claude` for a folder Claude has not trusted). An item carries up
to three buttons, never for a guest:

- **Run now** starts the job once, as a fire does (not as a run typed at a terminal: committed instructions only, the
  precheck too). It is not offered, and a press of it is refused, for a job that waits for a yes (launchd does not
  have it, it changed since apply, a run was refused for your apply, trust, interpreter, login or grant, Claude has
  not trusted its folder), for one held for usage, a keepalive, or vigil's own jobs; the item says it needs the
  terminal.
- **Tell <owner>** sends the job's owner the failure over AXOS, as `vigil` (`axos send --name vigil`), with what
  vigil recorded (result, exit, reason, log) and the words "these are vigil's words, not a person's". Only for a
  failing or down job whose owner is an AXOS address, not one of yours.
- **Open in terminal** opens a tab on the Mac in the job's folder running `vigil apply` (`meum tab new`); vigil types
  nothing into it, you answer there. Only for an item that waits for that apply.

A press reaches vigil as a vinea event; the feed reads them at its next run (within five minutes on this board, one on
the fleet strip at its usual interval) and acts on a press only when the list it pressed is vigil's (the feed's record
holds a clean write vigil read back), pressed by an operator, at the revision vigil last wrote (which
proves the list was not rewritten since, not that the reader saw this content). The item id is only a key into what vigil recorded when it wrote the list: the job, folder,
owner and command come from vigil's records, read again at the press, never from the board or the event. Each press
acts once (a cursor, saved before the act); one read more than ten minutes after it was made is not carried out, so a
feed that was down runs none of the presses it missed, and the first feed after connect only sets the cursor. What a
press did shows on its item for an hour ("told role:… (message 12)", "ran 14:02: failed (exit 1)", "not carried out:
…"). The buttons whose command the feed has not recorded at apply (axos, meum) are not offered. vigil keeps one small
file for this, `presses.json` beside the feed's state.

A device signed in to the board as an operator can re-run approved failing jobs, send Tell messages and open terminal
tabs on the Mac, bounded by the press rules above and a spacing of one board run per job within its schedule interval
or ten minutes, whichever is shorter (a run the board started stops with `vigil stop` like any other); sign out
devices you don't use.

After a vigil upgrade, run `vigil board connect` again (same board): the feed job then runs the new version. `vigil apply`
in any project checks the feeds (project `this-mac`, a name no repo may take) like any job's plist, launcher and settings, and lists them as `builtin` when something is to do; it
is never removed by apply, only by `vigil board disconnect`.

`connect` applies the definition shipped with vigil (`src/vigil/board.json`) through the `vinea` command and installs
one job, `this-mac/board-feed`, that pushes the data every five minutes, also through the `vinea` command. vinea's
address and token stay in vinea's own configuration: vigil never reads or holds them. Without the `vinea` command
`connect` refuses with one line, and nothing else changes. Widgets go stale after twice the feed interval plus a
minute, so a grey board means the feed really stopped (the Mac asleep, say). The feed job is installed by `connect`
only: `vigil apply` of any project leaves it alone, and `vigil status` lists it like any job.

## macOS privacy grants

A privacy grant (Full Disk Access, Calendars, …) attaches to the program launchd starts, and only a person in System
Settings can give it. A job's launcher is a script, so that program is its interpreter: by default the one vigil runs
with, which every other uv tool shares, and a grant to it would cover all of them. `vigil python install` copies that
interpreter twice into vigil's state directory and re-signs each copy ad-hoc with an identifier of vigil's own, so
macOS sees two programs that are vigil's and nobody else's:

- plain (`org.vigil.jobs`): every job runs on it, from the app `vigil-jobs.app` (see below); it is never granted anything;
- granted (`org.vigil.jobs.granted`): only a job with `protected = true` runs on it, never an agent job.

```sh
vigil python              # which copies exist, signed as what, and which one to allow
vigil python install      # the two copies; then `vigil apply` in each project (or the tick) rewrites the launchers
vigil python remove       # back to the interpreter vigil runs with, on the next apply; on a terminal only
```

Your one step, once per Mac: add the granted copy under System Settings > Privacy & Security > Full Disk Access
(`vigil python` and `vigil status -v` print its path; the list there shows file names only, so the copies are named
`vigil-granted` and `vigil-plain`, not `python3.12`). The grant survives a reinstall of vigil (the copies live in
vigil's state, not in the tool). What the grant does: macOS lets the granted copy read your protected data, so a
protected job runs where that works, and uv's shared Python, which every uv tool shares, gets nothing. What it does not
do: keep the grant away from your other jobs. `protected = true` versus any other script job is no separation against
a job: any job, and anything else running as you, can start the granted executable itself, or rewrite its tree and the
recorded hash beside it (both live in your state folder). Trusting a folder while the granted copy exists therefore
means its jobs can read your protected data (see the tick below). Both copies start with `-I -S`, so no
`.pth`, `sitecustomize` or `usercustomize` file in their tree runs, and a run refuses a copy whose tree holds one
(naming the file). The granted copy is checked whole: `vigil python install` records one sha over its file list and
bytes beside it (about 0.2 s cold, 0.06 s warm for a Python of 2000 files), and a protected run refuses when any file in
its tree was added, changed or removed (a check against an accident or a careless tool, not against a job of yours), naming `vigil python install`, which copies and records it again; a copy
installed before that record is checked by the names above, and `vigil python` and `vigil status` say to re-install. A run that macOS refused ("Operation not permitted" in its log) fails with the one line that says what to
do, in `vigil status`, on the jobs board and in `vigil logs`.

What runs is what apply saw. The script a job's `run` or `precheck` starts, when it lies inside the job's folder,
gets its sha recorded at apply: the program itself, or the first file after an interpreter or wrapper (`sh tick.sh`,
`python3 feed.py`, `env node --require ./trace.js job.js`). Every other word of the command that is a file of the
folder is recorded too when git tracks it there, a flag's value alike (`job.js` above, `bash --rcfile rc.sh work.sh`,
`--flag=./x.js`): one rule, no list of the flags that take a value. An untracked or ignored file is data the run may
rewrite (`--out report.json`, `--state cache.db`) and is left out; outside a repository only the script is recorded.
The tick gates all recorded files by the commit like the job file. A job recorded by an older vigil is compared on the files its record holds and
gets the others at the next apply. Any job's run refuses when one of them changed since apply: the run fails with the reason, shown in `vigil status`, on the jobs board and the fleet
strip, together with what clears it (commit the change and wait for the tick, or `vigil apply` in the folder). The claude,
vinea and axos commands vigil starts for a job are recorded at apply too, by their path, and not looked up at each run; a
job recorded by an older vigil still looks them up and `vigil status -v` says to re-record it. A protected job runs one recorded file, so its `run` and `precheck` take one form: a file in the job's
folder, or an interpreter (known by its real path's file name, in any case: `python3`, `Python`, `pypy3`, `sh`, …)
followed by plain single-letter flags only (`-I`, `-u`) and then a file in the job's folder. Anything else would decide
what runs where no sha is recorded (a flag with a value, `-c`, `-m`, `env`, `uv`, `nice`, `caffeinate`, `sh -c`) and is
a load error: "a protected job runs one recorded file". A protected job an older vigil recorded without its script's
sha gets it once, without a person, at its first run or tick: only when the folder is a repository and the script is
byte for byte the one at HEAD; `vigil status` then says once "script recorded from the commit <sha>". A script that
differs, or no repository, refuses the run (failed, with the command that records it); a recorded sha is never taken
again this way, only by `vigil apply` or the tick's commit gate. Files the script imports, sources or reads are not covered: a protected job's script should be
self-contained, or its helpers live where only you write.

### The vigil jobs app, own_identity and --around

A privacy dialog for a network volume, Documents, Desktop, Downloads or a removable volume is charged to the program a
job's processes descend from. A bare program shows its file name and no reason, so `vigil python install` also puts
the plain copy's program into an app bundle, `vigil-jobs.app` in vigil's state directory (`org.vigil.jobs`, shown as
"vigil jobs", no Dock icon). Every job that is not protected runs on it. Its Info.plist gives one general reason per
kind of access. The reasons name no job; they point at `vigil status -v --around <time>`. The bundle holds
`Contents/MacOS/vigil-jobs` and `Contents/lib` (hard links to the plain copy's library, so it costs no space) and is
signed ad-hoc as a whole on your Mac. vigil makes no signing identity and no keychain item.

The next `vigil apply` in each project (or the tick) moves the launchers to the bundle. Until then a job keeps starting
`plain/bin/vigil-plain`, which stays where it was. The switch is a new program to macOS: the grants you gave the old
one (to a network volume, say) do not carry over, and macOS asks once again for each kind of access your jobs actually
use. It does not make the dialogs fewer. It makes them say who asks and why.

- `own_identity = true` on a script job gives it an app of its own, `vigil-<project>-<job>.app` with identifier
  `org.vigil.jobs.<project>.<job>`, so a dialog and the list in System Settings name that job. `vigil apply` builds the
  bundle when it writes the job's launcher and removes it with the job (or when the field goes, once the job is not
  running). It is refused for an agent job, together with `protected = true`, and on a job name with `_`. The apply
  screen shows it as OWN IDENTITY, and a change either way is a change that asks: the job becomes another program to
  macOS, and its earlier grants stay with the old one.
- `vigil status --around <time>` (`HH:MM` today, or an ISO time; with `-v` or `--json` too) lists the jobs that were
  running in that minute, from their run records plus the keepalive jobs and kept sessions that are up. Agent jobs are
  marked `[agent]` and kept sessions `[kept session]`: a Claude session reads and searches files, so it is the likelier
  source of a folder prompt. vigil's board and fleet feeds keep no record of a run that went well and are named apart.

## Linux (systemd)

On Linux vigil installs each job as systemd user units, driven by `systemctl --user`; on macOS it stays launchd. The
platform picks the scheduler; the job file, `vigil apply`, `vigil status` and the board are the same on both. A job's
units are `~/.config/systemd/user/vigil-<project>-<job>.service`, plus a `.timer` when it runs on a schedule. Each file
is private (0600), and `vigil apply` runs `daemon-reload`, then `enable --now` on them.

| In the job file | launchd | systemd |
|---|---|---|
| `every = "5m"` | `StartInterval` | timer: `OnActiveSec` and `OnUnitActiveSec` |
| `at`, `calendar` | `StartCalendarInterval` | timer: one `OnCalendar` per entry, `Persistent=true` |
| `keepalive = true`, `restart_delay` | `KeepAlive`, `ThrottleInterval` | service: `Restart=always`, `RestartSec`, enabled at login |
| `run_at_load`, a one-off `once = true` | `RunAtLoad` | the service is enabled at login too |

What differs:

- A calendar time missed while the machine was off runs once when it is back (`Persistent=true`); launchd catches up
  only on a time missed while asleep.
- An interval counts time awake: on systemd a suspended machine does not advance it, on launchd a fire due during
  sleep comes on wake.
- `restart_delay` on systemd is the wait after the job exits; on launchd it is the least time between two starts.
- `priority`: launchd writes `ProcessType=Background` by default and `ProcessType=Standard` for `priority = "standard"`; the units name no priority either way, so on systemd the job runs at normal niceness whichever is set.
- `protected = true` and `vigil python` are macOS's Full Disk Access; on Linux they say "not needed on Linux".
- User units stop when the person's last session ends, and start at the next login, unless lingering is on for the
  account. Turning it on is the person's own step, once: `loginctl enable-linger`. vigil never runs it; `vigil status`
  says when it is off.

The tests use a fake systemctl and a temp unit folder (`VIGIL_SYSTEMCTL`, `VIGIL_SYSTEMD_USER_DIR`).

## Notes that stop a run, and notes that do not

Every note vigil makes about an installed job falls in one of two kinds. Only the first is shown by `vigil status`,
counted on the jobs board's headline and attention list and on the fleet strip; the second is listed by `vigil status -v`,
one line per folder, and the job keeps running as it is.

| Shown (a run stops, is refused, or changes) | Quiet (`-v` only: the job runs as it is) |
|---|---|
| a spec of a shape this vigil does not run ("recorded by another vigil: run `vigil apply` in <folder>"): runs are refused | a launcher an older vigil wrote |
| a folder the job uses moved: runs are refused | a bare program name an older vigil recorded, looked up at each run |
| a recorded program changed since apply: runs are refused until it is recorded (counted for you only where the tick does not apply the folder; there a commit clears it) | a tool path (claude, vinea, axos) an older vigil did not record |
| an agent job's drift: the next run refused, or going ahead without what changed (local settings left out, `CLAUDE.local.md` changed) | vigil's granted interpreter without a recorded hash (`vigil python install`; checked by name meanwhile) |
| an agent job whose folder files an older vigil recorded: they are not compared, a check that is off (its runs go on; not counted) | |
| a launcher edited by hand (something other than vigil wrote what every fire runs) | |
| any note that names a date ("before 1 Dec"): something stops that day | |

`vigil apply --all` records the quiet kinds in every folder at once; in a folder the tick applies, the tick records them
itself (see below).

apply writes the spec's shape (`spec_shape`) into each spec. The wrapper runs every shape from the oldest it can still
read to its own, so upgrading vigil never stops the jobs; a spec without the number counts as the oldest shape when it
holds every field the wrapper reads. The shape rises only when a field changes meaning or type, and the release note of
that version says so.

vigil reads some of Claude Code's own files, which are no public interface: the profile's trust record, its plugin list
and settings, the session listing and the transcripts (all in `claudefiles.py`). When one is there but not of the shape
vigil expects, `vigil status` says "claude: Claude's files changed shape: <which file>". A trust record vigil cannot
read counts as "cannot tell", never as untrusted.

## Applying by itself: the tick

The whole purpose of vigil is to start unattended jobs, so a committed job file in a consented folder should run
without anyone typing apply. `vigil sync on` installs one builtin job, `this-mac/sync`, that runs `vigil sync run`
every five minutes:

```sh
vigil sync on          # install the tick (a launch agent); --every 5m
vigil sync             # the last pass: one line per consented folder with a job file
vigil sync run         # one pass now, by hand
vigil sync off         # remove the tick; the jobs it applied stay installed; on a terminal only
```

What trusting a folder means, plainly (the same words as `vigil trust --help` and `vigil trust -v`):

Consent goes by folder. Once you trust a folder, any commit to it, now and later and by anyone who can commit there (a
collaborator's commit you pull, a session working in the folder), can add or change a job that runs code as you within
five minutes, without a question; a job acts as you with what its mode and the folder's Claude files allow. While
vigil's granted interpreter is installed, such a job can also run with access to your protected data, since any job
can start that interpreter itself. What still waits for your `vigil apply` on a terminal: a job turning protected, an
agent job turning to a mode without prompts, a program vigil cannot record, and what
no commit carries (the local Claude settings, a file a hook runs outside the folder); vigil's own config never arrives
through a folder. New commands in the folder's Claude files, an agent's other profile or model and a new agent job are
applied, and `vigil status` lists them afterwards with what else was unusual; `vigil undo <folder>` stops and holds every job of
the folder.

`vigil trust <folder> --scripts` is narrower: it covers script jobs only. A commit here, by you or by a session, runs
as you outside any session's sandbox, within five minutes. An agent job
waits for your `vigil apply` on a terminal; a script can still start one itself. An unattended agent job needs the
full `vigil trust`. A change that reaches the folder by pull, merge or rebase waits for your `vigil apply` on a terminal,
unless the folder was listed in `follow_pulls` before 0.7.52; `vigil trust --widen` replaces that list.

The question itself is short: one line per job (name, kind, schedule, its `why`), at most three marked lines for what
a yes lets happen without asking (acting without a prompt and on which account, then commands and file writes, then
protected data, then another account or model; reads fold into a stronger line), one line that says what the consent
means from now on, and the question, which names what the yes loads and the risky job. A rule is put in words only
where the words cannot understate it; any other rule is shown as written. After the yes there is one line per job:
loaded, waiting with its reason, or skipped with its reason. `v` at the question, or `-v`, shows every settings file
and rule, the fields, hashes and the config path.

A pass looks in every folder of `trusted_roots` (the machine's config, see below) for `vigil/jobs.toml` and applies
it as `vigil apply` would, without the terminal question. The gate is the commit, defined positively: the job file,
every brief it names and, of an agent job's folders, the files the record covers (every file under the folder's `.claude/` except `settings.local.json` (settings, skills with their scripts, agents, commands, rules, hook scripts), the folder's `CLAUDE.md`, `CLAUDE.local.md` and `.mcp.json`, of each parent folder up to the filesystem's root its `CLAUDE.md` and `CLAUDE.local.md`, and of each parent up to the repository's top every file under its `.claude/skills/`, `.claude/agents/`, `.claude/commands/` and `.claude/rules/` (Claude Code loads skills and subagents from every folder up to the top; a parent's `.claude/settings.json` and `.mcp.json` it does not read)) but the `CLAUDE.local.md` files and the parents' files above the repository's top, which no commit holds (held for your `vigil apply` at a terminal instead), must be in the last commit and identical to it. A file that is not (changed, staged, untracked, or ignored by `.gitignore`, which `git status` would hide), a
symlink (git does not gate its target), and a folder that is not inside a git repository are left alone, and the
pass says so. A folder with no `.git` in it or above it is no repository (an installed tool's own folder): `vigil trust` records the sha of each file the tick would load there (the job file, briefs, the scripts the jobs start from, an agent's folder Claude files), and the tick applies those bytes only; a changed file is held, shown in `vigil sync` and `vigil status`, until `vigil trust` runs again (a folder trusted by a vigil before 0.7.13 has no record and is held the same way); where a `.git` exists and git fails, the folder reads uncommitted ("git failed: …") and nothing is applied. Nothing is forced: a conflict (a launcher edited by hand, a
job installed from another folder, an agent whose session would work outside its repo) leaves the whole folder
untouched, and the folder shows in `vigil sync`, in `vigil status` and under "Needs a look" on the boards until a
person resolves it there with `vigil apply`. A change that waits for your yes holds only its own job where the tick
can tell which job it touches (the job's recorded spec, scripts, brief or Claude files: a job turning protected, an
agent job of a `--scripts` folder, an undone job, a job's untracked local files), and the other jobs' changes are
applied in the same pass; the whole folder waits where it cannot tell (a conflict, a pull where pulls wait, an undone
job that left the file, a job file that does not load, an uncommitted file). Every hold line says how many jobs it
stops: "holds 1 of 3 jobs: demo/bot: ..." or "holds the folder's 3 jobs: ...". Six things a commit alone never loads, because consent by folder never
named them: a job turning `protected = true` (it would run on the Full Disk Access interpreter), an agent job turning
unattended (`auto`, `bypassPermissions` or `dontAsk`, new or changed from an attended mode: the folder's yes may have been given
when no job there acted without a prompt), and a folder's Claude files that run commands (a hook, a settings key not
known to be inert, any allow rule, an MCP server, a hook or shell line in `.claude/skills`, `.claude/agents` or `.claude/commands`) when
they are new or changed, an installed agent job turning `bypassPermissions` from any other mode, `auto` and `dontAsk` included (no check at all stands between it and the act), an installed unattended agent job whose `profile` changes (it would act and spend as another account), and a new or changed `run` or `precheck` that vigil cannot record (anything but a program of the job's folder, or an interpreter with plain flags and then a script of the folder: `sh -c`, `python3 -m mod`, a wrapper such as `env`, or a system program such as `/usr/bin/rsync`); the yes guards how freely a job acts and as which account, and what an agent is told (its brief, its `why`, the folder's `CLAUDE.md`) is the folder's commits, applied by the tick; a `model` change is applied too; the pass reports them as conflicts, and a terminal `vigil apply` without `--yes`, where the
person reads the plan, loads them. The same rule holds everywhere vigil cannot see the person: an apply without a
terminal (a session's Bash tool has none), `vigil apply --yes`, `vigil trust --yes` and `vigil setup --yes` hold them
too, and `--force` resolves conflicts but never stands in for that yes. A job already protected or unattended (and keeping its mode and profile), an installed job whose `run` and `precheck` are unchanged, or Claude files already applied and unchanged, pass. A job
whose `cwd` lies outside its repository (a script's relative `run` resolves there, unseen by the commit gate) is a
conflict on first appearance for script jobs as for agent jobs, lifted once by a terminal `--force`. A hand-typed `vigil apply` keeps its question on a terminal; the
tick is the unattended path. A folder taken out of `trusted_roots` keeps the jobs the tick applied; the pass reports them as
no longer consented until someone applies or removes them by hand.

After an upgrade of vigil, the tick also re-records, without a person, what an older vigil wrote: a launcher, a spec
(a sha cut to 12 characters, a key it did not write) and a bare program name or a tool path it did not record. Only in
a folder that is itself in `trusted_roots` and passes the same gates as above, only when the command, schedule,
profile, permission mode, brief and every recorded program's sha are as recorded (a changed file is drift and holds as
before), only for a record an older vigil wrote (each spec now names the vigil that wrote it; a newer vigil's record
is never rewritten), and a path only when the bare name resolves to one regular file with the PATH the job's run uses,
never the tick's own (otherwise `vigil apply` records it). The launcher is written atomically, nothing is reloaded, a
running job is not touched, and who applied the job stays as it was. The pass reports one line per job: "re-recorded
after the upgrade to <version>: launcher, spec, program path /bin/bash".

What moves: a commit or a pull into a consented folder is at most five minutes from running on this Mac, where it
used to be one `vigil apply` away, and the plan is read in the tick's run log and on the board instead of on a
terminal. Consent stays by folder, exactly as for unattended agent sessions.

Two more things a pass does. A consented folder that is no git repository (an installed tool's own folder, adopted
with `vigil trust`) is applied as the file is, every change reported: the commit gate guards folders many hands write
into, and a tool's own folder is written by the tool the person installed. And when the config names a `code_root`,
a repository directly under it that holds a job file and is not consented is reported as `new` (in `vigil sync`, in
`vigil status --json`, under "Needs a look" on the boards) with the one command that loads it, `vigil trust <folder>`;
it is never loaded on its own: a new folder is the person's word.

### Three kinds of consent

A folder is in one of three states, each a list in the local config (see below), written only by `vigil trust`:

| Consent | Written by | The tick follows the folder's commits for | Not without your `vigil apply` on a terminal |
|---|---|---|---|
| none | | nothing; a folder under `code_root` is reported `new` | everything |
| scripts only (`follow_scripts`) | `vigil trust <folder> --scripts`, or `vigil trust <folder> --yes` off a terminal | script jobs: a script or brief change, the schedule, model and timeout, a new script job whose program is the folder's own, a removed job | every agent job (attended modes wait; an unattended mode is refused with "needs the full `vigil trust`"), a change that arrived by pull, merge or rebase (unless the folder is in `follow_pulls`, an old entry that is still read), and the always-waits list |
| full (`trusted_roots`) | `vigil trust <folder>` on a terminal | script and agent jobs, unattended modes included | the always-waits list |

The always-waits list is the same for both consents and for every apply that cannot see a person (`--yes`, no
terminal): a job turning `protected`, an agent job (or a wake) turning unattended or `bypassPermissions`, an unattended
job's `profile` changing, a folder's Claude files that run commands when new or changed, and a `run` or `precheck`
vigil cannot record (see above). `--scripts` loosens nothing on it.

`vigil trust <folder> --scripts` shows its agent jobs, and its script jobs that wake a session, as waiting for a
look, and its standing lines say that a script can still start a session itself and that pulls and agent jobs
wait. A file with an unattended job is refused up front.
`--yes` (a tool that asked in its own words) may grant `--scripts`, never an agent job. Off a terminal `--yes` grants
nothing wider: `vigil trust <folder> --yes` and `vigil setup --yes --trust <folder>` write the folder to
`follow_scripts`, say "Off a terminal --yes trusts for script jobs only", and refuse a folder with an agent job. Full
trust is only ever written after vigil's own question was answered on a terminal (`vigil trust`, `vigil trust --widen`,
`vigil setup`); a person on a terminal who passes `--yes` gives it without the question.
Every entry vigil writes into `trusted_roots` or `follow_scripts` is recorded in `trust-records.json` in vigil's config folder
(terminal or not, when, by which command; a full-trust entry can only say terminal), never in your config; a folder
trusted before that shows "full trust, how it was given not recorded" in `vigil status -v` (and `trust_unrecorded` in
`--json`) until your next terminal `vigil trust` or `vigil apply` there, and keeps its trust.

**How a change arrived.** In a `--scripts` folder the tick reads `git reflog show HEAD` back to the commit vigil
last recorded for the folder (written at every apply: the tick's, a terminal's, `vigil trust`'s) and sorts each step by
its kind, never by the commit's author field, which anyone can set:

| Reflog kind | Counts as |
|---|---|
| `commit`, `commit (amend)`, `commit (initial)` | a commit made here: followed |
| `pull`, `merge`, `rebase`, `reset`, `checkout`, `cherry-pick`, `commit (merge)`, and any other kind | arrived from elsewhere: waits |
| no recorded commit, or the recorded one no longer in the reflog | arrived from elsewhere: waits |

A change that arrived from elsewhere holds the whole folder, with the folder `held` ("holds the folder's 3 jobs: a
change reached the folder by pull (lib.sh) ...", naming the files `git diff --name-only` lists since the recorded
commit) and the command that loads it, until a terminal `vigil apply`, unless the folder is in `follow_pulls`
(an entry written before 0.7.52 by the `--follow-pulls` flag, which is gone: the entry is still read, nothing writes it
any more, and `vigil trust --widen` replaces it by moving the folder to full trust). The hold is the folder's, changed plan or not, because a pulled
file may be a helper a script sources or imports, which vigil records for no job: every scheduled fire of the folder's
jobs is refused while it lasts, and no apply without a person at a terminal (the tick, `--yes`, `--all`, `vigil trust
--yes`) records the folder's head past the pull. A terminal `vigil apply` or `vigil apply --all` prints the pull with its files and puts it into its y/N question, also when nothing runs new code; on no, nothing is applied and the head stays. A fully trusted folder
does not hold pulls. A commit made here of content fetched from
elsewhere (`git merge --squash` then `git commit`, `git checkout <ref> -- <path>` then a commit, a submodule bump)
counts as made here: the reflog sees a commit. Code that a submodule or a nested repository fetches is not seen as a pull. The reflog check catches an accidental pull; it is no wall against a
session that means to get round it (it can commit the same content itself, or rewrite the reflog). It is a guard
against a pull you did not look at, not against someone working against you on this Mac.

**What consent protects, honestly.** Consent decides which folder's commits may change what runs as you. It does not
stop someone with commit rights there (their commit, once here, is yours), nor a session on this Mac that edits vigil's
files (the config, the state folder). Every record that stands for your yes lies in the config folder (`~/.config/vigil`):
`trusted_roots` in the config, and in `trust-records.json` beside it how each entry was given, each kept session's
yes and its Remote Control yes, the wake commands `vigil oncall allow` allowed, the files `vigil trust` showed for
a folder without a repository, and each stop of a keepalive job (who stopped it: a person or a session, so a
session cannot pass a person's stop off as its own). An older vigil kept the kept yeses, the trust records, the
allowed wake commands and the files `vigil trust` showed in the state folder; the first vigil command after
the upgrade moves them once and deletes the old files, and never reads the state folder for a yes again. `vigil
protect` denies sessions' edits to that folder: with it installed, a session's Edit or Write there, or an obvious
shell write (a redirect, `tee`, `sed -i`), is refused. Without it, the files are yours alone (0600 in a 0700 folder),
which keeps other accounts out but not a session running as you. The state folder (heads, holds, the undo
mark, the applied record, the installed specs) is covered by neither, and holds no record of your yes: a mark
there can hold a job. What it records of the installed state (a spec's recorded program hashes, the tick's last heads)
a session can still rewrite, as it can a launch agent; that is the line `vigil protect` does not draw. A commit by a session, in a folder whose consent
the tick follows, runs outside that session's sandbox: it runs as you, from launchd.

**The applied record.** Each change the tick applies in a `--scripts` or fully trusted folder is one line in
`applied.jsonl` in the tick's state folder: when, the folder, the job, the action, what changed (fields, or old and new
values), the commit, how it arrived (`commit`, `pull`, or `no repository`) with the reflog kinds, and which consent let
it through, and `unusual`: what is worth a look afterwards, in words. A pull that passes is a line of its own (the
files, the commits' authors, the remote without credentials). Unusual is: a program a job starts that the last
recorded commit did not have; a pull that changed a job's program; every pull, with up to three of its files; every
script job the tick loads or changes in a `--scripts` folder ("loaded at commit <sha> in a folder trusted for script jobs
only, without a question": nobody was asked); and what a trusted folder follows that the tick once held (new
commands in Claude files, an agent job's other profile or model, a new agent job). `vigil status` opens with the
look-back, "14 changes applied in 3 folders in the last 24 hours", and lists the unusual ones of the last day not yet
seen, in words. The board shows one line naming the same ones, until a `vigil status` printed them to you on a
terminal (its output too: `vigil status | grep x` does not count), or for a day; a quiet day shows nothing. No push,
no card.

**Undo.** `vigil undo <job>`, on a terminal only, takes the job out of launchd, stops a run that is going, and marks
the job held "undone by the person: <the change>" (the tick's last applied change of that job, from the record). It
touches neither the repository nor the job's files and never runs an older version: the tick does not load the job
again and a fire is refused, until your `vigil apply` in the folder on a terminal lifts it. `vigil status` shows it
on the job's line as "held: undone by you, Sun 14:03". While a job is undone the whole folder waits: the tick cannot tell which jobs a change touches, and an undone job's code
can move to any job (a new job running the script with one more argument, a sibling switched to the script, a job
renamed), so no job of the folder is applied until your `vigil apply` there on a terminal. The history of holds records it as `held_change`, ended by `apply`. A per-job `hold = "always"` (a job the tick never follows) is not built.

`vigil undo <folder>`, on a terminal only, does that for every job installed from the folder, and holds the folder
itself: the tick follows nothing there, not the next commit either, and no job of it fires, until your `vigil apply`
in it on a terminal. Every job, not those of one change: a pulled helper that a script sources changes no job record,
so which jobs a change touched cannot be told.

## Commands

| Command | |
|---|---|
| `vigil setup [--code DIR] [--trust DIR …] [--yes] [--no-plugin]` | once per machine, by the person: takes the folder that holds your repositories from `--code` or `code_root` and asks once on a terminal when neither is set (an empty answer: none; off a terminal it refuses, never guessing a folder), trusts the repositories under it that hold a job file on one yes (each named with its job count and what needs the person's word), turns the tick on, makes vigil's two interpreters, offers the Claude Code plugin on a second yes through Claude Code's own command. Off a terminal it refuses and prints the plan; an installer that collected the yes itself passes `--code`, `--yes` and `--trust <its own folder>`: with `--yes` only the `--trust` folders are trusted (off a terminal for script jobs only, as `vigil trust --yes`; no job marked protected, no Claude files that run commands), and every other repository under the code folder stays `new` in the tick's report, so a cloned stranger's job file never rides on another tool's installer. A second run finds everything done |
| `vigil protect [--claude-settings] [--print \| off]` | by the person, on a terminal, with sudo: writes Claude Code's managed-settings drop-in (`managed-settings.d/vigil.json` under `/Library/Application Support/ClaudeCode` on macOS, `/etc/claude-code` on Linux; `managed-settings.json` itself is never touched) with deny rules for `Edit` and `Write` on `~/.config/vigil/` and the managed folder, plus Bash patterns for the obvious direct writes (a redirect, `tee`, `sed -i`). `--claude-settings` adds `settings.json` and `settings.local.json` of every Claude config folder vigil knows of (`~/.claude` and the folder of each profile an installed job names; a folder no job names is not covered), and asks first: a session that edits these files can give itself a hook or a permission mode, and with this your own sessions can no longer add a permission or hook for you either, you edit those files yourself. Shows the file, asks once, checks the JSON, runs one `sudo` (root's file, mode 644) and reads it back; `--print` shows target and JSON of both variants and the folders the second covers, and changes nothing; `off` removes it. `vigil status` says `protected: vigil's config`, `protected: vigil's config and Claude settings of N folders`, `not protected (vigil protect)` or `changed since vigil wrote it`. A session that helps too much is stopped from editing those files with its edit tools; the Bash patterns stop only the obvious forms, and a session set on breaking it, with a shell as you, can do what you can short of your password. Check that Claude Code merged the drop-in: after `vigil protect`, start a new Claude session and ask it to add a line to `~/.config/vigil/config.toml` with its edit tool. A managed rule should refuse it. If it does not, Claude Code did not load the drop-in folder: run `vigil protect off` and report it |
| `vigil trust <folder> [--scripts] [--yes] [--print]` | the one consent command: reads the folder's job file, asks once with the jobs named and what the yes lets happen without asking (what trusting a folder means and the short screen are described under Applying by itself: the tick; `-v` shows every detail); applies the file now and then writes the folder into `trusted_roots` (an apply that fails outright consents nothing; a conflict is consented and reported until a person resolves it); the tick keeps it current. Also how a tool registers a job it ships: its own folder (no repository needed), the yes collected in the tool's own words (`--print` gives them, off a terminal those of `--scripts`), then `--yes`, which off a terminal gives the narrower consent of `--scripts` (written to `follow_scripts`; a folder with an agent job is refused) and never full trust; on a terminal `--yes` covers script jobs and attended modes; an unattended agent mode, a job marked protected and Claude files that run commands are the person's yes on a terminal. `--yes` is trust in the caller, not consent: vigil cannot tell that the person said yes, only that the program calling it says so, so it covers only what a caller may be trusted with. `--scripts` is the narrower consent, written to `follow_scripts`: the tick follows the folder's commits for script jobs only (see Three kinds of consent) |
| `vigil paths <folder> [--json]` | read-only, for a tool that syncs a folder and wants to hold incoming changes to the files its jobs run: what the folder's job file says its jobs for this machine (`host`) run, as apply would record them. Needs no trust and writes nothing. `--json` prints `folder`, `globs` (`vigil/**`: the job file itself), `paths` (relative to the folder, sorted: each job's program, an agent job's brief, a precheck's program, and the Claude files its session loads: `.claude/` with its settings and hook scripts, `CLAUDE.md`), `outside` (absolute paths of files a job runs that lie outside the folder), `unlisted` (files a script sources or imports are not listed: vigil does not record them), `jobs` and `vigil`. A folder without a job file gives empty lists; a folder that is missing or a job file that does not load gives exit 1 and one line on stderr |
| `vigil init [--print] [--force]` | writes an annotated `vigil/jobs.toml` to start from, or prints it; `--force` overwrites an existing one |
| `vigil diff` | what `apply` would change, with the plist diff. A line gets a WARNING when a relative `run` names a file that doesn't exist, or when an agent job's profile hasn't trusted the folder (run `claude` there once under it). |
| `vigil apply --all [--yes]` | from any folder: every folder with a job installed on this Mac (the folders the installed specs name), each planned as `vigil apply` there would, printed as one plan grouped by folder (a folder with nothing to change is one line, "unchanged"; vigil's own jobs once, in a group of their own), and one question on a terminal, "apply all N folders?". The held kinds hold per folder, as for `vigil apply`. Off a terminal it records only what runs no new code, with `--yes` or without: a folder with an add or an update that runs new code is refused ("run `vigil apply --all` in a terminal tab"), since a session's yes vouches for the folder it stands in, not for every folder; `vigil apply --yes` in one folder stays as it is. On a terminal, `--yes` skips the one question. A folder that refuses (a conflict, a held job, a job file that is gone or does not load, new code off a terminal) is named and skipped; the others apply, and the exit code is 1. |
| `vigil apply [--force] [--yes]` | installs, updates and loads this project's agents, and removes agents whose job left the file. The plan is printed before anything is written or loaded, because a job with `run_at_load`, keepalive or a near one-off time fires as soon as launchd has it (its line says RUNS AT LOAD); on a terminal, an add or an update that changes what runs asks once (`--yes` skips the question; `vigil once` passes it, the entry was typed there). Without a terminal (a session's apply) nothing is asked and such a change is refused unless `--yes` says the person agreed elsewhere, and `vigil once` needs `--yes` too. Off a terminal, `--yes` loads only in a folder of `trusted_roots` or `follow_scripts`, and only what that consent covers (a scripts-only folder: script jobs); in any other folder it refuses with one line: "`vigil trust <folder> --yes` gives scripts-only trust off a terminal; committed script jobs then follow". A job turning protected, an agent turning unattended and Claude files that run commands load only on a terminal without `--yes` (see the tick); a `!` command in Claude Code is not a terminal, and the refusal says to run it in a terminal tab. "On a terminal" means a terminal on stdin and no Claude Code session among the process's ancestors (nor `CLAUDECODE` in its environment), so a session that asks `script` for a pseudo-terminal is still held; a process that leaves both behind passes: a reminder, not a wall. Each line says what will run: the command, and for agent jobs the profile, permission mode (tagged when it bypasses permissions or auto-approves them), and the `why` (it goes into the prompt). The brief is shown with the sha and length recorded at apply; an update shows a changed brief by its sha, and a run or `status -v` says "brief changed since apply" when the file differs from the recorded one (the session reads the file as it is; apply records the change). An update lists every field that changes, so a new command cannot ride unseen on a schedule change, and a schedule, `run_at_load` or `timeout` change asks like a new command, so a weekly job cannot become one every minute unseen. It refuses, unless you pass `--force`: a plist or a launcher that was edited by hand, or a plist that vigil didn't install; a job of the same project name installed from another folder (a second clone, or a borrowed name); a one-off whose time has passed, which would run right away. |
| `vigil once "YYYY-MM-DD HH:MM" …` | adds a one-off job to the job file and applies it (see One-off jobs) |
| `vigil status [--json] [--project P] [--owner O] [-v] [--around TIME]` | every job installed on this machine, with a legend of the states shown (`held` is a job that was due but stayed back because the profile's usage was over its limit; it turns `late` when the interval passes, so a job held day after day shows up, while a precheck skip is `skipped`, nothing to do); `--owner` keeps the jobs whose owner contains the text (`human:ann`, `maintainer`), so "which jobs are mine, and where are they defined" is one command; `-v` adds why, the job file it comes from, why the last run failed or was skipped, session, profile, attach command and last log, and for an agent job whether it is confined to its folder (`no` under bypassPermissions; otherwise `not known`: vigil passes Claude no allowed or denied tools and no folder limit, and does not read the allow and deny rules in the Claude settings that decide it); `--around TIME` lists the jobs running in that minute (see "The vigil jobs app"). TOOK is the work: for an agent job the time to its first done (the linger after it is waiting, not work), for a script the run. |
| `vigil run <job>` | runs a job now, through the same wrapper. A hand run gives a script job the caller's shell environment (a launchd run gets launchd's): what you have exported in that terminal, the script sees |
| `vigil logs <job> [-n N] [--list]` | the latest run's log |
| `vigil --version` | the installed version, and whether this checkout differs. Run from a checkout that is not what runs, it also loads every installed job's file with the checkout's rules and names what the upgrade would refuse, grouped by file, so the reinstall is prepared before any job fails. |
| `vigil fleet connect [--board ID] [--every 5m] [--ask-to ADDRESS]` / `disconnect` / `feed` / `fleet` | the fleet strip: a board in vinea (default `<user>/<host>/fleet`) with the count of open questions for you in AXOS (from `axos asks --json`, when the command is there) and one row per live Claude session of the default profile on this Mac (from `claude agents --json`, the default profile: name in plain characters cut to 40, the folder's last part only, working / waiting / idle, since when, what it waits for, and the `meum tab focus` command that opens its terminal) and the jobs that need a look, as the same "Needs a look" list as on vigil's board, with its buttons. Everything normal is grey; only a waiting session, a question for you or a job for you (as on the jobs board) is coloured, and the headline counts those, in state `waiting`; others' failures are a muted figure. Fed by the builtin job `this-mac/fleet-feed`, installed by `connect` like the jobs board's feed. What leaves the Mac: every five minutes the feed sends each live session's name, folder, state and what it waits for as Claude Code labels it ("permission prompt", "input needed", "dialog open": fixed labels, never a command or a question's words; any other text is not sent), the states of the jobs that are not ok with the commands that fix them, and the count of open questions to the vinea server you run, through the `vinea` command; nothing else, and to nobody else, except what a press of Tell sends the job's owner role over AXOS. A session's folder is sent as its last part only; a folder under your home folder in the reasons a job or folder needs a look is sent as `~/…`, on this board and the jobs board alike. |
| `vigil python [install \| remove]` | vigil's own two interpreters and the app `vigil-jobs.app` the plain one runs in, the programs macOS sees running the jobs (see "macOS privacy grants") |
| `vigil sync [on [--every 5m] \| off \| run]` | the tick that applies committed job files in `trusted_roots` by itself (see above); exit 1 from `run` when a folder has a conflict or does not load |
| `vigil cost [--days N \| --week \| --since DATE] [--project P] [--runs] [--json]` | what the runs cost over the last 7 days (default): runs, skipped and failed runs, time and tokens, of the jobs installed now; `--runs` adds each run with its work, its whole time and its cost. A token figure with `?` is a floor: some agent run gave no count (its transcript was missing or unreadable), and the run is recorded as unknown, never as free. |
| `vigil trust --widen` | on a terminal only; one screen with every `--scripts` folder, its jobs and who can push to it, one question; the yes moves each folder into trusted_roots and out of follow_scripts and follow_pulls |
| `vigil undo <job>` or `vigil undo <folder>` | on a terminal only; a folder (a path) undoes every job installed from it and holds the folder until a terminal `vigil apply` in it. A job: takes the job out of launchd, stops its run and holds it "undone by the person: <change>", so neither the tick nor a fire runs it; the repository is not touched and no older version runs; a terminal `vigil apply` in its folder lifts it (see Three kinds of consent) |
| `vigil stop <job>` | says first, in one line, what it does (`takes shop/x out of launchd until \`vigil start shop/x\`; 3 processes`), then stops the current run and its own process tree (the wrapper's process group; for an agent job also its Claude session). Processes its runs started outside that tree are named (how many, the oldest, the command that ends them), not ended; `--with-leftovers`, on a terminal only, ends them too (see "Ending what a job's runs started"). It signals the heartbeat's pid only while that process started at the recorded time and its command line is an interpreter whose first script argument is exactly this job's launcher (or the `vigil` command given `run` and the job), and passes `claude stop` only a plain session id. A keepalive job is taken out of launchd as well and recorded stopped, `by: person` on a terminal or `by: session` off one, in the record store in vigil's config folder: the tick and every apply without a terminal leave it stopped, and `vigil status` shows it as `stopped by the person since 14:03` (or `by a session`), never failing or late. Off a terminal, its first line points to `vigil restart`. A stopped run counts as neither ok nor failed. |
| `vigil start <job>` | the counterpart of a stop: clears it and loads the installed job again, when its launch agent and launcher are the ones vigil recorded (it grants nothing new). Off a terminal it clears only a stop a session made; a person's stop names the terminal command. A job file changed since the apply is named, and `vigil apply` records it. A terminal `vigil apply` in the folder ends a stop too. |
| `vigil restart <job>` | a keepalive job onto its installed code again: ends its run's own process tree only, leaves the job installed and loaded, and launchd starts it within its restart delay. Off a terminal too, wherever the installed job is the one vigil recorded; an edited launch agent or launcher is refused and `vigil apply` named. |
| `vigil attach <project>/<job>` | joins a kept session (an agent job with `keepalive = true`) on this terminal; Ctrl-\ detaches and leaves it running. Exit 0 on a detach, 3 when the session ended, 1 with one line on stderr when there is no such job, it is not a kept session, or it is not running (see Kept sessions) |
| `vigil oncall add <folder> --name N --brief TEXT [--channel SPEC]... [--wake-check CMD] [--mode default\|plan\|acceptEdits] [--profile P] [--sleep-after 3d] [--print \| --yes]` | keeps a session on call in the folder from vigil's own job file and loads it; writes nothing into the folder (see On-call agents). Exit 1 with one stderr line when it may not load without a terminal (`--yes` covers `default` and `plan` only) |
| `vigil oncall list [--json]` | the on-call sessions, their folder and state |
| `vigil oncall remove <name>` | unloads an on-call session and deletes its job and brief, without a question |
| `vigil oncall allow [--in <folder>] <program> [args...] \| --list [--json] \| --remove <program or command>` | on a terminal only: lets an on-call wake check added off a terminal run exactly this command in this folder (the folder, path, sha, the arguments in order and the sha of each file among them recorded) while those files stay unchanged; `--list` and `--remove` work anywhere |
| `vigil board [connect \| disconnect \| feed]` | vigil's own board in vinea (see above) |

You can name a job `<job>` inside its project's directory, or `<project>/<job>` from anywhere.

### States

| State | Meaning |
|---|---|
| `running` | a run is going now |
| `ok` | the last run succeeded and the next one isn't overdue |
| `failing` | the last run failed or timed out, or its wrapper died mid-run |
| `late` | no run finished within the interval plus the job's timeout and a margin (a tenth of the interval, at least a minute), or within the timeout plus 5 minutes after the last calendar time |
| `stopped` | the last run was stopped with `vigil stop`, and the next one isn't overdue |
| `skipped` | the last run was skipped by its precheck or by the usage gate |
| `held` | due, but the profile's usage was over the job's limit (it turns `late` when the interval passes); or the sync tick, whose last pass found a folder with a job file that waits for your consent (`vigil sync` names it, `vigil trust` loads it) |
| `waiting` | installed, and it hasn't run yet but isn't overdue either |
| `done` | a one-off job that has had its run |
| `down` | a keepalive job that isn't running |
| `unloaded` | the spec is installed, but launchd doesn't have the agent loaded |
| `unknown` | launchctl gave no listing, so whether launchd has it can't be said (not a login session, or launchctl not on PATH) |
| `unreadable` | its `spec.json` can't be read by this version, or is not this job's (its label is not `vigil.<project>.<job>`; `-v` says why); nothing runs it, and apply never unloads or removes what it names; the other jobs are unaffected |

`vigil status --json` is the one source for anything that shows jobs elsewhere: a board feeder, a sidebar. Its shape
is `{"schema": 1, "host", "generated_at", "launchctl": "ok" | "unavailable", "jobs": [...], "sync": {"on", "report"}, "holds": {...}}`,
every job row with every field (see `_FIELDS` in `src/vigil/status.py`; `interpreter` names the program macOS sees
running the job, the one to grant folder or disk access to), and the states above are the whole vocabulary. `sync`
is the tick: whether it is on, and its last pass (`report`, one entry per consented folder with a job file).
The human table `vigil status` prints is for people and is not to be parsed: its columns may change. `runs.jsonl`
in a job's state folder is vigil's own record, not a contract: its fields change between versions, and other tools
should read `vigil cost --json` instead.

### Processes earlier runs left running

A script run's program may start a child that leaves the run's process group (`setsid`, a daemonizing tool): when the
run ends or its keepalive job restarts, the child keeps running, out of reach of the group kill at a timeout. `vigil
status` names such processes, read only; it never ends one (`vigil stop` does, below). Every process a script run starts
inherits the run's marker in its environment: `VIGIL_PROJECT` and `VIGIL_JOB` name the job, `VIGIL_RUN`
(`<project>/<job>/<the run's log name>`) the run. One `ps -E` per status call lists the environment of your own
processes; a marked process that is not in the current run's process group is a leftover. `vigil status` gives a job
with processes from earlier runs one line (`leftovers: shop/x: 3 processes from earlier runs still running (oldest
4h19m)`), `-v` lists each one (pid, age, the command, and "left job's group" or "outlived its run (run ended HH:MM)";
a process a precheck or wake check started counts once it is older than such a check can run), and `--json` carries
a `leftovers` list per script job and a top-level `leftovers: {"known", "why"}`. The command comes from a second ps
without `-E`, so no other variable of the process (a token) is read into the output. Limits: a process that clears or
replaces its environment carries no marker; macOS hides the environment of its own programs (`/bin/sh`, `zsh`,
`bash`, `sleep`) from `ps`, so a leftover that is one of them shows only through a child that is not; an agent job's
session carries no marker (its environment is the profile daemon's), so its `leftovers` is null; a run from before
`VIGIL_RUN` is matched to a run by its start time; on Linux vigil does not look. When `ps` shows no environment at
all, `-v` says the leftovers are not known rather than guessing.

### Ending what a job's runs started

`vigil stop <job> --with-leftovers`, typed on a terminal, also ends the processes the job's runs started that are
still running outside the run's own process group. A plain `vigil stop`, and an apply or the tick that removes a job,
end the run's own tree only and name the rest: how many, the oldest, and the command that ends them (the job's log
lists them by pid). Off a terminal `--with-leftovers` is refused: a session that stopped a job to restart it once
ended wanted detached workers with it, and `vigil restart` is the command for that. A process is the job's when it carries the
job's marker (above), runs as you, and started no earlier than the run its marker names, by vigil's run records (one
without `VIGIL_RUN`, from an older vigil or a precheck: no earlier than the job's earliest recorded run); a marker
naming a run no record knows counts for nothing. Each gets SIGTERM; after 10 s each that still runs with the same pid
and the same start time gets SIGKILL. Never by name or pattern. On a terminal, with `--with-leftovers`, when there is more than the job's own
process, the stop first says what it ends (`shop/x: ends 13 processes: 1 its run's own, 12 started by it`) and the
limit, then ends them without a question; the job's log gets a file `<time>-stop.log` with the same lines and one
line per process (pid, start, command, signal, outcome); a removal by the tick writes one that lists what it left. An apply that replaces a
job ends nothing more than before and says what keeps running ("3 processes from its earlier run keep running;
`vigil stop shop/x --with-leftovers` on a terminal ends them"); launchd restarting a keepalive job's program ends nothing. A script job with
`leaves_running = true` has its processes listed, never ended. `vigil status` shows a script job with more than one
live process with the count (`running, 13 processes`; `--json`: `processes`). Limits: processes that hide their
environment (macOS's own programs, such as `sh`, `zsh`, `bash` and `sleep`) are not seen, so such a process outside
the run's group is not ended; and the marker is for listing and ending only, never for a consent, trust or record
decision, since anything running as you can set it. A kept or scheduled Claude session carries no marker today: an
agent job's session gets its profile daemon's environment, not the job's, so the processes a session starts are not
found by its marker, and `vigil stop` ends the session itself, as before, but not what the person asked that session
to start.

## Local config

`~/.config/vigil/config.toml` (or `$VIGIL_CONFIG`, except for `trusted_roots`: consent is read from, and `vigil trust` writes to, the file under your account's home folder as the system records it, whatever `$VIGIL_CONFIG`, `$XDG_CONFIG_HOME` or `$HOME` say; only a test sandbox takes it from `$VIGIL_CONFIG`: `VIGIL_STATE_DIR` outside `~/.local/state`, `VIGIL_LAUNCH_AGENTS_DIR` outside `~/Library`, and `VIGIL_LAUNCHCTL` not `/bin/launchctl`. A path test cannot prove a stand-in does not forward to the real one, so the check that counts is the run's: consent is read at every fire from the config under the account's home, because a launch agent carries no sandbox variable) holds what belongs to this machine rather than to a repo. vigil keeps
it the owner's alone (0600, also a file written by hand, as vigil reads it): it names every consented folder. What
that protects, honestly: `vigil trust` asks a person at a terminal, but the file itself is yours, so any program running
as you, a Claude session with edit rights included, can add a folder to `trusted_roots` without the question. Consent
stops an agent that goes through vigil's commands, not one that edits the file. All of it is optional:

```toml
usage_command       = ["<your usage reader>", "--json"]                   # refreshes <profile dir>/usage/last-usage.json
trusted_roots       = ["<folder of repos you trust>"]                     # folders whose agent jobs may run unattended (auto, bypassPermissions, dontAsk),
                                                                              # and whose committed job files the tick applies by itself (vigil sync on)
follow_scripts      = ["<folder>"]                                    # `vigil trust --scripts`: the tick follows its commits for script jobs only
follow_pulls        = ["<folder>"]                                    # read, no longer written (was `--follow-pulls`): a change that arrived by pull is followed; `vigil trust --widen` replaces it
code_root           = "<folder that holds your repos>"                    # the person's code folder: the tick reports a new repository with a job
                                                                              # file there (never loads it; `vigil trust` does)
board_ask_to        = "role:ann/shop/lead"                                # who answers questions typed on vigil's board and fleet board (`connect` without --ask-to)
tell_owner_on_failure = true                                              # vigil tells a failing job's AXOS owner on its own (default true; false: never)
```

`vigil setup` and `vigil trust` write `trusted_roots`, `follow_scripts` and `code_root`, one line each (`follow_pulls` is only read)
(the three consent lists are read from the account's home like `trusted_roots`), and leave every other line as it
is; a consent list that spans lines is left to your editor.

## Where things live

- `~/Library/LaunchAgents/vigil.<project>.<job>.plist`: the launchd agent, mode 0600 (it names the folder and the command). It starts the job's launcher, `vigil-<project>-<job>` in the state directory, which runs the wrapper. apply writes both and records their shas, so a hand edit of either is a conflict at the next diff; both go when the job is removed. An apply also makes plists from before 0.4.0 private.
- `~/.local/state/vigil/<project>/<job>/` holds:
  - `spec.json`: what apply installed;
  - `heartbeat.json`;
  - `lock`;
  - `logs/`: one file per run, the newest 50 kept;
  - `runs.jsonl`: one record per run (see Cost); the two feed jobs record only the runs that did not end ok;
  - `holds.jsonl`: the history of holds, see below;
  - `launchd.log`: the wrapper's own output.
- `~/.local/state/vigil/this-mac/sync/applied.jsonl`: one line per change the tick applied in a consented folder (see Three kinds of consent); `heads.json` beside it: the commit vigil last recorded per folder, where the reflog reading starts.
- `~/.local/state/vigil/this-mac/board-feed/board.json`: the board definition as applied to vinea.
- `~/.local/state/vigil/this-mac/<board-feed|fleet-feed>/presses.json`: the last press event read, the revision and item keys of the feed's last "Needs a look" list, and what each item's last press did (an hour).

Directories are created 0700 and logs and records 0600, because they hold job output. A running job is identified
by its pid and its start time, so a pid that another process got later is never signalled or shown as running.
`VIGIL_STATE_DIR`, `VIGIL_LAUNCH_AGENTS_DIR` and `VIGIL_LAUNCHCTL` override these locations, for tests.

### The history of holds

A hold is a stretch in which a job stood still waiting for a person: its program, brief or the folder's Claude files
changed since apply, consent for its folder is missing, or a change waits for a terminal `vigil apply`. vigil keeps
the record in `holds.jsonl` in the job's state folder, append-only: one line when the hold opens (`start`, `cause` one
of `program`, `brief`, `folder_files`, `consent`, `held_change`, and the refusal as `detail`) and one when it closes
(`end`, `ended_by` one of `apply`, `tick`, `trust`, `cleared`, and `runs`, the refused runs of the episode, the
deduplicated repeats included). It closes when a `vigil apply`, the tick or `vigil trust` records the job, or at the
first run that is no longer refused for a hold. The tick's own folder holds (a folder held or in `conflict` whole in
the tick's report) are kept the same way in the tick's folder, with a `folder` key on both lines. A job the tick holds
alone while it applies the folder's other jobs is kept in that job's own file with `"by": "tick"` on both lines; a run
of the job's installed version does not close it, only an apply that records the job or a pass that no longer holds it. `vigil status` prints one
line when a hold is open or one closed in the last 7 days ("waited for you: 2 holds open (longest 5d, consent); 7 days:
4 holds, 31h, 212 refused runs"), and "Needs a look" on both boards carries the same words as one item; on a quiet
week neither shows anything. `vigil status --json` has it as `holds`. The record changes nothing about what a run does.

## What vigil defends against, and what it does not

A scheduled run is defended. What starts it, the tools it runs (claude, vinea, axos, meum, git, ps, launchctl) and the
files `vigil apply` installs come from the job PATH and the install places, and from what the person approved. They
never come from the environment of whoever last typed a command. A command the person types is not defended against an
environment their own shell set: an allowed `.envrc`, a mise file, or an `env` block in their settings. Whoever can set
that already runs code as the person, so vigil adds no protection there. The `VIGIL_*` variables that choose a tool or
a stand-in count only inside a test sandbox (`config.sandboxed()`), so they cannot carry such a choice into a scheduled
run either. A security read lists a case of the typed-command kind as known. It is a finding only when it reaches a
scheduled run or what apply installs.

## Tests

```sh
PYTHONPATH=src python3 -m unittest -v tests/test_vigil.py
```

The tests replace launchctl and systemctl with fakes that record calls, so nothing gets installed.

## Not yet

In this order: what only vigil does comes first, sessions on a timer after.

- A daily look-back: one note on what ran, failed, stopped or waited for you.
- A skip reason for each run that did not happen (asleep, still running, held), and one catch-up after sleep.
- Reading Claude's own report of a session's state where it gives one (docs/design/claude-state.md).
- A reviewable list of what each job may do without asking, revocable per job.
- Choosing the account with the most usage left.
