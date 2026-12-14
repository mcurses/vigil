# A copy of the suite's terminal design language (tokens version 4): do not change it here.
"""A terminal look in three layers: tokens (tokens.json beside this file), components (this file), patterns (the caller).

Standard library only. Every screen reads completely without colour.
"""
import json
import os
import re
import shutil
import sys
import textwrap
import unicodedata

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "tokens.json"), encoding="utf-8") as _f:
    T = json.load(_f)
S = T["symbol"]



def clean(text):
    """Text for one line, wherever it came from: control, direction and invisible characters are dropped and every
    run of white space becomes one space. Every component passes what it is given through this."""
    kept = (" " if ch.isspace() or ch in _BLANK else ch for ch in str(text)
            if ch.isspace() or (unicodedata.category(ch)[0] != "C" and not 0xFE00 <= ord(ch) <= 0xFE0F
                                and not 0xE0100 <= ord(ch) <= 0xE01EF))
    return re.sub(" +", " ", "".join(kept)).strip()


def visible(text, one_line: bool = False):
    """Text that keeps its lines but cannot drive the terminal: every control character (C0 but tab and newline, DEL,
    C1, ESC among them) is written as a visible escape (`\\x1b`), so a job file's argument cannot move the cursor, erase
    a line or hide text in `vigil diff`, `vigil sync` or the tick's lines. `one_line`: a newline too, for a line
    that must stay one (a job's row), so an argument cannot start a line of its own."""
    text = _CONTROL.sub(lambda m: "\\x%02x" % ord(m.group()), str(text))
    return text.replace("\n", "\\n") if one_line else text


_CONTROL = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f]")


# letters that draw nothing but are neither white space nor control characters: they count as a space, so they
# cannot pad a text into a line of its own
_BLANK = frozenset("\u115f\u1160\u2800\u3164\uffa0")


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
        text = clean(text)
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
        if self.colour:
            key = "ansi256" if self.rich else "ansi16"
            label = "\x1b[%sm %s \x1b[0m" % (T["colour"]["label"][key], clean(tool))
        else:
            label = clean(tool)
        self.line(label + "  " + self.c(what, "dim"))
        self.line()

    def heading(self, text, right=""):
        text, right = clean(text), clean(right)
        fill = self.width - len(text) - len(right) - 2
        self.line("%s %s %s" % (self.c(text, "bold"), self.c(S["rule"] * max(fill, 3), "dim"), self.c(right, "dim")))

    def mark(self, kind):
        role = {"ok": "ok", "new": "ok", "changed": "warn", "needs_you": "warn", "bad": "bad"}.get(kind, "dim")
        return self.c(S[kind], role)

    def row(self, kind, name, text, name_width=0, state=None):
        """One thing and the one fact about it. `state` is a word in the mark's colour."""
        role = {"bad": "bad", "needs_you": "warn"}.get(kind)
        mid = ("  " + self.c(state, role)) if state else ""
        name = self.c(name, "bold") + " " * max(name_width - len(clean(name)), 0)
        self.line("%s %s%s  %s" % (self.mark(kind), name, mid, clean(text)))

    def table(self, kind, rows):
        """Aligned rows: name, quiet middle columns, the fact last."""
        rows = [[clean(x) for x in r] for r in rows]
        widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
        gap = " " * T["space"]["column_gap"]
        kinds = kind if isinstance(kind, (list, tuple)) else [kind] * len(rows)
        for kind, r in zip(kinds, rows):
            cells = [self.c(r[0], "bold") + " " * (widths[0] - len(r[0]))]
            cells += [self.c(x, "dim") + " " * (widths[i + 1] - len(x)) for i, x in enumerate(r[1:-1])]
            at = 2 + sum(widths[:-1]) + len(gap) * (len(widths) - 1)
            parts = self._wrap(r[-1], self.width - at, hang=0)
            self.line(("%s %s%s%s" % (self.mark(kind), gap.join(cells), gap, parts[0][1])).rstrip())
            for _, part in parts[1:]:
                self.line(" " * at + part)

    def detail(self, text):
        self.line(self.indent + self.c(text, "dim"))

    def next_step(self, command):
        self.line(self.indent + self.c("%s %s" % (S["next"], command), "accent"))

    def more(self, text):
        """What needs nobody, counted and not listed."""
        self.line(self.c("%s %s" % (S["same"], text), "dim"))

    def note(self, *lines):
        for text in lines:
            for pad, part in self._wrap(text, self.width):
                self.line(pad + self.c(part, "dim"))

    def caution(self, lines, more=None):
        """What a yes lets happen without asking. One line per kind of thing, naming every job it holds for, the
        gravest kind first: so the first line is never cut and no job hides behind the count. At most three kinds
        are shown, then a count. A line may be a pair (text, kind): the count then names the kinds it holds
        ("2 more: protected data, another account"), so no kind of thing is behind a bare number."""
        pairs = [x if isinstance(x, (tuple, list)) else (x, None) for x in lines]
        lines = [text for text, _ in pairs]
        hidden = [clean(kind) for _, kind in pairs[T["limit"]["caution_lines"]:] if kind]
        shown, rest = lines[:T["limit"]["caution_lines"]], len(lines) - T["limit"]["caution_lines"]
        self.line()
        bar = self.c(S["bar"], "warn") if self.colour else S["needs_you"]
        for i, text in enumerate(shown):
            for pad, part in self._wrap(text, self.width - 3):
                self.line("%s  %s%s" % (bar, pad, self.c(part, "bold") if i == 0 else part))
        if rest <= 0:
            tail = more
        else:
            names = list(dict.fromkeys(hidden))
            tail = "%d more" % rest + (": " + ", ".join(names) if names else "")
            if more:
                tail += (" (%s)" if names else ": %s") % more
        if tail:
            for pad, part in self._wrap(tail, self.width - 3):
                self.line("%s  %s%s" % (bar, pad, self.c(part, "dim")))
        self.line()


    @staticmethod
    def _wrap(text, width, hang=2):
        """[(indent, part)]: the text cleaned and wrapped to `width`, never cut; each line after the first is indented
        by `hang` (a hanging indent, under the bar in a caution block). A `code span` stays on one line."""
        keep = "\ue000"
        held = re.sub(r"`[^`]*`", lambda m: m.group(0).replace(" ", keep), clean(text))
        lines = textwrap.wrap(held, max(width, 20), subsequent_indent=" " * hang, break_long_words=False,
                              break_on_hyphens=False)
        lines = [x.replace(keep, " ") for x in lines]
        return [(x[:len(x) - len(x.lstrip(" "))], x.lstrip(" ")) for x in lines] or [("", "")]
    def ask(self, text):
        """The question is the last thing on the screen and says what a yes does. Never printed off a terminal."""
        self.line("%s %s" % (self.c(text, "bold"), self.c(T["word"]["question_suffix"], "dim")))
        self.line(self.c(T["word"]["key_hint"], "dim"))
        self.line()

    def result(self, kind, name, text="", name_width=0):
        name = self.c(name, "bold") + " " * max(name_width - len(clean(name)), 0)
        self.line(("%s %s  %s" % (self.mark(kind), name, clean(text))).rstrip())

    def error(self, what, command=None):
        """One sentence and the next step."""
        self.line("%s %s" % (self.mark("bad"), self.c(what, "bold")))
        if command:
            self.line("  " + self.c("%s %s" % (S["next"], command), "accent"))
        self.line()
