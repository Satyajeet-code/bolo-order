"""
Tests of the Tally integration.

No network: a fake transport answers like TallyPrime. The answers are the real responses saved from a TallyPrime 7.2
(tests/fixtures/tally/), so the code is checked against what Tally really sends. See docs/TALLY-FINDINGS.md.
"""

import logging
import re
import xml.etree.ElementTree as ET
from datetime import date

import httpx
import pytest

from integrations.tally import BREAKER_FAILURE_THRESHOLD, BREAKER_NAME, TallyIntegration
from schemas.tally import TallyOrderDraft, TallyOrderLine, TallyStandardPrice, TallyStockItem
from tests.tally_fakes import FakeTally, fixture
from utils import circuit_breaker
from utils.errors import TallyResponseError, TallyUnavailableError


@pytest.fixture(autouse=True)
def fresh_breakers(monkeypatch):
    """The Tally breaker is shared by the whole process: every test starts with a new, closed one."""
    monkeypatch.setattr(circuit_breaker, "_BREAKERS", {})


def live_version_of_cancelled(text: str) -> str:
    """The fixture with BO-TEST-1 cancelled, turned into the same order while it was still live."""
    return text.replace('<ISCANCELLED TYPE="Logical">Yes</ISCANCELLED>', '<ISCANCELLED TYPE="Logical">No</ISCANCELLED>')


def draft(**changes) -> TallyOrderDraft:
    values = {
        "voucher_number": "BO-TEST-9",
        "order_date": date(2026, 4, 1),
        "party_name": "Sharma General Store",
        "lines": [TallyOrderLine(item_name="Parle-G Carton", quantity=1, unit="pkt", rate=10)],
    }
    values.update(changes)
    return TallyOrderDraft(**values)


# ------------------------------------------------------------------ reading


def test_the_real_tally_files_need_the_control_character_cleanup():
    """Tally writes &#4;, which XML 1.0 forbids: a plain parser rejects the file, ours does not."""
    text = fixture("ledgers.xml")
    with pytest.raises(ET.ParseError):
        ET.fromstring(text)
    assert TallyIntegration._parse_xml(text).find(".//LEDGER") is not None


async def test_ping():
    assert await FakeTally([fixture("orders_none.xml")]).integration().ping() is True
    down = FakeTally([fixture("orders_none.xml")])
    down.down = True
    assert await down.integration().ping() is False


async def test_orders_are_read_with_the_live_order_and_the_cancelled_one():
    orders = await FakeTally([fixture("orders_live_and_cancelled.xml")]).integration().list_orders()

    live, cancelled = orders
    assert (live.voucher_number, live.is_cancelled, live.party_name) == ("1", False, "Sharma General Store")
    assert live.order_date == date(2026, 4, 1)
    assert [(line.item_name, line.quantity, line.unit, line.rate, line.amount) for line in live.lines] == [
        ("Parle-G Carton", 1.0, "pkt", 10.0, 10.0)
    ]
    # Tally blanks a cancelled order: only the number, date and GUID are left.
    assert (cancelled.voucher_number, cancelled.is_cancelled, cancelled.party_name, cancelled.lines) == (
        "BO-TEST-1",
        True,
        "",
        [],
    )
    assert cancelled.guid and live.guid and cancelled.guid != live.guid


async def test_no_orders():
    assert await FakeTally([fixture("orders_none.xml")]).integration().list_orders() == []


async def test_find_order_ignores_case():
    tally = FakeTally([fixture("orders_live_and_cancelled.xml")]).integration()
    found = await tally.find_order("bo-test-1")
    assert found is not None and found.is_cancelled
    assert await tally.find_order("BO-NOPE") is None


async def test_pending_quantities_skip_the_cancelled_order():
    """The screen showed 1 pkt for Parle-G Carton with one live and one cancelled order: so does this."""
    pending = await FakeTally([fixture("orders_live_and_cancelled.xml")]).integration().pending_quantities()
    assert pending == {"Parle-G Carton": 1.0}


async def test_pending_amounts_are_the_live_orders_value_per_customer_and_skip_the_cancelled_order():
    """The live order is 1 pkt at 10.00; the cancelled ones are blank in Tally and must add nothing."""
    amounts = await FakeTally([fixture("orders_live_and_cancelled.xml")]).integration().pending_amounts()
    assert amounts == {"Sharma General Store": 10.0}


async def test_stock_items_are_read_with_the_leading_space_in_the_quantity():
    items = await FakeTally([fixture("orders_none.xml")]).integration().get_stock_items()
    by_name = {item.name: item for item in items}
    assert (by_name["Parle-G Carton"].quantity, by_name["Parle-G Carton"].unit) == (100.0, "pkt")
    assert by_name["Surf Excel Easy Wash 500g"].quantity == 50.0
    assert by_name["Surf Excel Easy Wash 1 Kg"].quantity == 4.0


async def test_the_nameless_entry_at_the_start_of_tallys_exports_is_not_an_item_or_a_ledger():
    """The first real captures start with an entry whose NAME is empty (kept as fixtures)."""
    stock, ledgers = "stock_items_with_nameless_entry.xml", "ledgers_with_nameless_entry.xml"
    tally = FakeTally([fixture("orders_none.xml")])
    tally.stock_fixture, tally.ledger_fixture = stock, ledgers
    assert 'NAME=""' in fixture(stock) and 'NAME=""' in fixture(ledgers)
    assert sorted(i.name for i in await tally.integration().get_stock_items()) == [
        "Parle-G Carton",
        "Surf Excel Easy Wash 1 Kg",
        "Surf Excel Easy Wash 500g",
    ]
    assert all(ledger.name for ledger in await tally.integration().get_ledger_balances())


async def test_the_credit_limit_is_read_as_a_positive_amount_and_is_none_when_empty():
    """Tally writes Sharma's limit as -45000.00; the other ledgers have the field empty."""
    ledgers = await FakeTally([fixture("orders_none.xml")]).integration().get_ledger_balances()
    by_name = {ledger.name: ledger for ledger in ledgers}
    assert by_name["Sharma General Store"].credit_limit == 45000.0
    assert by_name["Cash"].credit_limit is None


async def test_selling_prices_are_read_with_their_dates():
    items = await FakeTally([fixture("orders_none.xml")]).integration().get_stock_items()
    by_name = {item.name: item for item in items}
    parle = by_name["Parle-G Carton"]
    assert [(p.applicable_from, p.rate) for p in parle.selling_prices] == [(date(2026, 4, 1), 540.0)]
    assert by_name["Surf Excel Easy Wash 1 Kg"].selling_rate_on(date(2026, 12, 5)) == 120.0
    assert by_name["Surf Excel Easy Wash 500g"].selling_rate_on(date(2026, 12, 5)) == 65.0


def test_the_price_in_force_is_the_latest_entry_not_after_the_day_and_never_a_guess():
    item = TallyStockItem(
        name="X",
        unit="pkt",
        quantity=1,
        selling_prices=[
            TallyStandardPrice(applicable_from=date(2026, 8, 1), rate=60.0),
            TallyStandardPrice(applicable_from=date(2026, 4, 1), rate=50.0),
        ],
    )
    assert item.selling_rate_on(date(2026, 3, 31)) is None  # before the first entry: no price
    assert item.selling_rate_on(date(2026, 4, 1)) == 50.0  # an entry applies from its own date
    assert item.selling_rate_on(date(2026, 7, 31)) == 50.0
    assert item.selling_rate_on(date(2026, 8, 1)) == 60.0
    assert TallyStockItem(name="Y", unit="pkt", quantity=1).selling_rate_on(date(2026, 8, 1)) is None


async def test_the_masters_are_fetched_with_the_credit_limit_and_the_price_fields():
    tally = FakeTally([fixture("orders_none.xml")])
    await tally.integration().get_ledger_balances()
    await tally.integration().get_stock_items()
    assert "CreditLimit" in tally.requests[0]
    assert "StandardPriceList.Date" in tally.requests[1] and "StandardPriceList.Rate" in tally.requests[1]


async def test_a_debit_balance_is_positive_money_owed():
    """Tally writes Sharma's 40,000 Dr as -40000.00."""
    ledgers = await FakeTally([fixture("orders_none.xml")]).integration().get_ledger_balances()
    by_name = {ledger.name: ledger for ledger in ledgers}
    assert by_name["Sharma General Store"].balance_due == 40000.0
    assert by_name["Sharma General Store"].group == "Sundry Debtors"
    assert by_name["Cash"].balance_due == 0.0  # an empty balance is zero
    assert by_name["Profit & Loss A/c"].name == "Profit & Loss A/c"  # &amp; is unescaped


async def test_tally_not_running_raises():
    tally = FakeTally([fixture("orders_none.xml")])
    tally.down = True
    with pytest.raises(TallyUnavailableError):
        await tally.integration().list_orders()


async def test_an_http_error_from_tally_raises():
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(500)))
    with pytest.raises(TallyUnavailableError):
        await TallyIntegration("test-request", client).list_orders()


async def test_an_answer_that_is_not_xml_raises():
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, text="not xml")))
    with pytest.raises(TallyResponseError):
        await TallyIntegration("test-request", client).list_orders()


async def test_an_export_tally_could_not_run_raises():
    failed = "<ENVELOPE><HEADER><VERSION>1</VERSION><STATUS>0</STATUS></HEADER><BODY><DATA/></BODY></ENVELOPE>"
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, text=failed)))
    with pytest.raises(TallyResponseError):
        await TallyIntegration("test-request", client).list_orders()


async def test_a_utf16_answer_is_read():
    text = fixture("orders_live_and_cancelled.xml").encode("utf-16")
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=text)))
    assert len(await TallyIntegration("test-request", client).list_orders()) == 2


# ------------------------------------------------------------------- create


async def test_create_sends_the_order_and_reports_created():
    tally = FakeTally([fixture("orders_none.xml")], fixture("import_created.xml"))

    result = await tally.integration().create_order(draft())

    assert (result.outcome, result.voucher_number, result.master_id) == ("created", "BO-TEST-9", "5")
    sent = tally.imports()[0]
    voucher = ET.fromstring(sent).find(".//VOUCHER")
    assert voucher.get("ACTION") == "Create" and voucher.get("VCHTYPE") == "Sales Order"
    # Our number is the voucher number, the Order no. and the batch order number.
    assert voucher.findtext("VOUCHERNUMBER") == voucher.findtext("REFERENCE") == "BO-TEST-9"
    assert voucher.findtext(".//BATCHALLOCATIONS.LIST/ORDERNO") == "BO-TEST-9"
    assert voucher.findtext(".//BATCHALLOCATIONS.LIST/ORDERDUEDATE") == "1-Apr-2026"
    assert voucher.findtext("DATE") == "20260401"
    assert voucher.findtext("LEDGERENTRIES.LIST/AMOUNT") == "-10.00"
    assert voucher.findtext("ALLINVENTORYENTRIES.LIST/BILLEDQTY") == " 1 pkt"
    assert voucher.findtext("ALLINVENTORYENTRIES.LIST/RATE") == "10.00/pkt"


async def test_create_looks_the_number_up_before_sending():
    tally = FakeTally([fixture("orders_none.xml")], fixture("import_created.xml"))
    await tally.integration().create_order(draft())
    assert "<TYPE>Voucher</TYPE>" in tally.requests[0]  # the look-up came first
    assert len(tally.imports()) == 1


async def test_an_order_that_is_already_in_tally_is_not_sent_again():
    live = live_version_of_cancelled(fixture("orders_live_and_cancelled.xml"))
    tally = FakeTally([live], fixture("import_created.xml"))

    result = await tally.integration().create_order(draft(voucher_number="BO-TEST-1"))

    assert result.outcome == "already_exists"
    assert tally.imports() == []


async def test_a_cancelled_number_is_never_reused():
    tally = FakeTally([fixture("orders_live_and_cancelled.xml")], fixture("import_created.xml"))

    result = await tally.integration().create_order(draft(voucher_number="BO-TEST-1"))

    assert result.outcome == "number_used"
    assert tally.imports() == []


async def test_an_unknown_shop_is_rejected_with_tallys_reason_unescaped():
    tally = FakeTally([fixture("orders_none.xml")], fixture("import_unknown_shop.xml"))

    result = await tally.integration().create_order(draft(party_name="Zzz Unknown Shop"))

    assert result.outcome == "rejected"
    assert result.error_message == "Ledger 'Zzz Unknown Shop' does not exist!"


async def test_an_unknown_item_is_rejected_with_tallys_reason():
    tally = FakeTally([fixture("orders_none.xml")], fixture("import_unknown_item.xml"))

    result = await tally.integration().create_order(
        draft(lines=[TallyOrderLine(item_name="Zzz Unknown Item", quantity=1, unit="pkt", rate=10)])
    )

    assert result.outcome == "rejected"
    assert result.error_message == "Stock Item 'Zzz Unknown Item' does not exist!"


async def test_a_refusal_without_a_reason_is_a_duplicate_when_the_order_is_there():
    """Another request created it between our look-up and our send: treat it as already committed."""
    live = live_version_of_cancelled(fixture("orders_live_and_cancelled.xml"))
    tally = FakeTally([fixture("orders_none.xml"), live], fixture("import_duplicate.xml"))

    result = await tally.integration().create_order(draft(voucher_number="BO-TEST-1"))

    assert result.outcome == "already_exists"
    assert len(tally.imports()) == 1


async def test_a_refusal_without_a_reason_and_no_order_is_a_failure():
    tally = FakeTally([fixture("orders_none.xml")], fixture("import_duplicate.xml"))

    result = await tally.integration().create_order(draft())

    assert result.outcome == "failed"


async def test_created_zero_with_no_exception_is_not_success():
    """ERRORS=0 alone is not success: only CREATED=1 is."""
    nothing = fixture("import_duplicate.xml").replace("<EXCEPTIONS>1</EXCEPTIONS>", "<EXCEPTIONS>0</EXCEPTIONS>")
    tally = FakeTally([fixture("orders_none.xml")], nothing)

    assert (await tally.integration().create_order(draft())).outcome == "failed"


async def test_an_import_answer_without_a_result_raises():
    tally = FakeTally([fixture("orders_none.xml")], "<ENVELOPE><BODY><DATA/></BODY></ENVELOPE>")
    with pytest.raises(TallyResponseError):
        await tally.integration().create_order(draft())


async def test_create_when_tally_is_down_raises_and_can_simply_be_repeated():
    tally = FakeTally([fixture("orders_none.xml")], fixture("import_created.xml"))
    tally.down = True
    with pytest.raises(TallyUnavailableError):
        await tally.integration().create_order(draft())

    tally.down = False
    assert (await tally.integration().create_order(draft())).outcome == "created"


# ---------------------------------------------------------- circuit breaker


async def open_the_breaker(tally: FakeTally) -> None:
    tally.down = True
    for _ in range(BREAKER_FAILURE_THRESHOLD):
        with pytest.raises(TallyUnavailableError):
            await tally.integration().list_orders()


async def test_repeated_failures_open_the_breaker_and_later_calls_make_no_request(caplog):
    tally = FakeTally([fixture("orders_none.xml")], fixture("import_created.xml"))
    await open_the_breaker(tally)
    assert circuit_breaker.get_breaker(BREAKER_NAME).state() == "open"

    tally.down = False  # Tally is back, but the breaker has not tried yet
    with caplog.at_level(logging.WARNING):
        with pytest.raises(TallyUnavailableError, match="paused"):
            await tally.integration().create_order(draft())

    assert tally.requests == []  # nothing was sent: not even the look-up
    skipped = [r.getMessage() for r in caplog.records if "circuit breaker open" in r.getMessage()]
    assert len(skipped) == 1 and skipped[0].startswith("request_id: 'test-request'")


async def test_ping_is_false_while_the_breaker_is_open():
    tally = FakeTally([fixture("orders_none.xml")])
    await open_the_breaker(tally)
    tally.down = False
    assert await tally.integration().ping() is False


async def test_the_breaker_closes_again_after_a_successful_probe(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(circuit_breaker, "_BREAKERS", {})
    # the breaker is created by the first call: give it a clock we can move
    original = circuit_breaker.CircuitBreaker

    def with_our_clock(name, **kwargs):
        return original(name, clock=lambda: clock[0], **kwargs)

    monkeypatch.setattr(circuit_breaker, "CircuitBreaker", with_our_clock)
    tally = FakeTally([fixture("orders_none.xml")], fixture("import_created.xml"))
    await open_the_breaker(tally)

    clock[0] += 31  # past the 30 s reset timeout
    tally.down = False
    assert (await tally.integration().create_order(draft())).outcome == "created"
    assert circuit_breaker.get_breaker(BREAKER_NAME).state() == "closed"


async def test_a_refused_order_does_not_count_as_a_failed_call():
    """Tally answered, so it is up: refusals and unreadable answers must never open the breaker."""
    tally = FakeTally([fixture("orders_none.xml")], fixture("import_unknown_shop.xml"))
    for _ in range(BREAKER_FAILURE_THRESHOLD + 2):
        assert (await tally.integration().create_order(draft())).outcome == "rejected"
    assert circuit_breaker.get_breaker(BREAKER_NAME).state() == "closed"

    bad = FakeTally([fixture("orders_none.xml")], "<ENVELOPE><BODY><DATA/></BODY></ENVELOPE>")
    for _ in range(BREAKER_FAILURE_THRESHOLD + 2):
        with pytest.raises(TallyResponseError):
            await bad.integration().create_order(draft())
    assert circuit_breaker.get_breaker(BREAKER_NAME).state() == "closed"


async def test_names_with_special_characters_are_escaped_in_the_request():
    tally = FakeTally([fixture("orders_none.xml")], fixture("import_created.xml"))

    await tally.integration().create_order(
        draft(
            party_name='Dal & Sons <"Main">',
            lines=[TallyOrderLine(item_name="Tea & Co 'Gold'", quantity=2, unit="pkt", rate=5)],
        )
    )

    voucher = ET.fromstring(tally.imports()[0]).find(".//VOUCHER")  # parsing proves the escaping is right
    assert voucher.findtext("PARTYLEDGERNAME") == 'Dal & Sons <"Main">'
    assert voucher.findtext("ALLINVENTORYENTRIES.LIST/STOCKITEMNAME") == "Tea & Co 'Gold'"


async def test_control_characters_in_a_name_are_removed():
    tally = FakeTally([fixture("orders_none.xml")], fixture("import_created.xml"))
    await tally.integration().create_order(draft(party_name="Sharma\x04 General Store"))
    voucher = ET.fromstring(tally.imports()[0]).find(".//VOUCHER")
    assert voucher.findtext("PARTYLEDGERNAME") == "Sharma General Store"


async def test_an_order_with_two_items_adds_up_to_the_party_amount():
    tally = FakeTally([fixture("orders_none.xml")], fixture("import_created.xml"))

    await tally.integration().create_order(
        draft(
            lines=[
                TallyOrderLine(item_name="Parle-G Carton", quantity=2.5, unit="pkt", unit_decimals=1, rate=10.33),
                TallyOrderLine(item_name="Surf Excel Easy Wash 500g", quantity=3, unit="pkt", rate=65),
            ]
        )
    )

    voucher = ET.fromstring(tally.imports()[0]).find(".//VOUCHER")
    amounts = [entry.findtext("AMOUNT") for entry in voucher.findall("ALLINVENTORYENTRIES.LIST")]
    assert amounts == ["25.83", "195.00"]  # 25.825 is kept to the paisa, as Tally does
    assert voucher.findtext("LEDGERENTRIES.LIST/AMOUNT") == "-220.83"  # the voucher balances
    assert voucher.findtext("ALLINVENTORYENTRIES.LIST/BILLEDQTY") == " 2.5 pkt"


async def test_the_company_is_sent_only_when_it_is_set(monkeypatch):
    import config

    monkeypatch.setattr(config, "TALLY_COMPANY", "Bolo Demo Distributors")
    tally = FakeTally([fixture("orders_none.xml")], fixture("import_created.xml"))
    await tally.integration().create_order(draft())
    assert all("<SVCURRENTCOMPANY>Bolo Demo Distributors</SVCURRENTCOMPANY>" in request for request in tally.requests)

    monkeypatch.setattr(config, "TALLY_COMPANY", "")
    tally = FakeTally([fixture("orders_none.xml")], fixture("import_created.xml"))
    await tally.integration().create_order(draft())
    assert all("SVCURRENTCOMPANY" not in request for request in tally.requests)


def test_a_draft_needs_at_least_one_item_and_a_real_number():
    with pytest.raises(ValueError):
        draft(lines=[])
    with pytest.raises(ValueError):
        draft(voucher_number="   ")
    with pytest.raises(ValueError):
        TallyOrderLine(item_name="Parle-G Carton", quantity=0, unit="pkt", rate=10)


def test_a_half_packet_is_refused_because_tally_would_silently_round_it():
    """Real TallyPrime stored 2.5 pkt as 3 pkt (unit pkt has 0 decimals) while the amount stayed 2.5 x rate."""
    with pytest.raises(ValueError, match="decimal places"):
        TallyOrderLine(item_name="Parle-G Carton", quantity=2.5, unit="pkt", rate=10.33)
    with pytest.raises(ValueError, match="decimal places"):
        TallyOrderLine(item_name="Parle-G Carton", quantity=2.5, unit="pkt", unit_decimals=0, rate=10.33)


def test_whole_quantities_pass_however_they_are_written():
    for quantity in (1, 1.0, 100, 100.0):
        assert TallyOrderLine(item_name="Parle-G Carton", quantity=quantity, unit="pkt", rate=10).quantity == quantity


def test_a_unit_that_allows_decimals_accepts_them_up_to_its_limit():
    line = TallyOrderLine(item_name="Rice", quantity=2.5, unit="kg", unit_decimals=1, rate=40)
    assert line.quantity == 2.5
    with pytest.raises(ValueError, match="decimal places"):
        TallyOrderLine(item_name="Rice", quantity=2.25, unit="kg", unit_decimals=1, rate=40)


# ------------------------------------------------------------------- cancel


async def test_cancel_sends_the_cancel_and_is_confirmed_by_reading_the_order_back():
    """Tally answers a cancel with ALTERED=1, CANCELLED=0: only the read-back says it worked."""
    live = live_version_of_cancelled(fixture("orders_live_and_cancelled.xml"))
    tally = FakeTally([live, fixture("orders_live_and_cancelled.xml")], fixture("import_cancelled.xml"))

    result = await tally.integration().cancel_order("BO-TEST-1")

    assert (result.outcome, result.voucher_number) == ("cancelled", "BO-TEST-1")
    voucher = ET.fromstring(tally.imports()[0]).find(".//VOUCHER")
    assert voucher.get("ACTION") == "Cancel" and voucher.get("VCHTYPE") == "Sales Order"
    assert (voucher.get("TAGNAME"), voucher.get("TAGVALUE"), voucher.get("DATE")) == (
        "VoucherNumber",
        "BO-TEST-1",
        "1-Apr-2026",
    )


async def test_cancel_that_did_not_take_is_a_failure():
    live = live_version_of_cancelled(fixture("orders_live_and_cancelled.xml"))
    tally = FakeTally([live], fixture("import_cancelled.xml"))  # the read-back still shows it live

    assert (await tally.integration().cancel_order("BO-TEST-1")).outcome == "failed"


async def test_cancel_of_an_unknown_or_already_cancelled_order_sends_nothing():
    tally = FakeTally([fixture("orders_live_and_cancelled.xml")], fixture("import_cancelled.xml"))

    assert (await tally.integration().cancel_order("BO-NOPE")).outcome == "not_found"
    assert (await tally.integration().cancel_order("BO-TEST-1")).outcome == "already_cancelled"
    assert tally.imports() == []


# ------------------------------------------------------------------ logging


async def test_shop_and_item_names_and_tallys_error_text_are_never_logged(caplog):
    tally = FakeTally([fixture("orders_none.xml")], fixture("import_unknown_shop.xml"))

    with caplog.at_level(logging.DEBUG):
        await tally.integration().create_order(draft(party_name="Zzz Unknown Shop"))
        await FakeTally([fixture("orders_live_and_cancelled.xml")]).integration().pending_quantities()

    assert "Tally create answered" in caplog.text  # the log was captured, so the checks below mean something
    for private in ("Zzz Unknown Shop", "Sharma", "Parle", "does not exist"):
        assert private not in caplog.text
    assert re.search(r"voucher: BO-TEST-9", caplog.text)  # ids and counts are logged
