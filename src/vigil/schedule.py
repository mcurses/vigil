"""Durations, schedules and the questions "when is it due" and "is it late"."""

from __future__ import annotations

import datetime as dt
import math
import re
from dataclasses import dataclass, field

_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
_CAL_KEYS = {"minute": "Minute", "hour": "Hour", "day": "Day", "weekday": "Weekday", "month": "Month"}


class ScheduleError(ValueError):
    pass


# a watched trigger's bounds when the job file names none: one run per five minutes at most, and 48 a day (one per
# half hour on average), so a watcher that says "go" at every call cannot run its job hundreds of times a day
WATCH_MIN_PAUSE_S = 300
WATCH_MAX_PER_DAY = 48


def parse_duration(value: str | int | float) -> int:
    """'90s', '5m', '1h30m', '2d' or a number of seconds -> seconds."""
    if isinstance(value, bool):
        raise ScheduleError(f"not a duration: {value!r}")
    if isinstance(value, (int, float)):
        if value <= 0:
            raise ScheduleError(f"duration must be positive: {value!r}")
        return int(value)
    text = str(value).replace(" ", "").lower()
    parts = re.findall(r"(\d+)([smhdw])", text)
    if not parts or "".join(n + u for n, u in parts) != text:
        raise ScheduleError(f"not a duration: {value!r} (use e.g. 30s, 5m, 1h30m, 2d)")
    seconds = sum(int(n) * _UNITS[u] for n, u in parts)
    if seconds <= 0:
        raise ScheduleError(f"duration must be positive: {value!r}")
    return seconds


def format_duration(seconds: float | None) -> str:
    if seconds is None or not math.isfinite(seconds):
        return "-"
    s = int(round(seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        m, s = divmod(s, 60)
        return f"{m}m{s:02d}s" if s else f"{m}m"
    if s < 86400:
        h, rem = divmod(s, 3600)
        m = rem // 60
        return f"{h}h{m:02d}m" if m else f"{h}h"
    d, rem = divmod(s, 86400)
    h = rem // 3600
    return f"{d}d{h}h" if h else f"{d}d"


def _parse_at(text: str) -> dict:
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(text))
    if not m:
        raise ScheduleError(f"'at' wants HH:MM, got {text!r}")
    hour, minute = int(m.group(1)), int(m.group(2))
    if hour > 23 or minute > 59:
        raise ScheduleError(f"'at' out of range: {text!r}")
    return {"Hour": hour, "Minute": minute}


def parse_once_at(text) -> dt.datetime:
    """'YYYY-MM-DD HH:MM' (local time) -> an aware datetime."""
    if isinstance(text, dt.datetime):
        when = text
    else:
        m = re.fullmatch(r"\s*(\d{4})-(\d{2})-(\d{2})[ T](\d{1,2}):(\d{2})\s*", str(text))
        if not m:
            raise ScheduleError(f"a one-off 'at' wants a date and a time, YYYY-MM-DD HH:MM, got {text!r}")
        try:
            when = dt.datetime(*(int(g) for g in m.groups()))
        except ValueError as e:
            raise ScheduleError(f"'at' {text!r}: {e}") from None
    return when.astimezone() if when.tzinfo is None else when


def format_once_at(when: dt.datetime) -> str:
    return when.astimezone().strftime("%Y-%m-%d %H:%M")


def _normalise_calendar_entry(entry: dict) -> dict:
    if not isinstance(entry, dict) or not entry:
        raise ScheduleError(f"calendar entry must be a non-empty table, got {entry!r}")
    out = {}
    limits = {"Minute": (0, 59), "Hour": (0, 23), "Day": (1, 31), "Weekday": (0, 7), "Month": (1, 12)}
    for key, value in entry.items():
        canon = _CAL_KEYS.get(str(key).lower())
        if canon is None:
            raise ScheduleError(f"unknown calendar key {key!r} (use minute, hour, day, weekday, month)")
        if not isinstance(value, int) or isinstance(value, bool):
            raise ScheduleError(f"calendar {key} must be an integer, got {value!r}")
        lo, hi = limits[canon]
        if not lo <= value <= hi:
            raise ScheduleError(f"calendar {key}={value} out of range {lo}..{hi}")
        out[canon] = value
    return out


@dataclass
class Schedule:
    """One of: every N seconds, calendar entries (launchd StartCalendarInterval), once at a moment, or keepalive.

    A one-off (once_at) is rendered as the calendar entry of that moment; after its single run vigil unloads it."""

    every: int | None = None
    calendar: list[dict] = field(default_factory=list)
    keepalive: bool = False
    once_at: dt.datetime | None = None
    # when = "precheck": one long-lived wrapper runs the precheck, waits for it to exit 0, runs the job, and starts it
    # again; min_pause and max_per_day bound how often that can be
    watch: bool = False
    min_pause: int | None = None
    max_per_day: int | None = None

    @property
    def long_lived(self) -> bool:
        """launchd keeps the wrapper alive (KeepAlive): a keepalive job, or a watched trigger's loop."""
        return self.keepalive or self.watch

    @classmethod
    def from_job(cls, job: dict) -> "Schedule":
        given = [k for k in ("every", "at", "calendar", "keepalive", "when") if k in job and job[k] not in (None, False)]
        if len(given) != 1:
            raise ScheduleError(
                "a job needs exactly one schedule: every, at, calendar, keepalive or when = \"precheck\""
                + (f" (found {', '.join(given)})" if given else "")
            )
        kind = given[0]
        limits = [k for k in ("min_pause", "max_per_day") if k in job]
        if limits and kind != "when":
            raise ScheduleError(f"{' and '.join(limits)} bound a watched trigger only (when = \"precheck\"); "
                                "the other schedules fire at their own times")
        if kind == "when":
            if job["when"] != "precheck":
                raise ScheduleError(f"when takes one value, \"precheck\", got {job['when']!r}")
            if job.get("once", False):
                raise ScheduleError("a watched trigger (when = \"precheck\") runs again and again; it takes no once")
            pause = parse_duration(job["min_pause"]) if "min_pause" in job else WATCH_MIN_PAUSE_S
            cap = job.get("max_per_day", WATCH_MAX_PER_DAY)
            if isinstance(cap, bool) or not isinstance(cap, int) or not 1 <= cap <= 1440:
                raise ScheduleError(f"max_per_day is a whole number of runs from 1 to 1440, got {cap!r}")
            return cls(watch=True, min_pause=pause, max_per_day=cap)
        once = job.get("once", False)
        if not isinstance(once, bool):
            raise ScheduleError("once must be true or false")
        if once:
            if kind != "at" or isinstance(job["at"], list):
                raise ScheduleError("a one-off job (once = true) wants one at = \"YYYY-MM-DD HH:MM\" and no other schedule")
            when = parse_once_at(job["at"])
            return cls(calendar=[_calendar_entry_of(when)], once_at=when)
        if kind == "at" and not isinstance(job["at"], list) and " " in str(job["at"]).strip():
            raise ScheduleError(f"at = {job['at']!r} names a date: a one-off job needs once = true")
        if kind == "every":
            return cls(every=parse_duration(job["every"]))
        if kind == "at":
            ats = job["at"] if isinstance(job["at"], list) else [job["at"]]
            return cls(calendar=[_parse_at(a) for a in ats])
        if kind == "calendar":
            entries = job["calendar"] if isinstance(job["calendar"], list) else [job["calendar"]]
            return cls(calendar=[_normalise_calendar_entry(e) for e in entries])
        if job["keepalive"] is not True:
            raise ScheduleError("keepalive must be true")
        return cls(keepalive=True)

    def to_dict(self) -> dict:
        if self.watch:
            return {"when": "precheck", "min_pause_s": self.min_pause, "max_per_day": self.max_per_day}
        if self.every is not None:
            return {"every_s": self.every}
        if self.once_at is not None:
            return {"calendar": self.calendar, "once_at": self.once_at.isoformat(timespec="minutes")}
        if self.calendar:
            return {"calendar": self.calendar}
        return {"keepalive": True}

    @classmethod
    def from_dict(cls, d: dict) -> "Schedule":
        once_at = dt.datetime.fromisoformat(d["once_at"]) if d.get("once_at") else None
        if d.get("when") == "precheck":
            return cls(watch=True, min_pause=d.get("min_pause_s") or WATCH_MIN_PAUSE_S,
                       max_per_day=d.get("max_per_day") or WATCH_MAX_PER_DAY)
        return cls(every=d.get("every_s"), calendar=list(d.get("calendar") or []), keepalive=bool(d.get("keepalive")),
                   once_at=once_at)

    def describe(self) -> str:
        if self.every is not None:
            return f"every {format_duration(self.every)}"
        if self.keepalive:
            return "keepalive"
        if self.watch:
            return (f"when its precheck says so, {format_duration(self.min_pause)} apart at least, "
                    f"at most {self.max_per_day} a day")
        if self.once_at is not None:
            return f"once {format_once_at(self.once_at)}"
        return ", ".join(_describe_entry(e) for e in self.calendar)

    def default_grace(self, timeout: int | None) -> int:
        """How long after a due time a missing run counts as late."""
        t = timeout or 0
        if self.every is not None:
            return t + max(60, self.every // 10)
        return t + 300

    def next_run(self, now: dt.datetime, last_start: dt.datetime | None, loaded_at: dt.datetime | None) -> dt.datetime | None:
        if self.long_lived:
            return None
        if self.once_at is not None:
            return self.once_at if self.once_at > now else None
        if self.every is not None:
            base = last_start or loaded_at
            if base is None:
                return None
            nxt = base + dt.timedelta(seconds=self.every)
            while nxt < now:
                nxt += dt.timedelta(seconds=self.every)
            return nxt
        return min((_next_fire(e, now) for e in self.calendar), default=None)

    def last_due(self, now: dt.datetime) -> dt.datetime | None:
        """Latest calendar fire time at or before now (calendar schedules only)."""
        return max((p for p in (_prev_fire(e, now) for e in self.calendar) if p), default=None)

    def late_since(
        self,
        now: dt.datetime,
        last_end: dt.datetime | None,
        applied_at: dt.datetime,
        grace: int,
    ) -> dt.datetime | None:
        """The moment the job became late, or None when it is not late."""
        if self.long_lived:
            return None
        if self.every is not None:
            base = max(last_end, applied_at) if last_end else applied_at
            deadline = base + dt.timedelta(seconds=self.every + grace)
            return deadline if now > deadline else None
        if self.once_at is not None:
            # a one-off that ran is done (its spec says so) and never late; one that didn't run by its time plus
            # the grace is late, however old the moment is: launchd fires a missed calendar time on wake or login
            deadline = self.once_at + dt.timedelta(seconds=grace)
            if last_end is not None and last_end >= self.once_at:
                return None
            return deadline if now > deadline else None
        due = self.last_due(now - dt.timedelta(seconds=grace))
        if due is None or due < applied_at:
            return None
        if last_end is not None and last_end >= due:
            return None
        return due + dt.timedelta(seconds=grace)


_WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _calendar_entry_of(when: dt.datetime) -> dict:
    return {"Month": when.month, "Day": when.day, "Hour": when.hour, "Minute": when.minute}


def _describe_entry(e: dict) -> str:
    hh = f"{e['Hour']:02d}" if "Hour" in e else "**"
    mm = f"{e['Minute']:02d}" if "Minute" in e else "**"
    parts = []
    if "Weekday" in e:
        parts.append(_WEEKDAYS[e["Weekday"]])
    if "Day" in e:
        parts.append(f"day {e['Day']}")
    if "Month" in e:
        parts.append(f"month {e['Month']}")
    parts.append(f"{hh}:{mm}")
    return " ".join(parts)


def _day_matches(e: dict, day: dt.date) -> bool:
    if "Month" in e and day.month != e["Month"]:
        return False
    if "Day" in e and day.day != e["Day"]:
        return False
    if "Weekday" in e and (day.weekday() + 1) % 7 != e["Weekday"] % 7:
        return False
    return True


def _times(e: dict) -> list[tuple[int, int]]:
    hours = [e["Hour"]] if "Hour" in e else list(range(24))
    minutes = [e["Minute"]] if "Minute" in e else list(range(60))
    return [(h, m) for h in hours for m in minutes]


def _prev_fire(e: dict, now: dt.datetime) -> dt.datetime | None:
    times = sorted(_times(e), reverse=True)
    for back in range(0, 400):
        day = (now - dt.timedelta(days=back)).date()
        if not _day_matches(e, day):
            continue
        for h, m in times:
            cand = dt.datetime.combine(day, dt.time(h, m), tzinfo=now.tzinfo)
            if cand <= now:
                return cand
    return None


def _next_fire(e: dict, now: dt.datetime) -> dt.datetime | None:
    times = sorted(_times(e))
    for fwd in range(0, 400):
        day = (now + dt.timedelta(days=fwd)).date()
        if not _day_matches(e, day):
            continue
        for h, m in times:
            cand = dt.datetime.combine(day, dt.time(h, m), tzinfo=now.tzinfo)
            if cand > now:
                return cand
    return None


def long_lived(sched: dict | None) -> bool:
    """A recorded schedule (`Schedule.to_dict`) whose wrapper launchd keeps alive: keepalive, or a watched trigger."""
    sched = sched or {}
    return bool(sched.get("keepalive")) or sched.get("when") == "precheck"
