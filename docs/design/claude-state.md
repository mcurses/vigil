# Reading Claude's own session state (design, not built)

vigil watches the Claude sessions it starts. Where Claude Code itself says what a session is doing, vigil reads that
instead of working it out. Checked on Claude Code 2.1.337, partly live and partly read from the program.

## What Claude reports

| Signal | Where | Checked |
|---|---|---|
| `state`: working, blocked, done, failed, stopped | `claude agents --json`, background sessions | live |
| `status`: busy, idle, waiting | `claude agents --json`, and the session files `<config>/sessions/<pid>.json` | live; "waiting" read from the program |
| `waitingFor`: "permission prompt", "input needed", "dialog open", "sandbox request", "worker request" | the same, only while status is "waiting" | read from the program; never seen live |
| Notification hook `agent_needs_input` / `agent_completed` | the agents view only, for background sessions shown there | read from the program; a `claude -p` run fired neither |
| `claude -p` exit code | the print process | exit 0 on a denied permission, live. Non-zero only when auto mode aborts the run: 3 refusals in a row or 20 in total, or its checker failing. Read from the program, not seen live |

A blocked background session does not always carry `waitingFor`: "blocked" can come from the job record, which has
none. Two blocked sessions on this Mac showed none.

## What vigil works out today, and what replaces it

| vigil today | Claude's signal | Then |
|---|---|---|
| A session on a permission prompt: status waiting, or state blocked with a live process; the run ends after a grace time | the same fields, plus `waitingFor` | Kept. `waitingFor` is added to the log and status: "waiting for an answer: permission prompt". Where it is missing, the words are "waiting for an answer". |
| The turn ended: state done, or idle with the transcript's last turn finished | `state` done | Kept as it is. The transcript check stays only for an idle interactive session, which has no `state`. |
| The session vanished from the list | — | Stays vigil's. |
| Stalled: the transcript has not grown for 20 minutes while the session says it is working | none: Claude reports no hung session | Stays vigil's. |
| The last reply is an API connection error | none | Stays vigil's. |
| The session waits on its own background tasks | none | Stays vigil's. |
| A `-p` run ended | exit code | Kept. A non-zero exit after auto mode aborted reads "stopped by auto mode: too many refusals". vigil matches the stderr line when it is there and otherwise says only the exit code. |

## The stuck session in status

This is the accepted no-dialog part: the default preset denies, and a stuck session reads "waiting for an answer" with the
session's last line. Claude's `waitingFor` gives the reason. vigil adds the session's last line from the Stop hook's
`last_assistant_message`, or from the transcript when that hook did not run. vigil does not use the Notification
types: they fire only in the agents view, not for the sessions vigil starts.

## Older Claude versions

- **No `state`:** fall back to status and the transcript, as before 2.1.337.
- **No `waitingFor`:** status shows "waiting for an answer" with no reason.
- **No `agents` command:** run sessions with `-p` only, as before. Status names the Claude version.

Each fallback is a field check, not a version number.

## What vigil does not do

- It does not read another tool's view of sessions.
- It does not answer a prompt or type into a session.
- It does not read the session files' key files.
