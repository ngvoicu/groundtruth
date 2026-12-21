"""Meter accounting, synced ledger rows, reset detection, and fresh Codex usage reading for cache-parity windows."""
import json
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import ports  # noqa: E402
from parity_hours import local  # noqa: E402
from parity_plan import REAL_TOKENS, now_iso, price  # noqa: E402


# --- the meter (decision 2, 5.2) ------------------------------------------------------------------------------------

class Meter:
    """The plan's meter (decision 2), read from the answers (`header`: the Codex plan's weekly meter,
    x-codex-primary-used-percent; its reset time from the matching -reset-at or -reset-after-seconds header), once
    before the window's setup (`take_fresh`: a fresh reading, never a saved one) and once after the window (`close`).

    Limits (OWNER_LIMITS, tightened by the plan): `week_points`, the points of the weekly meter parity may use in the
    provider's period (the ledger <G>/parity/meter.jsonl adds up the windows of the period); `start_below`, the
    ceiling: no window starts at or above it, and none primes when its projection would reach it; `windows`, how many
    windows the route may have at all (Devin: one, then decide); `night_hours`, the owner's local hours a window must
    lie in where he gives them (none today), checked together with the day's rule (allowed_hours, daytime_refusal).

    **The ledger** has two kinds of rows. A **request** row is written to disk (and synced) before each request is
    sent, so that a kill mid-request never leaves it out; when the client answers, what it reports beyond that one
    (a baseline of 2 model calls, a long session's keep-warm requests) is a second row. A **window** row is written
    at the end: the readings before and after, and what the window is charged (`spent`).

    **A window's charge.** The readings before and after, subtracted, when both are of one period. When the
    provider's reset fell inside the window (the reset time of the reading before has passed by the end, or, with no
    reset time, the local ISO week changed, or the meter reads lower after than before) the two readings are of two
    periods and are not subtracted: the window is charged its projected cost (`planned`, the largest projection it
    made), in the new period. Conservative, and simple. A window that left request rows and no window row (killed) is
    charged its requests at the plan's rate.

    **Saved readings expire** at the provider's reset time (`reset_at`, recorded with each row): a row whose reset
    has passed is the previous period's and counts for nothing. A row without one counts for its local ISO week.

    **The whole window is covered**: the fresh reading is the window's first, so the baselines and the controls are
    in what it spent; the projection (`project`) runs before the controls and before every block of rounds, against
    both the period's share and the ceiling.

    **A route whose meter header is not known** (the Claude plan, until its smoke run): its first window is the smoke
    run (baselines only, `--smoke`); any other window is refused before anything is sent. Its requests are what the
    request rows add up to (`unmetered`)."""

    def __init__(self, route, limits, ledger, window_id, header=None, prior_points=None, at_tokens=REAL_TOKENS,
                 model=None):
        self.route, self.limits, self.ledger, self.window = route, limits, ledger, window_id
        self.model = model
        self.header = header
        self.prior, self.at_tokens = prior_points, at_tokens
        self.first = self.last = None
        self.reset_at = None
        self.first_reset_at = None  # the reset time of the window's first reading: the period it started in
        self.fresh = None           # {"reading", "reset_at", "t"}: the reading taken before setup
        self.requests = 0           # answers seen
        self.sent = 0               # requests sent, as the request rows add them up
        self.projection = None
        self.planned = None         # the window's own projected cost (points), the largest it projected
        self._lock = threading.RLock()

    # the ledger ------------------------------------------------------------------------------------------------------
    def rows(self):
        out = []
        if self.ledger and os.path.exists(self.ledger):
            for line in open(self.ledger):
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
        return [r for r in out if r.get("route") == self.route]

    def window_rows(self):
        return [r for r in self.rows() if r.get("kind") != "request"]

    def request_rows(self):
        return [r for r in self.rows() if r.get("kind") == "request"]

    def _append(self, row):
        """One ledger row, on disk (synced) when this returns."""
        if not self.ledger:
            return
        data = (json.dumps(row) + "\n").encode()
        with self._lock:
            os.makedirs(os.path.dirname(self.ledger), mode=0o700, exist_ok=True)
            fd = os.open(self.ledger, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view):]
                os.fsync(fd)
            finally:
                os.close(fd)

    def _request_row(self, arm, role, n, t, **more):
        with self._lock:
            self.sent += n
            self._append({"kind": "request", "route": self.route, "model": self.model, "window": self.window, "arm": arm,
                          "role": role, "requests": n, "week": self.week(t), "reset_at": self.first_reset_at,
                          "at": now_iso(t), **more})

    def before_send(self, arm, role, t):
        """The request's ledger row, on disk before the request is sent."""
        self._request_row(arm, role, 1, t)

    def after_send(self, arm, role, reported, t):
        """What the client reports it made for the request (model calls and keep-warm requests), beyond the one
        written before it was sent: a baseline that makes 2 model calls is 2."""
        extra = max(0, int(reported or 0) - 1)
        if extra:
            self._request_row(arm, role, extra, t, reported=int(reported))

    @staticmethod
    def week(t):
        y, w, _ = local(t).isocalendar()
        return f"{y}-W{w:02d}"

    def live(self, row, t):
        """Whether a saved row is of the provider's current period: until its reset time (a row without one: its
        local ISO week)."""
        if row.get("reset_at"):
            return float(row["reset_at"]) > t
        return row.get("week") == self.week(t)

    def spent_this_week(self, t):
        """Points charged to the provider's current period by the other windows: each window row's charge (`spent`;
        an older row without one, its last reading less its first), and the request rows of a window that left no
        window row, at the plan's rate."""
        total = 0.0
        closed = set()
        for r in self.window_rows():
            closed.add(r.get("window"))
            if r.get("window") == self.window or not self.live(r, t):
                continue
            if r.get("spent") is not None:
                total += float(r["spent"])
            elif r.get("first") is not None:
                total += max(0.0, (r.get("last") or 0) - (r.get("first") or 0))
        if self.prior:
            total += self.prior * sum(r.get("requests") or 0 for r in self.request_rows()
                                      if r.get("window") not in closed and r.get("window") != self.window
                                      and self.live(r, t))
        return total

    def unmetered(self, t):
        """Requests the other windows of the period sent without a reading (the smoke runs of a route whose header is
        not known, a window killed before its end): their request rows, or an older window row's count."""
        metered = {r.get("window") for r in self.window_rows() if r.get("first") is not None}
        n = {}
        for r in self.request_rows():
            w = r.get("window")
            if w != self.window and w not in metered and self.live(r, t):
                n[w] = n.get(w, 0) + (r.get("requests") or 0)
        for r in self.window_rows():
            w = r.get("window")
            if w != self.window and w not in metered and self.live(r, t):
                n[w] = max(n.get(w, 0), r.get("requests_sent", r.get("requests")) or 0)
        return sum(n.values())

    # readings --------------------------------------------------------------------------------------------------------
    def _reset_names(self):
        """The reset headers of the meter's header: the Codex plan's `<stem>used-percent` has `<stem>reset-at` and
        `<stem>reset-after-seconds`; the Claude plan's `anthropic-ratelimit-unified-7d-utilization` (a fraction, read
        as percent) has `anthropic-ratelimit-unified-7d-reset` (epoch seconds), found in the smoke run of
        2026-11-29."""
        h = (self.header or "").lower()
        if h.endswith("-utilization"):
            return h[: -len("utilization")] + "reset", None
        if not h.endswith("used-percent"):
            return ()
        stem = h[: -len("used-percent")]
        return stem + "reset-at", stem + "reset-after-seconds"

    def _scale(self):
        """Points per unit of the header: a utilization is a fraction of 1, the meter counts percent."""
        return 100.0 if (self.header or "").lower().endswith("-utilization") else 1.0

    def read(self, headers, t):
        """(reading, reset time) of one answer's headers; (None, None) when it has none."""
        v = reset = None
        names = self._reset_names()
        for k, x in (headers or {}).items():
            k = k.lower()
            try:
                if self.header and k == self.header.lower():
                    v = float(x) * self._scale()
                elif names and k == names[0]:
                    reset = float(x)
                elif names and names[1] and k == names[1] and reset is None:
                    reset = t + float(x)
            except (TypeError, ValueError):
                pass
        return v, reset

    def take_fresh(self, reading, reset_at, t):
        """The reading taken before the window's setup: the window's first."""
        with self._lock:
            self.fresh = {"reading": reading, "reset_at": reset_at, "t": t}
            if reading is not None:
                self.first = self.last = float(reading)
                self.reset_at = self.first_reset_at = reset_at

    def before_start(self, t0, t1, smoke=False):
        """Refusals before anything is read or sent: the route's window count, a meter header not known (then only the
        smoke run). The route's hours are checked with the day's rule, in daytime_refusal."""
        lim = self.limits
        if "windows" in lim:
            primed = ({r.get("window") for r in self.window_rows() if r.get("primed")}
                      | {r.get("window") for r in self.request_rows() if r.get("role") == "prime"})
            if len(primed) >= lim["windows"]:
                return f"{self.route}: {len(primed)} window(s) already, the owner's limit is {lim['windows']}: he decides"
        if ("week_points" in lim or "start_below" in lim) and not self.header:
            if not smoke:
                return (f"{self.route}: the plan's meter header is not known: the first window is the smoke run "
                        "(--smoke, the baselines only); read its answers' headers, then name the header in the plan")
        return None

    def after_reading(self, t):
        """Refusals once the fresh reading is taken, before the window's setup: the ceiling and the period's share."""
        lim = self.limits
        if not self.header:
            return None
        if "start_below" in lim:
            v = (self.fresh or {}).get("reading")
            if v is None:
                return f"{self.route}: no fresh reading of the meter before setup: refused (a saved one is not enough)"
            if v >= lim["start_below"]:
                return f"{self.route}: the meter reads {v:g}% now: no window at or above {lim['start_below']:g}%"
        if "week_points" in lim and self.spent_this_week(t) >= lim["week_points"]:
            return f"{self.route}: the period's share of {lim['week_points']:g} points is used"
        return None

    def see(self, headers, t):
        """One answer's headers: the reading, and a stop when it passes a limit."""
        with self._lock:
            self.requests += 1
            v, reset = self.read(headers, t)
            if v is None:
                return None
            if reset is not None:
                self.reset_at = reset
            if self.first is None:
                self.first = v
                self.first_reset_at = reset
            self.last = v
            lim = self.limits
            if "start_below" in lim and v >= lim["start_below"]:
                return f"meter at {v:g}%: the owner's ceiling is {lim['start_below']:g}%"
            if "week_points" in lim and self.spent_this_week(t) + (v - self.first) >= lim["week_points"]:
                return f"meter: the week's share of {lim['week_points']:g} points is used"
            return None

    def project(self, remaining, t, target=REAL_TOKENS):
        """Before the controls and before every block of rounds: what the rest of the window would cost (`remaining`:
        {tokens: requests}, window_requests' shape, priced by price()), against the period's share and the ceiling.
        The rate is the plan's (points a request of REAL_TOKENS) or what the window has seen so far, the larger.
        Returns a reason to stop, or None."""
        with self._lock:
            lim = self.limits
            if "week_points" not in lim and "start_below" not in lim:
                return None
            if self.first is None:
                return f"{self.route}: no meter could be read, so the owner's limits cannot be kept: nothing primed"
            rate = self.prior or 0.0
            if self.requests and self.last > self.first:
                rate = max(rate, (self.last - self.first) / self.requests * REAL_TOKENS / float(target))
            ahead = price(remaining, rate)
            spent = max(0.0, self.last - self.first)
            self.planned = round(max(self.planned or 0.0, spent + ahead), 2)
            self.projection = round(self.spent_this_week(t) + spent + ahead, 2)
            self.projected_reading = round(self.last + ahead, 2)
            if "week_points" in lim and self.projection > lim["week_points"]:
                return (f"meter: the window would bring the week to about {self.projection:.1f} points, past the owner's "
                        f"{lim['week_points']:g}: nothing primed")
            if "start_below" in lim and self.projected_reading >= lim["start_below"]:
                return (f"meter: the window would bring the meter to about {self.projected_reading:.1f}%, at or past the "
                        f"owner's ceiling of {lim['start_below']:g}%: nothing primed")
            return None

    def small_done(self, model):
        """Whether a window of this route and model already primed its small rows (the Codex plan: once, Sol)."""
        return any(r.get("small") and r.get("primed") and r.get("model") == model for r in self.window_rows())

    def reset_inside(self, t_end, after=None):
        """Whether the provider's reset fell inside the window: the reset time of its first reading has passed by its
        end; with no reset time, the local ISO week changed; or the meter reads lower after than before."""
        t0 = (self.fresh or {}).get("t")
        if self.first_reset_at is not None and self.first_reset_at <= t_end:
            return True
        if self.first_reset_at is None and t0 is not None and self.week(t0) != self.week(t_end):
            return True
        return after is not None and self.first is not None and after < self.first

    def charge(self, t_end, after=None, after_reset=None):
        """(points charged to the window, the reset time of the period it is charged to, reset inside)."""
        if self.first is None:
            return None, self.reset_at, False
        if self.reset_inside(t_end, after):
            spent = self.planned if self.planned is not None else self.sent * (self.prior or 0.0)
            return round(spent, 2), after_reset, True
        last = after if after is not None else self.last
        spent = max(0.0, last - self.first)
        if after is None and self.planned is not None:   # no reading after: the larger of the two
            spent = max(spent, self.planned)
        return round(spent, 2), (after_reset if after is not None and after_reset else self.reset_at), False

    def close(self, t, primed, small=False, smoke=False, after=(None, None)):
        """The window's row. `after`: the meter read again after the window, (reading, reset time)."""
        if not self.ledger:
            return
        with self._lock:
            a, a_reset = after if after else (None, None)
            if a is not None:
                self.last = float(a)
            spent, reset_at, inside = self.charge(t, a, a_reset)
            self._append({"route": self.route, "model": self.model, "window": self.window,
                          "week": self.week(t), "first": self.first, "last": self.last, "after": a,
                          "reset_at": reset_at, "reset_inside": inside, "spent": spent, "planned": self.planned,
                          "fresh": (self.fresh or {}).get("reading"), "requests": self.requests,
                          "requests_sent": self.sent, "primed": primed, "small": bool(small),
                          "smoke": bool(smoke), "at": now_iso(t)})


def codex_usage(url, login, timeout=20, now=None):
    """A fresh reading of the Codex plan's meter before a window's setup: the usage endpoint Codex CLI's own status
    reads (`/backend-api/wham/usage`, its `rate_limit.primary_window`, the window x-codex-primary-* names), with the
    login's access token. Not a model request. Returns (used percent, reset time) or (None, None); prints nothing."""
    import urllib.request
    now = time.time() if now is None else now
    headers = {"Authorization": "Bearer " + login.access, "Accept": "application/json", "User-Agent": "groundtruth"}
    if getattr(login, "account", None):
        headers["ChatGPT-Account-Id"] = login.account
    try:
        with ports.open_url(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
            body = json.load(r)
    except Exception:  # noqa: BLE001 - no reading: the window is refused, never started on a saved one
        return None, None
    w = ((body or {}).get("rate_limit") or {}).get("primary_window") or {}
    used = w.get("used_percent")
    if not isinstance(used, (int, float)) or isinstance(used, bool):
        return None, None
    reset = w.get("reset_at")
    if not isinstance(reset, (int, float)) and isinstance(w.get("reset_after_seconds"), (int, float)):
        reset = now + w["reset_after_seconds"]
    return float(used), (float(reset) if isinstance(reset, (int, float)) else None)
