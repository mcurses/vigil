# A short `vigil trust` screen (built; the design the code follows)

What a person reads before saying yes to a folder. The default screen fits a glance, `-v` shows everything, and
`vigil trust --help` explains folder consent once. These screens wait for the suite's terminal look; that rule will
add colour and spacing to them.

## Rules

- One line per job: name, kind, schedule, and the job's own description.
- One `!` line per kind of thing a yes lets happen without asking, naming every job it holds for, the gravest kind
  first. At most three kinds are shown; more end in a count that names the kinds it holds back ("2 more: protected data,
  another account (`vigil trust -v`)"). The cap counts kinds, never
  jobs. Whatever lets a job act without a prompt or run any command is never counted away, in trust, apply or setup:
  1. acts without a prompt, and as which account: every such job on this one line, a job without any check
     (bypassPermissions) first;
  2. may run any command: every job whose rules allow any command, or hold a rule shown as written, on this one line,
     right after the first; such a job says its other rules here too. A rule shown as written is named once, at most
     3 per job; past that the line says "and N more", its bracket gives the count of rules and the one command that
     shows all, and the line still says the job may run any command;
     a Claude file that carries a command (a hook, an MCP server, a status line) counts as any command too: one line
     for every such job, directly under the rules one, never counted away; it names at most 3 reasons per job (the
     settings and MCP ones first), then "and N more files" with the one command that shows all, and the line still says
     the job may run any command; with several jobs a reason holds no `;`, so none reads as another job's part;
     then, of the same rank: may run named commands (one line for every job) and may edit files (one line);
  3. reads protected data: for a job that declares it, and for the whole folder where vigil's granted interpreter is
     installed, since any job can start it;
  4. wakes a session with another model or account;
  5. may read files or the web without asking (Read, Grep, Glob, WebFetch, WebSearch). A job with stronger rules
     says its reads on that line, so a read-only folder does not carry the same mark as a writing one.
- A line naming several jobs says after it where each job's rules come from ("ann: ls in .claude/settings.json; bob:
  cat in .claude/settings.json").
- In `vigil setup` each job is named by its folder as the row shows it (`~/code/shop/nightly`, so two folders with the same last name
  stay apart), and the row of a folder says which of its jobs
  act without a prompt or may run any command. `vigil apply --all` names each job with its project.
- A line too long for the screen wraps under its mark with a hanging indent; it is never cut. A job's description
  wraps under its column.
- Rules are said in words only where the words cannot understate them: Edit is "edit files", Read is "read files".
  Only a bare system tool is named in words ("run mkdir"). A command that can start other programs (git through
  aliases, hooks and config; a shell; an interpreter) reads as "run any command"; so does a rule that names a program
  by a path (`Bash(./ls:*)`, `Bash(/tmp/x:*)`, `Bash(bin/ls)`), which is also shown as written, path included. A `*`
  glued to a program's name (`Bash(tail*)`, which matches tailscale too) is shown as written; `Bash(tail:*)` and
  `Bash(tail *)` are tail. A rule vigil cannot put in words is shown as written and counts as any command.
- Text from the folder (a job's description, a rule) is shown cleaned: control, bidi and zero-width characters and
  variation selectors dropped, letters that draw nothing (braille blank, Hangul fillers) made a space, runs of spaces
  made one, so it cannot write a line of its own or reorder the screen.
- The question and the plan a yes executes come from one read of the job file.
- Two sentences say what the folder's consent means from now on: who reaches the folder (anyone who can push to
  its remote, credentials stripped, or with no remote anyone who can commit in it), then what follows by itself and
  what still waits.
- The question names what a yes loads, and names the risky jobs, the same ones the `!` lines name.
- After the yes, one line per job: loaded, waiting with the reason, or skipped with the reason.
- `-v` adds each settings file and rule, the full consent paragraph, hashes, fields and the config path.

## a) One script job, full trust

```
vigil trust ~/code/shop
  + tick    script  every 1h      ticks the shop sync
Anyone who can commit in this folder runs as you here.
From now on, whatever reaches this folder (your commits, pulls and merges) runs as you without asking, except a new
unattended agent, new protected data and vigil's config; what ran is shown afterwards, and `vigil undo` stops it.
Trust ~/code/shop and load 1 job? [y/N]
```

After the yes:

```
✓ ~/code/shop trusted
+ tick    loaded, every 1h
```

## b) A script job and an agent job with allow rules, full trust

```
vigil trust ~/code/shop
  + tick    script  every 1h      ticks the shop sync
  + round   agent   daily 02:00   reads the shop inbox
! round may run any command and edit files as you without asking (git, edit;
!   .claude/settings.json)
Anyone who can commit in this folder runs as you here.
From now on, whatever reaches this folder (your commits, pulls and merges) runs as you without asking, except a new
unattended agent, new protected data and vigil's config; what ran is shown afterwards, and `vigil undo` stops it.
Trust ~/code/shop and load 2 jobs, round with its rules? [y/N]
```

## c) The same folder with `--scripts`

```
vigil trust ~/code/shop --scripts
  + tick    script  every 1h      ticks the shop sync
  · round   agent   daily 02:00   waits for `vigil apply` here: agent jobs need your look
From now on, commits made here change script jobs as you, without asking; a script can still start a session itself.
Pulls that bring code, and agent jobs, wait.
Trust scripts in ~/code/shop and load 1 job? [y/N]
```

## d) The case that failed: an agent job that acts without a prompt, 28 rules that are nearly all reads

The folder has one script job and one agent job in a mode without prompts. Its Claude files carry 27 read rules and
one local `Bash(mkdir …)`.

```
vigil trust ~/code/demo
  + feed    script  every 15m     feeds the demo board
  + round   agent   daily 06:00   reviews the night's changes
! round acts as you without any prompt, on your default account
! round may run mkdir and read files and the web as you without asking (28 rules: `vigil trust -v`)
Anyone who can commit in this folder runs as you here.
From now on, whatever reaches this folder (your commits, pulls and merges) runs as you without asking, except a new
unattended agent, new protected data and vigil's config; what ran is shown afterwards, and `vigil undo` stops it.
Trust ~/code/demo and load 2 jobs, round acting without prompts? [y/N]
```

Today this screen is a wall: each job line runs to several hundred characters, the rule explanation is repeated
for each settings file, and the one fact that matters stands in the last clause of a 110-word paragraph.

## e) Full trust where vigil's granted interpreter is installed

Any job of the folder can start that interpreter, so the folder's yes reaches protected data:

```
vigil trust ~/code/shop
  + tick    script  every 1h      ticks the shop sync
! any job here can reach your protected data (it can start vigil's granted interpreter)
Anyone who can commit in this folder runs as you here.
From now on, whatever reaches this folder (your commits, pulls and merges) runs as you without asking, except a new
unattended agent, new protected data and vigil's config; what ran is shown afterwards, and `vigil undo` stops it.
Trust ~/code/shop and load 1 job, with access to protected data? [y/N]
```

## A job the Mac cannot run

After the yes, a job whose Claude profile is missing here is named, not skipped in silence:

```
✓ ~/code/shop trusted
+ tick    loaded, every 1h
· round   skipped: no Claude profile "default" on this Mac
```

## The same layout for `vigil apply`

`vigil apply` asks the same kind of question and moves to this layout in the same change.

## Checked before release

The security critic compares these screens with today's text. Its question: did anything that bears on the yes get
lost?
