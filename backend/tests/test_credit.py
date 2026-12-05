"""
Tests of the credit check: the rule (balance plus pending orders against the limit), the service against the fake Tally
with the real saved answers, and the tool function the model calls.

Demo data: Sharma General Store owes 40,000 (a debit), has a credit limit of 45,000 and one live order worth 10.00
(orders_one_live.xml, BO-TEST-1). Cash is a ledger, not a shop.
"""

import logging
import re
import uuid

import pytest
from google.adk.tools import FunctionTool

from schemas.credit import CreditCheckResult
from services.credit_service import CreditService
from tests.tally_fakes import FakeTally, fixture
from tools import credit_tools
from tools.session_state import DISTRIBUTOR_ID_KEY, SALESMAN_ID_KEY
from utils import circuit_breaker
from utils.errors import TallyUnavailableError, UnknownShop

SHARMA = "Sharma General Store"


@pytest.fixture(autouse=True)
def fresh_breakers(monkeypatch):
    monkeypatch.setattr(circuit_breaker, "_BREAKERS", {})


def tally(orders: str = "orders_one_live.xml", limit: str | None = None) -> FakeTally:
    """A fake Tally; `limit` replaces Sharma's credit limit in the ledger answer ("" = no limit)."""
    fake = FakeTally([fixture(orders)])
    if limit is not None:
        text = fixture("ledgers.xml")
        assert "-45000.00" in text
        fake.ledger_text = text.replace("-45000.00", limit)
    return fake


def service(orders: str = "orders_one_live.xml", limit: str | None = None) -> CreditService:
    return CreditService("test-request", tally=tally(orders, limit).integration())


# ------------------------------------------------------------------ the rule


async def test_used_credit_is_the_balance_plus_the_pending_orders():
    result = await service().check(SHARMA)
    assert result == CreditCheckResult(
        shop_name=SHARMA,
        credit_limit=45000.0,
        balance_due=40000.0,
        pending_orders_value=10.0,
        used=40010.0,
        room_left=4990.0,
        over_limit=False,
    )


async def test_a_cancelled_order_does_not_use_credit():
    """orders_live_and_cancelled.xml has one live order (10.00) and cancelled ones: only the live one counts."""
    assert (await service("orders_live_and_cancelled.xml").check(SHARMA)).pending_orders_value == 10.0


async def test_with_no_orders_at_all_only_the_balance_is_used():
    result = await service("orders_none.xml").check(SHARMA)
    assert (result.pending_orders_value, result.used, result.room_left) == (0.0, 40000.0, 5000.0)


async def test_a_shop_above_its_limit_is_over_limit_and_has_no_room_never_a_negative_number():
    result = await service(limit="-40005.00").check(SHARMA)  # used 40,010 against a limit of 40,005
    assert (result.over_limit, result.room_left) == (True, 0.0)


async def test_exactly_at_the_limit_is_not_over_limit():
    result = await service(limit="-40010.00").check(SHARMA)
    assert (result.over_limit, result.room_left) == (False, 0.0)


async def test_a_shop_without_a_limit_is_never_blocked():
    result = await service(limit="").check(SHARMA)
    assert (result.credit_limit, result.room_left, result.over_limit) == (None, None, False)
    assert result.fits(10_000_000)


def test_an_order_fits_when_the_total_stays_within_the_limit_to_the_paisa():
    result = CreditCheckResult(
        shop_name="X",
        credit_limit=1000.0,
        balance_due=900.0,
        pending_orders_value=50.0,
        used=950.0,
        room_left=50.0,
        over_limit=False,
    )
    assert result.fits(50.0) is True
    assert result.fits(50.01) is False
    assert result.fits(0) is True


async def test_the_name_is_matched_without_regard_to_case_and_spaces_and_comes_back_as_tally_has_it():
    assert (await service().check("  sharma GENERAL store ")).shop_name == SHARMA


async def test_a_name_that_is_not_a_customer_is_an_unknown_shop():
    with pytest.raises(UnknownShop):
        await service().check("Cash")  # a ledger, not a shop
    with pytest.raises(UnknownShop):
        await service().check("Nobody Stores")


async def test_a_dead_tally_raises():
    fake = tally("orders_none.xml")
    fake.down = True
    with pytest.raises(TallyUnavailableError):
        await CreditService("test-request", tally=fake.integration()).check(SHARMA)


# ------------------------------------------------------------------ the tool


@pytest.fixture
def fake_tally(monkeypatch):
    fake = tally()
    monkeypatch.setattr(
        credit_tools, "CreditService", lambda request_id: CreditService(request_id, tally=fake.integration())
    )
    return fake


async def test_the_tool_returns_a_plain_dict_with_every_number_computed(fake_tally):
    assert await credit_tools.check_credit(SHARMA) == {
        "status": "success",
        "shop_name": SHARMA,
        "credit_limit": 45000.0,
        "balance_due": 40000.0,
        "pending_orders_value": 10.0,
        "used": 40010.0,
        "room_left": 4990.0,
        "over_limit": False,
        "order_total": None,  # no draft order on this call: nothing is said about an order
        "order_fits": None,
        "room_after_order": None,
    }


class Context:
    """What ADK gives a tool: the session (its id) and the state the call set up."""

    def __init__(self):
        self.state = {DISTRIBUTOR_ID_KEY: str(uuid.uuid4()), SALESMAN_ID_KEY: str(uuid.uuid4())}
        self.session = type("Session", (), {"id": str(uuid.uuid4())})()


class RecordingCreditService:
    """Stands in for CreditService: remembers what it was asked and answers with an order that fits."""

    calls: list = []

    def __init__(self, request_id: str):
        pass

    async def check(self, *arguments):
        RecordingCreditService.calls.append(arguments)
        return CreditCheckResult(
            shop_name=SHARMA,
            credit_limit=45000.0,
            balance_due=40000.0,
            pending_orders_value=0.0,
            used=40000.0,
            room_left=5000.0,
            over_limit=False,
            order_total=3500.0,
            order_fits=True,
            room_after_order=1500.0,
        )


async def test_the_tool_tells_the_service_who_is_calling_from_the_call_state_and_returns_the_order_fields(monkeypatch):
    RecordingCreditService.calls = []
    monkeypatch.setattr(credit_tools, "CreditService", RecordingCreditService)
    ctx = Context()

    result = await credit_tools.check_credit("  " + SHARMA + " ", tool_context=ctx)

    ((shop_name, distributor_id, salesman_id, session_id),) = RecordingCreditService.calls
    assert shop_name == SHARMA
    assert (str(distributor_id), str(salesman_id), str(session_id)) == (
        ctx.state[DISTRIBUTOR_ID_KEY],
        ctx.state[SALESMAN_ID_KEY],
        ctx.session.id,
    )
    assert (result["order_total"], result["order_fits"], result["room_after_order"]) == (3500.0, True, 1500.0)


async def test_a_call_without_a_salesman_still_gets_the_shops_credit_without_an_order(monkeypatch):
    RecordingCreditService.calls = []
    monkeypatch.setattr(credit_tools, "CreditService", RecordingCreditService)

    await credit_tools.check_credit(SHARMA, tool_context=None)

    assert RecordingCreditService.calls == [(SHARMA,)]  # no ids: no draft is looked at


@pytest.mark.parametrize("name", ["", "   ", None, 5])
async def test_a_blank_or_mistyped_name_is_an_error_and_never_reaches_tally(fake_tally, name):
    result = await credit_tools.check_credit(name)
    assert result == {"status": "error", "error_message": "invalid_arguments", "retryable": False}
    assert fake_tally.requests == []


async def test_an_unknown_shop_tells_the_model_to_use_a_name_from_find_shop(fake_tally):
    assert await credit_tools.check_credit("Nobody Stores") == {
        "status": "error",
        "error_message": "unknown_shop",
        "retryable": False,
    }


async def test_a_dead_tally_is_a_retryable_error(fake_tally):
    fake_tally.down = True
    assert await credit_tools.check_credit(SHARMA) == {
        "status": "error",
        "error_message": "tally_unreachable",
        "retryable": True,
    }


async def test_no_shop_name_or_amount_is_logged(fake_tally, caplog):
    with caplog.at_level(logging.DEBUG):
        await credit_tools.check_credit(SHARMA)
        await credit_tools.check_credit("Nobody Stores")
        fake_tally.down = True
        await credit_tools.check_credit(SHARMA)
    text = " ".join(record.getMessage() for record in caplog.records).casefold()
    text = re.sub(r"request_id: '[^']*'", "", text)  # a random UUID may contain digits by chance
    for secret in ("sharma", "nobody", "45000", "40000", "40010", "4990"):
        assert secret not in text
    assert "tool check_credit called" in text


async def test_the_session_id_is_in_the_first_log_line(fake_tally, caplog):
    class Context:
        session = type("Session", (), {"id": "session-9"})()

    with caplog.at_level(logging.INFO):
        await credit_tools.check_credit(SHARMA, tool_context=Context())
    first = [r.getMessage() for r in caplog.records if "Tool check_credit called" in r.getMessage()][0]
    assert "session_id: session-9" in first and first.startswith("request_id: '")


def test_the_model_sees_only_the_shop_name():
    declaration = FunctionTool(credit_tools.check_credit)._get_declaration()
    schema = declaration.parameters_json_schema
    assert list(schema["properties"]) == ["shop_name"]
    assert schema["required"] == ["shop_name"]
