# A short `vigil trust` screen (design, not built)

What a person reads before saying yes to a folder. The default screen fits a glance, `-v` shows everything, and
`vigil trust --help` explains folder consent once. These screens wait for the suite's terminal look; that rule will
add colour and spacing to them.

## Rules

- One line per job: name, kind, schedule, and the job's own description.
- At most three `!` lines, ranked by what can be done without asking:
  1. acts without a prompt, and as which account;
  2. may run commands or write files (Bash, Edit, Write rules) without asking;
  3. reads protected data;
  4. wakes a session with another model or account;
  5. may read files or the web without asking (Read, Grep, Glob, WebFetch, WebSearch). This one is folded into a
     stronger line when there is one, so a read-only folder does not carry the same mark as a writing one.
- Rules are said in words only where the words cannot understate them: Bash(git:*) is "run git", Edit is "edit
  files". A rule vigil cannot put in words is shown raw and counts as wide.
- One line says what the folder's consent means from now on.
- The question names what a yes loads, and names the risky job when there is one.
- After the yes, one line per job: loaded, waiting with the reason, or skipped with the reason.
- `-v` adds each settings file and rule, the full consent paragraph, hashes, fields and the config path.

## a) One script job, full trust

```
vigil trust ~/code/shop
  + tick    script  every 1h      ticks the shop sync
From now on, any commit to this folder changes what runs as you, without asking.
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
! round may run git and edit files as you without asking; it may also read the web (.claude/settings.json)
From now on, any commit to this folder changes what runs as you, including these rules, without asking.
Trust ~/code/shop and load 2 jobs, round with its rules? [y/N]
```

## c) The same folder with `--scripts`

```
vigil trust ~/code/shop --scripts
  + tick    script  every 1h      ticks the shop sync
  · round   agent   daily 02:00   waits for `vigil apply` here: agent jobs need your look
From now on, commits made here change script jobs as you, without asking. Pulls and agent jobs wait.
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
! round's rules also let it run mkdir and read files and the web (28 rules: `vigil trust -v`)
From now on, any commit to this folder changes what runs as you, including what round may do, without asking.
Trust ~/code/demo and load 2 jobs, round acting without prompts? [y/N]
```

Today this screen is a wall: each job line runs to several hundred characters, the rule explanation is repeated
for each settings file, and the one fact that matters stands in the last clause of a 110-word paragraph.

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
