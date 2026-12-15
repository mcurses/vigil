# What vigil defends against, and what it does not

Back to the [README](../README.md).

- A scheduled run is defended.
- What starts it, the tools it runs (claude, vinea, axos, meum, git, ps, launchctl) and the files `vigil apply` installs come from the job PATH and the install places, and from what the person approved.
- They never come from the environment of whoever last typed a command.
- A command the person types is not defended against an environment their own shell set: an allowed `.envrc`, a mise file, or an `env` block in their settings.
- Whoever can set that already runs code as the person, so vigil adds no protection there.
- The `VIGIL_*` variables that choose a tool or a stand-in count only inside a test sandbox (`config.sandboxed()`), so they cannot carry such a choice into a scheduled run either.
- A security read lists a case of the typed-command kind as known.
- It is a finding only when it reaches a scheduled run or what apply installs.
