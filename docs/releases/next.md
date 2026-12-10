# vigil, next release

- What counts as failing changes: a script run that started while the Mac was in a background wake (a dark wake, in
  which launchd fires interval jobs of a sleeping Mac, often before the network is up) and failed is recorded as
  skipped, with the cause "the Mac was in a background wake (asleep) when it started; it runs again at its next
  interval" ("at its next slot" for a calendar job; a one-off job, which has no next slot, fails as before). It counts
  neither toward failing nor toward the owner's failure note. vigil reads the wake from the power manager as the run
  starts ("System Capabilities" of IOPMrootDomain: CPU without graphics); on Linux, or when the read fails, a run
  counts as awake. A run that succeeds in a background wake, and a run that fails while awake, count as before. The
  late rule does not count such a skip as a fire, so a job whose runs all land in a background wake still turns late.
  `VIGIL_IOREG` names a stand-in for `/usr/sbin/ioreg` inside a test sandbox only. vigil does not catch a missed
  calendar or one-off slot up.
- A one-off job whose one run failed or timed out now reads "failed" in vigil status and on the board, with the reason
  "ran once and failed, it does not run again"; before, it read "done" like one that worked. It stays unloaded and
  is not retried; a one-off that worked still reads "done". Its owner gets the usual failure note once, at the first
  feed that sees it, and never again, and it counts among the board's failures.
