# Notes that stop a run, and notes that do not

Back to the [README](../README.md).

Every note vigil makes about an installed job falls in one of two kinds. Only the first is shown by `vigil status`,
counted on the jobs board's headline and attention list and on the fleet strip; the second is listed by `vigil status -v`,
one line per folder, and the job keeps running as it is.

| Shown (a run stops, is refused, or changes) | Quiet (`-v` only: the job runs as it is) |
|---|---|
| a spec of a shape this vigil does not run ("recorded by another vigil: run `vigil apply` in <folder>"): runs are refused | a launcher an older vigil wrote |
| a folder the job uses moved: runs are refused | a bare program name an older vigil recorded, looked up at each run |
| a recorded program changed since apply: runs are refused until it is recorded (counted for you only where the tick does not apply the folder; there a commit clears it) | a tool path (claude, vinea, axos) an older vigil did not record |
| an agent job's drift: the next run refused, or going ahead without what changed (local settings left out, `CLAUDE.local.md` changed) | vigil's granted interpreter without a recorded hash (`vigil python install`; checked by name meanwhile) |
| an agent job whose folder files an older vigil recorded: they are not compared, a check that is off (its runs go on; not counted) | |
| a launcher edited by hand (something other than vigil wrote what every fire runs) | |
| any note that names a date ("before 1 Dec"): something stops that day | |

`vigil apply --all` records the quiet kinds in every folder at once; in a folder the tick applies, the tick records them
itself (see [consent and the tick](consent-and-the-tick.md)).

apply writes the spec's shape (`spec_shape`) into each spec. The wrapper runs every shape from the oldest it can still
read to its own, so upgrading vigil never stops the jobs; a spec without the number counts as the oldest shape when it
holds every field the wrapper reads. The shape rises only when a field changes meaning or type, and the release note of
that version says so.

vigil reads some of Claude Code's own files, which are no public interface: the profile's trust record, its plugin list
and settings, the session listing and the transcripts (all in `claudefiles.py`). When one is there but not of the shape
vigil expects, `vigil status` says "claude: Claude's files changed shape: <which file>". A trust record vigil cannot
read counts as "cannot tell", never as untrusted.
