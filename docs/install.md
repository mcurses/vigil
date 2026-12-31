# Installing vigil

Back to the [README](../README.md). The short install block is there; this page has the rest.

## Requirements

- Python 3.11 or newer.
- No dependencies outside the standard library.

## From a checkout

- `uv tool install .` installs what is checked out. Check out a release tag first (`git checkout v0.7.61.3`), since main may be ahead of the last release.
- After a version bump: `uv tool install --reinstall .`.

## Releases

- A release is `scripts/release.sh <version>` on a clean main with `docs/releases/<version>.md` committed. It checks those and reinstalls.
- `scripts/release.sh <version> --check` checks the version, the notes file and a clean main without installing.
- Each release is tagged `v<version>`.
- A second Mac installs with `uv tool install git+https://github.com/mcurses/vigil@v<version>`.

## What runs: the installed copy

- launchd runs the installed copy, never a checkout, so a `git pull` changes no job until you reinstall.
- `vigil --version` says when the checkout you stand in is not what runs.
- Install jobs with the installed `vigil` only. A launcher imports the vigil that wrote it, so `vigil apply` from a checkout refuses (a launcher from there would run the working tree's uncommitted code at every fire) unless you pass `--from-checkout`.
- The plan and `vigil status -v` name a launcher that imports anything but an installed vigil.
- `vigil status -v` lists, one line per folder, launchers an older vigil wrote (see [Notes that stop a run, and notes that do not](notes-that-stop-a-run.md)).
- Reading commands (`status`, `diff`, `--version`) are fine from the checkout.
- The tests use a state folder of their own.

## Once per machine

`vigil setup` (see [commands](commands.md#vigil-setup)):

- trusts the repositories under your code folder that hold a job file;
- turns the tick on;
- makes vigil's two interpreters;
- offers the plugin;
- says what it did at each step.

## The Claude Code plugin

The repo is also a Claude Code plugin. Install it once per machine (per Claude profile):

```sh
claude plugin marketplace add mcurses/vigil@v0.7.61.3 && claude plugin install vigil@vigil
```

It holds:

- One line at session start, saying that this Mac's background jobs go through vigil.
- A skill (`plugin/skills/vigil/SKILL.md`) on how to give vigil a job instead of writing a launchd plist, a cron line or a nohup loop by hand.
- A guard (`plugin/hooks/guard.sh`, a hook on Bash) that refuses, with that sentence and at the moment of the act:
  - a command loading or writing a launchd agent (`launchctl load`, a plist copied, written, `plutil`ed or `defaults write`n into `~/Library/LaunchAgents`);
  - editing a crontab.

About the guard:

- Reading commands pass.
- `VIGIL_GUARD=off` in a profile's environment turns the guard off for that install (opt-out per install).
- The guard is a reminder, not a wall. It matches the plain spelling of the command, and a quoted or variable one passes it. What keeps a session from a hand-made job is the sentence, not the regex.
- No MCP server, no token, no state.
