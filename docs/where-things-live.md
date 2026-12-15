# Where things live

Back to the [README](../README.md).

- `~/Library/LaunchAgents/vigil.<project>.<job>.plist`: the launchd agent, mode 0600 (it names the folder and the command). It starts the job's launcher, `vigil-<project>-<job>` in the state directory, which runs the wrapper. apply writes both and records their shas, so a hand edit of either is a conflict at the next diff; both go when the job is removed. An apply also makes plists from before 0.4.0 private.
- `~/.local/state/vigil/<project>/<job>/` holds:
  - `spec.json`: what apply installed;
  - `heartbeat.json`;
  - `lock`;
  - `logs/`: one file per run, the newest 50 kept;
  - `runs.jsonl`: one record per run (see [Cost](agent-jobs.md#cost)); the two feed jobs record only the runs that did not end ok;
  - `holds.jsonl`: the history of holds, see [The history of holds](#the-history-of-holds);
  - `launchd.log`: the wrapper's own output.
- `~/.local/state/vigil/this-mac/sync/applied.jsonl`: one line per change the tick applied in a consented folder (see [Three kinds of consent](consent-and-the-tick.md#three-kinds-of-consent)); `heads.json` beside it: the commit vigil last recorded per folder, where the reflog reading starts.
- `~/.local/state/vigil/this-mac/board-feed/board.json`: the board definition as applied to vinea.
- `~/.local/state/vigil/this-mac/<board-feed|fleet-feed>/presses.json`: the last press event read, the revision and item keys of the feed's last "Needs a look" list, and what each item's last press did (an hour).

Directories are created 0700 and logs and records 0600, because they hold job output. A running job is identified
by its pid and its start time, so a pid that another process got later is never signalled or shown as running.
`VIGIL_STATE_DIR`, `VIGIL_LAUNCH_AGENTS_DIR` and `VIGIL_LAUNCHCTL` override these locations, for tests.

## The history of holds

- A hold is a stretch in which a job stood still waiting for a person: its program, brief or the folder's Claude files changed since apply, consent for its folder is missing, or a change waits for a terminal `vigil apply`. vigil keeps the record in `holds.jsonl` in the job's state folder, append-only: one line when the hold opens (`start`, `cause` one of `program`, `brief`, `folder_files`, `consent`, `held_change`, and the refusal as `detail`) and one when it closes (`end`, `ended_by` one of `apply`, `tick`, `trust`, `cleared`, and `runs`, the refused runs of the episode, the deduplicated repeats included).
- It closes when a `vigil apply`, the tick or `vigil trust` records the job, or at the first run that is no longer refused for a hold.
- The tick's own folder holds (a folder held or in `conflict` whole in the tick's report) are kept the same way in the tick's folder, with a `folder` key on both lines.
- A job the tick holds alone while it applies the folder's other jobs is kept in that job's own file with `"by": "tick"` on both lines; a run of the job's installed version does not close it, only an apply that records the job or a pass that no longer holds it.
- `vigil status` prints one line when a hold is open or one closed in the last 7 days ("waited for you: 2 holds open (longest 5d, consent); 7 days: 4 holds, 31h, 212 refused runs"), and "Needs a look" on both boards carries the same words as one item; on a quiet week neither shows anything.
- `vigil status --json` has it as `holds`.
- The record changes nothing about what a run does.
