#!/usr/bin/env python3
"""The day rule, for every runner that sends a model request (the chief's decision of 2026-12-01).

Measurements run only in the day, Bucharest time: a run starts from 08:00 to 20:00 and is planned to end by 20:30,
and no request is sent at 20:30 or later (none with less than MIN_LEFT_S left). A request's own timeout is capped
at the time left, so that no answer is awaited past 20:30. Team vs Solo's rounds start at 22:00; the owner's rule
is 08:00 to 20:30.

harness/parity.py keeps its own copy of the same constants (DAY_FIRST_START, DAY_LAST_START, DAY_END, MIN_LEFT_S,
with the owner's hours per route); test/test_day.py checks that the two agree. harness/probe.py, harness/limits.py
and harness/codex_cache_ab.py's `run` use this module. Nothing here sends anything.
"""
import datetime as dt
import time

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Europe/Bucharest")
except Exception:  # noqa: BLE001 - no tz database: the Mac's local time (the owner's Mac is in Bucharest)
    TZ = None

FIRST_START = (8, 0)     # a run starts from 08:00 ...
LAST_START = (20, 0)     # ... to 20:00 local ...
END = (20, 30)           # ... is planned to end by 20:30, and sends nothing after it
MIN_LEFT_S = 5           # less than this before the end: nothing more is sent


def local(t):
    d = dt.datetime.fromtimestamp(t, dt.timezone.utc)
    return d.astimezone(TZ) if TZ else d.astimezone()


def _at(t, hm):
    d = local(t)
    return d.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0).timestamp()


def end_of(t0):
    """20:30 local on the day of t0: the latest moment a run started at t0 may send."""
    return _at(t0, END)


def refusal(t0, t1=None, who="the run"):
    """Why a run started at t0 and planned to end at t1 is refused by the day rule, or None."""
    d0 = local(t0)
    first, last, end = _at(t0, FIRST_START), _at(t0, LAST_START), _at(t0, END)
    if not first <= t0 <= last:
        return (f"{who}: starts at {d0:%H:%M}; runs start from {FIRST_START[0]:02d}:{FIRST_START[1]:02d} to "
                f"{LAST_START[0]:02d}:{LAST_START[1]:02d} local and end by {END[0]:02d}:{END[1]:02d} (the day rule)")
    if t1 is not None and t1 > end:
        return (f"{who}: planned to end at {local(t1):%H:%M}, after {END[0]:02d}:{END[1]:02d} (the day rule): start it "
                f"earlier or plan less")
    return None


class Day:
    """A run's day: its end (20:30 of the day it started), the time left, the gate before a request and the cap on
    a request's timeout. `now` is a clock (time.time by default)."""

    def __init__(self, t0=None, now=None):
        self.now = now or time.time
        self.end = end_of(self.now() if t0 is None else t0)

    def left(self):
        return self.end - self.now()

    def may_send(self):
        return self.left() >= MIN_LEFT_S

    def timeout(self, most):
        """A request's timeout: `most`, capped at the time left before the end."""
        return max(0.0, min(most, self.left()))
