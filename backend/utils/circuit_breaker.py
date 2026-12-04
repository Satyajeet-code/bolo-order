"""
Circuit breaker: stops calling an outside system that keeps failing, so a dead Tally, WhatsApp or Gemini fallback
fails fast instead of making every request wait for a timeout.

Usage:
    breaker = get_breaker("tally", failure_threshold=5, reset_timeout_s=30)
    try:
        async with breaker:
            response = await client.post(...)
            if response.status_code >= 500:
                breaker.record_failure()  # an error *response*, not an exception
    except CircuitOpen as e:
        ...  # treat like a retryable error; e.retry_in_s says how long until the next probe

States:
    closed     calls go through; consecutive failures are counted. At `failure_threshold` the breaker opens.
    open       calls fail at once with CircuitOpen until `reset_timeout_s` has passed, then it turns half-open.
    half_open  up to `half_open_max_calls` probe calls go through, and the rest get CircuitOpen.
               One success closes the breaker. One failure opens it again with a fresh timeout.

What counts, for a call made inside `async with breaker`:
    failure  an exception that is in `counted` and not in `ignored` (asyncio.TimeoutError is an Exception, so a
             timeout counts by default), or a call to record_failure().
    success  no exception, an exception in `ignored` (a business error that A or B raise on purpose: the system
             answered, so it is up), or a call to record_success().
    neither  an exception that is not in `counted` at all, such as asyncio.CancelledError. A cancelled half-open
             probe gives its slot back without closing or opening the breaker.
The context manager never swallows an exception.

Concurrency: every state change below runs without an `await`, so on one event loop it cannot be interleaved with
another coroutine. That is why there is no asyncio.Lock: record_failure() and record_success() are plain methods
(callers use them from sync code too), and a lock around the async part alone would guard nothing. If this code
ever gains an `await` inside a state change, that guarantee is gone and a lock is needed.

A call that started before the breaker changed state does not count towards the new state: a slow call that began
while it was closed and fails after it has opened must not re-open a breaker that has just closed again.

Every state change writes one log line and calls `on_state_change(name, old, new)`. A uses the callback to write
audit_log. The line has no request_id: a state change is not tied to one request.
"""

import time
from collections.abc import Callable
from contextvars import ContextVar
from datetime import UTC, datetime
from types import TracebackType
from typing import Any, Literal

from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

State = Literal["closed", "open", "half_open"]
_Outcome = Literal["success", "failure", "neutral"]


class CircuitOpen(Exception):
    """The breaker is open (or half-open with every probe slot taken), so the call was not made."""

    def __init__(self, name: str, retry_in_s: float):
        self.name = name
        self.retry_in_s = retry_in_s
        super().__init__(f"circuit breaker '{name}' is open, retry in {retry_in_s:.1f}s")


class _Ticket:
    """One call that the breaker let through. It remembers which state the breaker was in at that moment."""

    __slots__ = ("epoch", "probe", "resolved")

    def __init__(self, epoch: int, probe: bool):
        self.epoch = epoch  # the breaker's state-change counter when the call started
        self.probe = probe  # True when it was let through in the half-open state
        self.resolved = False  # record_success()/record_failure() inside the call settle it before the exit does


class CircuitBreaker:
    def __init__(
        self,
        name: str,
        *,
        failure_threshold: int = 5,
        reset_timeout_s: float = 30.0,
        half_open_max_calls: int = 1,
        counted: tuple[type[BaseException], ...] = (Exception,),
        ignored: tuple[type[BaseException], ...] = (),
        clock: Callable[[], float] = time.monotonic,
        on_state_change: Callable[[str, str, str], None] | None = None,
    ):
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be at least 1")
        if half_open_max_calls < 1:
            raise ValueError("half_open_max_calls must be at least 1")
        if reset_timeout_s < 0:
            raise ValueError("reset_timeout_s must not be negative")
        self.name = name
        self._failure_threshold = failure_threshold
        self._reset_timeout_s = reset_timeout_s
        self._half_open_max_calls = half_open_max_calls
        self._counted = counted
        self._ignored = ignored
        self._clock = clock
        self._on_state_change = on_state_change

        self._state: State = "closed"
        self._consecutive_failures = 0
        self._opened_at: float | None = None  # on `clock`, for the timeout
        self._opened_at_wall: datetime | None = None  # for the ops page only
        self._probes_in_flight = 0
        self._epoch = 0  # goes up on every state change
        # The calls now inside `async with breaker`, per task, innermost last. A ContextVar keeps two tasks that
        # use the same shared breaker from seeing each other's ticket.
        self._tickets: ContextVar[tuple[_Ticket, ...]] = ContextVar(f"circuit_breaker_tickets_{name}", default=())

    # ---- the context manager ----

    async def __aenter__(self) -> "CircuitBreaker":
        ticket = self._admit()  # raises CircuitOpen; then __aexit__ is not called, and no ticket was taken
        self._tickets.set(self._tickets.get() + (ticket,))
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> bool:
        stack = self._tickets.get()
        if stack:
            self._tickets.set(stack[:-1])
            self._resolve(stack[-1], self._classify(exc))
        return False  # never swallow

    # ---- recording a result by hand ----

    def record_failure(self) -> None:
        """Count an error response as a failure. Inside `async with breaker` it settles that call, so the exit
        does not then count it as a success. Outside one, it acts on the breaker directly."""
        self._record("failure")

    def record_success(self) -> None:
        """Count a good response. Same rules as record_failure()."""
        self._record("success")

    # ---- reading ----

    def state(self) -> State:
        self._refresh()
        return self._state

    def snapshot(self) -> dict[str, Any]:
        """For the ops page: {name, state, consecutive_failures, opened_at, retry_in_s}."""
        self._refresh()
        return {
            "name": self.name,
            "state": self._state,
            "consecutive_failures": self._consecutive_failures,
            "opened_at": self._opened_at_wall.isoformat() if self._opened_at_wall else None,
            "retry_in_s": round(self._retry_in_s(), 3) if self._state == "open" else 0.0,
        }

    # ---- internals (no await in any of them) ----

    def _classify(self, exc: BaseException | None) -> _Outcome:
        if exc is None or isinstance(exc, self._ignored):
            return "success"
        if isinstance(exc, self._counted):
            return "failure"
        return "neutral"

    def _record(self, outcome: _Outcome) -> None:
        stack = self._tickets.get()
        if stack:
            self._resolve(stack[-1], outcome)
            return
        self._refresh()
        self._apply(outcome)

    def _admit(self) -> _Ticket:
        self._refresh()
        if self._state == "open":
            raise CircuitOpen(self.name, self._retry_in_s())
        if self._state == "half_open":
            if self._probes_in_flight >= self._half_open_max_calls:
                raise CircuitOpen(self.name, 0.0)  # a probe is already out; it decides what happens next
            self._probes_in_flight += 1
            return _Ticket(self._epoch, probe=True)
        return _Ticket(self._epoch, probe=False)

    def _resolve(self, ticket: _Ticket, outcome: _Outcome) -> None:
        if ticket.resolved:
            return
        ticket.resolved = True
        self._refresh()
        if ticket.epoch != self._epoch:
            return  # the breaker changed state while this call ran: its result says nothing about the new state
        if outcome == "neutral":
            if ticket.probe:
                self._probes_in_flight -= 1  # give the probe slot back
            return
        self._apply(outcome)

    def _apply(self, outcome: _Outcome) -> None:
        if outcome == "neutral":
            return
        if outcome == "success":
            if self._state == "half_open":
                self._transition("closed")
            elif self._state == "closed":
                self._consecutive_failures = 0
        else:  # failure
            if self._state == "half_open":
                self._transition("open")
            elif self._state == "closed":
                self._consecutive_failures += 1
                if self._consecutive_failures >= self._failure_threshold:
                    self._transition("open")

    def _refresh(self) -> None:
        """Open turns half-open once the timeout has passed. It is time-based, so it is checked on every look."""
        if self._state == "open" and self._opened_at is not None:
            if self._clock() - self._opened_at >= self._reset_timeout_s:
                self._transition("half_open")

    def _retry_in_s(self) -> float:
        if self._opened_at is None:
            return 0.0
        return max(0.0, self._reset_timeout_s - (self._clock() - self._opened_at))

    def _transition(self, new: State) -> None:
        old = self._state
        self._state = new
        self._epoch += 1
        self._probes_in_flight = 0
        if new == "open":
            self._opened_at = self._clock()
            self._opened_at_wall = datetime.now(UTC)
        elif new == "closed":
            self._consecutive_failures = 0
            self._opened_at = None
            self._opened_at_wall = None
        logger.warning("Circuit breaker '%s': %s -> %s", self.name, old, new)
        if self._on_state_change is not None:
            try:
                self._on_state_change(self.name, old, new)
            except Exception as e:  # a broken callback must never break the call that triggered the change
                logger.error(
                    "Circuit breaker '%s': on_state_change callback failed", self.name, exc_info=safe_exc_info(e)
                )


_BREAKERS: dict[str, CircuitBreaker] = {}


def get_breaker(name: str, **kwargs: Any) -> CircuitBreaker:
    """One shared instance per name. The first call for a name decides its settings; later kwargs are ignored."""
    breaker = _BREAKERS.get(name)
    if breaker is None:
        breaker = _BREAKERS[name] = CircuitBreaker(name, **kwargs)
    return breaker


def all_breakers() -> list[CircuitBreaker]:
    """Every breaker created so far, for the ops page."""
    return list(_BREAKERS.values())
