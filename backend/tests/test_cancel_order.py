"""
Tests of cancel_order: a posted order is cancelled in Tally only after the salesman heard which order goes, and it is
kept in our database as 'reversed' with one reversal record.

The service runs against a real throwaway database (TEST_DATABASE_URL, skipped without it) and a fake Tally that
REMEMBERS what was created and blanks an order when it is cancelled, as the real one does. Demo data: Sharma General
Store, Parle-G Carton costs 540 (100 packets), Surf Excel Easy Wash 1 Kg costs 120.
"""

import asyncio
import logging
import os
import re
import uuid

import httpx
import pytest

import config
from database import Database
from schemas.order import CancelOrderResult, CancelQuestionResult
from services.cancel_order_service import CancelOrderService
from services.order_service import OrderService
from tests.tally_fakes import RememberingTally
from tools import order_tools
from tools.session_state import DISTRIBUTOR_ID_KEY, SALESMAN_ID_KEY
from utils import circuit_breaker
from utils.errors import (
    CancelNotConfirmed,
    OrderAlreadyCancelled,
    OrderNotSaved,
    OrderToCancelNotFound,
    TallyCancelFailed,
    TallyResponseError,
    TallyUnavailableError,
)

SHARMA = "Sharma General Store"
PARLE = "Parle-G Carton"
SURF_1KG = "Surf Excel Easy Wash 1 Kg"
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
needs_database = pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL is not set")


@pytest.fixture(autouse=True)
def fresh_breakers(monkeypatch):
    monkeypatch.setattr(circuit_breaker, "_BREAKERS", {})


@pytest.fixture
async def database(monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", TEST_DATABASE_URL)
    test_database = Database()
    await test_database.connect()
    yield test_database
    await test_database.disconnect()


async def make_salesman(database, distributor_id=None):
    """A salesman (of a new distribution, or of this one): (distributor_id, salesman_id)."""
    async with database.acquire() as conn:
        if distributor_id is None:
            distributor_id = await conn.fetchval(
                "INSERT INTO distributors (name) VALUES ('Cancel Distributors') RETURNING id"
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


def cancelling(database, tally: RememberingTally) -> CancelOrderService:
    return CancelOrderService("test-request", tally=tally.integration(), database=database)


async def posted_order(database, salesman, tally, packets: int = 3, items: dict[str, int] | None = None) -> str:
    """Builds, reads back and posts an order in its own call, through the real order service: its number."""
    session_id = uuid.uuid4()
    orders = OrderService("test-request", tally=tally.integration(), database=database)
    await orders.start(*salesman, session_id, SHARMA)
    for name, count in (items or {PARLE: packets}).items():
        await orders.set_line(*salesman, session_id, name, count)
    await orders.read_back(*salesman, session_id)
    return (await orders.post(*salesman, session_id)).order_number


async def order_row(database, number, distributor_id):
    async with database.acquire() as conn:
        return await conn.fetchrow(
            "SELECT * FROM orders WHERE number = $1 AND distributor_id = $2", number, distributor_id
        )


async def reversals(database, number, distributor_id):
    """The reversal records of this distribution for this number (every test has its own distribution)."""
    async with database.acquire() as conn:
        return await conn.fetch(
            "SELECT * FROM order_reversals WHERE number = $1 AND distributor_id = $2", number, distributor_id
        )


def cancels_sent(tally: RememberingTally) -> int:
    return sum('ACTION="Cancel"' in body for body in tally.imports())


# ------------------------------------------------------------------ asking


@needs_database
async def test_the_question_names_the_order_its_shop_and_its_total_and_cancels_nothing(database, salesman):
    tally = RememberingTally()
    number = await posted_order(database, salesman, tally, packets=3)  # 3 x 540

    question = await cancelling(database, tally).ask(*salesman, uuid.uuid4(), number)

    assert question == CancelQuestionResult(
        order_number="BO-1001",
        shop_name=SHARMA,
        order_total=1620.0,
        cancel_text="Order BO-1001, Sharma General Store ka, total 1620 rupaye. Isse cancel kar doon?",
    )
    assert cancels_sent(tally) == 0 and tally.cancelled == []
    assert (await order_row(database, number, salesman[0]))["status"] == "posted"


@needs_database
async def test_without_a_number_it_is_the_most_recent_posted_order_of_the_salesman(database, salesman):
    tally = RememberingTally()
    await posted_order(database, salesman, tally)
    second = await posted_order(database, salesman, tally)

    question = await cancelling(database, tally).ask(*salesman, uuid.uuid4(), None)

    assert question.order_number == second == "BO-1002"


@needs_database
async def test_a_number_picks_that_order_even_when_it_is_not_the_last(database, salesman):
    tally = RememberingTally()
    first = await posted_order(database, salesman, tally)
    await posted_order(database, salesman, tally)

    assert (await cancelling(database, tally).ask(*salesman, uuid.uuid4(), first)).order_number == "BO-1001"


@needs_database
async def test_nobody_can_cancel_the_order_of_another_salesman_or_another_distribution(database, salesman):
    tally = RememberingTally()
    number = await posted_order(database, salesman, tally)
    colleague = await make_salesman(database, salesman[0])  # same distribution
    stranger = await make_salesman(database)  # another distribution

    for caller in (colleague, stranger):
        with pytest.raises(OrderToCancelNotFound):
            await cancelling(database, tally).ask(*caller, uuid.uuid4(), number)
        with pytest.raises(OrderToCancelNotFound):  # "the last one" of someone who has none
            await cancelling(database, tally).ask(*caller, uuid.uuid4(), None)
        with pytest.raises(OrderToCancelNotFound):
            await cancelling(database, tally).cancel(*caller, uuid.uuid4(), number, "")


@needs_database
async def test_an_order_that_was_never_posted_is_not_found(database, salesman):
    tally = RememberingTally()
    orders = OrderService("test-request", tally=tally.integration(), database=database)
    await orders.start(*salesman, uuid.uuid4(), SHARMA)  # a draft only

    with pytest.raises(OrderToCancelNotFound):
        await cancelling(database, tally).ask(*salesman, uuid.uuid4(), None)
    with pytest.raises(OrderToCancelNotFound):
        await cancelling(database, tally).ask(*salesman, uuid.uuid4(), "BO-9999")


# ------------------------------------------------------------------ cancelling


@needs_database
async def test_a_cancel_after_the_question_cancels_in_tally_and_keeps_the_order_as_reversed(database, salesman):
    tally = RememberingTally()
    number = await posted_order(database, salesman, tally, items={PARLE: 3, SURF_1KG: 2})
    call, service = uuid.uuid4(), cancelling(database, tally)
    await service.ask(*salesman, call, number)

    result = await service.cancel(*salesman, call, number, "  dukaan band hai  ")

    assert result == CancelOrderResult(order_number="BO-1001", order_total=1860.0, already_cancelled=False)
    assert tally.cancelled == ["BO-1001"] and cancels_sent(tally) == 1
    row = await order_row(database, number, salesman[0])
    assert row["status"] == "reversed"
    async with database.acquire() as conn:  # nothing is deleted: the order's lines are still here
        assert await conn.fetchval("SELECT count(*) FROM order_lines WHERE order_id = $1", row["id"]) == 2
    (reversal,) = await reversals(database, number, salesman[0])
    assert (reversal["order_id"], reversal["cancelled_by"], reversal["reason"]) == (
        row["id"],
        salesman[1],
        "dukaan band hai",
    )
    assert reversal["distributor_id"] == salesman[0]


@needs_database
async def test_a_cancelled_order_no_longer_counts_in_tally_and_the_number_is_not_given_again(database, salesman):
    tally = RememberingTally()
    number = await posted_order(database, salesman, tally, packets=3)
    call, service = uuid.uuid4(), cancelling(database, tally)
    await service.ask(*salesman, call, number)
    assert (await tally.integration().pending_quantities())[PARLE] == 4  # the live order of 1 and ours of 3

    await service.cancel(*salesman, call, number, "")

    assert (await tally.integration().pending_quantities())[PARLE] == 1  # Tally blanks it: only the old order is left
    assert await posted_order(database, salesman, tally) == "BO-1002"


@needs_database
async def test_a_cancel_without_the_question_is_refused_and_sends_nothing(database, salesman):
    tally = RememberingTally()
    number = await posted_order(database, salesman, tally)

    with pytest.raises(CancelNotConfirmed):
        await cancelling(database, tally).cancel(*salesman, uuid.uuid4(), number, "")

    assert cancels_sent(tally) == 0 and (await order_row(database, number, salesman[0]))["status"] == "posted"


@needs_database
async def test_a_question_of_another_call_does_not_allow_the_cancel(database, salesman):
    tally = RememberingTally()
    number = await posted_order(database, salesman, tally)
    service = cancelling(database, tally)
    await service.ask(*salesman, uuid.uuid4(), number)  # asked in some other call

    with pytest.raises(CancelNotConfirmed):
        await service.cancel(*salesman, uuid.uuid4(), number, "")

    assert cancels_sent(tally) == 0


@needs_database
async def test_the_question_is_asked_for_the_order_that_goes_not_for_another_one(database, salesman):
    tally = RememberingTally()
    first = await posted_order(database, salesman, tally)
    second = await posted_order(database, salesman, tally)
    call, service = uuid.uuid4(), cancelling(database, tally)
    await service.ask(*salesman, call, second)  # he heard the second one named

    with pytest.raises(CancelNotConfirmed):
        await service.cancel(*salesman, call, first, "")

    assert cancels_sent(tally) == 0


@needs_database
async def test_cancelling_again_answers_already_cancelled_sends_nothing_and_keeps_one_reversal(database, salesman):
    tally = RememberingTally()
    number = await posted_order(database, salesman, tally)
    call, service = uuid.uuid4(), cancelling(database, tally)
    await service.ask(*salesman, call, number)
    await service.cancel(*salesman, call, number, "")

    again = await service.cancel(*salesman, call, number, "")

    assert again.already_cancelled is True and cancels_sent(tally) == 1
    assert len(await reversals(database, number, salesman[0])) == 1
    with pytest.raises(OrderAlreadyCancelled):  # and a new question about it has nothing to ask
        await service.ask(*salesman, uuid.uuid4(), number)


@needs_database
async def test_two_cancels_at_the_same_moment_leave_one_reversal(database, salesman):
    tally = RememberingTally()
    number = await posted_order(database, salesman, tally)
    call, service = uuid.uuid4(), cancelling(database, tally)
    await service.ask(*salesman, call, number)

    first, second = await asyncio.gather(
        service.cancel(*salesman, call, number, "a"), service.cancel(*salesman, call, number, "b")
    )

    assert first.order_number == second.order_number == number
    assert len(await reversals(database, number, salesman[0])) == 1
    assert (await order_row(database, number, salesman[0]))["status"] == "reversed"


@needs_database
async def test_a_reason_is_cut_to_two_hundred_characters(database, salesman):
    tally = RememberingTally()
    number = await posted_order(database, salesman, tally)
    call, service = uuid.uuid4(), cancelling(database, tally)
    await service.ask(*salesman, call, number)

    await service.cancel(*salesman, call, number, "x" * 500)

    assert len((await reversals(database, number, salesman[0]))[0]["reason"]) == 200


# ------------------------------------------------------------------ when Tally or the database fails


@needs_database
async def test_when_tally_does_not_answer_the_order_stays_posted_and_cancelling_again_works(database, salesman):
    tally = RememberingTally()
    number = await posted_order(database, salesman, tally)
    call, service = uuid.uuid4(), cancelling(database, tally)
    await service.ask(*salesman, call, number)
    tally.import_error = httpx.ReadTimeout("no answer")

    with pytest.raises(TallyUnavailableError):
        await service.cancel(*salesman, call, number, "")
    assert (await order_row(database, number, salesman[0]))["status"] == "posted"
    assert await reversals(database, number, salesman[0]) == []

    tally.import_error = None
    assert (await service.cancel(*salesman, call, number, "")).already_cancelled is False
    assert (await order_row(database, number, salesman[0]))["status"] == "reversed"


@needs_database
async def test_a_cancel_that_tally_did_not_carry_out_leaves_the_order_posted(database, salesman):
    tally = RememberingTally()
    number = await posted_order(database, salesman, tally)
    call, service = uuid.uuid4(), cancelling(database, tally)
    await service.ask(*salesman, call, number)
    tally.cancel_takes_effect = False  # the answer says altered, the read-back still shows the order live

    with pytest.raises(TallyCancelFailed):
        await service.cancel(*salesman, call, number, "")

    assert (await order_row(database, number, salesman[0]))["status"] == "posted"
    assert await reversals(database, number, salesman[0]) == []


@needs_database
async def test_an_order_cancelled_in_tally_by_hand_is_marked_reversed_here_too(database, salesman):
    tally = RememberingTally()
    number = await posted_order(database, salesman, tally)
    call, service = uuid.uuid4(), cancelling(database, tally)
    await service.ask(*salesman, call, number)
    tally.cancelled.append(number)  # someone cancelled it in Tally itself

    result = await service.cancel(*salesman, call, number, "")

    assert result.already_cancelled is True and cancels_sent(tally) == 0
    assert (await order_row(database, number, salesman[0]))["status"] == "reversed"
    assert len(await reversals(database, number, salesman[0])) == 1


@needs_database
async def test_a_cancel_that_reached_tally_but_was_not_saved_is_finished_without_a_second_cancel(
    database, salesman, monkeypatch
):
    tally = RememberingTally()
    number = await posted_order(database, salesman, tally)
    call, service = uuid.uuid4(), cancelling(database, tally)
    await service.ask(*salesman, call, number)

    async def database_down(*arguments):
        raise OrderNotSaved("not saved")

    monkeypatch.setattr(service, "_finish", database_down)
    with pytest.raises(OrderNotSaved):
        await service.cancel(*salesman, call, number, "")
    assert tally.cancelled == [number] and (await order_row(database, number, salesman[0]))["status"] == "posted"

    monkeypatch.delattr(service, "_finish")  # the database is back: only this one patch is undone
    result = await service.cancel(*salesman, call, number, "")

    assert result.already_cancelled is True and cancels_sent(tally) == 1  # Tally was asked once, in the first try
    assert (await order_row(database, number, salesman[0]))["status"] == "reversed"


@needs_database
async def test_tally_being_down_before_the_cancel_changes_nothing(database, salesman):
    tally = RememberingTally()
    number = await posted_order(database, salesman, tally)
    call, service = uuid.uuid4(), cancelling(database, tally)
    await service.ask(*salesman, call, number)
    tally.down = True

    with pytest.raises(TallyUnavailableError):
        await service.cancel(*salesman, call, number, "")

    assert (await order_row(database, number, salesman[0]))["status"] == "posted"


@needs_database
async def test_the_logs_never_hold_the_shop_the_reason_or_the_question(database, salesman, caplog):
    tally = RememberingTally()
    number = await posted_order(database, salesman, tally)
    call, service = uuid.uuid4(), cancelling(database, tally)

    with caplog.at_level(logging.DEBUG):
        await service.ask(*salesman, call, number)
        await service.cancel(*salesman, call, number, "secret-reason")

    text = re.sub(r"request_id: '[^']*'", "", caplog.text)
    assert "Order cancelled" in text  # the log was captured, so the checks below mean something
    for private in ("Sharma", "Parle", "secret-reason", "cancel kar doon"):
        assert private not in text


# ------------------------------------------------------------------ the tool the model calls


class FakeCancelService:
    """Stands in for CancelOrderService: remembers what it was asked and answers or raises as told."""

    asked: list = []
    cancelled: list = []
    outcome: object = None

    def __init__(self, request_id: str):
        pass

    async def ask(self, distributor_id, salesman_id, session_id, order_number):
        FakeCancelService.asked.append(order_number)
        if isinstance(FakeCancelService.outcome, Exception):
            raise FakeCancelService.outcome
        return CancelQuestionResult(order_number="BO-1001", shop_name=SHARMA, order_total=1620.0, cancel_text="Cancel?")

    async def cancel(self, distributor_id, salesman_id, session_id, order_number, reason):
        FakeCancelService.cancelled.append((order_number, reason))
        if isinstance(FakeCancelService.outcome, Exception):
            raise FakeCancelService.outcome
        return CancelOrderResult(order_number=order_number, order_total=1620.0, already_cancelled=False)


@pytest.fixture
def fake_service(monkeypatch):
    FakeCancelService.asked, FakeCancelService.cancelled, FakeCancelService.outcome = [], [], None
    monkeypatch.setattr(order_tools, "CancelOrderService", FakeCancelService)
    return FakeCancelService


class Context:
    """What ADK gives a tool: the session (its id and the caller in its state)."""

    def __init__(self):
        self.session = type("Session", (), {"id": str(uuid.uuid4())})()
        self.state = {DISTRIBUTOR_ID_KEY: str(uuid.uuid4()), SALESMAN_ID_KEY: str(uuid.uuid4())}


async def test_without_confirmed_the_tool_only_asks_and_a_missing_number_means_the_last_order(fake_service):
    result = await order_tools.cancel_order(tool_context=Context())

    assert result == {
        "status": "success",
        "order_number": "BO-1001",
        "shop_name": SHARMA,
        "order_total": 1620.0,
        "cancel_text": "Cancel?",
    }
    assert fake_service.asked == [None] and fake_service.cancelled == []


@pytest.mark.parametrize("spoken", ["BO-1001", " bo-1001 ", "BO 1001", "bo1001", "1001", "BO-01001"])
async def test_an_order_number_in_any_of_the_ways_it_is_said_is_the_same_order(fake_service, spoken):
    await order_tools.cancel_order(spoken, tool_context=Context())

    assert fake_service.asked == ["BO-1001"]


async def test_confirmed_cancels_with_the_number_and_the_reason(fake_service):
    result = await order_tools.cancel_order("BO-1001", confirmed=True, reason="galat order", tool_context=Context())

    assert result == {"status": "success", "order_number": "BO-1001", "order_total": 1620.0, "already_cancelled": False}
    assert fake_service.cancelled == [("BO-1001", "galat order")] and fake_service.asked == []


async def test_a_reason_that_is_not_text_is_left_out(fake_service):
    await order_tools.cancel_order("BO-1001", confirmed=True, reason=None, tool_context=Context())

    assert fake_service.cancelled == [("BO-1001", "")]


@pytest.mark.parametrize(
    ("arguments"),
    [
        {"order_number": "abc"},  # not an order number
        {"order_number": "BO-"},
        {"order_number": "BO-1001; drop"},
        {"confirmed": True},  # a cancel must name the order the question named
        {"confirmed": True, "order_number": "  "},
    ],
)
async def test_arguments_that_cannot_name_an_order_are_refused_before_anything_is_asked(fake_service, arguments):
    result = await order_tools.cancel_order(tool_context=Context(), **arguments)

    assert result == {"status": "error", "error_message": "invalid_arguments", "retryable": False}
    assert fake_service.asked == [] and fake_service.cancelled == []


@pytest.mark.parametrize(
    ("error", "message", "retryable"),
    [
        (OrderToCancelNotFound(), "order_not_found", False),
        (OrderAlreadyCancelled(), "already_cancelled", False),
        (CancelNotConfirmed(), "not_asked", False),
        (TallyCancelFailed(), "tally_cancel_failed", False),
        (TallyUnavailableError(), "tally_unreachable", True),
        (TallyResponseError(), "tally_error", False),
        (OrderNotSaved(), "order_not_saved", True),
    ],
)
async def test_each_failure_is_a_short_error_the_model_can_act_on(fake_service, error, message, retryable):
    fake_service.outcome = error

    asking = await order_tools.cancel_order("BO-1001", tool_context=Context())
    cancelling_it = await order_tools.cancel_order("BO-1001", confirmed=True, tool_context=Context())

    expected = {"status": "error", "error_message": message, "retryable": retryable}
    assert asking == expected and cancelling_it == expected


async def test_a_call_without_a_salesman_in_its_session_cannot_cancel(fake_service):
    context = Context()
    context.state = {}

    result = await order_tools.cancel_order("BO-1001", tool_context=context)

    assert result == {"status": "error", "error_message": "no_session", "retryable": False}
    assert fake_service.asked == []


async def test_the_tool_logs_no_shop_name_or_reason(fake_service, caplog):
    with caplog.at_level(logging.DEBUG):
        await order_tools.cancel_order("BO-1001", tool_context=Context())
        await order_tools.cancel_order("BO-1001", confirmed=True, reason="secret-reason", tool_context=Context())

    text = " ".join(record.getMessage() for record in caplog.records).casefold()
    assert "sharma" not in text and "secret-reason" not in text
    assert "tool cancel_order called" in text
