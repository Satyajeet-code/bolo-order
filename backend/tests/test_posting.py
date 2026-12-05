"""
Tests of post_order: the order goes to Tally once, with a number made by code, and only when it is allowed.

The service runs against a real throwaway database (TEST_DATABASE_URL, skipped without it) and a fake Tally that
REMEMBERS what was created, so a second create of the same number is refused the way the real Tally refuses it. Demo
data: Sharma General Store owes 40,000 with a limit of 45,000 and has one live order of 10.00 in Tally (so 4,990 of
room); Parle-G Carton costs 540 and has 100 packets, Surf Excel Easy Wash 1 Kg costs 120 and has 4.
"""

import asyncio
import os
import re
import uuid

import httpx
import pytest

import config
from database import Database
from schemas.order import PostOrderResult
from services.order_service import OrderService
from tests.tally_fakes import FakeTally, fixture
from tools import order_tools
from tools.session_state import DISTRIBUTOR_ID_KEY, SALESMAN_ID_KEY
from utils import circuit_breaker
from utils.errors import (
    EmptyOrder,
    NeedsApproval,
    NoOrderStarted,
    NotEnoughStock,
    NotReadBack,
    OrderNotSaved,
    TallyRejected,
    TallyResponseError,
    TallyUnavailableError,
    UnknownShop,
)

SHARMA = "Sharma General Store"
PARLE = "Parle-G Carton"
SURF_1KG = "Surf Excel Easy Wash 1 Kg"
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
needs_database = pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL is not set")


@pytest.fixture(autouse=True)
def fresh_breakers(monkeypatch):
    monkeypatch.setattr(circuit_breaker, "_BREAKERS", {})


class RememberingTally(FakeTally):
    """
    A Tally that keeps what it was sent. The first create of a number answers 'created'; the same number again is
    refused (EXCEPTIONS=1, no reason), as the real Tally does. Once something is created, the order export holds it
    (a copy of the saved order of Sharma with that number), so a lookup finds it.
    """

    def __init__(self, held_numbers: tuple[str, ...] = (), import_answer: str | None = None):
        super().__init__([fixture("orders_one_live.xml")], import_answer=import_answer or fixture("import_created.xml"))
        self.created: list[str] = list(held_numbers)
        self.import_error: Exception | None = None  # when set, a create dies with it (Tally stops answering)

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and not self.down:
            body = request.content.decode("utf-8")
            if "<TALLYREQUEST>Import</TALLYREQUEST>" in body:
                if self.import_error is not None:
                    raise self.import_error
                self.requests.append(body)
                number = re.search(r"<VOUCHERNUMBER>([^<]*)</VOUCHERNUMBER>", body).group(1)
                if number in self.created:
                    return httpx.Response(200, text=fixture("import_duplicate.xml"))
                if self.import_answers and "CREATED>1<" not in self.import_answers[0]:
                    return httpx.Response(200, text=self.import_answers[0])  # a refusal with its reason
                self.created.append(number)
                return httpx.Response(200, text=self.import_answers[0])
            if "<TYPE>Voucher</TYPE>" in body:
                self.requests.append(body)
                return httpx.Response(200, text=self.export())
        return super().handler(request)

    def export(self) -> str:
        """The saved order of Sharma (Parle-G Carton, 1 packet) once per created number, or no order at all."""
        if not self.created:
            return fixture("orders_none.xml")
        text = fixture("orders_one_live.xml")
        start = text.index("<VOUCHER ")
        end = text.index("</VOUCHER>", start) + len("</VOUCHER>")
        block = text[start:end]
        blocks = "\n".join(
            block.replace("<VOUCHERNUMBER>1</VOUCHERNUMBER>", f"<VOUCHERNUMBER>{n}</VOUCHERNUMBER>")
            for n in self.created
        )
        return text[:start] + blocks + text[end:]


@pytest.fixture
async def database(monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", TEST_DATABASE_URL)
    test_database = Database()
    await test_database.connect()
    yield test_database
    await test_database.disconnect()


@pytest.fixture
async def salesman(database):
    """A distribution and a salesman of it, made for this test only: (distributor_id, salesman_id)."""
    async with database.acquire() as conn:
        distributor_id = await conn.fetchval(
            "INSERT INTO distributors (name) VALUES ('Posting Distributors') RETURNING id"
        )
        salesman_id = await conn.fetchval(
            "INSERT INTO users (distributor_id, email, password_hash, role) "
            "VALUES ($1, $2, 'x', 'salesman') RETURNING id",
            distributor_id,
            f"{uuid.uuid4()}@example.com",
        )
    return distributor_id, salesman_id


def service(database, tally: RememberingTally) -> OrderService:
    return OrderService("test-request", tally=tally.integration(), database=database)


async def order_with(database, salesman, tally, items: dict[str, int], read_back: bool = True):
    """A call whose draft has these items (name: packets), read back unless told not to: (session id, service)."""
    session_id = uuid.uuid4()
    orders = service(database, tally)
    await orders.start(*salesman, session_id, SHARMA)
    for name, packets in items.items():
        await orders.set_line(*salesman, session_id, name, packets)
    if read_back:
        await orders.read_back(*salesman, session_id)
    return session_id, orders


async def order_row(database, session_id):
    async with database.acquire() as conn:
        return await conn.fetchrow("SELECT * FROM orders WHERE session_id = $1 ORDER BY created_at DESC", session_id)


# ------------------------------------------------------------------ the way through


@needs_database
async def test_a_read_back_order_that_fits_is_created_in_tally_with_a_number_and_marked_posted(database, salesman):
    tally = RememberingTally()
    session_id, orders = await order_with(database, salesman, tally, {PARLE: 3})

    result = await orders.post(*salesman, session_id)

    assert result == PostOrderResult(order_number="BO-1001", order_total=1620.0, line_count=1, already_posted=False)
    assert tally.created == ["BO-1001"] and len(tally.imports()) == 1
    sent = tally.imports()[0]
    assert "<VOUCHERNUMBER>BO-1001</VOUCHERNUMBER>" in sent and SHARMA in sent and PARLE in sent
    row = await order_row(database, session_id)
    assert (row["status"], row["number"], row["tally_master_id"]) == ("posted", "BO-1001", "5")
    assert row["posted_at"] is not None


@needs_database
async def test_the_next_order_of_the_distribution_gets_the_next_number(database, salesman):
    tally = RememberingTally()
    first_call, first = await order_with(database, salesman, tally, {PARLE: 1})
    second_call, second = await order_with(database, salesman, tally, {PARLE: 2})

    assert (await first.post(*salesman, first_call)).order_number == "BO-1001"
    assert (await second.post(*salesman, second_call)).order_number == "BO-1002"


@needs_database
async def test_posting_again_returns_the_same_number_and_sends_nothing(database, salesman):
    tally = RememberingTally()
    session_id, orders = await order_with(database, salesman, tally, {PARLE: 3})
    await orders.post(*salesman, session_id)

    again = await orders.post(*salesman, session_id)

    assert (again.order_number, again.already_posted) == ("BO-1001", True)
    assert len(tally.imports()) == 1


@needs_database
async def test_after_posting_the_call_can_start_another_order(database, salesman):
    tally = RememberingTally()
    session_id, orders = await order_with(database, salesman, tally, {PARLE: 3})
    await orders.post(*salesman, session_id)

    started = await orders.start(*salesman, session_id, SHARMA)

    assert started.already_started is False  # a new draft: the posted order is left as it is
    with pytest.raises(EmptyOrder):
        await orders.post(*salesman, session_id)


# ------------------------------------------------------------------ what is refused


@needs_database
async def test_an_order_that_was_never_read_back_is_not_posted(database, salesman):
    tally = RememberingTally()
    session_id, orders = await order_with(database, salesman, tally, {PARLE: 3}, read_back=False)

    with pytest.raises(NotReadBack):
        await orders.post(*salesman, session_id)

    assert tally.imports() == [] and (await order_row(database, session_id))["status"] == "draft"


@needs_database
async def test_an_order_changed_after_the_read_back_must_be_read_back_again(database, salesman):
    tally = RememberingTally()
    session_id, orders = await order_with(database, salesman, tally, {PARLE: 3})
    await orders.set_line(*salesman, session_id, PARLE, 2)  # he changed his mind after hearing it

    with pytest.raises(NotReadBack):
        await orders.post(*salesman, session_id)
    assert tally.imports() == []

    await orders.read_back(*salesman, session_id)
    assert (await orders.post(*salesman, session_id)).order_total == 1080.0


@needs_database
async def test_a_removed_product_after_the_read_back_must_be_read_back_again(database, salesman):
    tally = RememberingTally()
    session_id, orders = await order_with(database, salesman, tally, {PARLE: 1, SURF_1KG: 1})
    await orders.remove_line(*salesman, session_id, SURF_1KG)

    with pytest.raises(NotReadBack):
        await orders.post(*salesman, session_id)


@needs_database
async def test_an_order_over_the_credit_limit_is_not_posted(database, salesman):
    tally = RememberingTally()
    session_id, orders = await order_with(database, salesman, tally, {PARLE: 10})  # 5,400 against 4,990 of room

    with pytest.raises(NeedsApproval):
        await orders.post(*salesman, session_id)

    assert tally.imports() == [] and (await order_row(database, session_id))["status"] == "draft"


@needs_database
async def test_an_order_the_owner_approved_skips_the_credit_rule_but_not_the_stock_rule(database, salesman):
    tally = RememberingTally()
    session_id, orders = await order_with(database, salesman, tally, {PARLE: 10})
    async with database.acquire() as conn:
        await conn.execute("UPDATE orders SET status = 'approved' WHERE session_id = $1", session_id)

    result = await orders.post(*salesman, session_id)

    assert (result.order_number, result.order_total) == ("BO-1001", 5400.0)


@needs_database
async def test_an_order_with_more_packets_than_are_available_is_not_posted(database, salesman):
    tally = RememberingTally()
    session_id, orders = await order_with(database, salesman, tally, {SURF_1KG: 5})  # 4 are available

    with pytest.raises(NotEnoughStock):
        await orders.post(*salesman, session_id)

    assert tally.imports() == []


@needs_database
async def test_an_empty_order_and_a_call_without_an_order_are_not_posted(database, salesman):
    tally = RememberingTally()
    session_id, orders = await order_with(database, salesman, tally, {}, read_back=False)
    with pytest.raises(EmptyOrder):
        await orders.post(*salesman, session_id)
    with pytest.raises(NoOrderStarted):
        await orders.post(*salesman, uuid.uuid4())


@needs_database
async def test_a_call_cannot_post_the_order_of_another_call(database, salesman):
    tally = RememberingTally()
    session_id, orders = await order_with(database, salesman, tally, {PARLE: 1})

    with pytest.raises(NoOrderStarted):
        await orders.post(*salesman, uuid.uuid4())
    with pytest.raises(NoOrderStarted):
        await orders.post(uuid.uuid4(), salesman[1], session_id)  # another distribution
    assert tally.imports() == []


# ------------------------------------------------------------------ when Tally or the database fails


@needs_database
async def test_when_tally_does_not_answer_the_order_stays_posting_and_a_retry_finishes_it_with_the_same_number(
    database, salesman
):
    tally = RememberingTally()
    session_id, orders = await order_with(database, salesman, tally, {PARLE: 1})
    tally.import_error = httpx.ReadTimeout("no answer")  # Tally answers the checks and the lookup, not the create

    with pytest.raises(TallyUnavailableError):
        await orders.post(*salesman, session_id)
    row = await order_row(database, session_id)
    assert (row["status"], row["number"]) == ("posting", "BO-1001")

    tally.import_error = None
    result = await orders.post(*salesman, session_id)

    assert (result.order_number, result.already_posted) == ("BO-1001", False)
    assert tally.created == ["BO-1001"]
    assert (await order_row(database, session_id))["status"] == "posted"


@needs_database
async def test_an_order_that_reached_tally_but_was_not_marked_posted_is_finished_without_a_second_create(
    database, salesman, monkeypatch
):
    tally = RememberingTally()
    session_id, orders = await order_with(database, salesman, tally, {PARLE: 1})

    async def database_down(*arguments):
        raise OrderNotSaved("The order is in Tally but could not be marked posted")

    monkeypatch.setattr(orders, "_finish_posting", database_down)
    with pytest.raises(OrderNotSaved):
        await orders.post(*salesman, session_id)
    assert tally.created == ["BO-1001"] and (await order_row(database, session_id))["status"] == "posting"

    monkeypatch.delattr(orders, "_finish_posting")  # the database is back: only this one patch is undone
    result = await orders.post(*salesman, session_id)

    assert result.order_number == "BO-1001" and tally.created == ["BO-1001"]  # still one order in Tally
    assert (await order_row(database, session_id))["status"] == "posted"


@needs_database
async def test_two_posts_at_the_same_moment_leave_one_order_in_tally(database, salesman):
    tally = RememberingTally()
    session_id, orders = await order_with(database, salesman, tally, {PARLE: 1})

    first, second = await asyncio.gather(orders.post(*salesman, session_id), orders.post(*salesman, session_id))

    assert first.order_number == second.order_number == "BO-1001"
    assert tally.created == ["BO-1001"]
    async with database.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM orders WHERE session_id = $1", session_id) == 1


@needs_database
async def test_a_number_that_tally_holds_for_another_order_is_replaced_by_the_next_one(database, salesman):
    tally = RememberingTally(held_numbers=("BO-1001",))  # an order of Sharma (1 Parle-G) already has this number
    session_id, orders = await order_with(database, salesman, tally, {PARLE: 2})  # ours is different

    result = await orders.post(*salesman, session_id)

    assert result.order_number == "BO-1002"
    assert tally.created == ["BO-1001", "BO-1002"]
    assert (await order_row(database, session_id))["number"] == "BO-1002"


@needs_database
async def test_tally_refusing_the_order_with_a_reason_closes_it(database, salesman):
    tally = RememberingTally(import_answer=fixture("import_unknown_shop.xml"))
    session_id, orders = await order_with(database, salesman, tally, {PARLE: 1})

    with pytest.raises(TallyRejected):
        await orders.post(*salesman, session_id)

    assert (await order_row(database, session_id))["status"] == "failed"


@needs_database
async def test_tally_being_down_before_anything_is_sent_posts_nothing(database, salesman):
    tally = RememberingTally()
    session_id, orders = await order_with(database, salesman, tally, {PARLE: 1})
    tally.down = True

    with pytest.raises(TallyUnavailableError):
        await orders.post(*salesman, session_id)

    assert (await order_row(database, session_id))["status"] == "draft"  # it was never numbered


@needs_database
async def test_the_logs_never_hold_the_shop_or_the_products(database, salesman, caplog):
    import logging

    tally = RememberingTally()
    session_id, orders = await order_with(database, salesman, tally, {PARLE: 3})
    with caplog.at_level(logging.DEBUG):
        await orders.post(*salesman, session_id)

    text = re.sub(r"request_id: '[^']*'", "", caplog.text)
    assert "Sharma" not in text and "Parle" not in text


# ------------------------------------------------------------------ the tool the model calls


class Context:
    """What ADK gives a tool: the session (its id) and the state the call set up."""

    def __init__(self):
        self.state = {DISTRIBUTOR_ID_KEY: str(uuid.uuid4()), SALESMAN_ID_KEY: str(uuid.uuid4())}
        self.session = type("Session", (), {"id": str(uuid.uuid4())})()


class FakeService:
    outcome: object = None
    calls: list = []

    def __init__(self, request_id: str):
        pass

    async def post(self, *arguments):
        FakeService.calls.append(arguments)
        if isinstance(FakeService.outcome, Exception):
            raise FakeService.outcome
        return FakeService.outcome


@pytest.fixture
def fake_service(monkeypatch):
    FakeService.calls = []
    FakeService.outcome = PostOrderResult(
        order_number="BO-1001", order_total=1620.0, line_count=1, already_posted=False
    )
    monkeypatch.setattr(order_tools, "OrderService", FakeService)
    return FakeService


async def test_the_tool_returns_the_number_as_a_plain_dict(fake_service):
    ctx = Context()

    result = await order_tools.post_order(tool_context=ctx)

    assert result == {
        "status": "success",
        "order_number": "BO-1001",
        "order_total": 1620.0,
        "line_count": 1,
        "already_posted": False,
    }
    # who is calling comes from the call's session state, never from the model
    assert [str(value) for value in fake_service.calls[0]] == [
        ctx.state[DISTRIBUTOR_ID_KEY],
        ctx.state[SALESMAN_ID_KEY],
        ctx.session.id,
    ]


@pytest.mark.parametrize(
    ("error", "message", "retryable"),
    [
        (NoOrderStarted(), "no_order_started", False),
        (EmptyOrder(), "order_is_empty", False),
        (NotReadBack(), "not_read_back", False),
        (NeedsApproval(), "needs_approval", False),
        (NotEnoughStock(), "not_enough_stock", False),
        (TallyRejected(), "tally_rejected", False),
        (UnknownShop(), "tally_rejected", False),
        (TallyUnavailableError(), "tally_unreachable", True),
        (TallyResponseError(), "tally_error", False),
        (OrderNotSaved(), "order_not_saved", True),
    ],
)
async def test_each_failure_is_a_short_error_the_model_can_act_on(fake_service, error, message, retryable):
    fake_service.outcome = error

    result = await order_tools.post_order(tool_context=Context())

    assert result == {"status": "error", "error_message": message, "retryable": retryable}


async def test_a_call_without_a_salesman_posts_nothing(fake_service):
    ctx = Context()
    ctx.state = {}

    result = await order_tools.post_order(tool_context=ctx)

    assert result == {"status": "error", "error_message": "no_session", "retryable": False}
    assert fake_service.calls == []
