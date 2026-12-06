"""
Tests of the outbox: the jobs that follow a saved order (today the WhatsApp confirmation).

The pure parts (the payload, the registry, the wiring in main.py) need nothing. The rest runs against a real throwaway
database (TEST_DATABASE_URL, skipped without it) with fake handlers, and one group posts real orders through the order
service with a fake Tally that remembers what it created. The chaos tests check the promises: a job runs once however
many workers race for it, a crash loses nothing, and an order has exactly one confirmation job.
"""

import asyncio
import os
import uuid
from datetime import UTC, datetime

import asyncpg
import pytest

import config
from database import Database
from repository.outbox_repository import OutboxRepository
from schemas.dead_letter import DeadLetterResponse  # noqa: F401  (B's schema: the import proves the router loads)
from services.dead_letter_service import DeadLetterService
from services.order_service import OrderService
from services.outbox import registry
from services.outbox.types import Ok, OutboxRow, Permanent, Retryable
from services.outbox_dispatch_service import OutboxDispatchService, OutboxUnavailable
from services.outbox_worker import OutboxWorker
from tests.tally_fakes import RememberingTally
from utils import circuit_breaker
from utils.circuit_breaker import CircuitOpen
from utils.confirmation import build_confirmation_payload, format_items, format_rupees
from utils.errors import OrderNotSaved

SHARMA = "Sharma General Store"
PARLE = "Parle-G Carton"
DISTRIBUTOR_NAME = "Outbox Test Distributors"
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
needs_database = pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL is not set")


# ------------------------------------------------------------------ the payload and the wiring (no database)


def test_money_is_written_the_indian_way():
    assert format_rupees(0) == "₹0"
    assert format_rupees(999) == "₹999"
    assert format_rupees(1620) == "₹1,620"
    assert format_rupees(8690) == "₹8,690"
    assert format_rupees(123456) == "₹1,23,456"
    assert format_rupees(12345678) == "₹1,23,45,678"
    assert format_rupees(1620.5) == "₹1,620.50"
    assert format_rupees(10.05) == "₹10.05"


def test_items_are_listed_with_their_packets():
    lines = [{"item_name": PARLE, "packets": 10.0}, {"item_name": "Surf Excel 1 Kg", "packets": 4.5}]

    assert format_items(lines) == "Parle-G Carton x10, Surf Excel 1 Kg x4.5"


def test_too_many_items_end_with_how_many_are_left_out():
    lines = [{"item_name": f"Product number {n:02d} with a long name", "packets": 1} for n in range(40)]

    text = format_items(lines)

    assert len(text) <= 600
    assert text.startswith("Product number 00 with a long name x1, ")
    shown = text.count(" x1")
    assert text.endswith(f", +{40 - shown} more")


def test_one_item_that_alone_is_too_long_is_replaced_by_the_count():
    assert format_items([{"item_name": "x" * 700, "packets": 1}]) == "+1 more"


def test_no_confirmation_is_made_when_there_is_nobody_to_send_it_to(monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_RECIPIENT_OVERRIDE", "")

    assert build_confirmation_payload(SHARMA, "BO-1001", [{"item_name": PARLE, "packets": 3}], 1620.0) is None


def test_the_payload_has_what_the_senders_template_needs_and_no_phone_number(monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_RECIPIENT_OVERRIDE", "+919999999999")

    payload = build_confirmation_payload(SHARMA, "BO-1001", [{"item_name": PARLE, "packets": 3}], 1620.0)

    assert payload == {
        "to_e164": None,
        "opted_in": True,
        "language": "hi",
        "shop_name": SHARMA,
        "order_number": "BO-1001",
        "items_display": "Parle-G Carton x3",
        "total_display": "₹1,620",
        "total_paise": 162000,
    }
    assert "9999999999" not in str(payload)


def test_the_payload_is_one_the_whatsapp_sender_accepts(monkeypatch):
    from schemas.whatsapp import OrderConfirmationPayload

    monkeypatch.setattr(config, "WHATSAPP_RECIPIENT_OVERRIDE", "+919999999999")
    payload = build_confirmation_payload(SHARMA, "BO-1001", [{"item_name": PARLE, "packets": 3}], 1620.0)

    parsed = OrderConfirmationPayload.model_validate(payload)

    assert parsed.opted_in and parsed.order_number == "BO-1001" and parsed.total_display == "₹1,620"


def test_a_second_handler_for_the_same_job_kind_is_refused(monkeypatch):
    monkeypatch.setattr(registry, "_HANDLERS", {})

    async def first(row, request_id):
        return Ok()

    registry.register_handler("whatsapp", "confirm", first)

    with pytest.raises(ValueError):
        registry.register_handler("whatsapp", "confirm", first)
    assert registry.get_handler("whatsapp", "confirm") is first
    with pytest.raises(KeyError):
        registry.get_handler("tally", "create")


def test_the_app_registers_the_whatsapp_sender_and_connects_the_dead_letter_retry_to_the_enqueuer():
    import main
    from routes.dead_letter_routes import get_enqueue
    from services.outbox_enqueuer import outbox_enqueuer
    from services.whatsapp_service import handle_confirm

    assert registry.get_handler("whatsapp", "confirm") is handle_confirm
    assert asyncio.run(main.app.dependency_overrides[get_enqueue]()) == outbox_enqueuer.enqueue
    paths = main.app.openapi()["paths"]
    assert "/ops/dead-letters" in paths and "/ops/dead-letters/{outbox_id}/retry" in paths


def test_backoff_doubles_up_to_two_minutes_and_a_handlers_hint_wins():
    delay = OutboxDispatchService._delay_after

    assert [delay(n, None) for n in (1, 2, 3, 4, 5, 6, 7, 8)] == [2, 4, 8, 16, 32, 64, 120, 120]
    assert delay(1, 30.0) == 30.0
    assert delay(1, 99999.0) == 300.0
    assert delay(1, -5.0) == 0.0


# ------------------------------------------------------------------ the database


@pytest.fixture(autouse=True)
def fresh_breakers(monkeypatch):
    monkeypatch.setattr(circuit_breaker, "_BREAKERS", {})


@pytest.fixture
async def database(monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", TEST_DATABASE_URL)
    test_database = Database()
    await test_database.connect()
    await tidy(test_database)
    yield test_database
    await tidy(test_database)
    await test_database.disconnect()


async def tidy(test_database):
    """
    The throwaway database keeps what earlier tests committed. No job of theirs may be due now (a worker would run it),
    and the dead letters of these tests are removed: Developer B's tests count the rows of that table.
    """
    async with test_database.acquire() as conn:
        await conn.execute("UPDATE outbox SET status = 'done' WHERE status IN ('pending', 'in_progress')")
        await conn.execute(
            "DELETE FROM dead_letters WHERE distributor_id IN (SELECT id FROM distributors WHERE name = $1)",
            DISTRIBUTOR_NAME,
        )


async def make_salesman(database):
    async with database.acquire() as conn:
        distributor_id = await conn.fetchval(
            "INSERT INTO distributors (name) VALUES ($1) RETURNING id", DISTRIBUTOR_NAME
        )
        salesman_id = await conn.fetchval(
            "INSERT INTO users (distributor_id, email, password_hash, role) "
            "VALUES ($1, $2, 'x', 'salesman') RETURNING id",
            distributor_id,
            f"{uuid.uuid4()}@example.com",
        )
    return distributor_id, salesman_id


@pytest.fixture
async def salesman(database):
    return await make_salesman(database)


async def make_job(database, salesman, max_attempts: int = 8, target: str = "whatsapp", action: str = "confirm"):
    """A pending job of a fresh order: (outbox_id, order_id)."""
    distributor_id, salesman_id = salesman
    async with database.acquire() as conn:
        order_id = await conn.fetchval(
            """
            INSERT INTO orders (distributor_id, salesman_id, session_id, shop_name, idempotency_key)
            VALUES ($1, $2, $3, 'Sharma General Store', $4) RETURNING id
            """,
            distributor_id,
            salesman_id,
            uuid.uuid4(),
            uuid.uuid4(),
        )
        outbox_id = await OutboxRepository("test", conn).create(distributor_id, order_id, target, action, {"n": 1})
        await conn.execute("UPDATE outbox SET max_attempts = $2 WHERE id = $1", outbox_id, max_attempts)
    return outbox_id, order_id


async def job_row(database, outbox_id):
    async with database.acquire() as conn:
        return await conn.fetchrow("SELECT * FROM outbox WHERE id = $1", outbox_id)


async def dead_letters(database, outbox_id):
    async with database.acquire() as conn:
        return await conn.fetch("SELECT * FROM dead_letters WHERE outbox_id = $1", outbox_id)


class Handler:
    """A fake handler: remembers each call and answers what it was told to (a list is answered one by one)."""

    def __init__(self, *answers):
        self.answers = list(answers) or [Ok("wamid-1")]
        self.rows: list[OutboxRow] = []

    async def __call__(self, row, request_id):
        self.rows.append(row)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, BaseException):
            raise answer
        return answer


@pytest.fixture
def one_handler(monkeypatch):
    """The registry with only the handler a test gives it (the worker finds handlers there)."""

    def install(handler):
        monkeypatch.setattr(registry, "_HANDLERS", {("whatsapp", "confirm"): handler})

    return install


def dispatcher(database, handler) -> OutboxDispatchService:
    return OutboxDispatchService("test-request", database=database, find_handler=lambda target, action: handler)


# ------------------------------------------------------------------ the repository


@needs_database
async def test_an_order_has_one_job_of_each_kind(database, salesman):
    outbox_id, order_id = await make_job(database, salesman)

    async with database.acquire() as conn:
        repo = OutboxRepository("test", conn)
        again = await repo.create(salesman[0], order_id, "whatsapp", "confirm", {"n": 2})
        other = await repo.create(salesman[0], order_id, "tally", "create", {"n": 3})

    assert again is None and other is not None
    assert (await job_row(database, outbox_id))["payload"] == {"n": 1}


@needs_database
async def test_a_job_is_claimed_once_and_its_attempts_count_up(database, salesman):
    outbox_id, _ = await make_job(database, salesman)

    async with database.acquire() as conn:
        repo = OutboxRepository("test", conn)
        first = await repo.claim(outbox_id, 120)
        second = await repo.claim(outbox_id, 120)  # in progress and inside its lease

    assert first["status"] == "in_progress" and first["attempts"] == 1
    assert second is None


@needs_database
async def test_a_claimed_job_whose_lease_ran_out_is_taken_again(database, salesman):
    outbox_id, _ = await make_job(database, salesman)
    async with database.acquire() as conn:
        repo = OutboxRepository("test", conn)
        await repo.claim(outbox_id, 120)
        assert outbox_id not in await repo.list_due(120, 10)
        await asyncio.sleep(0.05)

        assert outbox_id in await repo.list_due(0, 10)
        again = await repo.claim(outbox_id, 0)

    assert again["attempts"] == 2


@needs_database
async def test_a_job_is_not_due_before_its_time_and_a_finished_one_never(database, salesman):
    outbox_id, _ = await make_job(database, salesman)
    async with database.acquire() as conn:
        repo = OutboxRepository("test", conn)
        await repo.claim(outbox_id, 120)
        await repo.mark_retry(outbox_id, "later", 60)
        assert outbox_id not in await repo.list_due(120, 10)

        await conn.execute("UPDATE outbox SET next_attempt_at = now() - interval '1 second' WHERE id = $1", outbox_id)
        assert outbox_id in await repo.list_due(120, 10)

        await repo.claim(outbox_id, 120)
        assert await repo.mark_done(outbox_id, "wamid-1")
        assert outbox_id not in await repo.list_due(0, 10)
        assert not await repo.mark_done(outbox_id, "again")  # only the attempt in progress can finish


@needs_database
async def test_only_a_dead_job_can_be_reset_for_a_retry(database, salesman):
    outbox_id, _ = await make_job(database, salesman)
    async with database.acquire() as conn:
        repo = OutboxRepository("test", conn)
        assert not await repo.reset_for_retry(outbox_id)  # pending
        await repo.claim(outbox_id, 120)
        assert not await repo.reset_for_retry(outbox_id)  # in progress
        await repo.mark_dead(outbox_id, "boom")

        assert await repo.reset_for_retry(outbox_id)
        assert not await repo.reset_for_retry(uuid.uuid4())

    row = await job_row(database, outbox_id)
    assert row["status"] == "pending" and row["attempts"] == 0 and row["next_attempt_at"] <= datetime.now(UTC)


# ------------------------------------------------------------------ the dispatcher


@needs_database
async def test_a_handler_that_succeeds_finishes_the_job_with_its_external_id(database, salesman):
    outbox_id, order_id = await make_job(database, salesman)
    handler = Handler(Ok("wamid-77"))

    result = await dispatcher(database, handler).dispatch(outbox_id)

    row = await job_row(database, outbox_id)
    assert result.outcome == "done"
    assert (row["status"], row["external_id"], row["attempts"], row["last_error"]) == ("done", "wamid-77", 1, None)
    (seen,) = handler.rows
    assert (seen.id, seen.order_id, seen.target, seen.action, seen.attempts) == (
        outbox_id,
        order_id,
        "whatsapp",
        "confirm",
        1,
    )
    assert seen.payload == {"n": 1} and seen.max_attempts == 8


@needs_database
async def test_a_finished_job_is_not_run_again(database, salesman):
    outbox_id, _ = await make_job(database, salesman)
    handler = Handler()
    await dispatcher(database, handler).dispatch(outbox_id)

    again = await dispatcher(database, handler).dispatch(outbox_id)

    assert again.outcome == "skipped" and len(handler.rows) == 1


@needs_database
async def test_a_retryable_answer_waits_and_tries_again_later(database, salesman):
    outbox_id, _ = await make_job(database, salesman)

    result = await dispatcher(database, Handler(Retryable("gateway_down"))).dispatch(outbox_id)

    row = await job_row(database, outbox_id)
    assert (result.outcome, result.retry_in_seconds) == ("retry", 2.0)
    assert (row["status"], row["attempts"], row["last_error"]) == ("pending", 1, "gateway_down")
    assert row["next_attempt_at"] > datetime.now(UTC)
    assert not await dead_letters(database, outbox_id)


@needs_database
async def test_the_last_attempt_failing_parks_the_job_as_a_dead_letter(database, salesman):
    outbox_id, order_id = await make_job(database, salesman, max_attempts=2)
    handler = Handler(Retryable("gateway_down"))
    service = dispatcher(database, handler)

    first = await service.dispatch(outbox_id)
    async with database.acquire() as conn:  # the backoff wait is over
        await conn.execute("UPDATE outbox SET next_attempt_at = now() WHERE id = $1", outbox_id)
    second = await service.dispatch(outbox_id)

    row = await job_row(database, outbox_id)
    (letter,) = await dead_letters(database, outbox_id)
    assert (first.outcome, second.outcome) == ("retry", "dead")
    assert (row["status"], row["attempts"], row["last_error"]) == ("dead", 2, "gateway_down")
    assert (letter["order_id"], letter["target"], letter["action"], letter["attempts"]) == (
        order_id,
        "whatsapp",
        "confirm",
        2,
    )
    assert letter["final_error"] == "gateway_down"


@needs_database
async def test_a_permanent_answer_parks_the_job_at_once(database, salesman):
    outbox_id, _ = await make_job(database, salesman)
    handler = Handler(Permanent("no_opt_in"))

    result = await dispatcher(database, handler).dispatch(outbox_id)

    row = await job_row(database, outbox_id)
    assert result.outcome == "dead" and (row["status"], row["attempts"]) == ("dead", 1)
    assert len(await dead_letters(database, outbox_id)) == 1


@needs_database
async def test_a_handler_that_raises_is_a_retryable_failure_not_a_crash(database, salesman):
    outbox_id, _ = await make_job(database, salesman)

    result = await dispatcher(database, Handler(KeyError("boom"))).dispatch(outbox_id)

    row = await job_row(database, outbox_id)
    assert result.outcome == "retry" and row["status"] == "pending" and row["last_error"] == "handler_error_KeyError"


@needs_database
async def test_an_open_circuit_is_a_retryable_failure(database, salesman):
    outbox_id, _ = await make_job(database, salesman)

    result = await dispatcher(database, Handler(CircuitOpen("whatsapp", 5.0))).dispatch(outbox_id)

    assert result.outcome == "retry" and (await job_row(database, outbox_id))["last_error"] == "circuit_open"


@needs_database
async def test_a_handler_that_hangs_is_cut_off_and_retried(database, salesman, monkeypatch):
    monkeypatch.setattr(config, "OUTBOX_HANDLER_TIMEOUT_SECONDS", 0.05)
    outbox_id, _ = await make_job(database, salesman)

    async def hangs(row, request_id):
        await asyncio.sleep(5)

    result = await dispatcher(database, hangs).dispatch(outbox_id)

    assert result.outcome == "retry" and (await job_row(database, outbox_id))["last_error"] == "handler_timeout"


@needs_database
async def test_the_hint_of_a_handler_sets_the_wait(database, salesman):
    outbox_id, _ = await make_job(database, salesman)

    result = await dispatcher(database, Handler(Retryable("rate_limited", retry_after_s=30))).dispatch(outbox_id)

    assert result.retry_in_seconds == 30.0


@needs_database
async def test_a_job_nobody_can_handle_is_parked_not_lost(database, salesman):
    outbox_id, _ = await make_job(database, salesman, target="tally", action="cancel")

    def nobody(target, action):
        raise KeyError((target, action))

    result = await OutboxDispatchService("test-request", database=database, find_handler=nobody).dispatch(outbox_id)

    assert result.outcome == "dead" and (await job_row(database, outbox_id))["last_error"] == "no_handler"
    assert len(await dead_letters(database, outbox_id)) == 1


@needs_database
async def test_the_database_going_away_is_reported_and_leaves_the_job_alone(database, salesman):
    outbox_id, _ = await make_job(database, salesman)

    with pytest.raises(OutboxUnavailable):
        await dispatcher(Database(), Handler()).dispatch(outbox_id)  # a database whose pool was never opened

    assert (await job_row(database, outbox_id))["status"] == "pending"


# ------------------------------------------------------------------ chaos: the job runs once, nothing is lost


@needs_database
async def test_ten_workers_racing_for_one_job_run_it_exactly_once(database, salesman):
    outbox_id, _ = await make_job(database, salesman)
    handler = Handler(Ok("wamid-1"))

    async def slow(row, request_id):
        await asyncio.sleep(0.05)  # long enough for the others to arrive while it is in progress
        return await handler(row, request_id)

    results = await asyncio.gather(*(dispatcher(database, slow).dispatch(outbox_id) for _ in range(10)))

    assert sorted(r.outcome for r in results) == ["done"] + ["skipped"] * 9
    assert len(handler.rows) == 1
    assert (await job_row(database, outbox_id))["attempts"] == 1


@needs_database
async def test_a_crash_after_the_claim_loses_nothing_the_job_is_taken_again(database, salesman, monkeypatch):
    monkeypatch.setattr(config, "OUTBOX_LEASE_SECONDS", 0)
    outbox_id, _ = await make_job(database, salesman)
    async with database.acquire() as conn:
        await OutboxRepository("test", conn).claim(outbox_id, 120)  # the process died right after this
    await asyncio.sleep(0.05)
    handler = Handler(Ok("wamid-1"))

    result = await dispatcher(database, handler).dispatch(outbox_id)

    row = await job_row(database, outbox_id)
    assert result.outcome == "done" and (row["status"], row["attempts"]) == ("done", 2)


@needs_database
async def test_a_job_that_crashed_on_its_last_attempt_is_parked_without_running_again(database, salesman, monkeypatch):
    monkeypatch.setattr(config, "OUTBOX_LEASE_SECONDS", 0)
    outbox_id, _ = await make_job(database, salesman, max_attempts=2)
    async with database.acquire() as conn:
        await conn.execute(
            "UPDATE outbox SET status = 'in_progress', attempts = 2, claimed_at = now() - interval '1 hour' "
            "WHERE id = $1",
            outbox_id,
        )
    handler = Handler()

    result = await dispatcher(database, handler).dispatch(outbox_id)

    assert result.outcome == "dead" and handler.rows == []
    assert (await job_row(database, outbox_id))["last_error"] == "gave_up_after_crash"
    assert len(await dead_letters(database, outbox_id)) == 1


@needs_database
async def test_a_dead_job_retried_by_the_admin_runs_again_and_finishes(database, salesman, one_handler):
    outbox_id, _ = await make_job(database, salesman)
    await dispatcher(database, Handler(Permanent("no_recipient"))).dispatch(outbox_id)
    handler = Handler(Ok("wamid-9"))
    one_handler(handler)
    woken: list = []

    async def enqueue(job_id):
        woken.append(job_id)

    async with database.acquire() as conn:  # B's retry, with the real repository
        await DeadLetterService("test-request", conn).retry_dead_letter(
            outbox_id, salesman[1], enqueue, distributor_id=salesman[0]
        )
    assert woken == [outbox_id]
    assert (await job_row(database, outbox_id))["status"] == "pending"

    taken = await OutboxWorker(database=database, poll_seconds=30).run_once()

    row = await job_row(database, outbox_id)
    assert taken >= 1 and (row["status"], row["external_id"], row["attempts"]) == ("done", "wamid-9", 1)
    assert [r.id for r in handler.rows if r.id == outbox_id] == [outbox_id]


# ------------------------------------------------------------------ the worker


@needs_database
async def test_the_worker_runs_what_is_due_and_leaves_what_is_not(database, salesman, one_handler):
    due, _ = await make_job(database, salesman)
    waiting, _ = await make_job(database, salesman)
    async with database.acquire() as conn:
        await conn.execute("UPDATE outbox SET next_attempt_at = now() + interval '1 hour' WHERE id = $1", waiting)
    handler = Handler(Ok("wamid-1"))
    one_handler(handler)

    taken = await OutboxWorker(database=database).run_once()

    assert taken >= 1
    assert (await job_row(database, due))["status"] == "done"
    assert (await job_row(database, waiting))["status"] == "pending"
    assert [row.id for row in handler.rows if row.id in (due, waiting)] == [due]


@needs_database
async def test_a_nudge_wakes_the_worker_without_waiting_for_the_next_poll(database, salesman, one_handler):
    handler = Handler(Ok("wamid-1"))
    one_handler(handler)
    worker = OutboxWorker(database=database, poll_seconds=30)
    worker.start()
    try:
        await asyncio.sleep(0.2)  # the first look finds nothing of ours, then the worker sleeps for 30 s
        outbox_id, _ = await make_job(database, salesman)
        await worker.enqueue(outbox_id)
        for _ in range(40):
            if (await job_row(database, outbox_id))["status"] == "done":
                break
            await asyncio.sleep(0.1)
    finally:
        await worker.stop()

    assert (await job_row(database, outbox_id))["status"] == "done"
    assert not worker.running


@needs_database
async def test_a_bug_in_the_loop_does_not_stop_the_worker(database, salesman, one_handler, monkeypatch):
    worker = OutboxWorker(database=database, poll_seconds=0.05)
    calls = {"n": 0}
    real = worker.run_once

    async def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise ValueError("bug")
        return await real()

    monkeypatch.setattr(worker, "run_once", flaky)
    worker.start()
    try:
        await asyncio.sleep(0.4)
    finally:
        await worker.stop()

    assert calls["n"] >= 3


# ------------------------------------------------------------------ the producer: posting an order


async def post_one(database, salesman, tally, session_id=None):
    session_id = session_id or uuid.uuid4()
    orders = OrderService("test-request", tally=tally.integration(), database=database)
    await orders.start(*salesman, session_id, SHARMA)
    await orders.set_line(*salesman, session_id, PARLE, 3)
    await orders.read_back(*salesman, session_id)
    return orders, session_id, await orders.post(*salesman, session_id)


async def jobs_of(database, distributor_id):
    async with database.acquire() as conn:
        return await conn.fetch("SELECT * FROM outbox WHERE distributor_id = $1", distributor_id)


@needs_database
async def test_a_posted_order_has_one_confirmation_job_with_the_payload(database, salesman, monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_RECIPIENT_OVERRIDE", "+919999999999")

    _, _, posted = await post_one(database, salesman, RememberingTally())

    (job,) = await jobs_of(database, salesman[0])
    assert (job["target"], job["action"], job["status"], job["attempts"]) == ("whatsapp", "confirm", "pending", 0)
    assert job["payload"]["order_number"] == posted.order_number == "BO-1001"
    assert job["payload"]["items_display"] == "Parle-G Carton x3" and job["payload"]["total_display"] == "₹1,620"


@needs_database
async def test_posting_again_never_makes_a_second_job(database, salesman, monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_RECIPIENT_OVERRIDE", "+919999999999")
    tally = RememberingTally()
    orders, session_id, first = await post_one(database, salesman, tally)

    again = await orders.post(*salesman, session_id)
    racing = await asyncio.gather(*(orders.post(*salesman, session_id) for _ in range(5)))

    assert again.already_posted and all(r.order_number == first.order_number for r in racing)
    assert len(await jobs_of(database, salesman[0])) == 1
    assert len(tally.created) == 1  # and one voucher in Tally


@needs_database
async def test_without_anybody_to_send_to_no_job_is_made(database, salesman, monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_RECIPIENT_OVERRIDE", "")

    await post_one(database, salesman, RememberingTally())

    assert await jobs_of(database, salesman[0]) == []


@needs_database
async def test_if_the_job_cannot_be_saved_the_order_is_not_marked_posted_and_the_retry_finishes_it(
    database, salesman, monkeypatch
):
    monkeypatch.setattr(config, "WHATSAPP_RECIPIENT_OVERRIDE", "+919999999999")
    tally = RememberingTally()
    session_id = uuid.uuid4()
    orders = OrderService("test-request", tally=tally.integration(), database=database)
    await orders.start(*salesman, session_id, SHARMA)
    await orders.set_line(*salesman, session_id, PARLE, 3)
    await orders.read_back(*salesman, session_id)

    async def fails(self, *args):
        raise asyncpg.PostgresError("the database went away")

    with monkeypatch.context() as broken:
        broken.setattr(OutboxRepository, "create", fails)
        with pytest.raises(OrderNotSaved):
            await orders.post(*salesman, session_id)

    async with database.acquire() as conn:
        status = await conn.fetchval("SELECT status FROM orders WHERE session_id = $1", session_id)
    assert status == "posting"  # the order and its job are saved together or not at all
    assert await jobs_of(database, salesman[0]) == []

    finished = await orders.post(*salesman, session_id)  # the retry finds the voucher in Tally and finishes

    assert finished.order_number == "BO-1001" and len(tally.created) == 1
    assert len(await jobs_of(database, salesman[0])) == 1


@needs_database
async def test_from_posting_to_one_confirmation_sent_exactly_once(database, salesman, monkeypatch, one_handler):
    monkeypatch.setattr(config, "WHATSAPP_RECIPIENT_OVERRIDE", "+919999999999")
    handler = Handler(Retryable("gateway_down"), Ok("wamid-5"))  # the first send fails, the second works
    one_handler(handler)
    tally = RememberingTally()
    orders, session_id, _ = await post_one(database, salesman, tally)
    await asyncio.gather(*(orders.post(*salesman, session_id) for _ in range(3)))  # repeated posts change nothing
    worker = OutboxWorker(database=database, poll_seconds=30)

    await worker.run_once()  # the first attempt fails and waits
    async with database.acquire() as conn:
        await conn.execute("UPDATE outbox SET next_attempt_at = now() WHERE distributor_id = $1", salesman[0])
    await worker.run_once()  # the second works
    await worker.run_once()  # nothing is left to do

    (job,) = await jobs_of(database, salesman[0])
    assert (job["status"], job["attempts"], job["external_id"]) == ("done", 2, "wamid-5")
    assert len(handler.rows) == 2 and len(tally.created) == 1
