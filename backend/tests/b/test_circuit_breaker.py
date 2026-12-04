import asyncio
import logging

import pytest

from utils import circuit_breaker as cb
from utils.circuit_breaker import CircuitBreaker, CircuitOpen


class FakeClock:
    """A clock the test moves by hand, so no test waits for real time."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class BusinessError(Exception):
    """An error that the called system raises on purpose, such as 'order not found'."""


def make(**kwargs) -> tuple[CircuitBreaker, FakeClock]:
    clock = FakeClock()
    kwargs.setdefault("failure_threshold", 3)
    kwargs.setdefault("reset_timeout_s", 30.0)
    return CircuitBreaker("test", clock=clock, **kwargs), clock


async def fail(breaker: CircuitBreaker) -> None:
    with pytest.raises(ConnectionError):
        async with breaker:
            raise ConnectionError("down")


async def succeed(breaker: CircuitBreaker) -> None:
    async with breaker:
        pass


async def trip(breaker: CircuitBreaker, times: int = 3) -> None:
    for _ in range(times):
        await fail(breaker)


# ---- closed ----


async def test_a_successful_call_passes_through_and_the_breaker_stays_closed():
    breaker, _ = make()
    await succeed(breaker)
    assert breaker.state() == "closed"


async def test_failures_below_the_threshold_keep_it_closed():
    breaker, _ = make(failure_threshold=3)
    await trip(breaker, 2)
    assert breaker.state() == "closed"
    assert breaker.snapshot()["consecutive_failures"] == 2


async def test_a_success_resets_the_count_so_only_consecutive_failures_open_it():
    breaker, _ = make(failure_threshold=3)
    await trip(breaker, 2)
    await succeed(breaker)
    await trip(breaker, 2)
    assert breaker.state() == "closed"


async def test_the_threshold_opens_it():
    breaker, _ = make(failure_threshold=3)
    await trip(breaker, 3)
    assert breaker.state() == "open"


async def test_the_context_manager_never_swallows_the_exception():
    breaker, _ = make()
    with pytest.raises(ConnectionError, match="down"):
        async with breaker:
            raise ConnectionError("down")


# ---- open ----


async def test_open_fails_fast_and_the_call_body_never_runs():
    breaker, _ = make()
    await trip(breaker)
    ran = False
    with pytest.raises(CircuitOpen) as info:
        async with breaker:
            ran = True
    assert not ran
    assert info.value.name == "test"
    assert info.value.retry_in_s == pytest.approx(30.0)


async def test_retry_in_counts_down_with_the_clock():
    breaker, clock = make(reset_timeout_s=30.0)
    await trip(breaker)
    clock.advance(12)
    with pytest.raises(CircuitOpen) as info:
        async with breaker:
            pass
    assert info.value.retry_in_s == pytest.approx(18.0)
    assert breaker.snapshot()["retry_in_s"] == pytest.approx(18.0)


async def test_it_stays_open_until_the_timeout_and_is_half_open_from_then_on():
    breaker, clock = make(reset_timeout_s=30.0)
    await trip(breaker)
    clock.advance(29.9)
    assert breaker.state() == "open"
    clock.advance(0.1)
    assert breaker.state() == "half_open"


# ---- half-open ----


async def test_a_successful_probe_closes_the_breaker_and_resets_the_count():
    breaker, clock = make()
    await trip(breaker)
    clock.advance(30)
    await succeed(breaker)
    assert breaker.state() == "closed"
    assert breaker.snapshot()["consecutive_failures"] == 0
    # fully closed again: it takes a whole new run of failures to open it
    await trip(breaker, 2)
    assert breaker.state() == "closed"


async def test_a_failed_probe_reopens_it_with_a_fresh_timeout():
    breaker, clock = make(reset_timeout_s=30.0)
    await trip(breaker)
    clock.advance(30)
    await fail(breaker)  # the probe
    assert breaker.state() == "open"
    clock.advance(29.9)  # counted from the failed probe, not from the first opening
    assert breaker.state() == "open"
    clock.advance(0.1)
    assert breaker.state() == "half_open"


async def test_only_half_open_max_calls_probes_get_through_at_the_same_time():
    breaker, clock = make(half_open_max_calls=2)
    await trip(breaker)
    clock.advance(30)

    entered: list[int] = []
    gate = asyncio.Event()

    async def call() -> str:
        try:
            async with breaker:
                entered.append(1)
                await gate.wait()
            return "ok"
        except CircuitOpen:
            return "rejected"

    tasks = [asyncio.create_task(call()) for _ in range(5)]
    await asyncio.sleep(0)  # every task runs up to the gate, or is turned away
    assert len(entered) == 2
    gate.set()
    results = await asyncio.gather(*tasks)
    assert sorted(results) == ["ok", "ok", "rejected", "rejected", "rejected"]
    assert breaker.state() == "closed"


async def test_a_cancelled_probe_gives_its_slot_back_without_changing_the_state():
    breaker, clock = make(half_open_max_calls=1)
    await trip(breaker)
    clock.advance(30)

    started = asyncio.Event()

    async def probe() -> None:
        async with breaker:
            started.set()
            await asyncio.Event().wait()  # never finishes by itself

    task = asyncio.create_task(probe())
    await started.wait()
    with pytest.raises(CircuitOpen):  # the one slot is taken
        async with breaker:
            pass
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert breaker.state() == "half_open"
    await succeed(breaker)  # the slot is free again, and this probe closes it
    assert breaker.state() == "closed"


# ---- what counts as a failure ----


async def test_a_timeout_counts_as_a_failure_by_default():
    breaker, _ = make(failure_threshold=2)
    for _ in range(2):
        with pytest.raises(TimeoutError):  # asyncio.TimeoutError is this same class
            async with breaker:
                raise TimeoutError
    assert breaker.state() == "open"


async def test_ignored_exceptions_never_open_the_breaker_and_end_a_streak_of_failures():
    breaker, _ = make(failure_threshold=2, ignored=(BusinessError,))
    for _ in range(10):
        with pytest.raises(BusinessError):
            async with breaker:
                raise BusinessError
    assert breaker.state() == "closed"
    # a business error means the system answered, so it breaks the run of failures
    await fail(breaker)
    with pytest.raises(BusinessError):
        async with breaker:
            raise BusinessError
    await fail(breaker)
    assert breaker.state() == "closed"


async def test_an_exception_outside_counted_is_neither_a_failure_nor_a_success():
    breaker, _ = make(failure_threshold=2, counted=(ConnectionError,))
    await fail(breaker)
    for _ in range(5):
        with pytest.raises(ValueError):
            async with breaker:
                raise ValueError("a bug in our own code")
    assert breaker.snapshot()["consecutive_failures"] == 1  # untouched: not counted, not reset
    await fail(breaker)
    assert breaker.state() == "open"


async def test_ignored_wins_over_counted():
    breaker, _ = make(failure_threshold=1, counted=(Exception,), ignored=(BusinessError,))
    with pytest.raises(BusinessError):
        async with breaker:
            raise BusinessError
    assert breaker.state() == "closed"


# ---- error responses (no exception) ----


async def test_record_failure_inside_the_block_counts_once_and_the_exit_does_not_undo_it():
    breaker, _ = make(failure_threshold=2)
    async with breaker:
        breaker.record_failure()  # for example an HTTP 503 response
    assert breaker.snapshot()["consecutive_failures"] == 1  # not reset to 0 by the clean exit
    async with breaker:
        breaker.record_failure()
    assert breaker.state() == "open"


async def test_record_failure_in_a_half_open_probe_reopens_it():
    breaker, clock = make()
    await trip(breaker)
    clock.advance(30)
    async with breaker:
        breaker.record_failure()
    assert breaker.state() == "open"


async def test_record_success_inside_the_block_is_not_overridden_by_a_later_exception():
    breaker, _ = make(failure_threshold=1)
    with pytest.raises(ConnectionError):
        async with breaker:
            breaker.record_success()
            raise ConnectionError("after the answer arrived")
    assert breaker.state() == "closed"


async def test_record_failure_and_record_success_work_outside_a_block_too():
    breaker, _ = make(failure_threshold=2)
    breaker.record_failure()
    breaker.record_success()
    breaker.record_failure()
    assert breaker.state() == "closed"
    breaker.record_failure()
    assert breaker.state() == "open"


# ---- a call that began before a state change ----


async def test_a_slow_call_that_started_before_the_breaker_changed_state_does_not_affect_the_new_state():
    breaker, clock = make(failure_threshold=1)
    gate = asyncio.Event()
    started = asyncio.Event()

    async def slow_call() -> None:
        try:
            async with breaker:
                started.set()
                await gate.wait()
                raise ConnectionError("finally failed")
        except ConnectionError:
            pass

    slow = asyncio.create_task(slow_call())
    await started.wait()
    await fail(breaker)  # opens it while the slow call is still running
    clock.advance(30)
    await succeed(breaker)  # the probe closes it
    assert breaker.state() == "closed"

    gate.set()
    await slow  # its failure belongs to the old state
    assert breaker.state() == "closed"
    assert breaker.snapshot()["consecutive_failures"] == 0


# ---- state changes: logging and callback ----


async def test_every_state_change_calls_the_callback_in_order():
    changes: list[tuple[str, str, str]] = []
    breaker, clock = make(on_state_change=lambda name, old, new: changes.append((name, old, new)))
    await trip(breaker)
    clock.advance(30)
    breaker.state()  # the open -> half_open change happens when it is looked at
    await succeed(breaker)
    assert changes == [
        ("test", "closed", "open"),
        ("test", "open", "half_open"),
        ("test", "half_open", "closed"),
    ]


async def test_every_state_change_writes_one_warning_without_a_request_id(caplog):
    breaker, _ = make()
    with caplog.at_level(logging.WARNING, logger="circuit_breaker"):
        await trip(breaker)
    messages = [r.getMessage() for r in caplog.records if r.name == "circuit_breaker"]
    assert messages == ["Circuit breaker 'test': closed -> open"]


async def test_a_callback_that_raises_does_not_break_the_call_or_the_state_change():
    def broken(name: str, old: str, new: str) -> None:
        raise RuntimeError("audit log is down")

    breaker, _ = make(failure_threshold=1, on_state_change=broken)
    await fail(breaker)  # the ConnectionError still reaches the caller; the RuntimeError does not
    assert breaker.state() == "open"


# ---- reading ----


async def test_snapshot_has_the_fields_the_ops_page_needs():
    breaker, _ = make()
    closed = breaker.snapshot()
    assert closed == {
        "name": "test",
        "state": "closed",
        "consecutive_failures": 0,
        "opened_at": None,
        "retry_in_s": 0.0,
    }
    await trip(breaker)
    opened = breaker.snapshot()
    assert (opened["state"], opened["consecutive_failures"]) == ("open", 3)
    assert opened["opened_at"] is not None


# ---- registry ----


def test_get_breaker_returns_one_shared_instance_per_name(monkeypatch):
    monkeypatch.setattr(cb, "_BREAKERS", {})
    first = cb.get_breaker("whatsapp", failure_threshold=2)
    again = cb.get_breaker("whatsapp", failure_threshold=99)  # ignored: the first call decides
    other = cb.get_breaker("tally")
    assert first is again
    assert first is not other
    assert cb.all_breakers() == [first, other]


@pytest.mark.parametrize(
    "kwargs",
    [{"failure_threshold": 0}, {"half_open_max_calls": 0}, {"reset_timeout_s": -1}],
)
def test_nonsense_settings_are_rejected(kwargs):
    with pytest.raises(ValueError):
        CircuitBreaker("bad", **kwargs)
