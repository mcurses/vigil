# No fallback to the approved script

Decided 2026-11-29: when a script job's program changed since a person approved it, vigil refuses the run until the
next `vigil apply`. It does not run the approved version instead. What it does is make the wait loud: the board,
`vigil status` and the job's owner hear at the first refused run that the job is stopped, what changed and the one
command.

## The question

vigil exists so jobs run. A job that stops because its script changed and nobody approved it yet is a failure of the
product. We asked whether vigil could keep running the bytes the person approved while the change waits.

## Three ways that were weighed

- (a) At apply, copy the recorded program files into vigil's state folder, and run the copy.
- (b) At apply, keep a git worktree of the folder at the approved commit, and run there with the cwd inside it.
- (b2) The same worktree, with the cwd left at the real folder.

## What a count over real jobs showed

The count covered twelve script jobs on one Mac. It used read-only reads of their specs and scripts, with file:line
evidence for each claim.

| Way | runs right | runs wrong | vigil can tell beforehand which |
|---|---|---|---|
| (a) copy the programs | 0 | 12 | 1 |
| (b) worktree, cwd inside | 4 | 8 | 10 |
| (b2) worktree, cwd real | 4 | 8 | 10 |

- **Why (a) fails everywhere.** Every entry script imports or reads files beside it by its own path (`__file__`,
  `BASH_SOURCE`, `import.meta.dir`, relative imports).
- **Why (b) and (b2) never differ.** No program finds its files through the cwd. Both ways also need vigil to rewrite
  the program path in argv into the snapshot.
- **Jobs that edit tracked files.** Six jobs edit tracked runtime files in their own folder (cursors, logs, recorded
  decisions). A snapshot resets that state or writes it in the wrong place. A dirty tree shows these.
- **Jobs a clean tree hides.** Two jobs have a clean tree but keep their state in gitignored files beside the code. A
  snapshot silently loses that state; one of them would skip pending input. "Ignored files present" cannot single
  these out, because three safe jobs also hold ignored files they never read.
- **A job that manages its own checkout.** One job manages its own checkout's git state, so from a snapshot it would
  operate on the snapshot.
- **Code beyond the recorded set.** Some code outside the recorded set still runs live from any snapshot: a symlinked
  argv[0], or a command found on PATH.

## Why no fallback

A job that runs wrongly is worse than one that is refused. The condition was that vigil falls back only where it can
show beforehand that the run is exactly the approved state. That holds for at most two of twelve jobs, and even there
the check has a known hole. The jobs it would serve are the read-only ones, and those rarely change unapproved.

## Open

Today only the recorded program files are hashed, and files beside them already run unapproved. Should a committed
script change in an applied folder therefore count as approved for script jobs? That removes a person's yes, so it is
the person's decision, not vigil's.
