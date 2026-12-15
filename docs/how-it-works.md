# How vigil works

Back to the [README](../README.md).

A project lists its jobs in `vigil/jobs.toml`: plain scripts, always-on daemons, and Claude sessions on a timer, in one
file. `vigil apply` turns them into launchd agents on a Mac or systemd user units on Linux.

## What sets vigil apart

- **Consent per folder.** Nothing in a folder runs as you until that folder has a yes vigil recorded. Full trust, and anything that acts without a prompt, is given only on a terminal. Off a terminal (a session's `--yes`), scripts-only trust lets committed script jobs follow. The question names each job, and each thing a job may do without asking.
- **A hold on a changed script.** When code arrives that you did not make (a pull, a merge), the jobs it touches wait, with the files named, until you look.
- **Undo.** `vigil undo <job>` takes a job out and holds its folder until you apply again.
- **Failures reach you.** A job that keeps failing is reported to its owner, at most once a day per job.
- **Plain scripts first.** A shell script needs no agent, no cloud and no app left open.
- **macOS and Linux, one model.** The same job file runs under launchd and systemd.

## The wrapper

Every run goes through one wrapper. It:

- holds a lock so runs don't overlap;
- enforces the timeout on the whole process group;
- writes a log per run;
- keeps a heartbeat file.

`vigil status` then says for each job whether it is ok, failing, running, waiting for you, or **late**. Late means no
run finished within its interval plus a margin. That is how a dead job becomes visible.

## Claude sessions on a timer

Claude sessions on a timer are one kind of job among these. Claude's own desktop and cloud scheduled tasks cover much
of that on their own. vigil adds consent, the hold and the look-back around such sessions, and keeps them next to the
scripts they work with.

## No daemon

vigil has no daemon of its own: launchd or systemd does the scheduling, and vigil does the bookkeeping.
