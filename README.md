<div align="center">
  <img src="assets/readme-icon.png" width="128" alt="vigil's icon">
  <h1>vigil</h1>
  <p><strong>Background jobs for a project, declared once in the repo, run only with your consent, and watched.</strong></p>
</div>

> Part of [Ensemble](https://github.com/mcurses/ensemble), five small tools for working with many coding-agent sessions. vigil works on its own.

> main may be ahead of the last release; releases are the tagged versions (`v<version>`).

## What it does

A project lists its jobs in `vigil/jobs.toml`: plain scripts, always-on daemons, and Claude sessions on a timer. vigil
turns them into launchd agents on a Mac or systemd user units on Linux.

- **Consent per folder.** Nothing in a folder runs as you until that folder has a yes vigil recorded. The question names each job and what it may do without asking.
- **Pulled code and trust.** In a folder trusted for script jobs only (`vigil trust --scripts`), code that arrives by a pull, merge or rebase holds every job of the folder until you run `vigil apply` there. A fully trusted folder applies pulled code at the next tick, within five minutes, except what [always waits](docs/consent-and-the-tick.md#three-kinds-of-consent): trust a folder fully only if you would run what others push to it.
- **Undo.** `vigil undo <job>` takes a job out and holds its folder until you apply again.
- **Failures reach you.** A job that keeps failing is reported to its owner, at most once a day per job.
- **Status.** `vigil status` says for each job whether it is ok, failing, running, waiting for you, or late.

More in [docs/how-it-works.md](docs/how-it-works.md).

## What it does not do

- It has no daemon of its own. launchd or systemd does the scheduling, and vigil does the bookkeeping.
- It does not replace Claude's own desktop and cloud scheduled tasks. They cover much of what a Claude session on a timer needs. vigil adds consent, the hold and the look-back around such sessions, and keeps them next to the scripts they work with.

## Install

Needs macOS or Linux, and Python 3.11 or newer. vigil has no dependencies outside the standard library.

```sh
uv tool install git+https://github.com/mcurses/vigil@v0.7.61.3   # the last release
```

From a checkout, `uv tool install .` installs what is checked out: check out a release tag first (`git checkout
v0.7.61.3`), since main may be ahead of the last release. After a version bump: `uv tool install --reinstall .`.

The Claude Code plugin is optional. Once per machine (per Claude profile):

```sh
claude plugin marketplace add mcurses/vigil@v0.7.61.3 && claude plugin install vigil@vigil
```

Then, once per machine, run `vigil setup` ([what it does](docs/commands.md#vigil-setup)). More on installing, releases
and the plugin: [docs/install.md](docs/install.md).

## First use

A job file in your repo, `vigil/jobs.toml` (`vigil init` writes an annotated one):

```toml
[job.board-feed]
kind    = "script"
run     = "bin/feed.py --once"   # a path relative to the repo becomes absolute
every   = "5m"
host    = "mac"
owner   = "role:ann"
why     = "the shop dashboard stays current"
timeout = "2m"
```

Then, in the repo:

```sh
vigil apply     # shows the plan, asks once on a terminal, installs the job
vigil status    # ok, failing, running, waiting for you, or late
```

Every field is in [docs/job-file.md](docs/job-file.md).

## More

- [The job file](docs/job-file.md): fields, schedules, one-off jobs, failure notes.
- [Agent jobs](docs/agent-jobs.md): Claude sessions as jobs, permission modes, the usage gate, cost.
- [Kept sessions and on-call agents](docs/kept-sessions.md).
- [Commands](docs/commands.md): every command, the job states, leftover processes.
- [Consent and the tick](docs/consent-and-the-tick.md): what trusting a folder means, what always waits for you.
- [Notes that stop a run](docs/notes-that-stop-a-run.md).
- [The board in vinea](docs/board.md).
- [macOS privacy grants](docs/macos-privacy.md) and [Linux (systemd)](docs/linux.md).
- [Local config](docs/config.md) and [where things live](docs/where-things-live.md).
- [What vigil defends against](docs/defends-against.md).
- [How it works](docs/how-it-works.md) and [installing](docs/install.md).
- [What vigil relies on in the Claude CLI](docs/claude-background-sessions.md) and [the consent gate](docs/consent-gate.md).
- [Release notes](docs/releases).

## Status

vigil is at 0.7. Releases are tagged, and each has notes in [docs/releases](docs/releases). Fields have been retired
between releases, and the notes say so.

The docs on main may describe behaviour not yet released; such a section says so in its first line. The docs of the
last release: [v0.7.61.3](https://github.com/mcurses/vigil/tree/v0.7.61.3).

Known limits of 0.7.61.3: what decides which jobs run is kept in vigil's state folder, which any program running as you
can write; a session running as you that edits it can change what runs without your yes. The next release moves those
records to the config folder that `vigil protect` guards.


Not built yet, in this order:

- A daily look-back: one note on what ran, failed, stopped or waited for you.
- A skip reason for each run that did not happen (asleep, still running, held), and one catch-up after sleep.
- Reading Claude's own report of a session's state where it gives one ([docs/design/claude-state.md](docs/design/claude-state.md)).
- A reviewable list of what each job may do without asking, revocable per job.
- Choosing the account with the most usage left.

## Contributing

Report a fault as an issue on GitHub. Contributions come in under the MIT licence. The tests replace launchctl and
systemctl with fakes that record calls, so nothing gets installed:

```sh
PYTHONPATH=src python3 -m unittest -v tests/test_vigil.py
```

## Licence

MIT. See [LICENSE](LICENSE).
