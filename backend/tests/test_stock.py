"""
Tests of the stock check: the rule (closing stock minus pending orders), the service against the fake Tally with the
real saved answers, and the tool function the model calls.

Demo data: Parle-G Carton has 100 in stock and 1 pending (BO-TEST-1's order number 1, live); Surf Excel Easy Wash 1 Kg
has 4 and none pending; Surf Excel Easy Wash 500g has 50.
"""

import logging
import re

import pytest
from google.adk.tools import FunctionTool

from schemas.stock import StockCheckResult
from services.stock_service import StockService
from tests.tally_fakes import FakeTally, fixture
from tools import stock_tools
from utils import circuit_breaker
from utils.errors import TallyUnavailableError, UnknownProduct


@pytest.fixture(autouse=True)
def fresh_breakers(monkeypatch):
    monkeypatch.setattr(circuit_breaker, "_BREAKERS", {})


def service(orders: str = "orders_one_live.xml") -> StockService:
    return StockService("test-request", tally=FakeTally([fixture(orders)]).integration())


# ------------------------------------------------------------------ the rule


async def test_pending_orders_are_subtracted_from_tallys_stock():
    result = await service().check("Parle-G Carton", 10)
    assert result == StockCheckResult(
        item_name="Parle-G Carton", unit="pkt", requested=10, available=99, enough=True, shortfall=0
    )


async def test_exactly_the_available_number_is_enough():
    assert (await service().check("Parle-G Carton", 99)).enough is True


async def test_one_more_than_available_is_not_enough_and_the_shortfall_is_exact():
    result = await service().check("Parle-G Carton", 100)  # Tally says 100, but 1 is promised to an open order
    assert (result.enough, result.available, result.shortfall) == (False, 99, 1)


async def test_an_item_with_nothing_pending_uses_the_closing_stock():
    result = await service().check("Surf Excel Easy Wash 1 Kg", 5)
    assert (result.available, result.enough, result.shortfall) == (4, False, 1)


async def test_a_cancelled_order_does_not_hold_stock():
    """orders_live_and_cancelled.xml has one live order (1 pkt) and cancelled ones: only the live one counts."""
    result = await service("orders_live_and_cancelled.xml").check("Parle-G Carton", 1)
    assert result.available == 99


async def test_with_no_orders_at_all_the_whole_stock_is_available():
    assert (await service("orders_none.xml").check("Parle-G Carton", 1)).available == 100


async def test_the_name_is_matched_without_regard_to_case_and_spaces_and_comes_back_as_tally_has_it():
    result = await service().check("  parle-g CARTON ", 1)
    assert result.item_name == "Parle-G Carton"


async def test_an_oversold_item_has_zero_available_never_a_negative_number():
    heavy = fixture("orders_one_live.xml").replace(" 1 pkt", " 150 pkt")  # more pending than in stock
    stock = StockService("test-request", tally=FakeTally([heavy]).integration())
    result = await stock.check("Parle-G Carton", 3)
    assert (result.available, result.enough, result.shortfall) == (0, False, 3)


async def test_a_name_that_is_not_in_tally_is_an_unknown_product():
    with pytest.raises(UnknownProduct):
        await service().check("Cash", 1)  # a ledger, not a stock item
    with pytest.raises(UnknownProduct):
        await service().check("biscuit", 1)


async def test_a_dead_tally_raises():
    tally = FakeTally([fixture("orders_none.xml")])
    tally.down = True
    with pytest.raises(TallyUnavailableError):
        await StockService("test-request", tally=tally.integration()).check("Parle-G Carton", 1)


# ------------------------------------------------------------------ the tool


@pytest.fixture
def fake_tally(monkeypatch):
    tally = FakeTally([fixture("orders_one_live.xml")])
    monkeypatch.setattr(
        stock_tools, "StockService", lambda request_id: StockService(request_id, tally=tally.integration())
    )
    return tally


async def test_the_tool_returns_a_plain_dict_with_every_number_computed(fake_tally):
    assert await stock_tools.check_stock("Parle-G Carton", 100) == {
        "status": "success",
        "item_name": "Parle-G Carton",
        "unit": "pkt",
        "requested": 100,
        "available": 99,
        "enough": False,
        "shortfall": 1,
    }


@pytest.mark.parametrize("packets", [0, -3, 100_001, 2.5, "5", None, True])
async def test_bad_quantities_are_an_error_and_never_reach_tally(fake_tally, packets):
    result = await stock_tools.check_stock("Parle-G Carton", packets)
    assert result == {"status": "error", "error_message": "invalid_arguments", "retryable": False}
    assert fake_tally.requests == []


@pytest.mark.parametrize("name", ["", "   ", None])
async def test_a_blank_name_is_an_error(fake_tally, name):
    assert (await stock_tools.check_stock(name, 1))["error_message"] == "invalid_arguments"
    assert fake_tally.requests == []


async def test_an_unknown_product_tells_the_model_to_use_a_name_from_find_product(fake_tally):
    assert await stock_tools.check_stock("biscuit", 1) == {
        "status": "error",
        "error_message": "unknown_product",
        "retryable": False,
    }


async def test_a_dead_tally_is_a_retryable_error(fake_tally):
    fake_tally.down = True
    assert await stock_tools.check_stock("Parle-G Carton", 1) == {
        "status": "error",
        "error_message": "tally_unreachable",
        "retryable": True,
    }


async def test_no_product_name_or_quantity_is_logged(fake_tally, caplog):
    with caplog.at_level(logging.DEBUG):
        await stock_tools.check_stock("Parle-G Carton", 37)
        await stock_tools.check_stock("biscuit", 1)
        fake_tally.down = True
        await stock_tools.check_stock("Parle-G Carton", 37)
    text = " ".join(record.getMessage() for record in caplog.records).casefold()
    text = re.sub(r"request_id: '[^']*'", "", text)  # a random UUID may contain "37" by chance
    text = re.sub(r"session_id: [0-9a-f-]+", "", text)  # and so may the session id
    for secret in ("parle", "carton", "biscuit", "37"):
        assert secret not in text
    assert "tool check_stock called" in text


async def test_the_session_id_is_in_the_first_log_line(fake_tally, caplog):
    class Context:
        session = type("Session", (), {"id": "session-9"})()

    with caplog.at_level(logging.INFO):
        await stock_tools.check_stock("Parle-G Carton", 1, tool_context=Context())
    first = [r.getMessage() for r in caplog.records if "Tool check_stock called" in r.getMessage()][0]
    assert "session_id: session-9" in first and first.startswith("request_id: '")


def test_the_model_sees_the_name_and_a_whole_number_of_packets_and_nothing_else():
    declaration = FunctionTool(stock_tools.check_stock)._get_declaration()
    schema = declaration.parameters_json_schema
    assert list(schema["properties"]) == ["item_name", "packets"]
    assert schema["properties"]["packets"]["type"] == "integer"
    assert schema["required"] == ["item_name", "packets"]
