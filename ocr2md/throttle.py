"""Adaptive concurrency for one conversion run.

The controller raises the number of in-flight API calls while the server keeps
answering quickly, and lowers it as soon as the server shows strain. It does
not need a configured limit. It finds the level where extra parallel requests
stop making the run faster, and stays close to it.

Signals
-------
Hard (reacted to immediately, at most one cut per window):
    timeout, 5xx or transport error  -> cap x HARD_CUT
    HTTP 429                         -> cap x RATE_LIMIT_CUT

Soft (checked once per window):
    median latency of the window > TOLERANCE x base latency  -> cap x SOFT_CUT

Growth (once per healthy window, i.e. no hard signal and no latency inflation):
    before the first strain signal:   slow start, cap x 2
    after it:                         congestion avoidance, cap += max(1, GROWTH_PCT x cap)

Ceiling memory: the level where strain appeared is remembered for CEILING_HOLD_SECS.
During that time growth stops at CEILING_SAFETY x that level, so the controller does
not climb straight back into the same 429s. After the hold it may probe again.

The base latency is the median of the first BASE_SAMPLES healthy windows (measured at
low load, where nothing queues). A minimum would be biased low by one lucky window and
make ordinary queueing look like saturation. If latency stays inflated while the limit
is already at BASE_RESET_LIMIT or below, the server has moved to a slower level for good,
so the base is relearned.
"""

import asyncio
import logging
import statistics
import time

logger = logging.getLogger(__name__)

# ── tuning knobs ──────────────────────────────────────────────────────────────
WINDOW_SECS     = 5.0    # decision window
MIN_SAMPLES     = 3      # a window closes once it has this many ok responses ...
MAX_WINDOW_SECS = 15.0   # ... or after this long (slow responses, low concurrency)
TOLERANCE       = 3.0    # window latency above this x base means the server is saturating
BASE_RESET_LIMIT = 4    # inflated latency at or below this limit means the base is stale
BASE_SAMPLES   = 3      # healthy windows used to learn the base latency
HARD_CUT        = 0.5    # timeout / 5xx / transport error
RATE_LIMIT_CUT  = 0.7    # HTTP 429
SOFT_CUT        = 0.8    # latency inflation
GROWTH_PCT      = 0.10   # congestion-avoidance step
CEILING_HOLD_SECS = 60.0 # how long a strain level stays a soft ceiling
CEILING_SAFETY  = 0.9    # growth stops at this share of the remembered ceiling
# ─────────────────────────────────────────────────────────────────────────────

OK = "ok"
RATE_LIMITED = "rate_limited"
ERROR = "error"
TIMEOUT = "timeout"


class AdaptiveThrottler:
    """Concurrency gate that adapts to server feedback (single event loop).

    Usage::

        throttler = AdaptiveThrottler(initial=16, max_cap=64)

        async with throttler.slot():
            t0 = time.monotonic()
            ...                                           # one API call
            throttler.record(OK, time.monotonic() - t0)   # or record(TIMEOUT), ...
    """

    def __init__(self, initial: int, max_cap: int | None = None, *, clock=time.monotonic) -> None:
        self._clock = clock
        self._min_cap = 1
        self._max_cap = max(1, max_cap or initial)
        self._limit = float(min(max(1, initial), self._max_cap))
        self._held = 0
        self._waiters: list[asyncio.Future] = []

        self._slow_start = True
        self._base: float | None = None
        self._base_samples: list[float] = []
        self._ceiling: float | None = None
        self._ceiling_until = 0.0
        self._cut_until = 0.0
        self._win_start: float | None = None
        self._win_latencies: list[float] = []
        self._win_strain = False

    # ── public ───────────────────────────────────────────────────────────────

    @property
    def current(self) -> int:
        """Number of calls currently allowed in flight."""
        return max(1, int(self._limit))

    def slot(self) -> "_SlotCtx":
        """``async with throttler.slot():`` holds one permit while the block runs."""
        return _SlotCtx(self)

    def record(self, outcome: str, latency: float = 0.0) -> None:
        """Report one API attempt. ``outcome`` is OK, RATE_LIMITED, ERROR or TIMEOUT."""
        now = self._clock()
        if self._win_start is None:
            self._win_start = now

        if outcome == OK:
            self._win_latencies.append(latency)
        else:
            self._win_strain = True
            factor = RATE_LIMIT_CUT if outcome == RATE_LIMITED else HARD_CUT
            if now >= self._cut_until:
                self._cut(factor, outcome, now)
                self._cut_until = now + WINDOW_SECS

        elapsed = now - self._win_start
        if elapsed >= WINDOW_SECS and (
            len(self._win_latencies) >= MIN_SAMPLES or elapsed >= MAX_WINDOW_SECS
        ):
            self._close_window(now)

    # ── decisions ────────────────────────────────────────────────────────────

    def _close_window(self, now: float) -> None:
        latencies, strain = self._win_latencies, self._win_strain
        self._win_start = now
        self._win_latencies = []
        self._win_strain = False

        if strain or not latencies:
            return  # hard signals already acted; no growth on a strained window

        median = statistics.median(latencies)
        if self._base is None:
            self._base_samples.append(median)
            if len(self._base_samples) < BASE_SAMPLES:
                if self._slow_start:
                    self._set_limit(self._limit * 2, "slow start")
                return  # not enough evidence yet to judge latency
            self._base = statistics.median(self._base_samples)
        elif median > TOLERANCE * self._base and self._limit <= BASE_RESET_LIMIT:
            self._base = median  # slow even at low load: the server's level has changed

        if median > TOLERANCE * self._base:
            self._cut(SOFT_CUT, f"latency {median:.1f}s vs base {self._base:.1f}s", now)
            return

        if self._slow_start:
            self._set_limit(self._limit * 2, "slow start")
            return

        target = self._limit + max(1.0, GROWTH_PCT * self._limit)
        if self._ceiling is not None:
            if now < self._ceiling_until:
                target = min(target, CEILING_SAFETY * self._ceiling)
            else:
                self._ceiling = None
        self._set_limit(target, "growth")

    def _cut(self, factor: float, reason: str, now: float) -> None:
        self._slow_start = False
        self._ceiling = self._limit
        self._ceiling_until = now + CEILING_HOLD_SECS
        self._set_limit(max(self._min_cap, self._limit * factor), f"cut: {reason}")

    def _set_limit(self, value: float, reason: str) -> None:
        value = min(float(self._max_cap), max(float(self._min_cap), value))
        old = self.current
        self._limit = value
        if self.current != old:
            logger.info("concurrency %d -> %d (%s)", old, self.current, reason)
            self._wake_all()

    # ── gate ─────────────────────────────────────────────────────────────────

    def _wake_all(self) -> None:
        waiters, self._waiters = self._waiters, []
        for fut in waiters:
            if not fut.done():
                fut.set_result(None)

    async def _acquire(self) -> None:
        while self._held >= self.current:
            fut = asyncio.get_running_loop().create_future()
            self._waiters.append(fut)
            await fut
        self._held += 1

    def _release(self) -> None:
        self._held -= 1
        while self._waiters:
            fut = self._waiters.pop(0)
            if not fut.done():
                fut.set_result(None)
                break


class _SlotCtx:
    __slots__ = ("_t",)

    def __init__(self, t: AdaptiveThrottler) -> None:
        self._t = t

    async def __aenter__(self) -> None:
        await self._t._acquire()

    async def __aexit__(self, *_) -> None:
        self._t._release()
