# macOS privacy grants

Back to the [README](../README.md).

A privacy grant (Full Disk Access, Calendars, …) attaches to the program launchd starts, and only a person in System
Settings can give it. A job's launcher is a script, so that program is its interpreter: by default the one vigil runs
with, which every other uv tool shares, and a grant to it would cover all of them. `vigil python install` copies that
interpreter twice into vigil's state directory and re-signs each copy ad-hoc with an identifier of vigil's own, so
macOS sees two programs that are vigil's and nobody else's:

- plain (`org.vigil.jobs`): every job runs on it, from the app `vigil-jobs.app` (see [The vigil jobs app](#the-vigil-jobs-app-own_identity-and---around)); it is never granted anything;
- granted (`org.vigil.jobs.granted`): only a job with `protected = true` runs on it, never an agent job.

```sh
vigil python              # which copies exist, signed as what, and which one to allow
vigil python install      # the two copies; then `vigil apply` in each project (or the tick) rewrites the launchers
vigil python remove       # back to the interpreter vigil runs with, on the next apply; on a terminal only
```

## The grant

- Your one step, once per Mac: add the granted copy under System Settings > Privacy & Security > Full Disk Access (`vigil python` and `vigil status -v` print its path; the list there shows file names only, so the copies are named `vigil-granted` and `vigil-plain`, not `python3.12`).
- The grant survives a reinstall of vigil (the copies live in vigil's state, not in the tool).
- What the grant does: macOS lets the granted copy read your protected data, so a protected job runs where that works, and uv's shared Python, which every uv tool shares, gets nothing.
- What it does not do: keep the grant away from your other jobs.
- `protected = true` versus any other script job is no separation against a job: any job, and anything else running as you, can start the granted executable itself, or rewrite its tree and the recorded hash beside it (both live in your state folder).
- Trusting a folder while the granted copy exists therefore means its jobs can read your protected data (see [consent and the tick](consent-and-the-tick.md)).
- Both copies start with `-I -S`, so no `.pth`, `sitecustomize` or `usercustomize` file in their tree runs, and a run refuses a copy whose tree holds one (naming the file).
- The granted copy is checked whole: `vigil python install` records one sha over its file list and bytes beside it (about 0.2 s cold, 0.06 s warm for a Python of 2000 files), and a protected run refuses when any file in its tree was added, changed or removed (a check against an accident or a careless tool, not against a job of yours), naming `vigil python install`, which copies and records it again; a copy installed before that record is checked by the names above, and `vigil python` and `vigil status` say to re-install.
- A run that macOS refused ("Operation not permitted" in its log) fails with the one line that says what to do, in `vigil status`, on the jobs board and in `vigil logs`.

## What runs is what apply saw

- The script a job's `run` or `precheck` starts, when it lies inside the job's folder, gets its sha recorded at apply: the program itself, or the first file after an interpreter or wrapper (`sh tick.sh`, `python3 feed.py`, `env node --require ./trace.js job.js`).
- Every other word of the command that is a file of the folder is recorded too when git tracks it there, a flag's value alike (`job.js` above, `bash --rcfile rc.sh work.sh`, `--flag=./x.js`): one rule, no list of the flags that take a value.
- An untracked or ignored file is data the run may rewrite (`--out report.json`, `--state cache.db`) and is left out; outside a repository only the script is recorded.
- The tick gates all recorded files by the commit like the job file.
- A job recorded by an older vigil is compared on the files its record holds and gets the others at the next apply.
- Any job's run refuses when one of them changed since apply: the run fails with the reason, shown in `vigil status`, on the jobs board and the fleet strip, together with what clears it (commit the change and wait for the tick, or `vigil apply` in the folder).
- The claude, vinea and axos commands vigil starts for a job are recorded at apply too, by their path, and not looked up at each run; a job recorded by an older vigil still looks them up and `vigil status -v` says to re-record it.
- A protected job runs one recorded file, so its `run` and `precheck` take one form: a file in the job's folder, or an interpreter (known by its real path's file name, in any case: `python3`, `Python`, `pypy3`, `sh`, …) followed by plain single-letter flags only (`-I`, `-u`) and then a file in the job's folder.
- Anything else would decide what runs where no sha is recorded (a flag with a value, `-c`, `-m`, `env`, `uv`, `nice`, `caffeinate`, `sh -c`) and is a load error: "a protected job runs one recorded file".
- A protected job an older vigil recorded without its script's sha gets it once, without a person, at its first run or tick: only when the folder is a repository and the script is byte for byte the one at HEAD; `vigil status` then says once "script recorded from the commit <sha>".
- A script that differs, or no repository, refuses the run (failed, with the command that records it); a recorded sha is never taken again this way, only by `vigil apply` or the tick's commit gate.
- Files the script imports, sources or reads are not covered: a protected job's script should be self-contained, or its helpers live where only you write.

## The vigil jobs app, own_identity and --around

- A privacy dialog for a network volume, Documents, Desktop, Downloads or a removable volume is charged to the program a job's processes descend from.
- A bare program shows its file name and no reason, so `vigil python install` also puts the plain copy's program into an app bundle, `vigil-jobs.app` in vigil's state directory (`org.vigil.jobs`, shown as "vigil jobs", no Dock icon).
- Every job that is not protected runs on it.
- Its Info.plist gives one general reason per kind of access.
- The reasons name no job; they point at `vigil status -v --around <time>`.
- The bundle holds `Contents/MacOS/vigil-jobs` and `Contents/lib` (hard links to the plain copy's library, so it costs no space) and is signed ad-hoc as a whole on your Mac. vigil makes no signing identity and no keychain item.

The next `vigil apply` in each project (or the tick) moves the launchers to the bundle. Until then a job keeps starting
`plain/bin/vigil-plain`, which stays where it was. The switch is a new program to macOS: the grants you gave the old
one (to a network volume, say) do not carry over, and macOS asks once again for each kind of access your jobs actually
use. It does not make the dialogs fewer. It makes them say who asks and why.

- `own_identity = true` on a script job gives it an app of its own, `vigil-<project>-<job>.app` with identifier
  `org.vigil.jobs.<project>.<job>`, so a dialog and the list in System Settings name that job. `vigil apply` builds the
  bundle when it writes the job's launcher and removes it with the job (or when the field goes, once the job is not
  running). It is refused for an agent job, together with `protected = true`, and on a job name with `_`. The apply
  screen shows it as OWN IDENTITY, and a change either way is a change that asks: the job becomes another program to
  macOS, and its earlier grants stay with the old one.
- `vigil status --around <time>` (`HH:MM` today, or an ISO time; with `-v` or `--json` too) lists the jobs that were
  running in that minute, from their run records plus the keepalive jobs and kept sessions that are up. Agent jobs are
  marked `[agent]` and kept sessions `[kept session]`: a Claude session reads and searches files, so it is the likelier
  source of a folder prompt. vigil's board and fleet feeds keep no record of a run that went well and are named apart.
