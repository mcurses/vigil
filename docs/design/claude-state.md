# Reading Claude's own session state (design, not built)

vigil watches the Claude sessions it starts. Where Claude Code itself says what a session is doing, vigil reads that
instead of working it out. Checked on Claude Code 2.1.337, partly live and partly read from the program.

## What Claude reports

| Signal | Where | Checked |
|---|---|---|
| `state`: working, blocked, done, failed, stopped | `claude agents --json`, background sessions | live |
| `status`: busy, idle, waiting | `claude agents --json`, and the session files `<config>/sessions/<pid>.json` | live |
| `waitingFor`: "permission prompt", "input needed", "dialog open", "sandbox request", "worker request" | the same, only while status is "waiting" | "permission prompt" seen live; the other values read from the program |
| `statusUpdatedAt` | the same | seen live: it records when the wait began and stays steady while the session waits |
| Hook `PermissionRequest` (with `tool_name` and `tool_input`), passed with `--settings` | fires in `--bg` sessions, at the prompt | seen live |
| Notification hook, type `permission_prompt` | fires in `--bg` sessions, about 6 s after the prompt | seen live |
| Notification hook, type `idle_prompt` | fires in `--bg` sessions, about 60 s after a turn that ends on a question; it does not repeat during a permission wait | seen live |
| Notification hook `agent_needs_input` / `agent_completed` | not seen in any live run, `claude -p` or `--bg` | read from the program only |
| `claude -p` exit code | the print process | exit 0 on a denied permission, live. Non-zero only when auto mode aborts the run: 3 refusals in a row or 20 in total, or its checker failing. Read from the program, not seen live |

At a permission prompt, the agents view and the session file both read `state` "blocked", `status` "waiting" and
`waitingFor` "permission prompt" within a second (seen live, 2.1.337).

`blocked` with `status` idle and no `waitingFor` means the turn ended on a question asked in text. vigil says "asked a
question" there and names no prompt (seen live, 2.1.337).

After a stop, a waiting session reads `state` "stopped"; a finished one keeps "done" (seen live, 2.1.337).

A deny hook on `PermissionRequest` makes the session explain the refusal, end its turn and read `state` "done". This
confirms the deny default (seen live, 2.1.337).

`EnterWorktree` itself raised no prompt, in default or auto mode. A tool called inside the worktree afterwards raised
the usual permission prompt (seen live, 2.1.337).

## What vigil works out today, and what replaces it

| vigil today | Claude's signal | Then |
|---|---|---|
| A session on a permission prompt: status waiting, or state blocked with a live process; the run ends after a grace time | the same fields, plus `waitingFor` | Kept. `waitingFor` is added to the log and status: "waiting for an answer: permission prompt" (seen live, 2.1.337). Blocked and idle with no `waitingFor` reads "asked a question". Where the reason is otherwise missing, the words are "waiting for an answer". |
| Polling for a stuck session | the `PermissionRequest` and Notification hooks fire at the prompt | Option, not a decision: this push signal could replace polling (seen live, 2.1.337). |
| The turn ended: state done, or idle with the transcript's last turn finished | `state` done | Kept as it is. The transcript check stays only for an idle interactive session, which has no `state`. |
| The session vanished from the list | — | Stays vigil's. |
| Stalled: the transcript has not grown for 20 minutes while the session says it is working | none: Claude reports no hung session | Stays vigil's. |
| The last reply is an API connection error | none | Stays vigil's. |
| The session waits on its own background tasks | none | Stays vigil's. |
| A `-p` run ended | exit code | Kept. A non-zero exit after auto mode aborted reads "stopped by auto mode: too many refusals". vigil matches the stderr line when it is there and otherwise says only the exit code. |

## The stuck session in status

This is the accepted no-dialog part: the default preset denies, and a stuck session reads "waiting for an answer" with the
session's last line. Claude's `waitingFor` gives the reason. No Stop hook fires while a session waits at a prompt (seen
live, 2.1.337), so the last line cannot come from Stop's `last_assistant_message`. vigil takes it from the
`PermissionRequest` hook's tool and input, for example "Bash: touch x", or from the transcript when that hook did not
run. The Notification types `permission_prompt` and `idle_prompt` do fire for background sessions started with
`--settings` (seen live, 2.1.337). Using them as a push signal in place of polling is an option, not a decision.

## Older Claude versions

- **No `state`:** fall back to status and the transcript, as before 2.1.337.
- **No `waitingFor`:** status shows "waiting for an answer" with no reason.
- **No `agents` command:** run sessions with `-p` only, as before. Status names the Claude version.

Each fallback is a field check, not a version number.

## What vigil does not do

- It does not read another tool's view of sessions.
- It does not answer a prompt or type into a session.
- It does not read the session files' key files.
