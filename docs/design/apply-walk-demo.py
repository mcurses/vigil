#!/usr/bin/env python3
"""A runnable reference for the one-change-at-a-time consent walk (`python3 docs/design/apply-walk-demo.py`;
`--full` draws on its own screen instead of inline). Standard library only. Nothing is applied: the changes are
staged, with the notes the changing agent would have written in its commit."""
import os
import shutil
import signal
import sys
import termios
import textwrap
import tty

# ---- the staged case --------------------------------------------------------------------------------------------------

POWERS_BOARD = ["acts as you with no prompt (a classifier decides), on your work account",
                "runs any command and edits files (12 rules, 2 hooks)",
                "reads and updates Confluence pages"]
CHANGES = [
    {"folder": "~/code/shop", "jobs": ["weekly-report"], "kind": "agent", "when": "Fri 13:30",
     "action": "changed",
     "note": "The report ran out of time twice in November while Confluence answered slowly, and both times the "
             "page was left half written. The time limit goes from 25 to 30 minutes.",
     "by": "commit 3f2a9c1 · 2 days ago",
     "sees": [("time limit", "25 min", "30 min")],
     "powers": POWERS_BOARD, "new_powers": [],
     "detail": ["agent.timeout: 1500 -> 1800", "plist: unchanged (the launcher reads the spec)"]},
    {"folder": "~/code/shop", "jobs": ["sprint-report", "workflow-health", "findings-check", "refresh"],
     "kind": "", "when": "",
     "rows": [("sprint-report", "agent", "weekdays 17:20"), ("workflow-health", "agent", "Fri 10:00"),
              ("findings-check", "agent", "Mon 08:30"), ("refresh", "script", "every 15 min")],
     "action": "changed",
     "note": "Homebrew removed Python 3.15.2 on the last upgrade, so these four would have failed at their next run. "
             "They now start Homebrew's stable path for Python 3.15, which survives upgrades.",
     "by": "commit bc0b067 · yesterday",
     "sees": [("Python", "…/Cellar/python@3.15/3.15.2/…/python3", "/opt/homebrew/opt/python@3.15/bin/python3")],
     "powers": POWERS_BOARD, "new_powers": [],
     "detail": ["run[0]: /opt/homebrew/Cellar/python@3.15/3.15.2/Frameworks/Python.framework/Versions/3.15/bin/python3",
                "     -> /opt/homebrew/opt/python@3.15/bin/python3",
                "the same change in all four jobs; the scripts they run are unchanged"]},
    {"folder": "~/code/demo", "jobs": ["curator"], "kind": "agent", "when": "daily 07:30",
     "action": "changed",
     "note": "The magazine kept showing finds you had already seen. The curator now checks the last 30 days of issues "
             "before it picks, and may look pages up on the web to confirm a find is still online.",
     "by": "commit 81d04e2 · today 09:12",
     "sees": [("brief", "curator.md", "+6 lines, −1 line"), ("rules", "4", "5: WebFetch added")],
     "powers": ["runs any command and edits files (4 rules)"],
     "new_powers": ["reads the web (WebFetch)"],
     "detail": ["+ Before picking, read issues/ from the last 30 days and drop anything already shown.",
                "+ Confirm with WebFetch that a find's page still answers.",
                "- Pick three to five finds.", "+ Pick three to five finds that are new to you.",
                ".claude/settings.json: allow += WebFetch"]},
    {"folder": "~/code/ann", "jobs": ["security-critic"], "kind": "agent", "when": "daily 09:00",
     "action": "changed", "note": None, "by": "not committed: edited in the folder, no commit yet",
     "sees": [("model", "fable", "opus")],
     "powers": ["acts as you with no prompt (a classifier decides)"], "new_powers": [],
     "detail": ["agent.model: fable -> opus", "the job file has uncommitted edits: git diff vigil/jobs.toml"]},
    {"folder": "~/code/demo", "jobs": ["more"], "kind": "script", "when": "every 3 min",
     "action": "stops",
     "note": "The More button now starts a curator run directly through the board's events, so the 3-minute poll "
             "is no longer needed.",
     "by": "commit 81d04e2 · today 09:12",
     "sees": [("job", "in jobs.toml", "removed")],
     "powers": [], "new_powers": [],
     "detail": ["launchd agent unloaded and removed", "its logs and history stay in vigil's state folder"]},
]
UNCHANGED = (9, 39)

# ---- look -------------------------------------------------------------------------------------------------------------

COLOUR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
C = {"dim": "38;5;245", "bold": "1", "warn": "38;5;214", "ok": "38;5;114", "bad": "38;5;203", "accent": "38;5;111",
     "label": "38;5;250", "key": "1;38;5;255", "border": "38;5;240", "head": "1;38;5;255"}


def c(text, *roles):
    if not COLOUR or not roles:
        return text
    return "\x1b[%sm%s\x1b[0m" % (";".join(C[r] for r in roles), text)


def vis(s):
    out, i = 0, 0
    while i < len(s):
        if s[i] == "\x1b":
            i = s.index("m", i) + 1
            continue
        out, i = out + 1, i + 1
    return out


def pad(s, w):
    return s + " " * max(w - vis(s), 0)


def wrap(text, w):
    return textwrap.wrap(text, max(w, 20), break_long_words=False, break_on_hyphens=False) or [""]


# ---- the card ---------------------------------------------------------------------------------------------------------

def card(ch, i, n, decisions, show_detail, sel=0):
    cols = shutil.get_terminal_size((90, 30)).columns
    W = min(cols - 4, 84)
    boxed = W >= 56
    inner = W - 4 if boxed else W
    lines = []

    def add(s=""):
        lines.append(s)

    where = c(f"{ch['folder']}  {i + 1} of {n}", "dim")
    state = {"changed": c("changed", "warn"), "stops": c("stops", "bad"), "new": c("new", "ok")}[ch["action"]]
    if ch.get("rows"):
        title = c(f"{len(ch['jobs'])} jobs, one change", "head")
        add(pad(title, inner - vis(where)) + where)
        nw = max(len(r[0]) for r in ch["rows"]) + 2
        for job, kind, when in ch["rows"]:
            add(c(job.ljust(nw), "bold") + c(kind.ljust(8) + when, "dim"))
    else:
        add(pad(c(ch["jobs"][0], "head"), inner - vis(where)) + where)
        add(c(f"{ch['kind']} · {ch['when']} · ", "dim") + state)
    add()
    add(c("WHY", "label"))
    if ch["note"]:
        for part in wrap(ch["note"], inner):
            add(part)
        add(c("— " + ch["by"], "dim"))
    else:
        add(c("Nobody said why.", "warn"))
        add(c(ch["by"], "dim"))
    add()
    add(c("WHAT VIGIL SEES", "label"))
    kw = max(len(k) for k, _o, _n in ch["sees"])
    for k, old, new in ch["sees"]:
        head = c(k.ljust(kw), "dim") + "  "
        body = f"{old}  →  {new}"
        if vis(head) + len(body) > inner:
            add(head + old)
            add(" " * (kw + 2) + "→  " + c(new, "bold"))
        else:
            add(head + old + c("  →  ", "dim") + c(new, "bold"))
    if ch["powers"] or ch["new_powers"]:
        add()
        add(c("WHAT IT MAY DO", "label") + "  " + (c("gains a power", "warn") if ch["new_powers"]
                                                   else c("same as your last yes", "dim")))
        for p in ch["new_powers"]:
            add(c("+ new  ", "warn", "bold") + c(p, "bold"))
        for p in ch["powers"]:
            for k, part in enumerate(wrap(p, inner - 2)):
                add(c(("· " if k == 0 else "  ") + part, "dim"))
    if show_detail:
        add()
        add(c("DETAIL", "label"))
        for d in ch["detail"]:
            for part in wrap(d, inner):
                add(c(part, "dim"))

    out = [""]
    if boxed:
        out.append("  " + c("┌" + "─" * (W - 2) + "┐", "border"))
        out += ["  " + c("│", "border") + " " + pad(x, inner) + " " + c("│", "border") for x in lines]
        out.append("  " + c("└" + "─" * (W - 2) + "┘", "border"))
    else:
        out += ["  " + x for x in lines]
    out.append("")
    opts = options(ch, i, decisions, show_detail)
    for j, (k, label, _a) in enumerate(opts):
        if j == sel:
            out.append("  " + c("❯ ", "accent") + c(k, "dim") + "  " + c(label, "accent", "bold"))
        else:
            out.append("    " + c(k, "dim") + "  " + c(label, "label"))
    out.append("")
    out.append("  " + c("↑↓ move · enter choose · or press the key · q quit", "dim") + "    " + progress(decisions, n, i))
    return out


def options(ch, i, decisions, show_detail):
    stops = ch["action"] == "stops"
    opts = [("y", "Stop it" if stops else "Accept", "y"),
            ("n", "Keep it running" if stops else "Hold: it waits for your next apply", "n"),
            ("d", "Hide details" if show_detail else "Show details", "d")]
    if safe_rest(i, decisions) > 1:
        opts.append(("a", f"Accept this and the {safe_rest(i, decisions) - 1} others that give a reason and gain no power", "a"))
    if i > 0:
        opts.append(("b", "Back to the previous change", "b"))
    return opts


def done_line(ch, accepted):
    who = ch["jobs"][0] if len(ch["jobs"]) == 1 else f"{len(ch['jobs'])} jobs"
    k, old, new = ch["sees"][0]
    if ch["action"] == "stops":
        what = "stops" if accepted else "keeps running"
    else:
        what = (f"accepted · {k} {old} → {new}" if accepted else "held: waits for your next apply")
    mark = c("✓", "ok") if accepted else c("–", "dim")
    line = f"{who}  {what}"
    cols = shutil.get_terminal_size((90, 30)).columns - 8
    if len(line) > cols:
        line = line[:cols - 1] + "…"
    return f"  {mark} " + c(who, "bold") + c(line[len(who):], "dim")


def safe(ch):
    return bool(ch["note"]) and not ch["new_powers"]


def safe_rest(i, decisions):
    return sum(1 for k in range(i, len(CHANGES)) if safe(CHANGES[k])) if safe(CHANGES[i]) else 0


def progress(decisions, n, at):
    marks = []
    for k in range(n):
        d = decisions.get(k)
        m = c("✓", "ok") if d is True else c("–", "dim") if d is False else c("○", "dim")
        marks.append(c("●", "accent") if k == at and d is None else m)
    return " ".join(marks)


def final(decisions):
    yes = sum(1 for d in decisions.values() if d)
    out = ["", "  " + c("·", "dim") + " " + c(f"{UNCHANGED[0]} folders unchanged, {UNCHANGED[1]} jobs", "dim"), ""]
    opts = [("enter", f"Apply {yes} of {len(CHANGES)}", "apply")] if yes else []
    opts += [("b", "Back to the last change", "b"), ("q", "Quit, nothing applied", "q")]
    return out, opts


# ---- terminal ---------------------------------------------------------------------------------------------------------

def key():
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        ch = os.read(fd, 8)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
    table = {b"\x03": "q", b"\x1b": "q", b"q": "q", b"Q": "q", b"\r": "enter", b"\n": "enter",
             b"\x1b[A": "up", b"\x1bOA": "up", b"k": "up", b"\x1b[B": "down", b"\x1bOB": "down", b"j": "down",
             b"\x1b[D": "b"}
    return table.get(ch, ch.decode(errors="ignore").lower())


class Inline:
    """Draws a live region under the cursor and redraws it in place; what is frozen stays in the scrollback."""
    def __init__(self):
        self.height = 0

    def draw(self, lines):
        rows = shutil.get_terminal_size((90, 30)).lines - 1
        if len(lines) > rows:
            lines = lines[:rows - 1] + ["  " + c(f"… {len(lines) - rows + 1} more lines: make the window taller", "dim")]
        up = f"\x1b[{self.height}F" if self.height else "\r"
        sys.stdout.write(up + "\x1b[J" + "\n".join(lines) + "\n")
        sys.stdout.flush()
        self.height = len(lines)

    def freeze(self, lines):
        """Replace the live region with lines that stay."""
        self.draw(lines)
        self.height = 0


class Full:
    def draw(self, lines):
        sys.stdout.write("\x1b[H\x1b[2J" + "\n".join(lines) + "\n")
        sys.stdout.flush()

    def freeze(self, lines):
        pass


def main():
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("vigil apply: this walk needs a terminal; a session gets the plain plan, as today")
        return 2
    full = "--full" in sys.argv
    screen = Full() if full else Inline()
    sys.stdout.write(("\x1b[?1049h" if full else "") + "\x1b[?25l")
    if not full:
        print()
        print("  " + c(" vigil ", "head") + c(f"  apply · {len(CHANGES)} changes in 3 folders, one at a time", "dim"))
    decisions, i, detail, sel = {}, 0, False, 0
    n = len(CHANGES)
    result = None
    try:
        while True:
            if i < n:
                lines = card(CHANGES[i], i, n, decisions, detail, sel)
                opts = options(CHANGES[i], i, decisions, detail)
            else:
                lines, opts = final(decisions)
                for j, (k, label, _a) in enumerate(opts):
                    lines.append(("  " + c("❯ ", "accent") + c(k.ljust(5), "dim") + " " + c(label, "accent", "bold"))
                                 if j == sel else ("    " + c(k.ljust(5), "dim") + " " + c(label, "label")))
                lines += ["", "  " + c("↑↓ move · enter choose · q quit", "dim")]
            screen.draw(lines)
            k = key()
            sel = min(sel, len(opts) - 1)
            if k == "up":
                sel = (sel - 1) % len(opts)
                continue
            if k == "down":
                sel = (sel + 1) % len(opts)
                continue
            if k == "enter" and i < n:
                k = opts[sel][2]
            elif k == "enter":
                k = opts[sel][2]
            if k == "q":
                result = "quit"
                break
            if i < n:
                if k in ("y", "n"):
                    decisions[i] = k == "y"
                    screen.freeze([done_line(CHANGES[i], decisions[i])])
                    i, detail, sel = i + 1, False, 0
                elif k == "a" and safe_rest(i, decisions) > 1:
                    frozen = []
                    for j in range(i, n):
                        if safe(CHANGES[j]) and j not in decisions:
                            decisions[j] = True
                            frozen.append(done_line(CHANGES[j], True))
                    screen.freeze(frozen)
                    nxt = [j for j in range(i, n) if j not in decisions]
                    i, detail, sel = (nxt[0] if nxt else n), False, 0
                elif k == "d":
                    detail = not detail
                elif k == "b" and i > 0:
                    i, detail, sel = i - 1, False, 0
                    decisions.pop(i, None)
                    screen.freeze(["  " + c("↶ back to " + ", ".join(CHANGES[i]["jobs"]), "dim")])
            else:
                if k == "apply":
                    result = "apply"
                    break
                if k == "b":
                    i, sel = n - 1, 0
                    decisions.pop(i, None)
                    screen.freeze(["  " + c("↶ back to " + ", ".join(CHANGES[i]["jobs"]), "dim")])
    except KeyboardInterrupt:
        result = "quit"
    finally:
        if full:
            sys.stdout.write("\x1b[?1049l")
        else:
            screen.draw([])
        sys.stdout.write("\x1b[?25h")
        sys.stdout.flush()
    if result == "apply":
        yes = [k for k, d in decisions.items() if d]
        held = [k for k, d in decisions.items() if d is False]
        print("  " + c("✓", "ok") + " " + c(f"applied {len(yes)} change{'s' if len(yes) != 1 else ''}", "bold")
              + (c(f" · {len(held)} held for your next vigil apply", "dim") if held else "")
              + c("  (prototype: nothing was really applied)", "dim"))
    else:
        print("  " + c("Nothing applied.", "bold") + c("  (prototype)", "dim"))
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
