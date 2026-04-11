"""Adaptive concurrency throttler.

Strategy
--------
Start at ``initial`` (ideally = number of items to process, so everything
fires at once) and auto-tune downward when the API starts pushing back.

Algorithm
---------
- Custom asyncio semaphore whose permit count can be raised *and* lowered at
  runtime without cancelling in-flight coroutines.
- 429 events are tracked in a sliding window (WINDOW_SECS).
- FIRST 429 in the window → immediate hard cut: new cap = max(MIN, cap * STEP_DOWN).
- Subsequent 429s in the same window → each one triggers another cut, so the
  throttler converges quickly when the API is genuinely overloaded.
- After PROBE_INTERVAL seconds with zero 429s → grow by STEP_UP_PCT of max_cap,
  slowly recovering headroom.
- Floor: MIN_CONCURRENCY (never go below this regardless of 429 rate).
- Ceiling: the ``initial`` value supplied at construction time.
"""

import asyncio
import logging
import time
from collections import deque

logger = logging.getLogger(__name__)

# ── tuning knobs ──────────────────────────────────────────────────────────────
MIN_CONCURRENCY = 4      # absolute floor
STEP_DOWN       = 0.40   # cut to 60 % of current cap on each 429 burst
STEP_UP_PCT     = 0.10   # grow by 10 % of max_cap per clean probe
WINDOW_SECS     = 8.0    # sliding window for 429 events
PROBE_INTERVAL  = 8.0    # seconds of clean operation before probing upward
# ─────────────────────────────────────────────────────────────────────────────


class AdaptiveThrottler:
    """Real-time adaptive concurrency controller for asyncio.

    Usage::

        throttler = AdaptiveThrottler(initial=len(pages))

        async with throttler.slot():
            result = await call_api(...)   # record_429 is called internally
                                           # by converter.py on HTTP 429

        await throttler.maybe_probe_up()  # call after each success
    """

    def __init__(self, initial: int) -> None:
        cap = max(MIN_CONCURRENCY, initial)
        self._cap      = cap
        self._max_cap  = cap
        self._value    = cap          # available permits
        self._waiters: deque[asyncio.Future] = deque()
        self._lock     = asyncio.Lock()

        self._events: deque[float] = deque()   # timestamps of recent 429s
        self._last_backoff   = 0.0
        self._last_clean_since = time.monotonic()
        self._shrink_pending = False           # dedupe concurrent shrink calls

    # ── public ───────────────────────────────────────────────────────────────

    @property
    def current(self) -> int:
        return self._cap

    def slot(self) -> "_SlotCtx":
        """``async with throttler.slot():`` — acquires / releases one permit."""
        return _SlotCtx(self)

    def record_429(self) -> None:
        """Signal that the API returned HTTP 429.  Thread-safe, non-blocking."""
        now = time.monotonic()
        self._events.append(now)
        self._prune(now)
        logger.debug("429 recorded — %d in %.0fs window", len(self._events), WINDOW_SECS)
        if not self._shrink_pending:
            self._shrink_pending = True
            asyncio.get_event_loop().call_soon(
                lambda: asyncio.ensure_future(self._shrink())
            )

    async def maybe_probe_up(self) -> None:
        """Call after each successful completion; grows cap if conditions are met."""
        now = time.monotonic()
        self._prune(now)
        if (
            len(self._events) == 0
            and self._cap < self._max_cap
            and (now - self._last_clean_since) >= PROBE_INTERVAL
        ):
            await self._grow()

    # ── internal ─────────────────────────────────────────────────────────────

    async def _shrink(self) -> None:
        async with self._lock:
            self._shrink_pending = False
            new_cap = max(MIN_CONCURRENCY, int(self._cap * (1 - STEP_DOWN)))
            if new_cap >= self._cap:
                return
            old, self._cap = self._cap, new_cap
            # Reclaim unallocated permits from the pool (never steal in-flight ones)
            reclaim = min(old - new_cap, self._value)
            self._value -= reclaim
            self._last_backoff = time.monotonic()
            self._last_clean_since = self._last_backoff
        logger.warning("⬇  conc %d → %d", old, new_cap)

    async def _grow(self) -> None:
        async with self._lock:
            step = max(1, int(self._max_cap * STEP_UP_PCT))
            new_cap = min(self._max_cap, self._cap + step)
            if new_cap <= self._cap:
                return
            old, self._cap = self._cap, new_cap
            self._last_clean_since = time.monotonic()
            # Release new permits (may directly wake waiting coroutines)
            for _ in range(new_cap - old):
                if self._waiters:
                    fut = self._waiters.popleft()
                    if not fut.done():
                        fut.set_result(None)
                else:
                    self._value += 1
        logger.info("⬆  conc %d → %d", old, new_cap)

    def _prune(self, now: float) -> None:
        cutoff = now - WINDOW_SECS
        while self._events and self._events[0] < cutoff:
            self._events.popleft()
        if not self._events and self._last_clean_since <= self._last_backoff:
            self._last_clean_since = now

    # ── semaphore primitives ──────────────────────────────────────────────────

    async def _acquire(self) -> None:
        async with self._lock:
            if self._value > 0:
                self._value -= 1
                return
            loop = asyncio.get_running_loop()
            fut: asyncio.Future = loop.create_future()
            self._waiters.append(fut)
        await fut

    async def _release(self) -> None:
        async with self._lock:
            while self._waiters:
                fut = self._waiters.popleft()
                if not fut.done():
                    fut.set_result(None)
                    return
            self._value += 1


class _SlotCtx:
    __slots__ = ("_t",)

    def __init__(self, t: AdaptiveThrottler) -> None:
        self._t = t

    async def __aenter__(self) -> None:
        await self._t._acquire()

    async def __aexit__(self, *_) -> None:
        await self._t._release()
