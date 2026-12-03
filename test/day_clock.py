"""The day rule's clock for the tests that run probe.py's main (harness/day.py): it reads 10:00 Bucharest time, today.

probe.py checks the day rule against the real clock before it runs anything (a run starts from 08:00 to 20:00 and is
planned to end by 20:30), so a test that reaches that check passed or failed by the hour CI ran it. `pin(case)`
replaces probe's `DAY` for the test with `Pinned()`: the same rule, checked as if it were 10:00 now, and a run's end
(`Day`) the same distance ahead as from 10:00 to 20:30. Nothing else of the clock changes: every other time the
probe reads is the real one. A subprocess pins itself with `probe.DAY = day_clock.Pinned()`.

test/test_day.py tests the rule itself, on fixed times.
"""
import os
import sys
import time
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "harness"))
import day  # noqa: E402

AT = (10, 0)   # inside the day: from 08:00 to 20:00 to start, 20:30 to end


def offset(hm=AT):
    """Seconds to add to the real clock for the day rule to read hm (HH, MM) local, today."""
    now = time.time()
    return day.local(now).replace(hour=hm[0], minute=hm[1], second=0, microsecond=0).timestamp() - now


class Pinned:
    """harness/day.py as probe.py uses it, with the clock read at AT."""

    def __init__(self, hm=AT):
        self.off = offset(hm)

    def __getattr__(self, name):
        return getattr(day, name)

    def refusal(self, t0, t1=None, who="the run"):
        return day.refusal(t0 + self.off, None if t1 is None else t1 + self.off, who)

    def end_of(self, t0):
        return day.end_of(t0 + self.off) - self.off

    def Day(self, t0=None, now=None):  # noqa: N802 - as day.Day
        d = day.Day(t0, now)
        d.end = self.end_of(d.now() if t0 is None else t0)
        return d


def pin(case, module):
    """For the test `case`: `module` (probe) checks the day rule at AT."""
    p = mock.patch.object(module, "DAY", Pinned())
    p.start()
    case.addCleanup(p.stop)
