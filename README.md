<div align="center">
  <img src="assets/icon-1024.png" width="128" alt="">
  <h1>vigil</h1>
  <p><strong>Background jobs for a project, declared once in the repo, run only with your consent, and watched.</strong></p>
</div>

> Part of [Ensemble](https://github.com/mcurses/ensemble), five small tools for working with many coding-agent sessions. vigil works on its own.

> main may be ahead of the last release; releases are the tagged versions (`v<version>`).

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
uv tool install git+https://github.com/mcurses/vigil@v0.7.61   # the last release
```

From a checkout, `uv tool install .` installs what is checked out: check out a release tag first (`git checkout
v0.7.61`), since main may be ahead of the last release. After a version bump: `uv tool install --reinstall .`.

Known limits of 0.7.61: what decides which jobs run is kept in vigil's state folder, which any program running as you
can write; a session running as you that edits it can change what runs without your yes. The next release moves those
records to the config folder that `vigil protect` guards.

Then, once per machine, `vigil setup` (see "Commands"): it trusts the repositories under your code folder that hold a
job file, turns the tick on, makes vigil's two interpreters and offers the plugin, each step saying what it did.

A release is `scripts/release.sh <version>` on a clean main with `docs/releases/<version>.md` committed: it checks those
and reinstalls; `scripts/release.sh <version> --check` checks the version, the notes file and a clean main without installing. Each release is tagged `v<version>`; a
second Mac installs with `uv tool install git+https://github.com/mcurses/vigil@v<version>`.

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
claude plugin marketplace add mcurses/vigil@v0.7.61 && claude plugin install vigil@vigil
```

## The job file

The jobs of a project are listed in `vigil/jobs.toml`. The fields, schedules, one-off jobs and failure notes are in
[docs/job-file.md](docs/job-file.md).

## Agent jobs

An agent job's run is a Claude Code background session. Its fields, the permission rules, the usage gate and the cost
record are in [docs/agent-jobs.md](docs/agent-jobs.md). Kept sessions and on-call agents are in
[docs/kept-sessions.md](docs/kept-sessions.md).

## vigil's board in vinea

vigil can show itself, and the Claude sessions on this Mac, on a vinea board. Needs vinea. See
[docs/board.md](docs/board.md).

## macOS privacy grants

A privacy grant attaches to the program launchd starts. vigil makes two interpreters of its own so that a grant covers
vigil's jobs and nothing else. See [docs/macos-privacy.md](docs/macos-privacy.md).

## Linux (systemd)

On Linux each job is a set of systemd user units. See [docs/linux.md](docs/linux.md).

## Notes that stop a run, and notes that do not

`vigil status` shows the notes that stop, refuse or change a run. `vigil status -v` also lists the quiet ones. See
[docs/notes-that-stop-a-run.md](docs/notes-that-stop-a-run.md).

## Applying by itself: the tick

`vigil sync on` installs a tick that applies the committed job files of consented folders every five minutes. Consent
goes by folder: full trust, scripts-only trust, or none. See
[docs/consent-and-the-tick.md](docs/consent-and-the-tick.md).

## Commands

Every command, with its options and its limits: [docs/commands.md](docs/commands.md).

## Local config

`~/.config/vigil/config.toml` holds what belongs to this machine: consented folders, the code folder, the usage
command. See [docs/config.md](docs/config.md).

## Where things live

Launch agents, state folders, logs and records: [docs/where-things-live.md](docs/where-things-live.md).

## What vigil defends against, and what it does not

A scheduled run, and what `vigil apply` installs, are defended. A command the person types is not defended against
their own shell's environment. See [docs/defends-against.md](docs/defends-against.md).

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

## Licence

MIT. See [LICENSE](LICENSE).
