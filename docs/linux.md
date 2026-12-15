# Linux (systemd)

Back to the [README](../README.md).

On Linux vigil installs each job as systemd user units, driven by `systemctl --user`; on macOS it stays launchd. The
platform picks the scheduler; the job file, `vigil apply`, `vigil status` and the board are the same on both. A job's
units are `~/.config/systemd/user/vigil-<project>-<job>.service`, plus a `.timer` when it runs on a schedule. Each file
is private (0600), and `vigil apply` runs `daemon-reload`, then `enable --now` on them.

| In the job file | launchd | systemd |
|---|---|---|
| `every = "5m"` | `StartInterval` | timer: `OnActiveSec` and `OnUnitActiveSec` |
| `at`, `calendar` | `StartCalendarInterval` | timer: one `OnCalendar` per entry, `Persistent=true` |
| `keepalive = true`, `restart_delay` | `KeepAlive`, `ThrottleInterval` | service: `Restart=always`, `RestartSec`, enabled at login |
| `run_at_load`, a one-off `once = true` | `RunAtLoad` | the service is enabled at login too |

What differs:

- A calendar time missed while the machine was off runs once when it is back (`Persistent=true`); launchd catches up
  only on a time missed while asleep.
- An interval counts time awake: on systemd a suspended machine does not advance it, on launchd a fire due during
  sleep comes on wake.
- `restart_delay` on systemd is the wait after the job exits; on launchd it is the least time between two starts.
- `priority`: launchd writes `ProcessType=Background` by default and `ProcessType=Standard` for `priority = "standard"`; the units name no priority either way, so on systemd the job runs at normal niceness whichever is set.
- `protected = true` and `vigil python` are macOS's Full Disk Access; on Linux they say "not needed on Linux".
- User units stop when the person's last session ends, and start at the next login, unless lingering is on for the
  account. Turning it on is the person's own step, once: `loginctl enable-linger`. vigil never runs it; `vigil status`
  says when it is off.

The tests use a fake systemctl and a temp unit folder (`VIGIL_SYSTEMCTL`, `VIGIL_SYSTEMD_USER_DIR`).
