import logging
import sys
import uuid
from datetime import UTC, datetime

import pytest

from services.dead_letter_service import (
    DEAD_LETTER_MARKER,
    MAX_ERROR_LENGTH,
    DeadLetterNotFound,
    DeadLetterNotRetryable,
    DeadLetterService,
    OutboxNotConnected,
)
from services.outbox.types import OutboxRow

PHONE = "+919876543210"
LOGGER_NAME = "dead_letter_service"


class FakeTransaction:
    def __init__(self, events: list[str]):
        self.events = events

    async def __aenter__(self):
        self.events.append("tx_begin")
        return self

    async def __aexit__(self, exc_type, exc, tb):
        self.events.append("tx_rollback" if exc_type else "tx_commit")
        return False


class FakeConn:
    """Stands in for the asyncpg connection: only what the service uses, and it records what happened."""

    def __init__(self, events: list[str]):
        self.events = events

    def transaction(self) -> FakeTransaction:
        return FakeTransaction(self.events)


class FakeDeadLetterRepository:
    """The same rules as the SQL of DeadLetterRepository, in a dict (the SQL is tested in test_dead_letter_db.py)."""

    def __init__(self, events: list[str], *, fail: bool = False):
        self.events = events
        self.fail = fail
        self.rows: dict[uuid.UUID, dict] = {}

    async def record(self, row: OutboxRow, final_error: str) -> bool:
        if self.fail:
            raise ConnectionError(f"database is down, key ({PHONE}) is secret")
        existing = self.rows.get(row.id)
        if existing is not None and existing["retried_at"] is None:
            return False
        self.rows[row.id] = {
            "outbox_id": row.id,
            "distributor_id": row.distributor_id,
            "attempts": row.attempts,
            "final_error": final_error,
            "retried_at": None,
            "retried_by": None,
        }
        return True

    async def list_recent(self, distributor_id, limit):
        self.listed_with = (distributor_id, limit)
        return [{"outbox_id": k} for k in self.rows]

    async def mark_retried(self, outbox_id, actor_id, distributor_id) -> bool:
        row = self.rows.get(outbox_id)
        if row is None or (distributor_id is not None and row["distributor_id"] != distributor_id):
            return False
        row["retried_at"] = datetime.now(UTC)
        row["retried_by"] = actor_id
        self.events.append("mark_retried")
        return True


class FakeOutboxRepository:
    def __init__(self, events: list[str], *, can_reset: bool = True):
        self.events = events
        self.can_reset = can_reset

    async def reset_for_retry(self, outbox_id) -> bool:
        self.events.append("reset")
        return self.can_reset


def make_row(**overrides) -> OutboxRow:
    values = {
        "id": uuid.uuid4(),
        "distributor_id": uuid.uuid4(),
        "order_id": uuid.uuid4(),
        "target": "whatsapp",
        "action": "confirm",
        "payload": {"to_e164": PHONE, "shop_name": "Sharma General Store"},
        "status": "in_progress",
        "attempts": 8,
        "max_attempts": 8,
        "created_at": datetime.now(UTC),
        "last_error": None,
    }
    values.update(overrides)
    return OutboxRow(**values)


def make_service(*, fail: bool = False, can_reset: bool = True) -> tuple[DeadLetterService, list[str]]:
    events: list[str] = []
    service = DeadLetterService(request_id="test-request", conn=FakeConn(events))  # type: ignore[arg-type]
    service.dead_letter_repo = FakeDeadLetterRepository(events, fail=fail)  # type: ignore[assignment]
    service.outbox_repo = FakeOutboxRepository(events, can_reset=can_reset)
    return service, events


def marker_lines(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == LOGGER_NAME and DEAD_LETTER_MARKER in r.getMessage()]


# ---- dead_letter() ----


async def test_a_dead_letter_is_recorded_and_one_alert_line_is_written(caplog):
    service, _ = make_service()
    row = make_row()
    with caplog.at_level(logging.DEBUG, logger=LOGGER_NAME):
        await service.dead_letter(row, "token expired")

    assert list(service.dead_letter_repo.rows) == [row.id]  # type: ignore[attr-defined]
    lines = marker_lines(caplog)
    assert len(lines) == 1
    message = lines[0].getMessage()
    assert lines[0].levelno == logging.ERROR
    assert message.startswith("request_id: 'test-request'")
    for expected in (str(row.id), str(row.order_id), "whatsapp", "confirm"):
        assert expected in message


async def test_the_alert_line_never_holds_the_payload_or_the_error_text(caplog):
    service, _ = make_service()
    with caplog.at_level(logging.DEBUG, logger=LOGGER_NAME):
        await service.dead_letter(make_row(), f"Meta said the number {PHONE} is invalid")

    assert PHONE not in caplog.text
    assert "Sharma General Store" not in caplog.text
    assert "invalid" not in caplog.text


async def test_calling_it_twice_leaves_one_row_and_raises_the_alert_once(caplog):
    service, _ = make_service()
    row = make_row()
    with caplog.at_level(logging.DEBUG, logger=LOGGER_NAME):
        await service.dead_letter(row, "first")
        await service.dead_letter(row, "second")

    assert len(service.dead_letter_repo.rows) == 1  # type: ignore[attr-defined]
    assert len(marker_lines(caplog)) == 1  # the second line must not match the alert filter


async def test_a_job_that_was_retried_and_died_again_is_recorded_and_alerted_again(caplog):
    service, _ = make_service()
    row = make_row()
    with caplog.at_level(logging.DEBUG, logger=LOGGER_NAME):
        await service.dead_letter(row, "first death")
        await service.retry_dead_letter(row.id, uuid.uuid4(), _noop_enqueue)
        await service.dead_letter(row, "second death")

    assert len(marker_lines(caplog)) == 2
    stored = service.dead_letter_repo.rows[row.id]  # type: ignore[attr-defined]
    assert stored["final_error"] == "second death"
    assert stored["retried_at"] is None  # open again, so it shows up on the ops page again


async def test_a_long_error_is_cut_before_it_is_stored():
    service, _ = make_service()
    row = make_row()
    await service.dead_letter(row, "x" * 5000)
    stored = service.dead_letter_repo.rows[row.id]["final_error"]  # type: ignore[attr-defined]
    assert len(stored) == MAX_ERROR_LENGTH and stored.endswith("...")


async def test_a_database_failure_is_logged_once_without_its_text_and_raised(caplog):
    service, _ = make_service(fail=True)
    with caplog.at_level(logging.DEBUG, logger=LOGGER_NAME):
        with pytest.raises(ConnectionError):  # A's transaction must see the error and roll back
            await service.dead_letter(make_row(), "boom")

    errors = [r for r in caplog.records if r.name == LOGGER_NAME and r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert DEAD_LETTER_MARKER not in errors[0].getMessage()  # a failed insert is not a recorded dead letter
    assert PHONE not in caplog.text  # safe_exc_info hides the driver's message


# ---- list_dead_letters() ----


@pytest.mark.parametrize("asked, used", [(100, 100), (0, 1), (-5, 1), (10_000, 500)])
async def test_the_listing_keeps_the_limit_in_range(asked, used):
    service, _ = make_service()
    distributor = uuid.uuid4()
    await service.list_dead_letters(distributor_id=distributor, limit=asked)
    assert service.dead_letter_repo.listed_with == (distributor, used)  # type: ignore[attr-defined]


# ---- retry_dead_letter() ----


async def _noop_enqueue(outbox_id):
    return None


async def test_a_retry_marks_it_resets_the_outbox_row_and_enqueues_once_after_the_commit():
    service, events = make_service()
    row = make_row()
    await service.dead_letter(row, "failed")
    actor = uuid.uuid4()

    async def enqueue(outbox_id):
        events.append(f"enqueue:{outbox_id}")

    await service.retry_dead_letter(row.id, actor, enqueue)

    assert events == ["tx_begin", "mark_retried", "reset", "tx_commit", f"enqueue:{row.id}"]
    stored = service.dead_letter_repo.rows[row.id]  # type: ignore[attr-defined]
    assert stored["retried_by"] == actor and stored["retried_at"] is not None


async def test_retrying_something_that_is_not_there_changes_and_enqueues_nothing():
    service, events = make_service()
    called = []

    async def enqueue(outbox_id):
        called.append(outbox_id)

    with pytest.raises(DeadLetterNotFound):
        await service.retry_dead_letter(uuid.uuid4(), uuid.uuid4(), enqueue)

    assert called == []
    assert "reset" not in events and events[-1] == "tx_rollback"


async def test_another_distributions_dead_letter_cannot_be_retried():
    service, events = make_service()
    row = make_row()
    await service.dead_letter(row, "failed")

    with pytest.raises(DeadLetterNotFound):
        await service.retry_dead_letter(row.id, uuid.uuid4(), _noop_enqueue, distributor_id=uuid.uuid4())

    assert "reset" not in events
    assert service.dead_letter_repo.rows[row.id]["retried_at"] is None  # type: ignore[attr-defined]


async def test_when_the_outbox_row_cannot_be_reset_the_whole_retry_rolls_back():
    service, events = make_service(can_reset=False)
    row = make_row()
    await service.dead_letter(row, "failed")
    called = []

    async def enqueue(outbox_id):
        called.append(outbox_id)

    with pytest.raises(DeadLetterNotRetryable):
        await service.retry_dead_letter(row.id, uuid.uuid4(), enqueue)

    assert called == []
    assert events[-1] == "tx_rollback"  # the real database undoes mark_retried with it


async def test_when_enqueue_fails_the_database_changes_stay_and_the_error_is_raised(caplog):
    service, events = make_service()
    row = make_row()
    await service.dead_letter(row, "failed")  # this setup call writes the real alert line
    caplog.clear()

    async def enqueue(outbox_id):
        raise TimeoutError("cloud tasks did not answer")

    with caplog.at_level(logging.ERROR, logger=LOGGER_NAME):
        with pytest.raises(TimeoutError):
            await service.retry_dead_letter(row.id, uuid.uuid4(), enqueue)

    assert events[-1] == "tx_commit"
    assert DEAD_LETTER_MARKER not in caplog.text  # a failed retry must not raise the dead-letter alert


async def test_the_retry_says_so_when_the_outbox_repository_does_not_exist_yet(monkeypatch):
    service, events = make_service()
    service.outbox_repo = None
    monkeypatch.setitem(sys.modules, "repository.outbox_repository", None)  # makes the import fail, wherever A is

    with pytest.raises(OutboxNotConnected):
        await service.retry_dead_letter(uuid.uuid4(), uuid.uuid4(), _noop_enqueue)

    assert events == []  # nothing was changed
