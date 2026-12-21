"""Pure calendar and daytime-window calculations for cache-parity windows."""
import datetime as dt

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Europe/Bucharest")
except Exception:  # noqa: BLE001 - no tz database: the Mac's local time (the owner's Mac is in Bucharest)
    TZ = None

DAY_FIRST_START = (8, 0)                # a window starts from 08:00 ...
DAY_LAST_START = (20, 0)                # ... to 20:00 local ...
DAY_END = (20, 30)                      # ... and is planned to end by 20:30 (Team vs Solo's rounds start at 22:00)
NIGHT_START = (0, 23, 0)                # Monday 23:00 ...
NIGHT_END = (1, 11, 30)                 # ... to Tuesday 11:30, Bucharest: the weekly night


def local(t):
    d = dt.datetime.fromtimestamp(t, dt.timezone.utc)
    return d.astimezone(TZ) if TZ else d.astimezone()


def in_weekly_night(t):
    """Whether moment t (epoch seconds) is inside the weekly night: Monday 23:00 to Tuesday 11:30, Bucharest."""
    d = local(t)
    minutes = d.weekday() * 1440 + d.hour * 60 + d.minute
    lo = NIGHT_START[0] * 1440 + NIGHT_START[1] * 60 + NIGHT_START[2]
    hi = NIGHT_END[0] * 1440 + NIGHT_END[1] * 60 + NIGHT_END[2]
    return lo <= minutes < hi


def _hm(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def allowed_hours(limits=None):
    """The local times a window may use, as minutes of the day (earliest start, latest start, latest end): the day's
    rule (08:00 to 20:00 to start, 20:30 to end), narrowed by the owner's hours for the route where he gives them
    (`night_hours` [from, to) in the route's limits: a window starts from `from` and ends by `to`). None when the two
    do not meet: then no window of the route can start."""
    first = DAY_FIRST_START[0] * 60 + DAY_FIRST_START[1]
    last = DAY_LAST_START[0] * 60 + DAY_LAST_START[1]
    end = DAY_END[0] * 60 + DAY_END[1]
    hours = (limits or {}).get("night_hours")
    if hours:
        lo, hi = hours
        first, last, end = max(first, lo * 60), min(last, hi * 60), min(end, hi * 60)
    return None if first >= last or first >= end else (first, last, end)


def day_end(t0, limits=None):
    """The latest moment a window started at t0 may send: 20:30 local that day, or the owner's earlier end for the
    route (allowed_hours)."""
    end = (allowed_hours(limits) or (0, 0, DAY_END[0] * 60 + DAY_END[1]))[2]
    return local(t0).replace(hour=end // 60, minute=end % 60, second=0, microsecond=0).timestamp()


def daytime_refusal(t0, t1, limits=None):
    """Parity and Team vs Solo apart in time, and the owner's hours for the route, checked together (allowed_hours):
    a window starts from 08:00 to 20:00 local and is planned (t1) to end by 20:30 the same day, inside the owner's
    hours where the route has them; Team vs Solo's rounds start at 22:00. Returns the reason to refuse, or None."""
    win = allowed_hours(limits)
    if win is None:
        lo, hi = limits["night_hours"]
        return (f"the owner's hours for this route ({lo:02d}:00 to {hi:02d}:00) and the day "
                f"({_hm(DAY_FIRST_START[0] * 60 + DAY_FIRST_START[1])} to {_hm(DAY_END[0] * 60 + DAY_END[1])}) "
                "do not meet: no window until the owner's hours move")
    first, last, end = win
    a = local(t0)
    if not first <= a.hour * 60 + a.minute < last:
        return f"a window starts only from {_hm(first)} to {_hm(last)} local (it is {a:%H:%M})"
    if t1 > day_end(t0, limits):
        return (f"the window is planned to end at {local(t1):%H:%M}, after {_hm(end)} local "
                "(fewer rounds, or start earlier)")
    return None


def crosses_weekly_night(t0, t1, step=300):
    t = t0
    while t <= t1:
        if in_weekly_night(t):
            return True
        t += step
    return in_weekly_night(t1)


def night_key(t):
    """The night a moment belongs to, as weekly.py names it (a Monday from noon, the Tuesday before noon), else the
    local date: where the window's login lock goes."""
    d = local(t)
    if d.weekday() == 0 and d.hour >= 12:
        return d.date().isoformat()
    if d.weekday() == 1 and d.hour < 12:
        return (d.date() - dt.timedelta(days=1)).isoformat()
    return d.date().isoformat()
