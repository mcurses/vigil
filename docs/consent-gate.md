# The consent gate

*From 0.7.62, not yet released.*

Every command and every tick path that loads, reloads, removes, starts or stops a job, or writes a record that stands
for a yes, asks one function: `vigil.gate.check(act, ...)`. It answers one of two things:

- **a person is at a terminal**: a terminal on stdin, and not inside a Claude Code session (`config.person_at_terminal`;
  a `!` command in Claude Code is not a terminal). `--yes` on a terminal gives that up: the command then counts as
  off a terminal for what only the person's word loads.
- **this record covers it**: a record that a person's terminal made, read from vigil's config folder
  (`~/.config/vigil`, the folder `vigil protect` denies sessions' edits to): `trusted_roots`, a kept session's yes, an
  allowed wake command.

Two narrower grants are made off a terminal by design, and the gate names each one. Scripts-only trust
(`follow_scripts`): `vigil trust --yes` gives it, and `vigil setup --yes --trust <folder>` does the same for its
folders; each record says `terminal: false`, and nothing it covers acts as the person without a prompt. vigil's own
jobs (the tick, the two board feeds, its interpreters) are vigil's code, not a folder's: their commands install them
off a terminal too. Two of them take away what guards or runs the jobs, and are the person's on a terminal: `vigil sync off` and `vigil python
remove`.
`vigil stop` is a brake, and `vigil restart` and `vigil start` bring back only the installed job vigil recorded: they
grant nothing new, so they act off a terminal too, within the limits below. A stop is recorded with who made it
(`by: person` when the gate answered "a person at a terminal", `by: session` otherwise) in the same protected record
store, so a session cannot pass a person's stop off as its own.

No path decides by its own flags. The state folder (`~/.local/state/vigil`) holds nothing that grants: heads, holds,
the undo mark, the applied record. A mark there can only hold a job, never let one through.

Nothing a start compares against is in the state folder either. vigil's own write of a job's spec records, in the same
config record store, the spec's digest and the shas of its launch agent, launcher and programs; `vigil python install`
records the granted interpreter's tree hash there. `vigil start` and `vigil restart` check the spec's digest and the
launch agent's and launcher's shas against that record; a fire (`vigil _run`, and so a kept session's start) and
`vigil run` refuse a spec whose digest differs, so its command, its programs' shas, its brief's sha and its folders'
recorded Claude files are the ones vigil wrote. What only the person's yes loads (protected data, an unattended or
`bypassPermissions` session, another profile, development channels, a run vigil cannot record, Claude files that run
commands) is judged by comparing the job file with the installed spec only when that spec's digest is the store's
record; a spec.json without one, or changed outside vigil, was installed by nobody, and the job file is judged as new.
A write that reads a spec back records it only when the file was the one
recorded; a terminal `vigil apply`, or the tick in a trusted folder, writes a changed one again from the job file.

"Trusted" is a folder in `trusted_roots`; "scripts-only" one in `follow_scripts` (`vigil trust --scripts`, or `vigil
trust --yes` off a terminal); "untrusted" one in neither. "Held" means the plan shows the job and names the person's
command that loads it.

| Command or path | What it changes | On a terminal | Off a terminal, trusted folder | Off a terminal, scripts-only folder | Off a terminal, untrusted folder |
|---|---|---|---|---|---|
| `vigil apply` | loads, reloads, removes the folder's jobs | asks, then applies; lifts `vigil undo` holds and ends a `vigil stop`; `--force` also takes over or removes a job installed from another folder, and points a job outside the repo | applies what the folder's consent covers; new code waits for the tick; held: kept sessions without their yes, undone and stopped jobs; `--force` resolves only what the job file covers (its own recorded job's edited launch agent or launcher, a passed one-off time); a job recorded for another folder (or whose folder the record cannot tell) or a cwd outside the repo refuses the apply, one line naming `vigil apply --force` on a terminal; whose job it is comes from the record store's recorded root, never spec.json: another folder's job is held, a job the store has no record of is held for a terminal | the same, script jobs only; agent jobs held | refused, nothing applied, removals included; names `vigil trust <folder> --yes` |
| `vigil apply --yes` | the same | applies what the folder's consent covers, as off a terminal | as `vigil apply` off a terminal | as `vigil apply` off a terminal | refused, as `vigil apply` off a terminal |
| `vigil apply --all` | every installed folder's jobs | asks once, then applies | per folder: loads, reloads and removes nothing, records only | the same | the folder refused |
| `vigil once` | adds a job to the job file, then `vigil apply` | the typed entry loads; the rest as `vigil apply` | as `vigil apply` | as `vigil apply` | the entry is written; nothing applied |
| `vigil run` | starts a job now | runs as typed (looser instruction check) | runs as a fire does: committed instructions only, its precheck kept | script jobs as a fire does; agent jobs refused, except a kept session its own yes covers | refused, except vigil's own jobs and a kept session its own yes covers |
| `vigil stop` | ends the run's own process tree; a long-lived job also out of launchd and recorded stopped (`by: person` or `by: session`, in the config folder) | says first what it does; stops, recorded `by: person`; names the processes its runs started outside that tree; `--with-leftovers` ends them too | stops, recorded `by: session`, and named once in the look-back of `vigil status` and the board (the job, by a session, when); names what it left; `--with-leftovers` refused; on a keepalive job its first line points to `vigil restart` | the same | the same |
| `vigil start` | clears a stop and loads the installed job, when its launch agent and launcher are the ones vigil recorded | starts any stopped job | only a stop recorded `by: session`; a person's stop is refused with the terminal command; a job file changed since is named, `vigil apply` records it | the same | the same |
| `vigil restart` | ends a keepalive job's run's own process tree; the job stays installed and launchd starts it again | restarts it when the installed job is the one vigil recorded | the same, off a terminal: it grants nothing new; an edited launch agent or launcher refused, `vigil apply` | the same | the same |
| `vigil undo` | holds a job or a folder, unloads it | holds | refused | refused | refused |
| `vigil trust <folder>` | writes `trusted_roots` (a record of the person's yes) | asks, writes full trust, applies | (trusted already) | `--yes` refused: widening is the terminal's | `--yes`: scripts-only trust (named grant); without `--yes` refused |
| `vigil trust --widen` | moves `follow_scripts` folders to `trusted_roots` | asks | refused | refused | refused |
| `vigil setup` | writes `code_root`, trust for the code folder's repositories | asks | `--yes --trust`: nothing new | `--yes --trust`: nothing new | `--yes --trust <folder>`: scripts-only trust (named grant); else nothing trusted |
| `vigil oncall add` | writes the on-call job file, a kept yes, loads the session | asks; records the kept yes (terminal) | refused, with or without `--yes`, in every mode: one line names the command to type on a terminal; `--print` shows what a yes keeps | (the on-call folder is vigil's own) | (the on-call folder is vigil's own) |
| `vigil oncall allow <command>` | records an allowed wake command | records it | refused | refused | refused |
| `vigil oncall allow --remove` | takes an allowed command off | takes it off | takes it off (only narrows) | the same | the same |
| `vigil oncall remove` | unloads an on-call session, drops its yes | removes | only a session whose yes an older vigil recorded off a terminal (`oncall add --yes`) | (the same) | (the same) |
| `vigil board connect`, `vigil board disconnect` | installs, removes vigil's board feed | installs, removes | installs, removes (vigil's own job) | the same | the same |
| `vigil fleet connect`, `vigil fleet disconnect` | installs, removes vigil's fleet feed | installs, removes | installs, removes (vigil's own job) | the same | the same |
| `vigil sync on`, `vigil sync off` | installs, removes the tick | installs, removes | `sync on` installs it (vigil's own job); `sync off` refused, names `vigil sync off` on a terminal | the same | the same |
| `vigil python install`, `vigil python remove` | copies, removes vigil's interpreters | installs, removes | `install` copies them (vigil's own files); `remove` refused, names `vigil python remove` on a terminal | the same | the same |
| `vigil protect` | writes the managed-settings drop-in (sudo) | writes it | refused | refused | refused |
| the tick (`vigil sync run`, the tick's job) | loads, reloads, removes committed jobs | as off a terminal | applies what consent covers; rewrites or removes only a job the record store records from this folder (another folder's, or one without a record, held); never reloads a stopped job; a removal ends no process outside the run's own tree, it names them; held: kept sessions without their yes, undone and stopped jobs, new agent jobs that act unattended | script jobs only | not followed; a folder whose consent went is reported, nothing applied |
| a fire (`vigil _run`) | starts a job's run | (not typed) | runs when the folder's consent holds; a kept session only with its yes record; committed instructions only | the same | the same; consent of an untrusted folder is the person's terminal apply |
| a kept session's start | starts the always-on session | (not typed) | only when its yes record covers the session as it is now | the same | the same |
| a wake check's start | runs a sleeping kept session's wake command | (not typed) | only where its start would run: a spec whose digest is the store's record, the fire's refusals, the kept session's own yes; a session added off a terminal also only when `vigil oncall allow` covers the exact command in its folder | (the same) | (the same) |
| the upgrade's one-time move (the first read without the record store) | writes the record store from an older vigil's state folder | (not typed) | grants nothing new: a spec is adopted only when its launch agent is loaded under the job's label, the launch agent and launcher on disk have the shas it records, and it is what its source renders now (the job file committed at the folder's HEAD, or vigil's own template for the tick and the feeds), and never when it says held, done, or a one-off past its time; a kept session's yes is carried as given without a record of how, and grants no session or Remote Control until a terminal `vigil apply` asks again; allowed wake commands and `vigil trust`'s shown files are not carried; a stop is carried (it only holds); the interpreter's hash only when it is the tree's; what is not taken is named once by `vigil status`, and that the store was rebuilt (when, how many adopted, which held) by `vigil status` once and on the board until then; vigil's config and state folders become 0700, said in one line | (the same) | (the same) |
| `vigil diff`, `vigil status`, `vigil cost`, `vigil logs`, `vigil paths`, `vigil attach`, `vigil init`, `vigil oncall list`, `vigil board`, `vigil board feed`, `vigil fleet`, `vigil fleet feed`, `vigil python`, `vigil sync`, `vigil trust --list` | nothing that runs (they read, write a template, push to a board, or join a session already running) | as off a terminal | runs | runs | runs |

Known limit: vigil cannot defend a file against a session running as the person unless `vigil protect` is installed; even then protect's Bash deny patterns catch `>`, `tee` and `sed -i`, not `cp`, `mv` or `rm`.

`tests/test_vigil.py` `StateSpecReadersTests` lists every reader of a state spec outside the record store, each with
why it decides nothing a forged spec could widen; a new reader fails it until it is listed.

`tests/test_vigil.py` `ConsentGateTests` checks one line of this table per test, and fails when a subcommand of the CLI
is missing here.
