"""
Tests of start_order, set_line, remove_line and get_readback, and of check_credit with a draft order: the services
against a fake Tally (the real saved answers) and a real throwaway database, and the tool functions the model calls.

The database tests need TEST_DATABASE_URL (an empty database that has had `python -m scripts.migrate` run on it) and
skip themselves without it. They never use DATABASE_URL, so they can never touch the development data.

Demo data: Sharma General Store is a customer (Sundry Debtors); Cash is a ledger, not a shop. orders_one_live.xml has
one live order of Sharma, dated 1-Apr-2026 (so not today) unless a test moves it to today.
"""

import asyncio
import logging
import os
import re
import time
import uuid
from datetime import date

import pytest
from google.adk.tools import FunctionTool

import config
from database import Database
from schemas.order import ReadBackResult, RemoveLineResult, SetLineResult, StartOrderResult
from services.credit_service import CreditService
from services.order_service import OrderService
from tests.tally_fakes import FakeTally, fixture
from tools import order_tools
from tools.session_state import DISTRIBUTOR_ID_KEY, SALESMAN_ID_KEY
from utils import circuit_breaker
from utils.errors import (
    EmptyOrder,
    LineNotOnOrder,
    NoOrderStarted,
    NoPrice,
    OrderHasItems,
    OrderNotSaved,
    TallyUnavailableError,
    TooManyLines,
    UnknownProduct,
    UnknownShop,
)
from utils.ids import uuid7

SHARMA = "Sharma General Store"
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
needs_database = pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL is not set")


@pytest.fixture(autouse=True)
def fresh_breakers(monkeypatch):
    monkeypatch.setattr(circuit_breaker, "_BREAKERS", {})


# ------------------------------------------------------------------ identifiers


def test_a_uuid7_has_the_version_and_variant_bits_and_the_time_in_front():
    first = uuid7()
    assert (first.version, first.variant) == (7, uuid.RFC_4122)
    time.sleep(0.003)
    second = uuid7()
    assert second.int > first.int  # later ids sort after earlier ones
    assert len({uuid7() for _ in range(1000)}) == 1000


# ------------------------------------------------------------------ the service with a real database


@pytest.fixture
async def database(monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", TEST_DATABASE_URL)
    test_database = Database()
    await test_database.connect()
    yield test_database
    await test_database.disconnect()


async def add_salesman(database, distributor_name: str) -> tuple[uuid.UUID, uuid.UUID]:
    """A new distribution and a salesman of it: (distributor_id, salesman_id)."""
    insert_user = (
        "INSERT INTO users (distributor_id, email, password_hash, role) VALUES ($1, $2, 'x', 'salesman') RETURNING id"
    )
    async with database.acquire() as conn:
        distributor_id = await conn.fetchval(
            "INSERT INTO distributors (name) VALUES ($1) RETURNING id", distributor_name
        )
        salesman_id = await conn.fetchval(insert_user, distributor_id, f"{uuid.uuid4()}@example.com")
    return distributor_id, salesman_id


@pytest.fixture
async def salesman(database):
    """A distribution and a salesman of it, made for this test only."""
    return await add_salesman(database, "Test Distributors")


def order_service(
    database,
    orders: str = "orders_none.xml",
    down: bool = False,
    ledgers: str | None = None,
    stock: str | None = None,
) -> OrderService:
    fake = FakeTally([fixture(orders)])
    fake.down = down
    fake.ledger_text = ledgers
    fake.stock_text = stock
    return OrderService("test-request", tally=fake.integration(), database=database)


def ledgers_with_a_second_customer() -> tuple[str, str]:
    """The saved ledgers plus a copy of Sharma's entry under another name: (the XML, the new name)."""
    text = fixture("ledgers.xml")
    start = text.index('<LEDGER NAME="Sharma General Store"')
    end = text.index("</LEDGER>", start) + len("</LEDGER>")
    copy = text[start:end].replace("Sharma General Store", "Gupta Traders")
    return text[:end] + "\n    " + copy + text[end:], "Gupta Traders"


def orders_dated_today(name: str = "orders_one_live.xml") -> str:
    """The saved Tally orders, moved to today's date (they are dated 1-Apr-2026)."""
    assert "20260401" in fixture(name)
    return fixture(name).replace("20260401", date.today().strftime("%Y%m%d"))


async def rows(database, session_id) -> list:
    async with database.acquire() as conn:
        return await conn.fetch("SELECT * FROM orders WHERE session_id = $1", session_id)


@needs_database
async def test_a_draft_is_saved_for_the_call_with_a_uuid7_key(database, salesman):
    distributor_id, salesman_id = salesman
    session_id = uuid.uuid4()

    result = await order_service(database).start(distributor_id, salesman_id, session_id, SHARMA)

    assert (result.shop_name, result.already_started, result.possible_duplicate) == (SHARMA, False, False)
    (row,) = await rows(database, session_id)
    assert row["id"] == result.order_id
    assert (row["status"], row["shop_name"], row["salesman_id"], row["distributor_id"]) == (
        "draft",
        SHARMA,
        salesman_id,
        distributor_id,
    )
    assert row["idempotency_key"].version == 7


@needs_database
async def test_the_name_is_matched_without_regard_to_case_and_comes_back_as_tally_has_it(database, salesman):
    result = await order_service(database).start(*salesman, uuid.uuid4(), "  sharma GENERAL store ")
    assert result.shop_name == SHARMA


@needs_database
async def test_starting_again_in_the_same_call_returns_the_same_draft(database, salesman):
    session_id = uuid.uuid4()
    first = await order_service(database).start(*salesman, session_id, SHARMA)
    again = await order_service(database).start(*salesman, session_id, SHARMA)

    assert again.order_id == first.order_id
    assert (first.already_started, again.already_started) == (False, True)
    assert len(await rows(database, session_id)) == 1


@needs_database
async def test_naming_another_shop_in_the_same_call_moves_the_one_draft(database, salesman):
    ledgers, second_shop = ledgers_with_a_second_customer()
    session_id = uuid.uuid4()

    first = await order_service(database, ledgers=ledgers).start(*salesman, session_id, SHARMA)
    second = await order_service(database, ledgers=ledgers).start(*salesman, session_id, second_shop)

    assert second.order_id == first.order_id and second.already_started is True
    assert second.shop_name == second_shop
    (row,) = await rows(database, session_id)
    assert row["shop_name"] == second_shop


@needs_database
async def test_two_starts_at_the_same_moment_make_one_draft(database, salesman):
    session_id = uuid.uuid4()
    results = await asyncio.gather(*(order_service(database).start(*salesman, session_id, SHARMA) for _ in range(5)))

    assert len({result.order_id for result in results}) == 1
    assert len(await rows(database, session_id)) == 1


@needs_database
async def test_a_name_that_is_not_a_customer_is_refused_and_nothing_is_saved(database, salesman):
    session_id = uuid.uuid4()
    for name in ("Cash", "Nobody Stores"):  # a ledger that is not a shop; a name Tally does not have
        with pytest.raises(UnknownShop):
            await order_service(database).start(*salesman, session_id, name)
    assert await rows(database, session_id) == []


@needs_database
async def test_a_dead_tally_raises_and_nothing_is_saved(database, salesman):
    session_id = uuid.uuid4()
    with pytest.raises(TallyUnavailableError):
        await order_service(database, down=True).start(*salesman, session_id, SHARMA)
    assert await rows(database, session_id) == []


@needs_database
async def test_an_order_of_the_shop_dated_today_in_tally_is_a_possible_duplicate(database, salesman):
    service = OrderService(
        "test-request",
        tally=FakeTally([orders_dated_today()]).integration(),
        database=database,
    )
    result = await service.start(*salesman, uuid.uuid4(), SHARMA)
    assert (result.possible_duplicate, result.orders_today_in_tally, result.other_open_orders) == (True, 1, 0)


@needs_database
async def test_an_older_order_is_not_a_duplicate(database, salesman):
    old = await order_service(database, "orders_one_live.xml").start(*salesman, uuid.uuid4(), SHARMA)  # 1-Apr-2026
    assert (old.possible_duplicate, old.orders_today_in_tally) == (False, 0)


@needs_database
async def test_a_cancelled_order_of_today_is_not_counted_only_the_live_one(database, salesman):
    """orders_live_and_cancelled.xml has one live order and cancelled ones, all moved to today."""
    service = OrderService(
        "test-request",
        tally=FakeTally([orders_dated_today("orders_live_and_cancelled.xml")]).integration(),
        database=database,
    )
    assert (await service.start(*salesman, uuid.uuid4(), SHARMA)).orders_today_in_tally == 1


@needs_database
async def test_another_call_that_started_an_order_for_the_shop_is_a_possible_duplicate(database, salesman):
    first = await order_service(database).start(*salesman, uuid.uuid4(), SHARMA)
    second = await order_service(database).start(*salesman, uuid.uuid4(), SHARMA)

    assert (first.possible_duplicate, first.other_open_orders) == (False, 0)
    assert (second.possible_duplicate, second.other_open_orders) == (True, 1)


@needs_database
async def test_an_old_draft_of_another_call_is_not_a_duplicate_and_another_distribution_never_is(database, salesman):
    other_call = uuid.uuid4()
    await order_service(database).start(*salesman, other_call, SHARMA)

    async with database.acquire() as conn:  # that draft is now older than the window
        await conn.execute(
            "UPDATE orders SET created_at = now() - interval '2 hours' WHERE session_id = $1", other_call
        )
    stranger = await add_salesman(database, "Other Distributors")

    # the old draft does not count: this call sees no other order
    assert (await order_service(database).start(*salesman, uuid.uuid4(), SHARMA)).other_open_orders == 0

    # another distribution's fresh draft does not count either: of ours only the call above is alive
    await order_service(database).start(*stranger, uuid.uuid4(), SHARMA)
    assert (await order_service(database).start(*salesman, uuid.uuid4(), SHARMA)).other_open_orders == 1


async def test_a_database_that_is_not_open_is_an_order_not_saved_never_a_crash():
    closed = Database()  # connect() was never called
    with pytest.raises(OrderNotSaved):
        await order_service(closed).start(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), SHARMA)


# ------------------------------------------------------------------ set_line with a real database

PARLE = "Parle-G Carton"  # 540.00 a packet in the saved Tally answer
SURF_1KG = "Surf Excel Easy Wash 1 Kg"  # 120.00
SURF_500G = "Surf Excel Easy Wash 500g"  # 65.00


async def started(database, salesman, shop: str = SHARMA) -> tuple[uuid.UUID, OrderService]:
    """A call with a started draft: (the call's session id, a service)."""
    session_id = uuid.uuid4()
    service = order_service(database)
    await service.start(*salesman, session_id, shop)
    return session_id, service


async def line_rows(database, session_id) -> list:
    async with database.acquire() as conn:
        return await conn.fetch(
            "SELECT l.* FROM order_lines l JOIN orders o ON o.id = l.order_id WHERE o.session_id = $1", session_id
        )


@needs_database
async def test_a_line_is_saved_at_tallys_selling_price_with_the_totals_computed(database, salesman):
    session_id, service = await started(database, salesman)

    result = await service.set_line(*salesman, session_id, PARLE, 10)

    assert result == SetLineResult(
        item_name=PARLE,
        unit="pkt",
        packets=10,
        previous_packets=None,
        unit_price=540.0,
        line_total=5400.0,
        order_total=5400.0,
        line_count=1,
    )
    (row,) = await line_rows(database, session_id)
    assert (row["item_name"], row["packets"], row["unit_price"], row["line_total"]) == (PARLE, 10, 540.0, 5400.0)


@needs_database
async def test_a_second_product_adds_a_line_and_the_order_total_is_the_sum(database, salesman):
    session_id, service = await started(database, salesman)
    await service.set_line(*salesman, session_id, PARLE, 10)

    result = await service.set_line(*salesman, session_id, SURF_1KG, 2)

    assert (result.line_total, result.order_total, result.line_count) == (240.0, 5640.0, 2)
    assert len(await line_rows(database, session_id)) == 2


@needs_database
async def test_setting_a_product_again_changes_the_line_it_does_not_add(database, salesman):
    session_id, service = await started(database, salesman)
    await service.set_line(*salesman, session_id, PARLE, 10)

    result = await service.set_line(*salesman, session_id, "  parle-g CARTON ", 6)  # "nahi, chhe"

    assert (result.packets, result.previous_packets, result.line_total, result.order_total) == (6, 10, 3240.0, 3240.0)
    assert result.item_name == PARLE  # as Tally has it
    (row,) = await line_rows(database, session_id)
    assert (row["packets"], row["line_total"]) == (6, 3240.0)


@needs_database
async def test_money_is_added_to_the_paisa_without_float_noise(database, salesman):
    session_id = uuid.uuid4()
    stock = fixture("stock_items.xml").replace("540.00/pkt", "0.10/pkt").replace("120.00/pkt", "0.20/pkt")
    service = order_service(database, stock=stock)
    await service.start(*salesman, session_id, SHARMA)

    first = await service.set_line(*salesman, session_id, PARLE, 3)  # 3 x 0.10 is 0.30000000000000004 as a float
    second = await service.set_line(*salesman, session_id, SURF_1KG, 1)

    assert first.line_total == 0.3
    assert second.order_total == 0.5


@needs_database
async def test_a_call_without_a_started_order_cannot_add_a_line(database, salesman):
    session_id = uuid.uuid4()
    with pytest.raises(NoOrderStarted):
        await order_service(database).set_line(*salesman, session_id, PARLE, 1)
    assert await line_rows(database, session_id) == []


@needs_database
async def test_a_call_can_only_reach_its_own_draft(database, salesman):
    session_id, service = await started(database, salesman)
    stranger = await add_salesman(database, "Other Distributors")

    with pytest.raises(NoOrderStarted):  # another call
        await service.set_line(*salesman, uuid.uuid4(), PARLE, 1)
    with pytest.raises(NoOrderStarted):  # the same call id, but another salesman and distribution
        await service.set_line(*stranger, session_id, PARLE, 1)
    assert await line_rows(database, session_id) == []


@needs_database
async def test_a_name_that_is_not_a_product_is_refused_and_nothing_is_saved(database, salesman):
    session_id, service = await started(database, salesman)
    for name in ("Cash", "biscuit"):  # a ledger; a name Tally does not have
        with pytest.raises(UnknownProduct):
            await service.set_line(*salesman, session_id, name, 1)
    assert await line_rows(database, session_id) == []


@needs_database
async def test_a_product_without_a_price_today_is_refused_never_priced_at_a_guess(database, salesman):
    session_id = uuid.uuid4()
    future_price = fixture("stock_items.xml").replace("20260401", "20271231")  # no price in force yet
    service = order_service(database, stock=future_price)
    await service.start(*salesman, session_id, SHARMA)

    with pytest.raises(NoPrice):
        await service.set_line(*salesman, session_id, PARLE, 1)
    assert await line_rows(database, session_id) == []


@needs_database
async def test_an_order_cannot_have_more_products_than_the_limit_but_a_full_order_can_still_be_corrected(
    database, salesman
):
    session_id, service = await started(database, salesman)
    service.MAX_LINES = 2
    await service.set_line(*salesman, session_id, PARLE, 1)
    await service.set_line(*salesman, session_id, SURF_1KG, 1)

    with pytest.raises(TooManyLines):
        await service.set_line(*salesman, session_id, SURF_500G, 1)
    assert (await service.set_line(*salesman, session_id, PARLE, 4)).packets == 4  # an existing line is not "more"
    assert len(await line_rows(database, session_id)) == 2


@needs_database
async def test_changes_at_the_same_moment_leave_one_line_with_one_of_the_values(database, salesman):
    session_id, service = await started(database, salesman)

    results = await asyncio.gather(*(service.set_line(*salesman, session_id, PARLE, n) for n in range(1, 6)))

    (row,) = await line_rows(database, session_id)
    assert row["packets"] in range(1, 6)
    assert row["line_total"] == row["packets"] * 540.0
    assert max(result.line_count for result in results) == 1


@needs_database
async def test_a_dead_tally_raises_and_no_line_is_saved(database, salesman):
    session_id, _ = await started(database, salesman)
    with pytest.raises(TallyUnavailableError):
        await order_service(database, down=True).set_line(*salesman, session_id, PARLE, 1)
    assert await line_rows(database, session_id) == []


@needs_database
async def test_a_draft_with_items_stays_with_its_shop_but_the_same_shop_can_be_started_again(database, salesman):
    ledgers, other_shop = ledgers_with_a_second_customer()
    session_id = uuid.uuid4()
    service = order_service(database, ledgers=ledgers)
    first = await service.start(*salesman, session_id, SHARMA)
    await service.set_line(*salesman, session_id, PARLE, 1)

    with pytest.raises(OrderHasItems):
        await service.start(*salesman, session_id, other_shop)
    again = await service.start(*salesman, session_id, SHARMA)

    assert again.order_id == first.order_id and again.already_started is True
    (row,) = await rows(database, session_id)
    assert row["shop_name"] == SHARMA


async def test_a_database_that_is_not_open_makes_a_line_not_saved_never_a_crash():
    with pytest.raises(OrderNotSaved):
        await order_service(Database()).set_line(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), PARLE, 1)


# ------------------------------------------------------------------ remove_line with a real database


@needs_database
async def test_a_product_is_taken_off_and_the_order_total_is_what_is_left(database, salesman):
    session_id, service = await started(database, salesman)
    await service.set_line(*salesman, session_id, PARLE, 10)
    await service.set_line(*salesman, session_id, SURF_1KG, 2)

    result = await service.remove_line(*salesman, session_id, "  parle-g CARTON ")

    assert result == RemoveLineResult(item_name=PARLE, unit="pkt", removed_packets=10, order_total=240.0, line_count=1)
    (row,) = await line_rows(database, session_id)
    assert row["item_name"] == SURF_1KG


@needs_database
async def test_removing_the_last_product_leaves_an_empty_order_that_can_change_shop_again(database, salesman):
    ledgers, other_shop = ledgers_with_a_second_customer()
    session_id = uuid.uuid4()
    service = order_service(database, ledgers=ledgers)
    await service.start(*salesman, session_id, SHARMA)
    await service.set_line(*salesman, session_id, PARLE, 1)

    result = await service.remove_line(*salesman, session_id, PARLE)
    moved = await service.start(*salesman, session_id, other_shop)

    assert (result.order_total, result.line_count) == (0.0, 0)
    assert moved.shop_name == other_shop and moved.already_started is True


@needs_database
async def test_a_removed_product_can_be_added_again(database, salesman):
    session_id, service = await started(database, salesman)
    await service.set_line(*salesman, session_id, PARLE, 10)
    await service.remove_line(*salesman, session_id, PARLE)

    again = await service.set_line(*salesman, session_id, PARLE, 3)

    assert (again.previous_packets, again.packets, again.order_total) == (None, 3, 1620.0)


@needs_database
async def test_removing_a_product_that_is_not_on_the_order_changes_nothing(database, salesman):
    session_id, service = await started(database, salesman)
    await service.set_line(*salesman, session_id, PARLE, 10)

    with pytest.raises(LineNotOnOrder):
        await service.remove_line(*salesman, session_id, SURF_1KG)
    assert len(await line_rows(database, session_id)) == 1


@needs_database
async def test_removing_works_while_tally_is_down(database, salesman):
    session_id, service = await started(database, salesman)
    await service.set_line(*salesman, session_id, PARLE, 10)

    result = await order_service(database, down=True).remove_line(*salesman, session_id, PARLE)

    assert result.line_count == 0


@needs_database
async def test_a_call_can_only_remove_from_its_own_draft(database, salesman):
    session_id, service = await started(database, salesman)
    await service.set_line(*salesman, session_id, PARLE, 10)
    stranger = await add_salesman(database, "Other Distributors")

    with pytest.raises(NoOrderStarted):
        await service.remove_line(*salesman, uuid.uuid4(), PARLE)  # another call
    with pytest.raises(NoOrderStarted):
        await service.remove_line(*stranger, session_id, PARLE)  # another salesman and distribution
    assert len(await line_rows(database, session_id)) == 1


@needs_database
async def test_a_call_without_a_started_order_cannot_remove_anything(database, salesman):
    with pytest.raises(NoOrderStarted):
        await order_service(database).remove_line(*salesman, uuid.uuid4(), PARLE)


async def test_a_database_that_is_not_open_makes_a_removal_not_saved_never_a_crash():
    with pytest.raises(OrderNotSaved):
        await order_service(Database()).remove_line(uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), PARLE)


# ------------------------------------------------------------------ read_back with a real database


@needs_database
async def test_the_saved_draft_is_read_back_in_the_order_it_was_built_with_the_total(database, salesman):
    session_id, service = await started(database, salesman)
    await service.set_line(*salesman, session_id, PARLE, 10)
    await service.set_line(*salesman, session_id, SURF_1KG, 2)

    result = await service.read_back(*salesman, session_id)

    assert result == ReadBackResult(
        readback_text=(
            "Sharma General Store ke liye: Parle-G Carton 10 packet, Surf Excel Easy Wash 1 Kg 2 packet. "
            "Total 5640 rupaye. Sab theek hai?"
        ),
        order_total=5640.0,
        line_count=2,
    )


@needs_database
async def test_a_changed_quantity_and_a_removed_product_are_in_the_next_read_back(database, salesman):
    session_id, service = await started(database, salesman)
    await service.set_line(*salesman, session_id, PARLE, 10)
    await service.set_line(*salesman, session_id, SURF_1KG, 2)
    await service.set_line(*salesman, session_id, PARLE, 6)  # "nahi, chhe": keeps its place, new quantity
    await service.remove_line(*salesman, session_id, SURF_1KG)
    await service.set_line(*salesman, session_id, SURF_500G, 4)

    result = await service.read_back(*salesman, session_id)

    assert result.readback_text == (
        "Sharma General Store ke liye: Parle-G Carton 6 packet, Surf Excel Easy Wash 500g 4 packet. "
        "Total 3500 rupaye. Sab theek hai?"
    )
    assert result.order_total == 3500.0  # 6 x 540 + 4 x 65


@needs_database
async def test_the_read_back_follows_a_shop_that_was_changed_before_any_item(database, salesman):
    ledgers, other_shop = ledgers_with_a_second_customer()
    session_id = uuid.uuid4()
    service = order_service(database, ledgers=ledgers)
    await service.start(*salesman, session_id, SHARMA)
    await service.start(*salesman, session_id, other_shop)
    await service.set_line(*salesman, session_id, PARLE, 1)

    assert (await service.read_back(*salesman, session_id)).readback_text.startswith(f"{other_shop} ke liye:")


@needs_database
async def test_reading_back_works_while_tally_is_down(database, salesman):
    session_id, service = await started(database, salesman)
    await service.set_line(*salesman, session_id, PARLE, 1)

    result = await order_service(database, down=True).read_back(*salesman, session_id)

    assert result.line_count == 1


@needs_database
async def test_an_order_without_items_is_not_read_back(database, salesman):
    session_id, service = await started(database, salesman)
    with pytest.raises(EmptyOrder):
        await service.read_back(*salesman, session_id)


@needs_database
async def test_a_call_without_a_started_order_cannot_read_anything_back(database, salesman):
    with pytest.raises(NoOrderStarted):
        await order_service(database).read_back(*salesman, uuid.uuid4())


@needs_database
async def test_a_call_can_only_read_back_its_own_draft(database, salesman):
    session_id, service = await started(database, salesman)
    await service.set_line(*salesman, session_id, PARLE, 1)
    stranger = await add_salesman(database, "Other Distributors")

    with pytest.raises(NoOrderStarted):
        await service.read_back(*stranger, session_id)  # the same call id, another salesman and distribution


async def test_a_database_that_is_not_open_makes_a_read_back_not_saved_never_a_crash():
    with pytest.raises(OrderNotSaved):
        await order_service(Database()).read_back(uuid.uuid4(), uuid.uuid4(), uuid.uuid4())


# ------------------------------------------------------------------ check_credit knows the call's draft order


def credit_service(database, ledgers: str | None = None) -> CreditService:
    """The credit check against the saved Tally answers: Sharma owes 40,000, limit 45,000, nothing pending."""
    fake = FakeTally([fixture("orders_none.xml")])
    fake.ledger_text = ledgers
    return CreditService("test-request", tally=fake.integration(), database=database)


def with_limit(limit: str) -> str:
    """The saved ledgers with Sharma's credit limit replaced (-45000.00 is a limit of 45,000; "" is no limit)."""
    return fixture("ledgers.xml").replace("-45000.00", limit)


@needs_database
async def test_an_order_within_the_limit_fits_and_the_room_after_it_is_computed(database, salesman):
    session_id, service = await started(database, salesman)
    await service.set_line(*salesman, session_id, PARLE, 6)  # 3,240
    await service.set_line(*salesman, session_id, SURF_500G, 4)  # 260: the order is 3,500, the room is 5,000

    result = await credit_service(database).check(SHARMA, *salesman, session_id)

    assert (result.order_total, result.order_fits, result.room_after_order) == (3500.0, True, 1500.0)
    assert (result.room_left, result.over_limit) == (5000.0, False)


@needs_database
async def test_an_order_over_the_limit_does_not_fit_and_has_no_room_after_it(database, salesman):
    session_id, service = await started(database, salesman)
    await service.set_line(*salesman, session_id, PARLE, 10)  # 5,400 against a room of 5,000

    result = await credit_service(database).check(SHARMA, *salesman, session_id)

    assert (result.order_total, result.order_fits, result.room_after_order) == (5400.0, False, 0.0)


@needs_database
async def test_an_order_that_uses_exactly_the_room_fits(database, salesman):
    session_id, service = await started(database, salesman)
    await service.set_line(*salesman, session_id, PARLE, 10)  # 5,400

    result = await credit_service(database, ledgers=with_limit("-45400.00")).check(SHARMA, *salesman, session_id)

    assert (result.order_fits, result.room_after_order) == (True, 0.0)


@needs_database
async def test_a_shop_without_a_limit_always_fits(database, salesman):
    session_id, service = await started(database, salesman)
    await service.set_line(*salesman, session_id, PARLE, 10)

    result = await credit_service(database, ledgers=with_limit("")).check(SHARMA, *salesman, session_id)

    assert (result.order_total, result.order_fits, result.room_after_order) == (5400.0, True, None)


@needs_database
async def test_the_next_check_sees_a_changed_or_a_removed_item(database, salesman):
    session_id, service = await started(database, salesman)
    await service.set_line(*salesman, session_id, PARLE, 10)
    await service.set_line(*salesman, session_id, SURF_500G, 4)  # 5,660: over
    assert (await credit_service(database).check(SHARMA, *salesman, session_id)).order_fits is False

    await service.remove_line(*salesman, session_id, PARLE)  # 260: within

    result = await credit_service(database).check(SHARMA, *salesman, session_id)
    assert (result.order_total, result.order_fits) == (260.0, True)


@needs_database
async def test_without_items_a_draft_says_nothing_about_an_order(database, salesman):
    session_id, _ = await started(database, salesman)

    result = await credit_service(database).check(SHARMA, *salesman, session_id)

    assert (result.order_total, result.order_fits, result.room_after_order) == (None, None, None)
    assert result.room_left == 5000.0  # the shop's own credit is still answered


@needs_database
async def test_without_a_draft_the_order_fields_are_empty(database, salesman):
    result = await credit_service(database).check(SHARMA, *salesman, uuid.uuid4())
    assert (result.order_total, result.order_fits, result.room_after_order) == (None, None, None)


@needs_database
async def test_the_draft_of_another_shop_is_never_counted(database, salesman):
    ledgers, other_shop = ledgers_with_a_second_customer()
    session_id = uuid.uuid4()
    service = order_service(database, ledgers=ledgers)
    await service.start(*salesman, session_id, other_shop)
    await service.set_line(*salesman, session_id, PARLE, 10)

    sharma = await credit_service(database, ledgers=ledgers).check(SHARMA, *salesman, session_id)
    other = await credit_service(database, ledgers=ledgers).check(other_shop, *salesman, session_id)

    assert sharma.order_fits is None  # the draft is for the other shop
    assert other.order_total == 5400.0


@needs_database
async def test_the_draft_of_another_call_or_another_distribution_is_never_counted(database, salesman):
    session_id, service = await started(database, salesman)
    await service.set_line(*salesman, session_id, PARLE, 10)
    stranger = await add_salesman(database, "Other Distributors")

    other_call = await credit_service(database).check(SHARMA, *salesman, uuid.uuid4())
    other_distribution = await credit_service(database).check(SHARMA, *stranger, session_id)

    assert other_call.order_fits is None and other_distribution.order_fits is None


async def test_a_database_that_is_not_open_still_gives_the_shops_credit_and_says_nothing_about_an_order():
    closed = Database()  # connect() was never called

    result = await credit_service(closed).check(SHARMA, uuid.uuid4(), uuid.uuid4(), uuid.uuid4())

    assert (result.room_left, result.order_total, result.order_fits) == (5000.0, None, None)


# ------------------------------------------------------------------ the tools


class Context:
    """What ADK gives a tool: the session (its id) and the state the call set up."""

    def __init__(self, state: dict | None, session_id: str | None = None):
        self.state = {} if state is None else state
        self.session = type("Session", (), {"id": session_id or str(uuid.uuid4())})()


def context() -> Context:
    return Context({DISTRIBUTOR_ID_KEY: str(uuid.uuid4()), SALESMAN_ID_KEY: str(uuid.uuid4())})


class FakeOrderService:
    """Stands in for OrderService: remembers what it was asked and answers or raises as told."""

    calls: list = []
    outcome: object = None

    def __init__(self, request_id: str):
        pass

    async def start(self, *arguments):
        FakeOrderService.calls.append(arguments)
        if isinstance(FakeOrderService.outcome, Exception):
            raise FakeOrderService.outcome
        return FakeOrderService.outcome

    set_line = remove_line = read_back = start  # the same: remember the arguments, then answer or raise


@pytest.fixture
def fake_service(monkeypatch):
    FakeOrderService.calls = []
    FakeOrderService.outcome = StartOrderResult(
        order_id=uuid.uuid4(),
        shop_name=SHARMA,
        already_started=False,
        possible_duplicate=False,
        orders_today_in_tally=0,
        other_open_orders=0,
    )
    monkeypatch.setattr(order_tools, "OrderService", FakeOrderService)
    return FakeOrderService


async def test_the_tool_returns_a_plain_dict_with_the_order_id_as_text(fake_service):
    ctx = context()
    result = await order_tools.start_order(SHARMA, tool_context=ctx)

    assert result == {
        "status": "success",
        "order_id": str(fake_service.outcome.order_id),
        "shop_name": SHARMA,
        "already_started": False,
        "possible_duplicate": False,
        "orders_today_in_tally": 0,
        "other_open_orders": 0,
    }


async def test_who_is_calling_comes_from_the_call_state_never_from_the_model(fake_service):
    ctx = context()
    await order_tools.start_order("  " + SHARMA + " ", tool_context=ctx)

    (distributor_id, salesman_id, session_id, shop_name) = fake_service.calls[0]
    assert str(distributor_id) == ctx.state[DISTRIBUTOR_ID_KEY]
    assert str(salesman_id) == ctx.state[SALESMAN_ID_KEY]
    assert str(session_id) == ctx.session.id
    assert shop_name == SHARMA


@pytest.mark.parametrize("name", ["", "   ", None, 5])
async def test_a_blank_or_mistyped_name_is_an_error_and_never_reaches_the_service(fake_service, name):
    result = await order_tools.start_order(name, tool_context=context())
    assert result == {"status": "error", "error_message": "invalid_arguments", "retryable": False}
    assert fake_service.calls == []


@pytest.mark.parametrize(
    "tool_context",
    [
        None,
        Context({}),  # no salesman in the state
        Context({DISTRIBUTOR_ID_KEY: "not-a-uuid", SALESMAN_ID_KEY: "x"}),
        Context({DISTRIBUTOR_ID_KEY: str(uuid.uuid4()), SALESMAN_ID_KEY: str(uuid.uuid4())}, session_id="not-a-uuid"),
    ],
)
async def test_a_call_without_a_salesman_is_refused(fake_service, tool_context):
    result = await order_tools.start_order(SHARMA, tool_context=tool_context)
    assert result == {"status": "error", "error_message": "no_session", "retryable": False}
    assert fake_service.calls == []


@pytest.mark.parametrize(
    ("error", "message", "retryable"),
    [
        (UnknownShop("x"), "unknown_shop", False),
        (TallyUnavailableError("x"), "tally_unreachable", True),
        (OrderNotSaved("x"), "order_not_saved", True),
    ],
)
async def test_each_failure_is_a_plain_error_for_the_model(fake_service, error, message, retryable):
    fake_service.outcome = error
    assert await order_tools.start_order(SHARMA, tool_context=context()) == {
        "status": "error",
        "error_message": message,
        "retryable": retryable,
    }


async def test_no_shop_name_is_logged(fake_service, caplog):
    with caplog.at_level(logging.DEBUG):
        await order_tools.start_order(SHARMA, tool_context=context())
        fake_service.outcome = UnknownShop("x")
        await order_tools.start_order(SHARMA, tool_context=context())
    text = " ".join(record.getMessage() for record in caplog.records).casefold()
    assert "sharma" not in text
    assert "tool start_order called" in text


async def test_the_session_id_is_in_the_first_log_line(fake_service, caplog):
    with caplog.at_level(logging.INFO):
        await order_tools.start_order(SHARMA, tool_context=Context(context().state, session_id="session-9"))
    first = [r.getMessage() for r in caplog.records if "Tool start_order called" in r.getMessage()][0]
    assert "session_id: session-9" in first and first.startswith("request_id: '")


def test_the_model_sees_only_the_shop_name():
    schema = FunctionTool(order_tools.start_order)._get_declaration().parameters_json_schema
    assert list(schema["properties"]) == ["shop_name"]
    assert schema["required"] == ["shop_name"]


async def test_start_order_tells_the_model_when_the_draft_has_items_for_another_shop(fake_service):
    fake_service.outcome = OrderHasItems("x")
    assert await order_tools.start_order(SHARMA, tool_context=context()) == {
        "status": "error",
        "error_message": "order_has_items",
        "retryable": False,
    }


# ------------------------------------------------------------------ the set_line tool


@pytest.fixture
def fake_line_service(fake_service):
    fake_service.outcome = SetLineResult(
        item_name=PARLE,
        unit="pkt",
        packets=10,
        previous_packets=None,
        unit_price=540.0,
        line_total=5400.0,
        order_total=5400.0,
        line_count=1,
    )
    return fake_service


async def test_set_line_returns_a_plain_dict_with_every_amount_computed(fake_line_service):
    assert await order_tools.set_line(PARLE, 10, tool_context=context()) == {
        "status": "success",
        "item_name": PARLE,
        "unit": "pkt",
        "packets": 10,
        "previous_packets": None,
        "unit_price": 540.0,
        "line_total": 5400.0,
        "order_total": 5400.0,
        "line_count": 1,
    }


async def test_set_line_takes_who_is_calling_from_the_call_state_never_from_the_model(fake_line_service):
    ctx = context()
    await order_tools.set_line("  " + PARLE + " ", 10, tool_context=ctx)

    (distributor_id, salesman_id, session_id, item_name, packets) = fake_line_service.calls[0]
    assert str(distributor_id) == ctx.state[DISTRIBUTOR_ID_KEY]
    assert str(salesman_id) == ctx.state[SALESMAN_ID_KEY]
    assert str(session_id) == ctx.session.id
    assert (item_name, packets) == (PARLE, 10)


@pytest.mark.parametrize("packets", [0, -3, 100_001, 2.5, "5", None, True])
async def test_set_line_refuses_bad_quantities_before_anything_is_read_or_saved(fake_line_service, packets):
    result = await order_tools.set_line(PARLE, packets, tool_context=context())
    assert result == {"status": "error", "error_message": "invalid_arguments", "retryable": False}
    assert fake_line_service.calls == []


@pytest.mark.parametrize("name", ["", "   ", None, 5])
async def test_set_line_refuses_a_blank_or_mistyped_name(fake_line_service, name):
    result = await order_tools.set_line(name, 1, tool_context=context())
    assert result["error_message"] == "invalid_arguments"
    assert fake_line_service.calls == []


async def test_set_line_without_a_salesman_in_the_call_is_refused(fake_line_service):
    assert (await order_tools.set_line(PARLE, 1, tool_context=None))["error_message"] == "no_session"
    assert (await order_tools.set_line(PARLE, 1, tool_context=Context({})))["error_message"] == "no_session"
    assert fake_line_service.calls == []


@pytest.mark.parametrize(
    ("error", "message", "retryable"),
    [
        (NoOrderStarted("x"), "no_order_started", False),
        (UnknownProduct("x"), "unknown_product", False),
        (NoPrice("x"), "no_price", False),
        (TooManyLines("x"), "too_many_lines", False),
        (TallyUnavailableError("x"), "tally_unreachable", True),
        (OrderNotSaved("x"), "order_not_saved", True),
    ],
)
async def test_each_set_line_failure_is_a_plain_error_for_the_model(fake_line_service, error, message, retryable):
    fake_line_service.outcome = error
    assert await order_tools.set_line(PARLE, 1, tool_context=context()) == {
        "status": "error",
        "error_message": message,
        "retryable": retryable,
    }


async def test_set_line_logs_no_product_name_or_quantity(fake_line_service, caplog):
    with caplog.at_level(logging.DEBUG):
        await order_tools.set_line(PARLE, 37, tool_context=context())
        fake_line_service.outcome = UnknownProduct("x")
        await order_tools.set_line(PARLE, 37, tool_context=context())
    text = " ".join(record.getMessage() for record in caplog.records).casefold()
    text = re.sub(r"request_id: '[^']*'", "", text)  # a random UUID may contain "37" by chance
    text = re.sub(r"session_id: [0-9a-f-]+", "", text)  # and so may the session id
    for secret in ("parle", "carton", "37"):
        assert secret not in text
    assert "tool set_line called" in text


# ------------------------------------------------------------------ the remove_line tool


@pytest.fixture
def fake_removal_service(fake_service):
    fake_service.outcome = RemoveLineResult(
        item_name=PARLE, unit="pkt", removed_packets=10, order_total=240.0, line_count=1
    )
    return fake_service


async def test_remove_line_returns_a_plain_dict_with_the_numbers_computed(fake_removal_service):
    assert await order_tools.remove_line(PARLE, tool_context=context()) == {
        "status": "success",
        "item_name": PARLE,
        "unit": "pkt",
        "removed_packets": 10,
        "order_total": 240.0,
        "line_count": 1,
    }


async def test_remove_line_takes_who_is_calling_from_the_call_state_never_from_the_model(fake_removal_service):
    ctx = context()
    await order_tools.remove_line("  " + PARLE + " ", tool_context=ctx)

    (distributor_id, salesman_id, session_id, item_name) = fake_removal_service.calls[0]
    assert str(distributor_id) == ctx.state[DISTRIBUTOR_ID_KEY]
    assert str(salesman_id) == ctx.state[SALESMAN_ID_KEY]
    assert str(session_id) == ctx.session.id
    assert item_name == PARLE


@pytest.mark.parametrize("name", ["", "   ", None, 5])
async def test_remove_line_refuses_a_blank_or_mistyped_name(fake_removal_service, name):
    assert (await order_tools.remove_line(name, tool_context=context()))["error_message"] == "invalid_arguments"
    assert fake_removal_service.calls == []


async def test_remove_line_without_a_salesman_in_the_call_is_refused(fake_removal_service):
    assert (await order_tools.remove_line(PARLE, tool_context=None))["error_message"] == "no_session"
    assert fake_removal_service.calls == []


@pytest.mark.parametrize(
    ("error", "message", "retryable"),
    [
        (NoOrderStarted("x"), "no_order_started", False),
        (LineNotOnOrder("x"), "not_on_order", False),
        (OrderNotSaved("x"), "order_not_saved", True),
    ],
)
async def test_each_remove_line_failure_is_a_plain_error_for_the_model(fake_removal_service, error, message, retryable):
    fake_removal_service.outcome = error
    assert await order_tools.remove_line(PARLE, tool_context=context()) == {
        "status": "error",
        "error_message": message,
        "retryable": retryable,
    }


async def test_remove_line_logs_no_product_name(fake_removal_service, caplog):
    with caplog.at_level(logging.DEBUG):
        await order_tools.remove_line(PARLE, tool_context=context())
        fake_removal_service.outcome = LineNotOnOrder("x")
        await order_tools.remove_line(PARLE, tool_context=context())
    text = " ".join(record.getMessage() for record in caplog.records).casefold()
    assert "parle" not in text and "carton" not in text
    assert "tool remove_line called" in text


# ------------------------------------------------------------------ the get_readback tool

READBACK = "Sharma General Store ke liye: Parle-G Carton 10 packet. Total 5400 rupaye. Sab theek hai?"


@pytest.fixture
def fake_readback_service(fake_service):
    fake_service.outcome = ReadBackResult(readback_text=READBACK, order_total=5400.0, line_count=1)
    return fake_service


async def test_get_readback_returns_the_sentence_and_the_numbers_behind_it(fake_readback_service):
    assert await order_tools.get_readback(tool_context=context()) == {
        "status": "success",
        "readback_text": READBACK,
        "order_total": 5400.0,
        "line_count": 1,
    }


async def test_get_readback_takes_who_is_calling_from_the_call_state_never_from_the_model(fake_readback_service):
    ctx = context()
    await order_tools.get_readback(tool_context=ctx)

    (distributor_id, salesman_id, session_id) = fake_readback_service.calls[0]
    assert str(distributor_id) == ctx.state[DISTRIBUTOR_ID_KEY]
    assert str(salesman_id) == ctx.state[SALESMAN_ID_KEY]
    assert str(session_id) == ctx.session.id


async def test_get_readback_without_a_salesman_in_the_call_is_refused(fake_readback_service):
    assert (await order_tools.get_readback(tool_context=None))["error_message"] == "no_session"
    assert fake_readback_service.calls == []


@pytest.mark.parametrize(
    ("error", "message", "retryable"),
    [
        (NoOrderStarted("x"), "no_order_started", False),
        (EmptyOrder("x"), "order_is_empty", False),
        (OrderNotSaved("x"), "order_not_saved", True),
    ],
)
async def test_each_get_readback_failure_is_a_plain_error_for_the_model(
    fake_readback_service, error, message, retryable
):
    fake_readback_service.outcome = error
    assert await order_tools.get_readback(tool_context=context()) == {
        "status": "error",
        "error_message": message,
        "retryable": retryable,
    }


async def test_get_readback_logs_neither_the_sentence_nor_the_shop_nor_the_products(fake_readback_service, caplog):
    with caplog.at_level(logging.DEBUG):
        await order_tools.get_readback(tool_context=context())
        fake_readback_service.outcome = EmptyOrder("x")
        await order_tools.get_readback(tool_context=context())
    text = " ".join(record.getMessage() for record in caplog.records).casefold()
    assert "sharma" not in text and "parle" not in text and "rupaye" not in text
    assert "tool get_readback called" in text


def test_the_model_gives_get_readback_nothing():
    schema = FunctionTool(order_tools.get_readback)._get_declaration().parameters_json_schema
    assert not (schema or {}).get("properties")


def test_the_model_sees_only_the_product_name_of_remove_line():
    schema = FunctionTool(order_tools.remove_line)._get_declaration().parameters_json_schema
    assert list(schema["properties"]) == ["item_name"]
    assert schema["required"] == ["item_name"]


def test_the_model_sees_the_product_name_and_a_whole_number_of_packets_and_nothing_else():
    schema = FunctionTool(order_tools.set_line)._get_declaration().parameters_json_schema
    assert list(schema["properties"]) == ["item_name", "packets"]
    assert schema["properties"]["packets"]["type"] == "integer"
    assert schema["required"] == ["item_name", "packets"]
