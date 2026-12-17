"""Behaviour of the adaptive concurrency controller, checked against a simple server model.

Server model (fluid approximation): a server that can finish ``mu`` requests per second,
with a base latency ``w0``. With ``L`` requests in flight, each takes ``max(w0, L / mu)``
seconds, so throughput is ``min(L / w0, mu)``. Past the knee ``L* = mu * w0``, extra
concurrency only adds latency. That is the point the controller has to find.
"""
import asyncio

import pytest

from ocr2md.throttle import ERROR, OK, RATE_LIMITED, TIMEOUT, AdaptiveThrottler


def simulate(mu, w0, seconds, *, hard_cap=None, outcome_over_cap=RATE_LIMITED,
             initial=4, max_cap=128, dt=0.05):
    """Drive the controller in simulated time. Returns (throttler, samples).

    samples: (t, limit, throughput, errors_per_second) recorded every simulated step.
    """
    clock = {"t": 0.0}
    t = AdaptiveThrottler(initial, max_cap, clock=lambda: clock["t"])
    acc = 0.0
    samples = []
    while clock["t"] < seconds:
        limit = t.current
        latency = max(w0, limit / mu)
        completions_per_s = limit / latency
        acc += completions_per_s * dt
        n = int(acc)
        acc -= n
        errors = 0
        for _ in range(n):
            if hard_cap is not None and limit > hard_cap:
                t.record(outcome_over_cap)
                errors += 1
            else:
                t.record(OK, latency)
        clock["t"] += dt
        samples.append((clock["t"], limit, completions_per_s, errors / dt))
    return t, samples


def tail(samples, from_t):
    return [s for s in samples if s[0] >= from_t]


def test_converges_near_the_knee_and_keeps_throughput():
    mu, w0 = 2.7, 3.0          # knee = 8.1 requests in flight
    _, samples = simulate(mu, w0, seconds=300)
    late = tail(samples, 150)
    limits = [s[1] for s in late]
    throughput = sum(s[2] for s in late) / len(late)

    # The controller tolerates queueing up to TOLERANCE x base latency before cutting, so
    # the limit may sit above the knee. Throughput stays at capacity either way.
    assert max(limits) <= 3.5 * mu * w0, "must not run far past the saturation point"
    assert min(limits) >= 0.6 * mu * w0, "must not collapse below the knee"
    assert throughput >= 0.95 * mu, "must keep the server's full throughput"


def test_grows_quickly_when_the_server_is_healthy():
    _, samples = simulate(mu=1000.0, w0=3.0, seconds=60, max_cap=64)
    assert samples[-1][1] == 64, "with no strain it should reach the ceiling fast"


def test_backs_off_below_a_hard_server_limit():
    # The server answers 429 for anything above 20 requests in flight.
    _, samples = simulate(mu=50.0, w0=3.0, seconds=300, hard_cap=20)
    late = tail(samples, 150)
    assert max(s[1] for s in late) <= 25, "must settle near the 429 threshold"
    errors_late = sum(s[3] for s in late) / len(late)
    assert errors_late < 1.0, "should spend little time above the limit once settled"


def test_one_burst_of_errors_cuts_once_not_repeatedly():
    clock = {"t": 0.0}
    t = AdaptiveThrottler(initial=16, max_cap=64, clock=lambda: clock["t"])
    for _ in range(50):          # 50 timeouts at the same instant
        t.record(TIMEOUT)
    assert t.current == 8, "one cut of x0.5 per cooldown window, not 50 cuts"


def test_rate_limit_cut_is_gentler_than_timeout_cut():
    clock = {"t": 0.0}
    a = AdaptiveThrottler(initial=40, max_cap=64, clock=lambda: clock["t"])
    b = AdaptiveThrottler(initial=40, max_cap=64, clock=lambda: clock["t"])
    a.record(RATE_LIMITED)
    b.record(ERROR)
    assert a.current > b.current


def test_latency_inflation_alone_cuts_the_limit():
    clock = {"t": 0.0}
    t = AdaptiveThrottler(initial=8, max_cap=64, clock=lambda: clock["t"])
    # Establish a base latency of 2 s over a few healthy windows.
    for _ in range(3):
        for _ in range(8):
            t.record(OK, 2.0)
        clock["t"] += 6.0
        t.record(OK, 2.0)
    before = t.current
    # Now every response takes 7 s (3.5x base): the controller must cut, not grow.
    for _ in range(8):
        t.record(OK, 7.0)
    clock["t"] += 6.0
    t.record(OK, 7.0)
    assert t.current < before


def test_concurrency_gate_never_exceeds_current_limit():
    async def scenario():
        t = AdaptiveThrottler(initial=4, max_cap=4)
        inflight = peak = 0

        async def worker():
            nonlocal inflight, peak
            async with t.slot():
                inflight += 1
                peak = max(peak, inflight)
                await asyncio.sleep(0.005)
                inflight -= 1

        await asyncio.gather(*[worker() for _ in range(40)])
        return peak

    assert asyncio.run(scenario()) <= 4


def test_gate_grows_when_the_limit_is_raised():
    async def scenario():
        clock = {"t": 0.0}
        t = AdaptiveThrottler(initial=2, max_cap=16, clock=lambda: clock["t"])
        peak = 0
        inflight = 0

        async def worker():
            nonlocal inflight, peak
            async with t.slot():
                inflight += 1
                peak = max(peak, inflight)
                await asyncio.sleep(0.005)
                inflight -= 1
                t.record(OK, 0.001)

        for _ in range(3):
            clock["t"] += 6.0       # a healthy window closes (3 samples, >= 5 s): limit doubles
            for _ in range(3):
                t.record(OK, 0.001)
            await asyncio.gather(*[worker() for _ in range(8)])
        return peak, t.current

    peak, limit = asyncio.run(scenario())
    assert limit > 2
    assert peak > 2, "after the limit grows, more calls should run at once"


@pytest.mark.parametrize("mu", [1.0, 4.0])
def test_throughput_is_close_to_server_capacity_for_different_servers(mu):
    _, samples = simulate(mu, w0=3.0, seconds=300)
    late = tail(samples, 150)
    assert sum(s[2] for s in late) / len(late) >= 0.9 * mu


def test_base_latency_relearns_after_a_permanent_slowdown():
    clock = {"t": 0.0}
    t = AdaptiveThrottler(initial=2, max_cap=8, clock=lambda: clock["t"])
    for _ in range(4):              # healthy at 2 s: base learned from the first 3 windows
        for _ in range(3):
            t.record(OK, 2.0)
        clock["t"] += 6.0
    assert t._base == pytest.approx(2.0)
    for _ in range(16):             # server is now 7 s for good: cuts run down to the reset level
        for _ in range(3):
            t.record(OK, 7.0)
        clock["t"] += 6.0
    assert t._base == pytest.approx(7.0)


def test_ceiling_limits_regrowth_during_the_hold_then_releases():
    clock = {"t": 0.0}
    t = AdaptiveThrottler(initial=40, max_cap=64, clock=lambda: clock["t"])
    t.record(RATE_LIMITED)          # 40 -> 28, ceiling = 40 for 60 s
    during, after = [], []
    for _ in range(20):             # healthy windows, 6 s apart (~120 s)
        for _ in range(3):
            t.record(OK, 1.0)
        clock["t"] += 6.0
        (during if clock["t"] < 60 else after).append(t.current)
    assert max(during) <= 36, "growth must stop at 90 % of the 429 level during the hold"
    assert max(after) > 36, "after the hold the controller may probe past it again"
