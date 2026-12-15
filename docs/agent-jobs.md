# Agent jobs

Back to the [README](../README.md). The fields every job has are in [the job file](job-file.md).

An agent job's run is a Claude Code background session (`claude --bg`). The wrapper:

1. checks that the profile exists and has logged in once;
2. starts the session in the job's folder:
   - under that profile (`CLAUDE_CONFIG_DIR`);
   - with the model and permission mode;
   - with a prompt that names the job and its reason, the AXOS role to claim, and the brief;
3. records the session id in the heartbeat;
4. waits until the session's turn is done, then keeps it open for its linger time (default: none), so a session
   waiting for an answer can still get one;
5. stops the session.

A stopped session keeps its conversation: `claude attach <id>` opens it, and `vigil status -v` shows the id. The run
log ends with the session's last reply.

## Agent fields

| Field | Meaning |
|---|---|
| `brief` | Required: a path inside the repo. The prompt names the file; the session reads it. |
| `profile` | The profile name. Default: `default`. Choosing by usage left isn't supported yet. |
| `model`, `permission` | Passed through. `permission` is required. See [model and permission](#model-and-permission). |
| `role` | The AXOS role the session is told to claim. See [role](#role). |
| `linger` | How long the session stays open after its turn is done. Default: closed at once. See [linger](#linger). |
| `max_usage` | A percentage: the run is skipped when a usage window is above it. See [max_usage](#max_usage). |

A session that stalls or blocks is stopped: see [stalled sessions](#stalled-sessions) and
[blocked sessions](#blocked-sessions).

## model and permission

`model` and `permission` are passed through to Claude Code.

### model

- `model` may not start with a dash.

### permission

- `permission` is required: `acceptEdits`, `auto`, `plan`, `manual`, `dontAsk` or `bypassPermissions`.
- `auto` (a classifier decides), `bypassPermissions` (nobody does) and `dontAsk` (what the rules allow runs, nothing is asked) are refused unless the local config lists the repo's folder in `trusted_roots` (see [config](config.md)). If the job's `cwd` is another folder, that folder must be listed too.
- Why: a job file is a repo commit, and a commit must not act as you without a prompt. Consent goes by the folder the machine knows, not by the name a repo gives itself.

### The mode is a floor, not a ceiling

A committed `.claude/settings.json` in the job's folder adds its own allow rules and hooks to any session there once
the folder is trusted.

vigil reads that file and the folder's `.mcp.json` (servers started at session start) and says so on the apply line:

- "the folder's own Claude settings add N allow rules and M hooks";
- "the folder's .mcp.json starts N MCP servers".

### What apply records

For the folder the session works in, and for each added folder, apply records one sha over exactly these files:

- In the folder:
  - every file under the folder's `.claude/` except `settings.local.json` (settings, skills with their scripts, agents, commands, rules, hook scripts);
  - the folder's `CLAUDE.md`, `CLAUDE.local.md` and `.mcp.json`.
- In each parent folder up to the filesystem's root: its `CLAUDE.md` and `CLAUDE.local.md`. Claude Code loads them from every folder above, also outside a repository.
- In each parent folder up to the repository's top: every file under its `.claude/skills/`, `.claude/agents/`, `.claude/commands/` and `.claude/rules/`. Claude Code loads skills and subagents from every folder up to the top. A parent's `.claude/settings.json` and `.mcp.json` it does not read.

Recorded apart from that sha: `.claude/settings.local.json` and each file a hook runs outside those files. For
`settings.local.json` that means:

- the one at the repository's top (in a worktree, the main checkout's), which Claude Code reads and writes even when a session starts in a subfolder;
- the folder's own, beside it.

Not covered: `CLAUDE.md` files in folders below, and any other file a session reads because its brief sends it there.

A change shows as a settings change.

A parent's file that no commit holds (above the repository's top, or a `CLAUDE.local.md`) is held like the folder's local files:

- only your `vigil apply` at a terminal records it, and the tick waits for that;
- while it differs, a `bypassPermissions` or `dontAsk` run refuses;
- every other mode runs and says "changed since apply (<when>): run `vigil apply` in <dir>".

### What counts as a command

A hook, an MCP server, or any settings key not known to be inert is a command Claude Code runs without a prompt in
any mode. For consent they count as unattended:

- the trust question names them ("sets statusLine");
- `vigil trust --yes` refuses them;
- the tick holds a change in them until a terminal `vigil apply`;
- a hooks value of a shape vigil cannot read holds too.

Keys that count as commands include `statusLine`, `env`, `apiKeyHelper`, `otelHeadersHelper` and `enabledPlugins`.
Claude Code runs a command from more keys than any list of them knows, so the list vigil keeps is of the inert ones:
`permissions`, `model`, `theme`, `language` and the like.

### Allow rules

- Any allow rule holds like a hook when it is new or changed, in the project file as in the local one ("allows Bash(git log:*) without a prompt").
- A session acts on it without asking. No list of tools tells a harmless rule from one that runs commands (`Bash(python3:*)`, an MCP tool) or writes outside the folder (`Edit(~/**)`, a shell profile).
- A run refuses on a changed allow rule in the committed `.claude/settings.json`.
- A changed `.claude/settings.local.json` (Claude Code writes it at every "always allow") is only left out of the run. The run goes on and says so, until a terminal `vigil apply` records it.

### Skills, agents and commands

- Hooks in the frontmatter of `.claude/skills/*/SKILL.md` and `.claude/agents/**/*.md`, and shell lines in `.claude/commands/**/*.md` (a line that starts with `!`, or holds the inline form `` !`command` ``), are commands too.
- They are counted on the apply line ("the folder's Claude skills, agents and commands: 3 files, 1 hook or shell line"), gated by the commit, and a reason to hold like a hook.

### Local files no commit holds

`.claude/settings.local.json` and `CLAUDE.local.md` are untracked, so the commit gate cannot see them.

- vigil reports the first on the apply line ("the folder's local Claude settings add N hooks").
- The tick never records a change to either, in any mode. It leaves the spec as applied, and the folder reads `held` ("CLAUDE.local.md changed since apply: run `vigil apply` in <dir>").
- An apply off a terminal holds them too. Only `vigil apply` on a terminal records them.

### Scheduled runs read committed instructions only

This holds in every mode, for a scheduled run (launchd's fire, not a typed `vigil run`).

- When the brief, a `CLAUDE.md` or a `.claude/rules/` file in the repository differs from the recording and the change is not committed, the run refuses with the commit that clears it.
- A commit clears it. The run records what the tick would record quietly for the folder, judged by the tick's own gate and plan, logs "recorded from commit <sha>", and goes on.
- A change the tick holds for a person (a script a hook runs, wherever it lies and whatever it is named) refuses the run with the tick's reason and the `vigil apply` that clears it. A refused run records nothing.
- `vigil status` and the fleet strip judge such a committed change as the run will, as cleared, not as "next run refused".

A typed `vigil run`:

- in an attended mode reads them as they are, and its log names what changed;
- in `auto`, `bypassPermissions` or `dontAsk` it refuses on a changed brief as well.

### Drift at run time

At run time an unattended job also refuses when:

- the folder's `.claude/settings.json` or `.mcp.json` differs from what apply recorded;
- new or changed skills, agents or commands hold a hook or a shell line.

A changed `CLAUDE.local.md` (the folder's own, or a `CLAUDE.md` or `CLAUDE.local.md` above the repository's top):

- refuses a `bypassPermissions` or `dontAsk` run, which reads failed with the reason and the `vigil apply` that clears it (in `vigil status`, the fleet strip and the board);
- in every other mode the run goes ahead with it, and status and the fleet strip say "CLAUDE.local.md changed since apply (<when>): run `vigil apply` in <dir>" until an apply.

In every mode a new or changed `.claude/settings.local.json` is left out (claude starts with `--setting-sources user,project`), so none of its allow rules or env reach a run before an apply.

Two drifts let an unattended job run:

- that one (the left-out local settings);
- new or changed skills, agents or commands without hooks or shell lines, which run as they are.

The run log and the result line name both, and the `vigil apply` that approves them. A run that then fails on a tool the left-out file allows says it may have needed the folder's unapproved local settings. An attended job's log names what appeared.

### The prompt

The prompt is the last argument of `claude --bg`, so `ps` shows it to every user of the Mac while the session starts. It holds the job's name, owner, why and brief path: all repo commits, nothing secret.

## role

- The AXOS role the session is told to claim.
- It doesn't force a role that an online session holds.
- It is a request to the session, not an identity vigil enforces: AXOS records who claimed what.
- The run record and heartbeat hold the role the session was asked for.
- Without the AXOS plugin in the profile the session is told nothing about roles, questions or an inbox (the run log says so).

## Stalled sessions

- A session that Claude lists as working but whose transcript has not grown for 20 minutes (no message, no tool result: held API calls, a stuck shell) is stopped, and the run fails with "stalled", instead of sitting until the timeout. Long thinking writes nothing for minutes, so 20 is the floor.
- A session that ended its turn to wait for its own background task (a shell command moved to the background, a subagent launched async) is not stalled while that task has not reported back. The log says so once, and the timeout is the cap.
- A session listed as working without a process, whose transcript never appears in those 20 minutes, fails as "never started".
- A session Claude lists as idle but still working, whose transcript shows the turn ended with no background task open, is done.
- A session whose last reply is an API connection error that Claude Code itself wrote is stopped at once, and the run fails with "the session could not reach the API (ENOTFOUND)". This applies when the error is marked as Claude Code's own API error in the transcript and names an unreachable server (ENOTFOUND, ECONNREFUSED, ETIMEDOUT and the like), and the session has been quiet for a minute since, or its turn ended on it. A reply the model wrote never counts, whatever it says. Only the error's code is shown, never the reply's text.

## Blocked sessions

- A session that sits on a permission prompt or another dialog (Claude lists it as waiting) is stopped after 3 minutes, and the run fails with "blocked on a prompt".
- Nobody answers an unattended session, and waiting until the timeout only holds the lock and the allowance.
- Fix: give the job a permission mode that does not ask, or an allow rule in the folder's own Claude settings.

## linger

- How long the session stays open after its turn is done, in case it is waiting for an answer.
- Default: closed at once, because nobody attaches to an unattended session.
- The timeout and the linger are wall-clock times, the same the session is told ("stays open until about HH:MM"): a sleep of the Mac eats into them.
- If the session starts working again, vigil waits for that turn too.
- Answer it with `claude attach <id>`.

## max_usage

- A percentage. The run is skipped (state `skipped`, the reason in the log) when one of these windows of the profile is above it:
  - `five_hour`;
  - `seven_day` (all models);
  - the `seven_day_<model>` window of the job's model, which is its `model` or else the `model` in the profile's Claude `settings.json`. With no model known, per-model windows never gate.
- Other windows (`extra_usage`, a name vigil does not know) are named in the log and passed through, but never gate: their number may mean something else.
- Without a fresh reading the run goes ahead and says so.

## The usage gate

The usage gate reads `<profile dir>/usage/last-usage.json`
(`{"rate_limits": {"<window>": {"used_percentage", "resets_at"}}}`). Before reading, it runs a command that
refreshes that file, under the job's profile: `usage_command` in the [local config](config.md). `VIGIL_USAGE_COMMAND`
overrides it, and an empty value means no refresh. Expired windows don't count. If no reading is
younger than 15 minutes, the run goes ahead and the log says "usage unknown".

## Cost

Every run of every job appends a record to `runs.jsonl` in its state directory. For an agent run the
record holds:

- the profile and model;
- the session id;
- the tokens (input, output, cache read, cache write, in total and per model), summed from the session's transcript
  and its subagents' transcripts, one count per API message.

Tokens are exact and are the cost figure; a run whose transcript gives no count is recorded with `tokens: null` and a
`tokens_error`, and `vigil cost` then marks the sums as a floor. `vigil cost` adds the records up per job. Records
from before 0.7.4 also carry a `usage_delta` (the profile's usage after the run minus before, an upper bound because
other sessions share the windows); it is read past. `vigil cost` counts only the state directories an installed job
claims (they hold a `spec.json`); `vigil status -v` names the others, which a person removes by hand.

`vigil cost --json` is the contract for anything that shows cost elsewhere. Its shape is `{"schema": 2, "since",
"until", "jobs": [...], "total", "note"}`; a job has `runs`, `skipped`, `failed`, `stopped`, `duration_s`, `work_s`,
`tokens` (input, output, cache_read, cache_write), `tokens_unknown` and `by_model`. Schema 2 (0.7.4) dropped
`usage_delta` and `usage_delta_by_profile`. Run results are `ok`, `failed`, `timeout`, `stopped` and `skipped`. With `--runs`
the JSON also carries `runs`: one row per run in the period (oldest first; a skipped run, which ran nothing, is left out) with `start`, `end`, `trigger`, `result`,
`duration_s`, `work_s`, `turns`, `profile`, `model`, `session_id`, `tokens` and `tokens_unknown`.
`work_s` is the work: an agent run's time to its first done (the linger after it is waiting, not work); a run without
one (a script, a timeout, a record from before 0.5.0) counts its whole duration, and the rows add up to the job's
`work_s`.

The job's folder must be trusted by that profile: run `claude` there once and accept the prompt. Otherwise the run
fails with that reason. What vigil relies on in the Claude CLI is written down in
[claude-background-sessions.md](claude-background-sessions.md).
