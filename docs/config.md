# Local config

Back to the [README](../README.md).

`~/.config/vigil/config.toml` (or `$VIGIL_CONFIG`) holds what belongs to this machine rather than to a repo. All of it is optional.

## Where it is read from

- `trusted_roots` is the exception to `$VIGIL_CONFIG`. Consent is read from, and `vigil trust` writes to, the file under your account's home folder as the system records it, whatever `$VIGIL_CONFIG`, `$XDG_CONFIG_HOME` or `$HOME` say.
- Only a test sandbox takes it from `$VIGIL_CONFIG`. A sandbox is: `VIGIL_STATE_DIR` outside `~/.local/state`, `VIGIL_LAUNCH_AGENTS_DIR` outside `~/Library`, and `VIGIL_LAUNCHCTL` not `/bin/launchctl`.
- A path test cannot prove a stand-in does not forward to the real one, so the check that counts is the run's: consent is read at every fire from the config under the account's home, because a launch agent carries no sandbox variable.

## Who can write it

- vigil keeps the file the owner's alone (0600, also a file written by hand, as vigil reads it). It names every consented folder.
- What that protects, honestly: `vigil trust` asks a person at a terminal, but the file itself is yours. Any program running as you, a Claude session with edit rights included, can add a folder to `trusted_roots` without the question.
- Consent stops an agent that goes through vigil's commands, not one that edits the file.

## The keys

```toml
usage_command       = ["<your usage reader>", "--json"]                   # refreshes <profile dir>/usage/last-usage.json
trusted_roots       = ["<folder of repos you trust>"]                     # folders whose agent jobs may run unattended (auto, bypassPermissions, dontAsk),
                                                                              # and whose committed job files the tick applies by itself (vigil sync on)
follow_scripts      = ["<folder>"]                                    # `vigil trust --scripts`: the tick follows its commits for script jobs only
follow_pulls        = ["<folder>"]                                    # read, no longer written (was `--follow-pulls`): a change that arrived by pull is followed; `vigil trust --widen` replaces it
code_root           = "<folder that holds your repos>"                    # the person's code folder: the tick reports a new repository with a job
                                                                              # file there (never loads it; `vigil trust` does)
board_ask_to        = "role:ann/shop/lead"                                # who answers questions typed on vigil's board and fleet board (`connect` without --ask-to)
tell_owner_on_failure = true                                              # vigil tells a failing job's AXOS owner on its own (default true; false: never)
```

## What vigil writes

- `vigil setup` and `vigil trust` write `trusted_roots`, `follow_scripts` and `code_root`, one line each, and leave every other line as it is. `follow_pulls` is only read.
- The three consent lists are read from the account's home like `trusted_roots`.
- A consent list that spans lines is left to your editor.
