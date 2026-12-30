#!/bin/sh
# vigil's guard: a PreToolUse hook on Bash. When a command would install or change a background job behind vigil's
# back (a launchd agent loaded or written by hand, a cron line), it refuses with the one sentence that matters at that
# moment: background jobs on this Mac go through vigil. Pattern match on the command text only: no network, no state,
# nothing read but stdin and one environment variable. A reminder, not a wall: a quoted or variable spelling passes it,
# and a session that means to get around it can. Off for this install when VIGIL_GUARD=off is in the
# environment (a profile's settings.json env block, or the shell); "opt-out per install" (the reader's word, 2026-11-07).
[ "${VIGIL_GUARD:-on}" = "off" ] && exit 0
input=$(cat)
hit=""
# launchctl's writing verbs (list, print, blame and such read and pass)
printf '%s' "$input" | grep -Eq 'launchctl[[:space:]]+(load|unload|bootstrap|bootout|submit|enable|disable|kickstart|start|stop|remove|setenv)' && hit="launchctl"
# a plist written, copied, linked, edited or removed in ~/Library/LaunchAgents (or the system folders): a redirect, or
# a writing verb as a command (after the start, a space, ; | & ( ` a quote, or a path's slash: /bin/cp); sed with any
# -i spelling (-i.bak, -E -i); reading (cat, grep, ls, plutil -p) passes
printf '%s' "$input" | grep -Eq '(>|(^|[[:space:];|&(`"/])(tee|cp|mv|ln|install|touch|rm|ditto|rsync|sed[[:space:]]+([^;|&]*[[:space:]])?-i|plutil[[:space:]]+-(convert|insert|replace|remove|create)|defaults[[:space:]]+write)[[:space:]=.]?)[^;|&]*Library/(LaunchAgents|LaunchDaemons)' && hit="a launchd plist"
# crontab, unless every mention only lists (crontab -l; `(crontab -l; echo …) | crontab -` installs)
# crontab as a command: at the start of a command (after ; | & ( ` a quote or a newline), also behind sudo/env/exec/nohup;
# `man crontab` or a word in prose is not one
n_all=$(printf '%s' "$input" | grep -oE '(^|["{;|&(`]|\\n)[[:space:]]*((sudo|env|exec|nohup)[[:space:]]+)?crontab([^[:alnum:]_]|$)' | wc -l)
n_list=$(printf '%s' "$input" | grep -oE 'crontab[[:space:]]+-l([^[:alnum:]]|$)' | wc -l)
[ "$n_all" -gt "$n_list" ] && hit="crontab"
[ -z "$hit" ] && exit 0
cat <<JSON
{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "vigil's guard: background jobs on this Mac go through vigil, not $hit by hand. Put the job in the repo's vigil/jobs.toml and run \`vigil apply\` (the vigil skill says how); \`vigil run <project>/<job>\` starts one now, \`vigil status\` shows what runs. A person who means the raw command types it in their own terminal; VIGIL_GUARD=off in this install's environment turns the guard off."}}
JSON
exit 0
