# A copy of the suite's terminal design language (design/terminal/termlook.py, tokens version 1): do not change it here.
"""The suite's terminal look: the reference implementation of design/terminal (tokens -> components -> patterns).

Standard library only. A tool does not import this file from here: it keeps its own copy or its own port (the suite's
tools do not depend on each other), and its output must match samples/*.txt line for line when colour is off.
Tokens come from tokens.json beside this file.
"""
import json
import os
import shutil
import sys

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "tokens.json"), encoding="utf-8") as _f:
    T = json.load(_f)
S = T["symbol"]


class Look:
    def __init__(self, stream=None, env=None):
        self.out_stream = stream or sys.stdout
        env = os.environ if env is None else env
        tty = self.out_stream.isatty() or bool(env.get("FORCE_COLOR"))
        self.colour = tty and not env.get("NO_COLOR") and env.get("TERM") != "dumb"
        self.rich = self.colour and ("256" in env.get("TERM", "") or env.get("COLORTERM") in ("truecolor", "24bit"))
        cols = shutil.get_terminal_size((88, 24)).columns if self.out_stream.isatty() else T["space"]["max_width"]
        self.width = min(cols, T["space"]["max_width"]) - T["space"]["margin"]
        self.margin = " " * T["space"]["margin"]
        self.indent = " " * T["space"]["detail_indent"]

    # tokens
    def c(self, text, *roles):
        if not self.colour or not roles:
            return text
        key = "ansi256" if self.rich else "ansi16"
        return "\x1b[%sm%s\x1b[0m" % (";".join(T["colour"][r][key] for r in roles), text)

    def line(self, text=""):
        print((self.margin + text) if text else "", file=self.out_stream)

    # components
    def title(self, tool, what):
        """The one line that says what this screen is."""
        self.line()
        self.line((self.c(" %s " % tool, "label") if self.colour else tool) + "  " + self.c(what, "dim"))
        self.line()

    def heading(self, text, right=""):
        fill = self.width - len(text) - len(right) - 2
        self.line("%s %s %s" % (self.c(text, "bold"), self.c(S["rule"] * max(fill, 3), "dim"), self.c(right, "dim")))

    def mark(self, kind):
        role = {"ok": "ok", "new": "ok", "changed": "warn", "needs_you": "warn", "bad": "bad"}.get(kind, "dim")
        return self.c(S[kind], role)

    def row(self, kind, name, text, name_width=0, state=None):
        """One thing and the one fact about it. `state` is a word in the mark's colour."""
        role = {"bad": "bad", "needs_you": "warn"}.get(kind)
        mid = ("  " + self.c(state, role)) if state else ""
        self.line("%s %s%s  %s" % (self.mark(kind), self.c(name.ljust(name_width), "bold"), mid, text))

    def table(self, kind, rows):
        """Aligned rows: name, quiet middle columns, the fact last."""
        widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
        gap = " " * T["space"]["column_gap"]
        kinds = kind if isinstance(kind, (list, tuple)) else [kind] * len(rows)
        for kind, r in zip(kinds, rows):
            cells = [self.c(r[0].ljust(widths[0]), "bold")]
            cells += [self.c(x.ljust(widths[i + 1]), "dim") for i, x in enumerate(r[1:-1])]
            self.line(("%s %s%s%s" % (self.mark(kind), gap.join(cells), gap, r[-1])).rstrip())

    def detail(self, text):
        self.line(self.indent + self.c(text, "dim"))

    def next_step(self, command):
        self.line(self.indent + self.c("%s %s" % (S["next"], command), "accent"))

    def more(self, text):
        """What needs nobody, counted and not listed."""
        self.line(self.c("%s %s" % (S["same"], text), "dim"))

    def note(self, *lines):
        for text in lines:
            self.line(self.c(text, "dim"))

    def caution(self, lines, more=None):
        """What a yes lets happen without asking: most serious first, at most three, then a count."""
        shown, rest = lines[:T["limit"]["caution_lines"]], len(lines) - T["limit"]["caution_lines"]
        self.line()
        bar = self.c(S["bar"], "warn") if self.colour else S["needs_you"]
        for i, text in enumerate(shown):
            self.line("%s  %s" % (bar, self.c(text, "bold") if i == 0 else text))
        tail = more if rest <= 0 else ("%d more" % rest + (": " + more if more else ""))
        if tail:
            self.line("%s  %s" % (bar, self.c(tail, "dim")))
        self.line()

    def ask(self, text):
        """The question is the last thing on the screen and says what a yes does. Never printed off a terminal."""
        self.line("%s %s" % (self.c(text, "bold"), self.c(T["word"]["question_suffix"], "dim")))
        self.line(self.c(T["word"]["key_hint"], "dim"))
        self.line()

    def result(self, kind, name, text=""):
        self.line("%s %s%s" % (self.mark(kind), self.c(name, "bold"), ("  " + text) if text else ""))

    def error(self, what, command=None):
        """One sentence and the next step."""
        self.line("%s %s" % (self.mark("bad"), self.c(what, "bold")))
        if command:
            self.line("  " + self.c("%s %s" % (S["next"], command), "accent"))
        self.line()
