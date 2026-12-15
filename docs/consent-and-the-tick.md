# Consent and the tick

Back to the [README](../README.md).

The whole purpose of vigil is to start unattended jobs, so a committed job file in a consented folder should run
without anyone typing apply. `vigil sync on` installs one builtin job, `this-mac/sync`, that runs `vigil sync run`
every five minutes:

```sh
vigil sync on          # install the tick (a launch agent); --every 5m
vigil sync             # the last pass: one line per consented folder with a job file
vigil sync run         # one pass now, by hand
vigil sync off         # remove the tick; the jobs it applied stay installed; on a terminal only
```

## What trusting a folder means

What trusting a folder means, plainly (the same words as `vigil trust --help` and `vigil trust -v`):

- Consent goes by folder.
- Once you trust a folder, any commit to it, now and later and by anyone who can commit there (a collaborator's commit you pull, a session working in the folder), can add or change a job that runs code as you within five minutes, without a question; a job acts as you with what its mode and the folder's Claude files allow.
- While vigil's granted interpreter is installed, such a job can also run with access to your protected data, since any job can start that interpreter itself.
- What still waits for your `vigil apply` on a terminal: a job turning protected, an agent job turning to a mode without prompts, a program vigil cannot record, and what no commit carries (the local Claude settings, a file a hook runs outside the folder); vigil's own config never arrives through a folder.
- New commands in the folder's Claude files, an agent's other profile or model and a new agent job are applied, and `vigil status` lists them afterwards with what else was unusual; `vigil undo <folder>` stops and holds every job of the folder.

`vigil trust <folder> --scripts` is narrower: it covers script jobs only. A commit here, by you or by a session, runs
as you outside any session's sandbox, within five minutes. An agent job
waits for your `vigil apply` on a terminal; a script can still start one itself. An unattended agent job needs the
full `vigil trust`. A change that reaches the folder by pull, merge or rebase waits for your `vigil apply` on a terminal,
unless the folder was listed in `follow_pulls` before 0.7.52; `vigil trust --widen` replaces that list.

- The question itself is short: one line per job (name, kind, schedule, its `why`), at most three marked lines for what a yes lets happen without asking (acting without a prompt and on which account, then commands and file writes, then protected data, then another account or model; reads fold into a stronger line), one line that says what the consent means from now on, and the question, which names what the yes loads and the risky job.
- A rule is put in words only where the words cannot understate it; any other rule is shown as written.
- After the yes there is one line per job: loaded, waiting with its reason, or skipped with its reason.
- `v` at the question, or `-v`, shows every settings file and rule, the fields, hashes and the config path.

## What a pass does

- A pass looks in every folder of `trusted_roots` (the machine's [config](config.md)) for `vigil/jobs.toml` and applies it as `vigil apply` would, without the terminal question.
- The gate is the commit, defined positively: the job file, every brief it names and, of an agent job's folders, the files the record covers (every file under the folder's `.claude/` except `settings.local.json` (settings, skills with their scripts, agents, commands, rules, hook scripts), the folder's `CLAUDE.md`, `CLAUDE.local.md` and `.mcp.json`, of each parent folder up to the filesystem's root its `CLAUDE.md` and `CLAUDE.local.md`, and of each parent up to the repository's top every file under its `.claude/skills/`, `.claude/agents/`, `.claude/commands/` and `.claude/rules/` (Claude Code loads skills and subagents from every folder up to the top; a parent's `.claude/settings.json` and `.mcp.json` it does not read)) but the `CLAUDE.local.md` files and the parents' files above the repository's top, which no commit holds (held for your `vigil apply` at a terminal instead), must be in the last commit and identical to it.
- A file that is not (changed, staged, untracked, or ignored by `.gitignore`, which `git status` would hide), a symlink (git does not gate its target), and a folder that is not inside a git repository are left alone, and the pass says so.
- A folder with no `.git` in it or above it is no repository (an installed tool's own folder): `vigil trust` records the sha of each file the tick would load there (the job file, briefs, the scripts the jobs start from, an agent's folder Claude files), and the tick applies those bytes only; a changed file is held, shown in `vigil sync` and `vigil status`, until `vigil trust` runs again (a folder trusted by a vigil before 0.7.13 has no record and is held the same way); where a `.git` exists and git fails, the folder reads uncommitted ("git failed: …") and nothing is applied.
- Nothing is forced: a conflict (a launcher edited by hand, a job installed from another folder, an agent whose session would work outside its repo) leaves the whole folder untouched, and the folder shows in `vigil sync`, in `vigil status` and under "Needs a look" on the boards until a person resolves it there with `vigil apply`.
- A change that waits for your yes holds only its own job where the tick can tell which job it touches (the job's recorded spec, scripts, brief or Claude files: a job turning protected, an agent job of a `--scripts` folder, an undone job, a job's untracked local files), and the other jobs' changes are applied in the same pass; the whole folder waits where it cannot tell (a conflict, a pull where pulls wait, an undone job that left the file, a job file that does not load, an uncommitted file).
- Every hold line says how many jobs it stops: "holds 1 of 3 jobs: demo/bot: ..." or "holds the folder's 3 jobs: ...".
- Six things a commit alone never loads, because consent by folder never named them: a job turning `protected = true` (it would run on the Full Disk Access interpreter), an agent job turning unattended (`auto`, `bypassPermissions` or `dontAsk`, new or changed from an attended mode: the folder's yes may have been given when no job there acted without a prompt), and a folder's Claude files that run commands (a hook, a settings key not known to be inert, any allow rule, an MCP server, a hook or shell line in `.claude/skills`, `.claude/agents` or `.claude/commands`) when they are new or changed, an installed agent job turning `bypassPermissions` from any other mode, `auto` and `dontAsk` included (no check at all stands between it and the act), an installed unattended agent job whose `profile` changes (it would act and spend as another account), and a new or changed `run` or `precheck` that vigil cannot record (anything but a program of the job's folder, or an interpreter with plain flags and then a script of the folder: `sh -c`, `python3 -m mod`, a wrapper such as `env`, or a system program such as `/usr/bin/rsync`); the yes guards how freely a job acts and as which account, and what an agent is told (its brief, its `why`, the folder's `CLAUDE.md`) is the folder's commits, applied by the tick; a `model` change is applied too; the pass reports them as conflicts, and a terminal `vigil apply` without `--yes`, where the person reads the plan, loads them.
- The same rule holds everywhere vigil cannot see the person: an apply without a terminal (a session's Bash tool has none), `vigil apply --yes`, `vigil trust --yes` and `vigil setup --yes` hold them too, and `--force` resolves conflicts but never stands in for that yes.
- A job already protected or unattended (and keeping its mode and profile), an installed job whose `run` and `precheck` are unchanged, or Claude files already applied and unchanged, pass.
- A job whose `cwd` lies outside its repository (a script's relative `run` resolves there, unseen by the commit gate) is a conflict on first appearance for script jobs as for agent jobs, lifted once by a terminal `--force`.
- A hand-typed `vigil apply` keeps its question on a terminal; the tick is the unattended path.
- A folder taken out of `trusted_roots` keeps the jobs the tick applied; the pass reports them as no longer consented until someone applies or removes them by hand.

## After an upgrade

- After an upgrade of vigil, the tick also re-records, without a person, what an older vigil wrote: a launcher, a spec (a sha cut to 12 characters, a key it did not write) and a bare program name or a tool path it did not record.
- Only in a folder that is itself in `trusted_roots` and passes the same gates as above, only when the command, schedule, profile, permission mode, brief and every recorded program's sha are as recorded (a changed file is drift and holds as before), only for a record an older vigil wrote (each spec now names the vigil that wrote it; a newer vigil's record is never rewritten), and a path only when the bare name resolves to one regular file with the PATH the job's run uses, never the tick's own (otherwise `vigil apply` records it).
- The launcher is written atomically, nothing is reloaded, a running job is not touched, and who applied the job stays as it was.
- The pass reports one line per job: "re-recorded after the upgrade to <version>: launcher, spec, program path /bin/bash".

## What changes for you

What moves: a commit or a pull into a consented folder is at most five minutes from running on this Mac, where it
used to be one `vigil apply` away, and the plan is read in the tick's run log and on the board instead of on a
terminal. Consent stays by folder, exactly as for unattended agent sessions.

## Two more things a pass does

- Two more things a pass does.
- A consented folder that is no git repository (an installed tool's own folder, adopted with `vigil trust`) is applied as the file is, every change reported: the commit gate guards folders many hands write into, and a tool's own folder is written by the tool the person installed.
- And when the config names a `code_root`, a repository directly under it that holds a job file and is not consented is reported as `new` (in `vigil sync`, in `vigil status --json`, under "Needs a look" on the boards) with the one command that loads it, `vigil trust <folder>`; it is never loaded on its own: a new folder is the person's word.

## Three kinds of consent

*From 0.7.62, not yet released.*

A folder is in one of three states, each a list in the local config (see [config](config.md)), written only by `vigil trust`:

| Consent | Written by | The tick follows the folder's commits for | Not without your `vigil apply` on a terminal |
|---|---|---|---|
| none | | nothing; a folder under `code_root` is reported `new` | everything |
| scripts only (`follow_scripts`) | `vigil trust <folder> --scripts`, or `vigil trust <folder> --yes` off a terminal | script jobs: a script or brief change, the schedule, model and timeout, a new script job whose program is the folder's own, a removed job | every agent job (attended modes wait; an unattended mode is refused with "needs the full `vigil trust`"), a change that arrived by pull, merge or rebase (unless the folder is in `follow_pulls`, an old entry that is still read), and the always-waits list |
| full (`trusted_roots`) | `vigil trust <folder>` on a terminal | script and agent jobs, unattended modes included | the always-waits list |

The always-waits list is the same for both consents and for every apply that cannot see a person (`--yes`, no
terminal): a job turning `protected`, an agent job (or a wake) turning unattended or `bypassPermissions`, an unattended
job's `profile` changing, a folder's Claude files that run commands when new or changed, and a `run` or `precheck`
vigil cannot record (see [What a pass does](#what-a-pass-does)). `--scripts` loosens nothing on it.

- `vigil trust <folder> --scripts` shows its agent jobs, and its script jobs that wake a session, as waiting for a look, and its standing lines say that a script can still start a session itself and that pulls and agent jobs wait.
- A file with an unattended job is refused up front.
- `--yes` (a tool that asked in its own words) may grant `--scripts`, never an agent job.
- Off a terminal `--yes` grants nothing wider: `vigil trust <folder> --yes` and `vigil setup --yes --trust <folder>` write the folder to `follow_scripts`, say "Off a terminal --yes trusts for script jobs only", and refuse a folder with an agent job.
- Full trust is only ever written after vigil's own question was answered on a terminal (`vigil trust`, `vigil trust --widen`, `vigil setup`); a person on a terminal who passes `--yes` gives it without the question.
- Every entry vigil writes into `trusted_roots` or `follow_scripts` is recorded in `trust-records.json` in vigil's config folder (terminal or not, when, by which command; a full-trust entry can only say terminal), never in your config; a folder trusted before that shows "full trust, how it was given not recorded" in `vigil status -v` (and `trust_unrecorded` in `--json`) until your next terminal `vigil trust` or `vigil apply` there, and keeps its trust.

## How a change arrived

In a `--scripts` folder the tick reads `git reflog show HEAD` back to the commit vigil
last recorded for the folder (written at every apply: the tick's, a terminal's, `vigil trust`'s) and sorts each step by
its kind, never by the commit's author field, which anyone can set:

| Reflog kind | Counts as |
|---|---|
| `commit`, `commit (amend)`, `commit (initial)` | a commit made here: followed |
| `pull`, `merge`, `rebase`, `reset`, `checkout`, `cherry-pick`, `commit (merge)`, and any other kind | arrived from elsewhere: waits |
| no recorded commit, or the recorded one no longer in the reflog | arrived from elsewhere: waits |

- A change that arrived from elsewhere holds the whole folder, with the folder `held` ("holds the folder's 3 jobs: a change reached the folder by pull (lib.sh) ...", naming the files `git diff --name-only` lists since the recorded commit) and the command that loads it, until a terminal `vigil apply`, unless the folder is in `follow_pulls` (an entry written before 0.7.52 by the `--follow-pulls` flag, which is gone: the entry is still read, nothing writes it any more, and `vigil trust --widen` replaces it by moving the folder to full trust).
- The hold is the folder's, changed plan or not, because a pulled file may be a helper a script sources or imports, which vigil records for no job: every scheduled fire of the folder's jobs is refused while it lasts, and no apply without a person at a terminal (the tick, `--yes`, `--all`, `vigil trust --yes`) records the folder's head past the pull.
- A terminal `vigil apply` or `vigil apply --all` prints the pull with its files and puts it into its y/N question, also when nothing runs new code; on no, nothing is applied and the head stays.
- A fully trusted folder does not hold pulls.
- A commit made here of content fetched from elsewhere (`git merge --squash` then `git commit`, `git checkout <ref> -- <path>` then a commit, a submodule bump) counts as made here: the reflog sees a commit.
- Code that a submodule or a nested repository fetches is not seen as a pull.
- The reflog check catches an accidental pull; it is no wall against a session that means to get round it (it can commit the same content itself, or rewrite the reflog).
- It is a guard against a pull you did not look at, not against someone working against you on this Mac.

## What consent protects, honestly

*From 0.7.62, not yet released.*

- Consent decides which folder's commits may change what runs as you.
- It does not stop someone with commit rights there (their commit, once here, is yours), nor a session on this Mac that edits vigil's files (the config, the state folder).
- Every record that stands for your yes lies in the config folder (`~/.config/vigil`): `trusted_roots` in the config, and in `trust-records.json` beside it how each entry was given, each kept session's yes and its Remote Control yes, the wake commands `vigil oncall allow` allowed, the files `vigil trust` showed for a folder without a repository, and each stop of a keepalive job (who stopped it: a person or a session, so a session cannot pass a person's stop off as its own).
- An older vigil kept the kept yeses, the trust records, the allowed wake commands and the files `vigil trust` showed in the state folder; the first vigil command after the upgrade moves them once and deletes the old files, and never reads the state folder for a yes again.
- `vigil protect` denies sessions' edits to that folder: with it installed, a session's Edit or Write there, or an obvious shell write (a redirect, `tee`, `sed -i`), is refused.
- Without it, the files are yours alone (0600 in a 0700 folder), which keeps other accounts out but not a session running as you.
- The state folder (heads, holds, the undo mark, the applied record, the installed specs) is covered by neither, and holds no record of your yes: a mark there can hold a job.
- What it records of the installed state (a spec's recorded program hashes, the tick's last heads) a session can still rewrite, as it can a launch agent; that is the line `vigil protect` does not draw.
- A commit by a session, in a folder whose consent the tick follows, runs outside that session's sandbox: it runs as you, from launchd.

## The applied record

- Each change the tick applies in a `--scripts` or fully trusted folder is one line in `applied.jsonl` in the tick's state folder: when, the folder, the job, the action, what changed (fields, or old and new values), the commit, how it arrived (`commit`, `pull`, or `no repository`) with the reflog kinds, and which consent let it through, and `unusual`: what is worth a look afterwards, in words.
- A pull that passes is a line of its own (the files, the commits' authors, the remote without credentials).
- Unusual is: a program a job starts that the last recorded commit did not have; a pull that changed a job's program; every pull, with up to three of its files; every script job the tick loads or changes in a `--scripts` folder ("loaded at commit <sha> in a folder trusted for script jobs only, without a question": nobody was asked); and what a trusted folder follows that the tick once held (new commands in Claude files, an agent job's other profile or model, a new agent job).
- `vigil status` opens with the look-back, "14 changes applied in 3 folders in the last 24 hours", and lists the unusual ones of the last day not yet seen, in words.
- The board shows one line naming the same ones, until a `vigil status` printed them to you on a terminal (its output too: `vigil status | grep x` does not count), or for a day; a quiet day shows nothing.
- No push, no card.

## Undo

- `vigil undo <job>`, on a terminal only, takes the job out of launchd, stops a run that is going, and marks the job held "undone by the person: <the change>" (the tick's last applied change of that job, from the record).
- It touches neither the repository nor the job's files and never runs an older version: the tick does not load the job again and a fire is refused, until your `vigil apply` in the folder on a terminal lifts it.
- `vigil status` shows it on the job's line as "held: undone by you, Sun 14:03".
- While a job is undone the whole folder waits: the tick cannot tell which jobs a change touches, and an undone job's code can move to any job (a new job running the script with one more argument, a sibling switched to the script, a job renamed), so no job of the folder is applied until your `vigil apply` there on a terminal.
- The history of holds records it as `held_change`, ended by `apply`.
- A per-job `hold = "always"` (a job the tick never follows) is not built.

`vigil undo <folder>`, on a terminal only, does that for every job installed from the folder, and holds the folder
itself: the tick follows nothing there, not the next commit either, and no job of it fires, until your `vigil apply`
in it on a terminal. Every job, not those of one change: a pulled helper that a script sources changes no job record,
so which jobs a change touched cannot be told.
