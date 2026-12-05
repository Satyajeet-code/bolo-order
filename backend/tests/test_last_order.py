"""
Tests of get_last_order ("pichla wala"): the service against a fake Tally (the real saved answers, edited into the cases
below) and the tool function the model calls. No database: the last order is read live from Tally.

Demo data: Sharma General Store is a customer; Cash is a ledger, not a shop. orders_one_live.xml has one live order of
Sharma, Parle-G Carton, 1 packet, dated 1-Apr-2026.
"""

import logging
import re
import uuid
from datetime import date

import pytest

from schemas.order import LastOrderLine, LastOrderResult
from services.last_order_service import LastOrderService
from tests.tally_fakes import FakeTally, fixture
from tools import order_tools
from utils import circuit_breaker
from utils.errors import NoPreviousOrder, TallyResponseError, TallyUnavailableError, UnknownShop

SHARMA = "Sharma General Store"
PARLE = "Parle-G Carton"
SURF = "Surf Excel Easy Wash 1 Kg"


@pytest.fixture(autouse=True)
def fresh_breakers(monkeypatch):
    monkeypatch.setattr(circuit_breaker, "_BREAKERS", {})


def _split(text: str, tag: str) -> tuple[str, str, str]:
    """The text before the first <tag ...> element, that element, and the text after it."""
    start = text.index(f"<{tag} ") if f"<{tag} " in text else text.index(f"<{tag}>")
    end = text.index(f"</{tag}>", start) + len(f"</{tag}>")
    return text[:start], text[start:end], text[end:]


def voucher(number: str = "1", day: str = "20260401", party: str = SHARMA, packets: str = "1", cancelled=False) -> str:
    """One saved order of Sharma (Parle-G Carton, 1 packet) with the number, date, shop and packets changed."""
    _, block, _ = _split(fixture("orders_one_live.xml"), "VOUCHER")
    block = block.replace("<VOUCHERNUMBER>1<", f"<VOUCHERNUMBER>{number}<").replace("20260401", day)
    block = block.replace(SHARMA, party).replace(" 1 pkt<", f" {packets} pkt<")
    if cancelled:
        block = block.replace("</VOUCHER>", '<ISCANCELLED TYPE="Logical">Yes</ISCANCELLED></VOUCHER>')
    return block


def with_item(block: str, item: str, packets: str) -> str:
    """The order with one more inventory entry (a copy of the Parle-G one, as another product or the same one)."""
    _, entry, _ = _split(block, "ALLINVENTORYENTRIES.LIST")
    extra = re.sub(r" [\d.]+ pkt<", f" {packets} pkt<", entry.replace(PARLE, item))
    return block.replace(entry, entry + extra, 1)


def orders_xml(*blocks: str) -> str:
    """The saved Tally answer with these orders in it."""
    head, _, tail = _split(fixture("orders_one_live.xml"), "VOUCHER")
    return head + "\n".join(blocks) + tail


def service(orders: str = "orders_one_live.xml", down: bool = False, text: str | None = None) -> LastOrderService:
    fake = FakeTally([text or fixture(orders)])
    fake.down = down
    return LastOrderService("test-request", tally=fake.integration())


# ------------------------------------------------------------------ the service


async def test_the_last_order_of_the_shop_is_its_products_and_packets_without_prices():
    result = await service().get(SHARMA)

    assert result == LastOrderResult(
        order_date=date(2026, 4, 1), lines=[LastOrderLine(item_name=PARLE, packets=1, unit="pkt")], skipped_lines=0
    )
    assert set(result.model_dump()) == {"order_date", "lines", "skipped_lines"}  # no price, no old order number


async def test_the_shop_name_may_be_in_any_case():
    assert (await service().get("sharma general store")).lines[0].item_name == PARLE


async def test_the_order_with_the_latest_date_is_the_last_one_wherever_tally_lists_it():
    older, newer = voucher("A-1", "20260401", packets="1"), voucher("A-2", "20260501", packets="7")

    for listing in ((older, newer), (newer, older)):
        result = await service(text=orders_xml(*listing)).get(SHARMA)
        assert (result.order_date, result.lines[0].packets) == (date(2026, 5, 1), 7)


async def test_two_orders_on_the_same_day_give_the_one_tally_lists_later():
    first, second = voucher("A-1", packets="2"), voucher("A-2", packets="9")

    result = await service(text=orders_xml(first, second)).get(SHARMA)

    assert result.lines[0].packets == 9


async def test_a_cancelled_order_and_another_shops_order_never_count():
    cancelled_newer = voucher("A-2", "20260601", packets="5", cancelled=True)
    other_shops_newer = voucher("A-3", "20260701", party="Gupta Traders", packets="6")

    result = await service(text=orders_xml(voucher("A-1", packets="3"), cancelled_newer, other_shops_newer)).get(SHARMA)

    assert (result.order_date, result.lines[0].packets) == (date(2026, 4, 1), 3)


async def test_a_product_twice_on_the_order_is_one_line_with_the_packets_added():
    block = with_item(voucher("A-1", packets="2"), PARLE, "4")

    result = await service(text=orders_xml(block)).get(SHARMA)

    assert result.lines == [LastOrderLine(item_name=PARLE, packets=6, unit="pkt")]


async def test_each_product_of_the_order_is_a_line_in_the_order_it_was_made():
    block = with_item(voucher("A-1", packets="2"), SURF, "3")

    result = await service(text=orders_xml(block)).get(SHARMA)

    assert [(line.item_name, line.packets) for line in result.lines] == [(PARLE, 2), (SURF, 3)]


async def test_a_quantity_that_is_not_whole_packets_is_left_out_and_counted_never_rounded():
    block = with_item(voucher("A-1", packets="2"), SURF, "2.5")

    result = await service(text=orders_xml(block)).get(SHARMA)

    assert [(line.item_name, line.packets) for line in result.lines] == [(PARLE, 2)]
    assert result.skipped_lines == 1


async def test_an_order_with_only_fractional_lines_has_no_lines_and_says_how_many_were_skipped():
    result = await service(text=orders_xml(voucher("A-1", packets="2.5"))).get(SHARMA)

    assert (result.lines, result.skipped_lines) == ([], 1)


async def test_a_shop_without_an_earlier_order_has_nothing_to_copy():
    with pytest.raises(NoPreviousOrder):
        await service("orders_none.xml").get(SHARMA)
    with pytest.raises(NoPreviousOrder):  # its only order is cancelled
        await service(text=orders_xml(voucher("A-1", cancelled=True))).get(SHARMA)


async def test_a_name_that_is_not_a_customer_is_refused():
    with pytest.raises(UnknownShop):
        await service().get("Nobody Traders")
    with pytest.raises(UnknownShop):
        await service().get("Cash")  # a ledger, not a shop


async def test_tally_being_down_is_raised_and_an_unreadable_answer_too():
    with pytest.raises(TallyUnavailableError):
        await service(down=True).get(SHARMA)
    with pytest.raises(TallyResponseError):
        await service(text="this is not xml").get(SHARMA)


async def test_the_logs_never_hold_the_shop_or_the_products(caplog):
    with caplog.at_level(logging.DEBUG):
        await service().get(SHARMA)

    text = re.sub(r"request_id: '[^']*'", "", caplog.text)
    assert "Sharma" not in text and "Parle" not in text


# ------------------------------------------------------------------ the tool the model calls


class FakeLastOrderService:
    """Stands in for LastOrderService: remembers what it was asked and answers or raises as told."""

    calls: list = []
    outcome: object = None

    def __init__(self, request_id: str):
        pass

    async def get(self, shop_name):
        FakeLastOrderService.calls.append(shop_name)
        if isinstance(FakeLastOrderService.outcome, Exception):
            raise FakeLastOrderService.outcome
        return FakeLastOrderService.outcome


@pytest.fixture
def fake_service(monkeypatch):
    FakeLastOrderService.calls = []
    FakeLastOrderService.outcome = LastOrderResult(
        order_date=date(2026, 4, 1), lines=[LastOrderLine(item_name=PARLE, packets=10, unit="pkt")], skipped_lines=0
    )
    monkeypatch.setattr(order_tools, "LastOrderService", FakeLastOrderService)
    return FakeLastOrderService


class Context:
    """What ADK gives a tool: the session (its id)."""

    session = type("Session", (), {"id": str(uuid.uuid4())})()


async def test_the_tool_returns_a_plain_dict_with_the_date_as_text(fake_service):
    result = await order_tools.get_last_order(f"  {SHARMA} ", tool_context=Context())

    assert result == {
        "status": "success",
        "order_date": "2026-04-01",
        "lines": [{"item_name": PARLE, "packets": 10, "unit": "pkt"}],
        "skipped_lines": 0,
    }
    assert fake_service.calls == [SHARMA]  # the name is trimmed


@pytest.mark.parametrize(
    ("error", "message", "retryable"),
    [
        (UnknownShop(), "unknown_shop", False),
        (NoPreviousOrder(), "no_previous_order", False),
        (TallyUnavailableError(), "tally_unreachable", True),
        (TallyResponseError(), "tally_error", False),
    ],
)
async def test_each_failure_is_a_short_error_the_model_can_act_on(fake_service, error, message, retryable):
    fake_service.outcome = error

    result = await order_tools.get_last_order(SHARMA, tool_context=Context())

    assert result == {"status": "error", "error_message": message, "retryable": retryable}


@pytest.mark.parametrize("shop_name", ["", "   ", None])
async def test_a_missing_name_is_refused_before_tally_is_asked(fake_service, shop_name):
    result = await order_tools.get_last_order(shop_name, tool_context=Context())

    assert result == {"status": "error", "error_message": "invalid_arguments", "retryable": False}
    assert fake_service.calls == []


async def test_the_tool_logs_no_shop_or_product_name(fake_service, caplog):
    with caplog.at_level(logging.DEBUG):
        await order_tools.get_last_order(SHARMA, tool_context=Context())
        fake_service.outcome = UnknownShop("x")
        await order_tools.get_last_order(SHARMA, tool_context=Context())

    text = " ".join(record.getMessage() for record in caplog.records).casefold()
    assert "sharma" not in text and "parle" not in text
    assert "tool get_last_order called" in text
