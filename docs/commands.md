# Commands

Back to the [README](../README.md).

You can name a job `<job>` inside its project's directory, or `<project>/<job>` from anywhere.

| Command | What it does |
|---|---|
| `vigil setup [--code DIR] [--trust DIR ...] [--yes] [--no-plugin]` | Once per machine, by the person. [Details](#vigil-setup). |
| `vigil protect [--claude-settings] [--print \| off]` | Denies sessions' edits to vigil's config. [Details](#vigil-protect). |
| `vigil trust <folder> [--scripts] [--yes] [--print]` | The one consent command. [Details](#vigil-trust). |
| `vigil trust --widen` | Moves every `--scripts` folder to full trust, on a terminal only. [Details](#vigil-trust---widen). |
| `vigil paths <folder> [--json]` | Read-only: the files a folder's jobs run. [Details](#vigil-paths). |
| `vigil init [--print] [--force]` | Writes an annotated `vigil/jobs.toml` to start from, or prints it. `--force` overwrites an existing one. |
| `vigil diff` | What `apply` would change, with the plist diff. A line gets a WARNING when a relative `run` names a file that doesn't exist, or when an agent job's profile hasn't trusted the folder (run `claude` there once under it). |
| `vigil apply [--force] [--yes]` | Installs, updates and loads this project's agents, and removes agents whose job left the file. [Details](#vigil-apply). |
| `vigil apply --all [--yes]` | The same for every folder with a job installed on this Mac. [Details](#vigil-apply---all). |
| `vigil once "YYYY-MM-DD HH:MM" ...` | Adds a one-off job to the job file and applies it (see [One-off jobs](job-file.md#one-off-jobs)). |
| `vigil status [--json] [--project P] [--owner O] [-v] [--around TIME]` | Every job installed on this machine. [Details](#vigil-status). |
| `vigil run <job>` | Runs a job now, through the same wrapper. [Details](#vigil-run). |
| `vigil logs <job> [-n N] [--list]` | The latest run's log. |
| `vigil cost [--days N \| --week \| --since DATE] [--project P] [--runs] [--json]` | What the runs cost. [Details](#vigil-cost). |
| `vigil stop <job>` | Stops the current run and its process tree. [Details](#vigil-stop). |
| `vigil start <job>` | The counterpart of a stop. [Details](#vigil-start). |
| `vigil restart <job>` | Puts a keepalive job onto its installed code again. [Details](#vigil-restart). |
| `vigil undo <job>` or `vigil undo <folder>` | On a terminal only: takes a job, or every job of a folder, out and holds it. [Details](#vigil-undo). |
| `vigil attach <project>/<job>` | Joins a kept session on this terminal. Ctrl-\ detaches and leaves it running. Exit 0 on a detach, 3 when the session ended, 1 with one line on stderr when there is no such job, it is not a kept session, or it is not running (see [Kept sessions](kept-sessions.md)). |
| `vigil oncall add <folder> --name N --brief TEXT [--channel SPEC]... [--wake-check CMD] [--mode default\|plan\|acceptEdits] [--profile P] [--sleep-after 3d] [--print \| --yes]` | Keeps a session on call in the folder from vigil's own job file and loads it. Writes nothing into the folder. On a terminal only: off one, and with `--yes`, it exits 1 with one stderr line naming the terminal command (see [On-call agents](kept-sessions.md#on-call-agents)). |
| `vigil oncall list [--json]` | The on-call sessions, their folder and state. |
| `vigil oncall remove <name>` | Unloads an on-call session and deletes its job and brief, without a question. |
| `vigil oncall allow [--in <folder>] <program> [args...] \| --list [--json] \| --remove <program or command>` | On a terminal only: lets an on-call wake check added off a terminal run exactly this command in this folder while those files stay unchanged. `--list` and `--remove` work anywhere (see [Allowing a wake check](kept-sessions.md#allowing-a-wake-check)). |
| `vigil fleet connect [--board ID] [--every 5m] [--ask-to ADDRESS]` / `disconnect` / `feed` / `fleet` | The fleet strip: a board in vinea with your open questions, the live Claude sessions and the jobs that need a look. [Details](#vigil-fleet). |
| `vigil board [connect \| disconnect \| feed]` | vigil's own board in vinea (see [the board](board.md)). |
| `vigil python [install \| remove]` | vigil's own two interpreters and the app `vigil-jobs.app` the plain one runs in, the programs macOS sees running the jobs (see [macOS privacy grants](macos-privacy.md)). |
| `vigil sync [on [--every 5m] \| off \| run]` | The tick that applies committed job files in `trusted_roots` by itself (see [consent and the tick](consent-and-the-tick.md)). Exit 1 from `run` when a folder has a conflict or does not load. |
| `vigil --version` | The installed version, and whether this checkout differs. [Details](#vigil---version). |

## Command details

### vigil setup

- Once per machine, by the person.
- It takes the folder that holds your repositories from `--code` or `code_root`. When neither is set it asks once on a terminal (an empty answer: none). Off a terminal it refuses, never guessing a folder.
- It trusts the repositories under that folder that hold a job file, on one yes. Each is named with its job count and what needs the person's word.
- It turns the tick on, makes vigil's two interpreters, and offers the Claude Code plugin on a second yes through Claude Code's own command.
- Off a terminal it refuses and prints the plan.
- An installer that collected the yes itself passes `--code`, `--yes` and `--trust <its own folder>`:
  - with `--yes`, only the `--trust` folders are trusted: off a terminal for script jobs only, as `vigil trust --yes`, with no job marked protected and no Claude files that run commands;
  - every other repository under the code folder stays `new` in the tick's report, so a cloned stranger's job file never rides on another tool's installer.
- A second run finds everything done.

### vigil protect

By the person, on a terminal, with sudo.

- It writes Claude Code's managed-settings drop-in: `managed-settings.d/vigil.json` under `/Library/Application Support/ClaudeCode` on macOS, `/etc/claude-code` on Linux. `managed-settings.json` itself is never touched.
- The drop-in holds deny rules for `Edit` and `Write` on `~/.config/vigil/` and the managed folder, plus Bash patterns for the obvious direct writes (a redirect, `tee`, `sed -i`).
- `--claude-settings` adds `settings.json` and `settings.local.json` of every Claude config folder vigil knows of (`~/.claude` and the folder of each profile an installed job names; a folder no job names is not covered).
  - It asks first: a session that edits these files can give itself a hook or a permission mode.
  - With it, your own sessions can no longer add a permission or hook for you either. You edit those files yourself.
- It shows the file, asks once, checks the JSON, runs one `sudo` (root's file, mode 644) and reads it back.
- `--print` shows target and JSON of both variants and the folders the second covers, and changes nothing.
- `off` removes it.
- `vigil status` says one of: `protected: vigil's config`, `protected: vigil's config and Claude settings of N folders`, `not protected (vigil protect)` or `changed since vigil wrote it`.

What it stops, honestly:

- A session that helps too much is stopped from editing those files with its edit tools.
- The Bash patterns stop only the obvious forms. A session set on breaking it, with a shell as you, can do what you can short of your password.

Check that Claude Code merged the drop-in:

1. After `vigil protect`, start a new Claude session.
2. Ask it to add a line to `~/.config/vigil/config.toml` with its edit tool.
3. A managed rule should refuse it. If it does not, Claude Code did not load the drop-in folder: run `vigil protect off` and report it.

### vigil trust

The one consent command.

- It reads the folder's job file and asks once, with the jobs named and what the yes lets happen without asking. What trusting a folder means and the short screen are described in [consent and the tick](consent-and-the-tick.md#what-trusting-a-folder-means); `-v` shows every detail.
- It applies the file now, and then writes the folder into `trusted_roots`. An apply that fails outright consents nothing. A conflict is consented and reported until a person resolves it.
- The tick keeps it current.

How a tool registers a job it ships:

- It uses its own folder (no repository needed).
- It collects the yes in its own words (`--print` gives them; off a terminal, those of `--scripts`).
- Then it runs `--yes`.

What `--yes` does:

- Off a terminal it gives the narrower consent of `--scripts`, written to `follow_scripts`. A folder with an agent job is refused. It never gives full trust.
- On a terminal it covers script jobs and attended modes. An unattended agent mode, a job marked protected and Claude files that run commands are the person's yes on a terminal.
- `--yes` is trust in the caller, not consent. vigil cannot tell that the person said yes, only that the program calling it says so. So it covers only what a caller may be trusted with.

`--scripts` is the narrower consent, written to `follow_scripts`: the tick follows the folder's commits for script jobs
only (see [Three kinds of consent](consent-and-the-tick.md#three-kinds-of-consent)).

### vigil trust --widen

- On a terminal only.
- One screen with every `--scripts` folder, its jobs and who can push to it, and one question.
- The yes moves each folder into `trusted_roots` and out of `follow_scripts` and `follow_pulls`.

### vigil paths

Read-only, for a tool that syncs a folder and wants to hold incoming changes to the files its jobs run.

- It says what the folder's job file says its jobs for this machine (`host`) run, as apply would record them.
- It needs no trust and writes nothing.
- `--json` prints:
  - `folder`;
  - `globs` (`vigil/**`: the job file itself);
  - `paths` (relative to the folder, sorted: each job's program, an agent job's brief, a precheck's program, and the Claude files its session loads: `.claude/` with its settings and hook scripts, `CLAUDE.md`);
  - `outside` (absolute paths of files a job runs that lie outside the folder);
  - `unlisted` (files a script sources or imports are not listed: vigil does not record them);
  - `jobs` and `vigil`.
- A folder without a job file gives empty lists.
- A folder that is missing, or a job file that does not load, gives exit 1 and one line on stderr.

### vigil apply

- It installs, updates and loads this project's agents, and removes agents whose job left the file.
- The plan is printed before anything is written or loaded, because a job with `run_at_load`, keepalive or a near one-off time fires as soon as launchd has it (its line says RUNS AT LOAD).

Asking:

- On a terminal, an add or an update that changes what runs asks once. `--yes` skips the question. `vigil once` passes it, because the entry was typed there.
- Without a terminal (a session's apply) nothing is asked, and such a change is refused unless `--yes` says the person agreed elsewhere. `vigil once` needs `--yes` too.
- Off a terminal, `--yes` loads only in a folder of `trusted_roots` or `follow_scripts`, and only what that consent covers (a scripts-only folder: script jobs).
- In any other folder it refuses with one line: "`vigil trust <folder> --yes` gives scripts-only trust off a terminal; committed script jobs then follow".
- A job turning protected, an agent turning unattended and Claude files that run commands load only on a terminal without `--yes` (see [consent and the tick](consent-and-the-tick.md#what-a-pass-does)). A `!` command in Claude Code is not a terminal, and the refusal says to run it in a terminal tab.
- "On a terminal" means a terminal on stdin and no Claude Code session among the process's ancestors (nor `CLAUDECODE` in its environment). So a session that asks `script` for a pseudo-terminal is still held. A process that leaves both behind passes: a reminder, not a wall.

What it shows:

- Each line says what will run: the command, and for agent jobs the profile, the permission mode (tagged when it bypasses permissions or auto-approves them), and the `why` (it goes into the prompt).
- The brief is shown with the sha and length recorded at apply. An update shows a changed brief by its sha. A run or `status -v` says "brief changed since apply" when the file differs from the recorded one (the session reads the file as it is; apply records the change).
- An update lists every field that changes, so a new command cannot ride unseen on a schedule change.
- A schedule, `run_at_load` or `timeout` change asks like a new command, so a weekly job cannot become one every minute unseen.

What it refuses, unless you pass `--force`:

- a plist or a launcher that was edited by hand, or a plist that vigil didn't install;
- a job of the same project name installed from another folder (a second clone, or a borrowed name);
- a one-off whose time has passed, which would run right away.

### vigil apply --all

- It runs from any folder, over every folder with a job installed on this Mac (the folders the installed specs name), each planned as `vigil apply` there would.
- It prints one plan grouped by folder. A folder with nothing to change is one line, "unchanged". vigil's own jobs are once, in a group of their own.
- On a terminal it asks one question, "apply all N folders?". `--yes` skips it.
- The held kinds hold per folder, as for `vigil apply`.
- Off a terminal it records only what runs no new code, with `--yes` or without. A folder with an add or an update that runs new code is refused ("run `vigil apply --all` in a terminal tab"), since a session's yes vouches for the folder it stands in, not for every folder. `vigil apply --yes` in one folder stays as it is.
- A folder that refuses (a conflict, a held job, a job file that is gone or does not load, new code off a terminal) is named and skipped. The others apply, and the exit code is 1.

### vigil status

- It lists every job installed on this machine, with a legend of the states shown (see [States](#states)).
- `held` is a job that was due but stayed back because the profile's usage was over its limit. It turns `late` when the interval passes, so a job held day after day shows up. A precheck skip is `skipped`: nothing to do.
- `--owner` keeps the jobs whose owner contains the text (`human:ann`, `maintainer`), so "which jobs are mine, and where are they defined" is one command.
- `-v` adds why, the job file it comes from, why the last run failed or was skipped, session, profile, attach command and last log.
- For an agent job `-v` also says whether it is confined to its folder: `no` under bypassPermissions, otherwise `not known`. vigil passes Claude no allowed or denied tools and no folder limit, and does not read the allow and deny rules in the Claude settings that decide it.
- `--around TIME` lists the jobs running in that minute (see [The vigil jobs app](macos-privacy.md#the-vigil-jobs-app-own_identity-and---around)).
- TOOK is the work: for an agent job the time to its first done (the linger after it is waiting, not work), for a script the run.

### vigil run

- It runs a job now, through the same wrapper.
- A hand run gives a script job the caller's shell environment (a launchd run gets launchd's): what you have exported in that terminal, the script sees.

### vigil cost

- It shows what the runs cost over the last 7 days (default): runs, skipped and failed runs, time and tokens, of the jobs installed now.
- `--runs` adds each run with its work, its whole time and its cost.
- A token figure with `?` is a floor: some agent run gave no count (its transcript was missing or unreadable), and the run is recorded as unknown, never as free.
- See [Cost](agent-jobs.md#cost) for the record and for `--json`.

### vigil stop

*From 0.7.62, not yet released.*

It says first, in one line, what it does (``takes shop/x out of launchd until `vigil start shop/x`; 3 processes``).

- It stops the current run and its own process tree: the wrapper's process group, and for an agent job also its Claude session.
- Processes its runs started outside that tree are named (how many, the oldest, the command that ends them), not ended. `--with-leftovers`, on a terminal only, ends them too (see [Ending what a job's runs started](#ending-what-a-jobs-runs-started)).
- It signals the heartbeat's pid only while that process started at the recorded time and its command line is an interpreter whose first script argument is exactly this job's launcher (or the `vigil` command given `run` and the job). It passes `claude stop` only a plain session id.
- A keepalive job is taken out of launchd as well and recorded stopped:
  - `by: person` on a terminal, `by: session` off one, in the record store in vigil's config folder;
  - the tick and every apply without a terminal leave it stopped;
  - `vigil status` shows it as `stopped by the person since 14:03` (or `by a session`), never failing or late.
- Off a terminal, its first line points to `vigil restart`.
- A stopped run counts as neither ok nor failed.

### vigil start

*From 0.7.62, not yet released.*

- It is the counterpart of a stop: it clears the stop and loads the installed job again, when its launch agent and launcher are the ones vigil recorded. It grants nothing new.
- Off a terminal it clears only a stop a session made. A person's stop names the terminal command.
- A job file changed since the apply is named, and `vigil apply` records it.
- A terminal `vigil apply` in the folder ends a stop too.

### vigil restart

*From 0.7.62, not yet released.*

- It puts a keepalive job onto its installed code again: it ends the run's own process tree only, leaves the job installed and loaded, and launchd starts it within its restart delay.
- It works off a terminal too, wherever the installed job is the one vigil recorded. An edited launch agent or launcher is refused and `vigil apply` named.

### vigil undo

- On a terminal only.
- `vigil undo <job>` takes the job out of launchd, stops its run and holds it "undone by the person: <change>", so neither the tick nor a fire runs it. The repository is not touched and no older version runs. A terminal `vigil apply` in its folder lifts it (see [Undo](consent-and-the-tick.md#undo)).
- `vigil undo <folder>` (a path) undoes every job installed from the folder and holds the folder until a terminal `vigil apply` in it.

### vigil fleet

The fleet strip is a board in vinea (default id `<user>/<host>/fleet`). It shows:

- the count of open questions for you in AXOS (from `axos asks --json`, when the command is there);
- one row per live Claude session of the default profile on this Mac (from `claude agents --json`): the name in plain characters cut to 40, the folder's last part only, working / waiting / idle, since when, what it waits for, and the `meum tab focus` command that opens its terminal;
- the jobs that need a look, as the same "Needs a look" list as on vigil's board, with its buttons.

Colour and headline:

- Everything normal is grey. Only a waiting session, a question for you or a job for you (as on the jobs board) is coloured.
- The headline counts those, in state `waiting`. Others' failures are a muted figure.

The feed is the builtin job `this-mac/fleet-feed`, installed by `connect` like the jobs board's feed.

What leaves the Mac, every five minutes, through the `vinea` command to the vinea server you run:

- each live session's name, folder, state and what it waits for, as Claude Code labels it ("permission prompt", "input needed", "dialog open": fixed labels, never a command or a question's words; any other text is not sent);
- the states of the jobs that are not ok, with the commands that fix them;
- the count of open questions.

Nothing else leaves, and to nobody else, except what a press of Tell sends the job's owner role over AXOS. A session's
folder is sent as its last part only. A folder under your home folder in the reasons a job or folder needs a look is
sent as `~/...`, on this board and the jobs board alike.

### vigil --version

- It prints the installed version, and whether this checkout differs.
- Run from a checkout that is not what runs, it also loads every installed job's file with the checkout's rules and names what the upgrade would refuse, grouped by file, so the reinstall is prepared before any job fails.

## States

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

- `vigil status --json` is the one source for anything that shows jobs elsewhere: a board feeder, a sidebar.
- Its shape is `{"schema": 1, "host", "generated_at", "launchctl": "ok" | "unavailable", "jobs": [...], "sync": {"on", "report"}, "holds": {...}}`, every job row with every field (see `_FIELDS` in `src/vigil/status.py`; `interpreter` names the program macOS sees running the job, the one to grant folder or disk access to), and the states above are the whole vocabulary.
- `sync` is the tick: whether it is on, and its last pass (`report`, one entry per consented folder with a job file).
- The human table `vigil status` prints is for people and is not to be parsed: its columns may change.
- `runs.jsonl` in a job's state folder is vigil's own record, not a contract: its fields change between versions, and other tools should read `vigil cost --json` instead.

## Processes earlier runs left running

- A script run's program may start a child that leaves the run's process group (`setsid`, a daemonizing tool): when the run ends or its keepalive job restarts, the child keeps running, out of reach of the group kill at a timeout.
- `vigil status` names such processes, read only; it never ends one (`vigil stop` does, below).
- Every process a script run starts inherits the run's marker in its environment: `VIGIL_PROJECT` and `VIGIL_JOB` name the job, `VIGIL_RUN` (`<project>/<job>/<the run's log name>`) the run.
- One `ps -E` per status call lists the environment of your own processes; a marked process that is not in the current run's process group is a leftover.
- `vigil status` gives a job with processes from earlier runs one line (`leftovers: shop/x: 3 processes from earlier runs still running (oldest 4h19m)`), `-v` lists each one (pid, age, the command, and "left job's group" or "outlived its run (run ended HH:MM)"; a process a precheck or wake check started counts once it is older than such a check can run), and `--json` carries a `leftovers` list per script job and a top-level `leftovers: {"known", "why"}`.
- The command comes from a second ps without `-E`, so no other variable of the process (a token) is read into the output.
- Limits: a process that clears or replaces its environment carries no marker; macOS hides the environment of its own programs (`/bin/sh`, `zsh`, `bash`, `sleep`) from `ps`, so a leftover that is one of them shows only through a child that is not; an agent job's session carries no marker (its environment is the profile daemon's), so its `leftovers` is null; a run from before `VIGIL_RUN` is matched to a run by its start time; on Linux vigil does not look.
- When `ps` shows no environment at all, `-v` says the leftovers are not known rather than guessing.

## Ending what a job's runs started

- `vigil stop <job> --with-leftovers`, typed on a terminal, also ends the processes the job's runs started that are still running outside the run's own process group.
- A plain `vigil stop`, and an apply or the tick that removes a job, end the run's own tree only and name the rest: how many, the oldest, and the command that ends them (the job's log lists them by pid).
- Off a terminal `--with-leftovers` is refused: a session that stopped a job to restart it once ended wanted detached workers with it, and `vigil restart` is the command for that.
- A process is the job's when it carries the job's marker (above), runs as you, and started no earlier than the run its marker names, by vigil's run records (one without `VIGIL_RUN`, from an older vigil or a precheck: no earlier than the job's earliest recorded run); a marker naming a run no record knows counts for nothing.
- Each gets SIGTERM; after 10 s each that still runs with the same pid and the same start time gets SIGKILL.
- Never by name or pattern.
- On a terminal, with `--with-leftovers`, when there is more than the job's own process, the stop first says what it ends (`shop/x: ends 13 processes: 1 its run's own, 12 started by it`) and the limit, then ends them without a question; the job's log gets a file `<time>-stop.log` with the same lines and one line per process (pid, start, command, signal, outcome); a removal by the tick writes one that lists what it left.
- An apply that replaces a job ends nothing more than before and says what keeps running ("3 processes from its earlier run keep running; `vigil stop shop/x --with-leftovers` on a terminal ends them"); launchd restarting a keepalive job's program ends nothing.
- A script job with `leaves_running = true` has its processes listed, never ended.
- `vigil status` shows a script job with more than one live process with the count (`running, 13 processes`; `--json`: `processes`).
- Limits: processes that hide their environment (macOS's own programs, such as `sh`, `zsh`, `bash` and `sleep`) are not seen, so such a process outside the run's group is not ended; and the marker is for listing and ending only, never for a consent, trust or record decision, since anything running as you can set it.
- A kept or scheduled Claude session carries no marker today: an agent job's session gets its profile daemon's environment, not the job's, so the processes a session starts are not found by its marker, and `vigil stop` ends the session itself, as before, but not what the person asked that session to start.
