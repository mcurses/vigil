# vigil's board in vinea

Back to the [README](../README.md).

vigil can show itself on a vinea board.

## What it needs

- The board feature requires vinea. The fleet feed also needs the `claude` command.
- axos and meum are optional. Without them the board only loses its Tell and Open in terminal buttons.

## What the board shows

- What needs a look.
- The week as a calendar grid:
  - runs to come, at their time with the job's last duration;
  - runs that happened, as long as they took;
  - every run that failed or was skipped;
  - always-on jobs and frequent ones (scheduled under six hours apart, or more than six runs on one day) as one line on top with the week's counts, their ok runs not drawn.
- Every job on this Mac as a small card: four to a row, a project's cards together, with state, last and next run, and why when something is wrong. The same as one table, folded, is the fallback view.
- What the runs cost over seven days.

The board belongs to the installed vigil on this machine, not to any repo, so its id names the machine:
`<owner>/<machine>/vigil`.

## The headline

The headline (the board's Summary) speaks only when something waits for you. Its state is then `waiting`, with what to do in a few words, and the line names each:

- "1 needs your vigil apply". This counts a run refused with a command for you, a job whose next run is refused for a change since apply or that launchd does not have, and a folder the tick holds for your terminal. When more than one folder waits for your apply it reads "3 folders need your approval: run `vigil apply --all`"; the attention list still names each folder.
- "1 keepalive down" (yours).
- "2 of yours failed last run": your own jobs (owner `human:<your login name>` or none) whose last run failed or timed out. They retry on schedule.

Nothing waiting is state `ok`.

- A failure of a job a role or another person owns (its maintainers hear of it) is only the muted figure "others' failing".
- A late job, one held back by usage, a change a commit clears and an older vigil's note are no alarm.
- The attention list, the cards and the table keep showing every job.
- The fleet strip counts the same way.
- Which refusal waits for you comes from what vigil records where it refuses, never from a run's error text or a job's output (one of five known kinds; any other value counts as none).
- A macOS grant, read from the output, counts for your own jobs only.

## Commands

```sh
vigil board connect --board ann/mac/vigil     # default id: <user>/<host>/vigil; --every 5m
vigil board connect --ask-to role:ann/shop/lead   # the board takes typed questions; that AXOS address answers on its Answers tab
                                                         # (or set board_ask_to in the config: both boards take it)
vigil board                                   # connected? which board, last feed, and how to open it
vigil board feed                              # push once, by hand
vigil board disconnect                        # remove the feed job; the board stays in vinea
```

## Needs a look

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

## Presses

- A press reaches vigil as a vinea event; the feed reads them at its next run (within five minutes on this board, one on the fleet strip at its usual interval) and acts on a press only when the list it pressed is vigil's (the feed's record holds a clean write vigil read back), pressed by an operator, at the revision vigil last wrote (which proves the list was not rewritten since, not that the reader saw this content).
- The item id is only a key into what vigil recorded when it wrote the list: the job, folder, owner and command come from vigil's records, read again at the press, never from the board or the event.
- Each press acts once (a cursor, saved before the act); one read more than ten minutes after it was made is not carried out, so a feed that was down runs none of the presses it missed, and the first feed after connect only sets the cursor.
- What a press did shows on its item for an hour ("told role:… (message 12)", "ran 14:02: failed (exit 1)", "not carried out: …").
- The buttons whose command the feed has not recorded at apply (axos, meum) are not offered. vigil keeps one small file for this, `presses.json` beside the feed's state.

A device signed in to the board as an operator can re-run approved failing jobs, send Tell messages and open terminal
tabs on the Mac, bounded by the press rules above and a spacing of one board run per job within its schedule interval
or ten minutes, whichever is shorter (a run the board started stops with `vigil stop` like any other); sign out
devices you don't use.

## Upgrades and the feed job

After a vigil upgrade, run `vigil board connect` again (same board): the feed job then runs the new version. `vigil apply`
in any project checks the feeds (project `this-mac`, a name no repo may take) like any job's plist, launcher and settings, and lists them as `builtin` when something is to do; it
is never removed by apply, only by `vigil board disconnect`.

- `connect` applies the definition shipped with vigil (`src/vigil/board.json`) through the `vinea` command and installs one job, `this-mac/board-feed`, that pushes the data every five minutes, also through the `vinea` command. vinea's address and token stay in vinea's own configuration: vigil never reads or holds them.
- Without the `vinea` command `connect` refuses with one line, and nothing else changes.
- Widgets go stale after twice the feed interval plus a minute, so a grey board means the feed really stopped (the Mac asleep, say).
- The feed job is installed by `connect` only: `vigil apply` of any project leaves it alone, and `vigil status` lists it like any job.
