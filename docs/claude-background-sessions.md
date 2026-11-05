# Claude Code background sessions: what vigil relies on

These were checked against Claude Code 2.1.317 on 2026-11-03, with probe sessions on the default profile, and
re-checked against 2.1.318 on 2026-11-04 (the environment row changed) and on 2026-11-05 by vigil's architecture critic
(each row says when it was last seen to hold). `--bg` is
a research preview, so re-check this page when Claude Code changes. Everything vigil needs from the CLI goes through
`src/vigil/agent.py`.

## Verified

| Question | Answer |
|---|---|
| What does `claude --bg` print? | `backgrounded · <8-hex id> · <name>`, then hints. It returns at once with exit 0. The first start also prints `Starting background service…`. |
| Does the session get the starting process's environment? | **No (2.1.318, seen 2026-11-04).** `claude --bg` hands the session a pre-spawned spare process of a per-profile daemon, and the spare keeps the daemon's environment. The daemon is transient: the first `claude --bg` of a profile starts it with *that* caller's environment, and it serves every later session of the profile until it exits. Seen on this Mac: the default-profile daemon started by one job at 14:00 and three spares it made later all carried that job's variables; a session started at 15:00 by another job saw them. So the environment of the first caller is what every session gets. vigil therefore passes nothing of the job to `claude --bg` and tells the session its job in the prompt. `CLAUDE_CONFIG_DIR` still picks the profile: the daemon is per config dir. There is no flag to opt out of the spare pool and `claude daemon` has only run, status, logs, stop and uninstall; a daemon started on purpose with a clean environment would need vigil to own Claude's daemon, which it does not. The real fix is upstream: the spare should take the claimant's environment. Until then a `claude --bg` started by hand while a vigil-started daemon lives runs with launchd's `PATH`. (On 2.1.317, 2026-11-03, a probe saw the caller's variable; that probe had started the daemon itself.) `claude daemon --help` (2.1.318) says the daemon runs on demand and exits when the last client disconnects, so after a quiet spell the environment is taken again from whichever job starts it next. Seen again 2026-11-05: the daemon then running was started by one job at 14:00 and a session of another job carried its variables. |
| How do you know a run's turn is over? | `claude agents --json --all --cwd <dir>` gives the session `"state": "done"` and `"status": "idle"`. While it works: `"working"` with `"busy"`. A session that was stopped shows `"done"` (2.1.318, seen 2026-11-04) or `"stopped"`, in both cases without a `pid` and without `status`; dead sessions have shown `"blocked"` without a pid; interactive sessions are listed without an `id` key (2.1.318, 2026-11-05; earlier builds gave `id: null`). `--cwd` matches the folder and its subfolders (seen 2026-11-05), so vigil picks its session by id from the listing, never by folder alone. An entry with neither `state` nor `status` is a shape vigil does not know: the run ends at once as failed, saying so. Seen 2026-11-05 (2.1.318): a stopped session is `done` with neither `pid` nor `status`; a lingering one `done` + `idle` with a pid; the `pid` key is absent, not null. The listing's `cwd` stays the launch folder even after the session moved into a git worktree, so `--cwd` keeps finding it. |
| How does a session on a permission prompt show up? | `"status": "waiting"`, `"waitingFor": "dialog open"`, `"state": "blocked"`, with a pid (2.1.318, seen live 2026-11-05 20:16 on a critic job). vigil logs the change (`session waiting/blocked`), waits 3 minutes in case someone attached and answers, then ends the run as failed ("blocked on a prompt") and stops the session: nobody answers an unattended session's prompt. |
| What does `claude stop <id>` keep? | The conversation. The entry stays in `--all`, and `claude attach <id>` resumes it. `claude rm <id>` deletes it. |
| Does `claude --bg --resume <sessionId> "prompt"` give an idle session a new turn? | **Only once it is stopped.** On a session that is still running (idle after its turn) it starts a *copy* with a new id and says so ("already running in the background, so this started a copy as …"). After `claude stop <id>`, the same command wakes the original ("woke session <id> with its saved options (-n, --model)") and appends the turn to the same transcript, under the same AXOS identity. It keeps every option it was started with (`--permission-mode`, `-n`, `--model`), and *any* flag on the resume starts a copy instead ("keeps its own saved options, so the flags you passed started a copy"). Resuming right after the pid disappears also starts a copy ("already running"); about 3–6 s later it wakes the original. A stopped session is listed as `done` without a pid. vigil treats a stop and resume while a session lingers as still lingering. |
| Does `claude respawn <id>` keep the id? | Yes: the same `id` and `sessionId`, and a new pid. A place keyed by the bg id survives a respawn. Last seen on 2.1.317 (2026-11-03); vigil does not use `respawn`. |
| Does the AXOS channel work in a background session? | **No (2026-11-03).** `--dangerously-load-development-channels plugin:axos@axos --bg …` is accepted and the session starts; its SessionStart hook joins AXOS, so it is listed and can send. But the channel never comes up: a message sent to the session while it was idle after its turn stayed unread, the session did not wake, and its terminal output shows no channel banner. An answer through AXOS therefore cannot wake a vigil session. While it lingers, `claude attach <id>` is the way to answer it. 2026-11-05, 2.1.318: `--dangerously-load-development-channels` is no longer in `claude --help` but is still accepted. vigil therefore never starts a session with the channel (the job field `channel` and the setting `no_channel_profiles` are retired); `bell` is how AXOS mail wakes a lingering session. |
| Untrusted folder? | Refused: `Workspace not trusted. Run claude in <dir> once and accept the trust prompt, then retry.` Exit 1. vigil reports that sentence as the run's error. Run `claude` in the job's folder once, under the job's profile. Last seen on 2.1.317; the trust flag vigil reads first (`hasTrustDialogAccepted` in Claude's config file) was still there on 2.1.318 (2026-11-05). |
| Where is the transcript? | `<profile dir>/projects/<cwd with every non-alphanumeric character replaced by '-'>/<sessionId>.jsonl`. vigil copies the last assistant text into the run log. Subagent transcripts lie beside it under `<sessionId>/subagents/`; vigil counts their tokens too. |
| Session record | `<profile dir>/sessions/<pid>.json` holds `jobId` (the bg id), `sessionId`, `status`, `procStart` and `messagingSocketPath`. 2.1.318 also writes a `<pid>.<sha>.key` file beside each record; vigil reads neither. |
| Permission mode when none is given | The shared settings' default; auto mode was on in the probe. Name `permission` in the job to be explicit. Last seen on 2.1.317; the apply line shows the mode each job will run with. |

## The design's open questions

1. **Does `claude agents --json` cover every account?** No, only the profile it runs under (an outside review found
   this); vigil sidesteps it by always listing with the job's own profile. That review also saw dead background jobs
   listed as "blocked", so vigil's status comes from its own heartbeat and treats Claude's listing only as the run's
   progress.
2. **Can attach be read-only?** `claude attach` has no read-only option: it opens the session for typing. Watching
   without typing means `claude logs <id>`, a raw terminal dump with ANSI codes. A viewer's "watch" should use logs, or
   strip the codes.
3. **How stable is `--bg`?** It's still a research preview. Its daemon state lives under `/tmp/cc-daemon-<uid>`, so it
   doesn't survive a reboot. A run that a reboot interrupts ends as "failed: the background session disappeared". The
   fallback (a terminal multiplexer session running `claude`) would only replace `agent.start`, `find_session` and `stop_session`.

## Not verified yet

- `agents --json` on a Team-account profile. The listing should behave the same.
- (Now verified: a session on a permission prompt, see the table.)
