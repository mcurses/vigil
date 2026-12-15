# Kept sessions and on-call agents

Back to the [README](../README.md). These are agent jobs that stay open. The fields every agent job has are in
[agent jobs](agent-jobs.md).

## Kept sessions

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
  give either, also in a trusted folder; removing the job forgets the yes. The yes covers the session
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

## On-call agents

`vigil oncall add <folder> --name N --brief TEXT` keeps a session on call in a folder of yours without writing
anything into it.

- The job goes into vigil's own job file `~/.config/vigil/oncall/vigil/jobs.toml` (project `oncall`, `cwd` your folder), its brief next to it, and the command loads it itself.
- Your yes to the command, on a terminal, is the job's own yes. Remote Control is not offered.
- Off a terminal, and with `--yes`, it adds nothing and exits 1 with one line naming the command to type on a terminal.
- `--print` shows what a yes keeps and changes nothing, so a session can show you the words first.
- The folder's Claude files count as for any agent job: the screen names settings that run commands (hooks, a status line).
- `--mode` is `default`, `plan` or `acceptEdits` (which changes files in that folder without asking, also while nobody is attached). Unattended modes are refused.
- `--channel SPEC` (repeatable), `--wake-check CMD` and `--sleep-after` (default `3d`) are the fields above. The screen and `--print` name each development channel and the wake command in full.
- To share a job, move its entry into the repository's `vigil/jobs.toml` by hand. The tick does not follow vigil's on-call folder.

### Allowing a wake check

*From 0.7.62, not yet released.*

A wake check is a command the tick runs as you. `oncall add` keeps the one you read on its screen.

An on-call session that an older vigil added off a terminal (`oncall add --yes`) runs its wake check only when its
whole command is one you allowed on a terminal for its folder:

- `vigil oncall allow [--in <folder>] <program> [args...]` (or `vigil oncall allow [--in <folder>] -- <program> [args...]`) resolves the program (a path, or a name on the PATH a job runs with) and hashes its file.
- It records, in `trust-records.json` in vigil's config folder: the folder the check runs in (`--in`, the current folder by default), the path and sha, the exact arguments in order, and the sha of every file among the arguments.
- A wake check passes only when it runs in that folder and its argv equals an allowed one exactly. `python3 -m mailcheck` or `make check` take their code from the folder, so an allow for one folder covers no other.
- Before every run of such a job's wake check the tick checks the record again, the arguments included. A changed program or argument file is not run ("the wake program changed since it was allowed: run `vigil oncall allow <command>` on a terminal").
- `vigil oncall allow` refuses off a terminal.
- `--list` shows the allowed commands and whether each changed. `--remove <program>` takes every command of a program off, and `--remove '<command>'` that one.
