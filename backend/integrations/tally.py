"""
Tally Integration

Reads from and writes Sales Orders to TallyPrime through its XML API (HTTP, port 9000).

Everything here was checked on a real TallyPrime 7.2 (EDU). The full evidence is in docs/TALLY-FINDINGS.md and the real
answers are the test fixtures in tests/fixtures/tally/. The rules the code follows:

- Our order number goes in Tally's voucher number. Tally refuses a voucher number it has seen before, with different
  content too (a create never overwrites an order), and also after the order was cancelled: a number is single use.
- A create succeeded only when IMPORTRESULT says CREATED=1. ERRORS=0 alone means nothing (a refusal also has it).
- A refusal has EXCEPTIONS>0. With a LINEERROR it says why (unknown shop or item; Tally does not create the missing
  master). Without one, the order is looked up to find out what happened.
- Every create looks the number up first, so sending the same order again after a timeout is safe.
- A cancel is confirmed by reading the order back (ISCANCELLED=Yes), because Tally reports it as ALTERED, not CANCELLED.
- Tally blanks a cancelled order: party, items and amounts are gone. Our own database keeps the order.
- A Sales Order does not reduce stock in Tally. Available stock is closing stock minus pending, which is the caller's
  job: pending_quantities() gives the pending part from the live orders.
- Tally's XML contains character references XML 1.0 forbids (&#4;), quantities like " 100 pkt" and debits as negative
  numbers. They are handled in this file.

Tally answers one request at a time and takes 0.02-0.2 s per call. Shop and item names are personal data: this class
never logs them, nor Tally's error text (which repeats them).
"""

import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from xml.sax.saxutils import escape

import httpx

import config
from integrations.connector_hub import connector_hub
from schemas.tally import (
    TallyCancelResult,
    TallyCommitResult,
    TallyLedgerBalance,
    TallyOrder,
    TallyOrderDraft,
    TallyOrderedItem,
    TallyStandardPrice,
    TallyStockItem,
)
from utils.circuit_breaker import CircuitOpen, get_breaker
from utils.errors import TallyResponseError, TallyUnavailableError
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

# One breaker for every Tally call in the process. get_breaker keeps the settings of its FIRST call for a name, so
# they are set here and nowhere else. Five failed calls in a row open it; after 30 s one probe call is let through.
BREAKER_NAME = "tally"
BREAKER_FAILURE_THRESHOLD = 5
BREAKER_RESET_TIMEOUT_S = 30.0

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
# Control-character references (&#4; ...) that Tally writes and XML 1.0 does not allow: they make a strict parser fail.
_FORBIDDEN_CHAR_REFS = re.compile(r"&#(?:[0-8]|1[12]|1[4-9]|2\d|3[01]);")
_FORBIDDEN_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_QUANTITY = re.compile(r"^\s*(-?[\d,]*\.?\d+)\s*(.*?)\s*$")


class TallyIntegration:
    """
    Talks to TallyPrime. One instance per call or per request, like the other integrations.

    Attributes:
        request_id: Unique identifier for tracking the call across log lines
    """

    SALES_ORDER = "Sales Order"
    ORDER_VIEW = "Invoice Voucher View"  # what Tally itself stores for a Sales Order
    BATCH_NAME = "Primary Batch"
    RUNNING_MESSAGE = "TallyPrime Server is Running"

    # The fields read for an order (verified to come back as listed).
    _ORDER_FIELDS = (
        "Date, VoucherTypeName, VoucherNumber, Reference, PartyLedgerName, IsCancelled, GUID, MasterID, "
        "AllInventoryEntries.StockItemName, AllInventoryEntries.BilledQty, AllInventoryEntries.Rate, "
        "AllInventoryEntries.Amount"
    )

    def __init__(self, request_id: str, client: httpx.AsyncClient | None = None):
        """
        Initialize the integration.

        Args:
            request_id: Unique request identifier
            client: An HTTP client to use (tests pass one with a fake transport). Without one, each call opens a short
                lived client.
        """
        self.request_id = request_id
        self._client = client
        logger.debug("request_id: '%s' TallyIntegration initialized", self.request_id)

    # ------------------------------------------------------------------ reads

    async def ping(self) -> bool:
        """True when Tally's HTTP server answers. Never raises."""
        try:
            text = await self._send("GET", None)
        except TallyUnavailableError:
            return False
        return self.RUNNING_MESSAGE in text

    async def list_orders(self) -> list[TallyOrder]:
        """
        Every Sales Order of the financial year (config TALLY_PERIOD_FROM / TO), live and cancelled.

        Tally is asked for all vouchers of the period and they are filtered here: a server-side filter was not verified.
        """
        root = await self._export_collection("BoloOrders", "Voucher", self._ORDER_FIELDS)
        orders = [self._read_order(voucher) for voucher in root.iter("VOUCHER") if self._is_sales_order(voucher)]
        logger.info(
            "request_id: '%s' Tally orders read (count: %d, cancelled: %d)",
            self.request_id,
            len(orders),
            sum(1 for order in orders if order.is_cancelled),
        )
        return orders

    async def find_order(self, voucher_number: str) -> TallyOrder | None:
        """
        The Sales Order with this voucher number, or None. The comparison ignores case, so a number that Tally would
        treat as the same one is never missed.
        """
        wanted = voucher_number.strip().casefold()
        for order in await self.list_orders():
            if order.voucher_number.casefold() == wanted:
                return order
        return None

    async def get_stock_items(self) -> list[TallyStockItem]:
        """Closing stock and Standard Selling Price list of every stock item. Pending orders are not subtracted from the
        quantity (see pending_quantities)."""
        root = await self._export_collection(
            "BoloStock",
            "StockItem",
            "Name, Parent, BaseUnits, ClosingBalance, StandardPriceList.Date, StandardPriceList.Rate",
        )
        items = []
        for element in root.iter("STOCKITEM"):
            if not element.get("NAME", "").strip():
                continue  # Tally's export starts with one entry that has no name: it is not an item
            quantity, unit = self._read_quantity(self._text(element, "CLOSINGBALANCE"))
            items.append(
                TallyStockItem(
                    name=element.get("NAME", "").strip(),
                    unit=self._text(element, "BASEUNITS") or unit,
                    quantity=quantity,
                    selling_prices=self._read_selling_prices(element),
                )
            )
        logger.info("request_id: '%s' Tally stock items read (count: %d)", self.request_id, len(items))
        return items

    async def get_ledger_balances(self) -> list[TallyLedgerBalance]:
        """Closing balance and credit limit of every ledger. balance_due is positive when the customer owes money;
        credit_limit is positive too, and None when the ledger has no limit."""
        root = await self._export_collection("BoloLedgers", "Ledger", "Name, Parent, ClosingBalance, CreditLimit")
        ledgers = []
        for element in root.iter("LEDGER"):
            if not element.get("NAME", "").strip():
                continue  # the same nameless first entry as in the stock export
            closing = self._to_float(self._text(element, "CLOSINGBALANCE"))
            ledgers.append(
                TallyLedgerBalance(
                    name=element.get("NAME", "").strip(),
                    group=self._text(element, "PARENT"),
                    balance_due=0.0 if closing == 0 else -closing,  # Tally writes a debit as a negative number
                    # Tally writes the limit as a negative number too (-45000.00); empty means no limit
                    credit_limit=abs(limit) if (limit := self._to_float(self._text(element, "CREDITLIMIT"))) else None,
                )
            )
        logger.info("request_id: '%s' Tally ledgers read (count: %d)", self.request_id, len(ledgers))
        return ledgers

    async def pending_quantities(self, orders: Iterable[TallyOrder] | None = None) -> dict[str, float]:
        """
        Pending quantity per stock item name: the sum over the live Sales Orders. Cancelled orders do not count (Tally's
        own pending screen leaves them out too). The API has no pending-orders report, so this is computed here.

        Args:
            orders: Orders already read with list_orders(), to save a call.
        """
        pending: dict[str, float] = {}
        for order in orders if orders is not None else await self.list_orders():
            if order.is_cancelled:
                continue
            for line in order.lines:
                pending[line.item_name] = pending.get(line.item_name, 0.0) + line.quantity
        return pending

    async def pending_amounts(self, orders: Iterable[TallyOrder] | None = None) -> dict[str, float]:
        """
        Value of the live Sales Orders per customer name (the sum of their line amounts). Cancelled orders do not count.
        Tally keeps this out of the ledger balance, so a customer's credit used is balance plus this.

        A line has an amount in every real answer; if it were missing the quantity times the rate is used.

        Args:
            orders: Orders already read with list_orders(), to save a call.
        """
        pending: dict[str, float] = {}
        for order in orders if orders is not None else await self.list_orders():
            if order.is_cancelled:
                continue
            value = 0.0
            for line in order.lines:
                if line.amount is not None:
                    value += line.amount
                elif line.rate is not None:
                    value += line.quantity * line.rate
            pending[order.party_name] = pending.get(order.party_name, 0.0) + value
        return {name: round(value, 2) for name, value in pending.items()}

    # ----------------------------------------------------------------- writes

    async def create_order(self, draft: TallyOrderDraft) -> TallyCommitResult:
        """
        Creates the order in Tally, once. Safe to call again with the same draft after a failure or a timeout.

        Raises:
            TallyUnavailableError: Tally did not answer. The order may or may not exist: just call this again.
            TallyResponseError: Tally's answer cannot be read.
        """
        number = draft.voucher_number
        existing = await self.find_order(number)
        if existing is not None:
            return self._already_there(existing, number)

        text = await self._send("POST", self._import_envelope(self._create_voucher_xml(draft)))
        result = self._read_import_result(text)
        logger.info(
            "request_id: '%s' Tally create answered (voucher: %s, created: %d, errors: %d, exceptions: %d)",
            self.request_id,
            number,
            result["CREATED"],
            result["ERRORS"],
            result["EXCEPTIONS"],
        )

        if result["CREATED"] >= 1 and result["ERRORS"] == 0 and result["EXCEPTIONS"] == 0:
            return TallyCommitResult(
                outcome="created",
                voucher_number=number,
                master_id=str(result["LASTVCHID"]) if result["LASTVCHID"] else None,
            )
        if result["LINEERROR"]:
            return TallyCommitResult(outcome="rejected", voucher_number=number, error_message=result["LINEERROR"])

        # Refused without a reason: the usual cause is a number that already exists (another request got there first).
        existing = await self.find_order(number)
        if existing is not None:
            return self._already_there(existing, number)
        return TallyCommitResult(
            outcome="failed", voucher_number=number, error_message="Tally did not create the order and gave no reason."
        )

    async def cancel_order(self, voucher_number: str) -> TallyCancelResult:
        """
        Cancels a Sales Order in Tally and confirms it by reading the order back. The order's contents are blanked by
        Tally, so keep them in our own database.

        Raises:
            TallyUnavailableError: Tally did not answer.
            TallyResponseError: Tally's answer cannot be read.
        """
        existing = await self.find_order(voucher_number)
        if existing is None:
            return TallyCancelResult(outcome="not_found", voucher_number=voucher_number)
        if existing.is_cancelled:
            return TallyCancelResult(outcome="already_cancelled", voucher_number=voucher_number)
        if existing.order_date is None:
            return TallyCancelResult(outcome="failed", voucher_number=voucher_number)

        text = await self._send(
            "POST", self._import_envelope(self._cancel_voucher_xml(existing.voucher_number, existing.order_date))
        )
        result = self._read_import_result(text)
        logger.info(
            "request_id: '%s' Tally cancel answered (voucher: %s, altered: %d, errors: %d, exceptions: %d)",
            self.request_id,
            voucher_number,
            result["ALTERED"],
            result["ERRORS"],
            result["EXCEPTIONS"],
        )

        confirmed = await self.find_order(voucher_number)
        outcome = "cancelled" if confirmed is not None and confirmed.is_cancelled else "failed"
        return TallyCancelResult(outcome=outcome, voucher_number=voucher_number)

    # ---------------------------------------------------------------- helpers

    @staticmethod
    def _already_there(existing: TallyOrder, number: str) -> TallyCommitResult:
        outcome = "number_used" if existing.is_cancelled else "already_exists"
        return TallyCommitResult(outcome=outcome, voucher_number=number)

    async def _send(self, method: str, body: str | None) -> str:
        """One HTTP call to Tally, through the shared circuit breaker.

        Raises TallyUnavailableError when Tally cannot be reached, gives an HTTP error, or the breaker is open (Tally
        kept failing, so no call is made). Only "Tally did not answer" counts against the breaker: a refused order or
        an unreadable answer means Tally is up, and those errors are raised by the callers after this returns.
        """
        breaker = get_breaker(
            BREAKER_NAME,
            failure_threshold=BREAKER_FAILURE_THRESHOLD,
            reset_timeout_s=BREAKER_RESET_TIMEOUT_S,
            counted=(TallyUnavailableError,),
        )
        try:
            async with breaker:
                return await self._send_once(method, body)
        except CircuitOpen as error:
            logger.warning(
                "request_id: '%s' Tally call skipped, circuit breaker open (retry in %.0f s)",
                self.request_id,
                error.retry_in_s,
            )
            raise TallyUnavailableError("Tally calls are paused after repeated failures") from error

    async def _send_once(self, method: str, body: str | None) -> str:
        if config.TALLY_VIA_CONNECTOR:
            # Production: Tally is on another PC and is never opened to a network. The Bolo Connector there dials out
            # to us and relays the request to its own localhost:9000 (integrations/connector_hub.py).
            answer = await connector_hub.request(method, body, config.TALLY_TIMEOUT_SECONDS, self.request_id)
            if answer.status != 200:
                raise TallyUnavailableError(f"Tally answered HTTP {answer.status}")
            return self._decode(answer.content)
        try:
            if self._client is not None:
                response = await self._request(self._client, method, body)
            else:
                async with httpx.AsyncClient(timeout=config.TALLY_TIMEOUT_SECONDS) as client:
                    response = await self._request(client, method, body)
        except httpx.HTTPError as error:
            raise TallyUnavailableError("Tally did not answer") from error
        if response.status_code != 200:
            raise TallyUnavailableError(f"Tally answered HTTP {response.status_code}")
        return self._decode(response.content)

    @staticmethod
    async def _request(client: httpx.AsyncClient, method: str, body: str | None) -> httpx.Response:
        if method == "GET":
            return await client.get(config.TALLY_URL)
        assert body is not None
        return await client.post(
            config.TALLY_URL, content=body.encode("utf-8"), headers={"Content-Type": "text/xml; charset=utf-8"}
        )

    @staticmethod
    def _decode(raw: bytes) -> str:
        """Tally answers in UTF-8, or in UTF-16 with a byte-order mark."""
        if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
            return raw.decode("utf-16", errors="replace")
        return raw.decode("utf-8", errors="replace")

    @staticmethod
    def _parse_xml(text: str) -> ET.Element:
        """Parses Tally's answer after removing the character references XML 1.0 forbids. The answer comes from our own
        Tally (directly, or through our authenticated connector), so no hardened XML parser is used."""
        try:
            return ET.fromstring(_FORBIDDEN_CHAR_REFS.sub("", text))
        except ET.ParseError as error:
            raise TallyResponseError("Tally sent an answer that is not valid XML") from error

    async def _export_collection(self, name: str, object_type: str, fields: str) -> ET.Element:
        text = await self._send("POST", self._collection_request(name, object_type, fields))
        root = self._parse_xml(text)
        status = root.findtext("./HEADER/STATUS")
        if status is not None and status.strip() == "0":
            raise TallyResponseError("Tally could not run the export")  # its message is not logged: it can name things
        return root

    def _read_import_result(self, text: str) -> dict:
        """The counters and the reason of an import answer. LINEERROR repeats names: never log it."""
        node = self._parse_xml(text).find(".//IMPORTRESULT")
        if node is None:
            raise TallyResponseError("Tally's answer has no import result")
        counters = {
            key: int(self._to_float(self._text(node, key)))
            for key in ("CREATED", "ALTERED", "ERRORS", "EXCEPTIONS", "LASTVCHID")
        }
        counters["LINEERROR"] = "; ".join(
            (error.text or "").strip() for error in node.findall("LINEERROR") if (error.text or "").strip()
        )
        return counters

    # ----------------------------------------------------- reading what Tally sent

    @staticmethod
    def _text(element: ET.Element, tag: str) -> str:
        child = element.find(tag)
        return (child.text or "").strip() if child is not None else ""

    @staticmethod
    def _to_float(text: str) -> float:
        text = text.replace(",", "").strip()
        try:
            return float(text) if text else 0.0
        except ValueError:
            return 0.0

    @classmethod
    def _read_selling_prices(cls, item: ET.Element) -> list[TallyStandardPrice]:
        """The item's Standard Selling Price list: DATE (20260401) and RATE ('540.00/pkt') per entry. An entry with a
        date or rate that cannot be read is skipped: a price is never guessed."""
        prices = []
        for entry in item.findall("STANDARDPRICELIST.LIST"):
            raw_date = cls._text(entry, "DATE")
            rate_text = cls._text(entry, "RATE")
            try:
                applicable_from = date(int(raw_date[0:4]), int(raw_date[4:6]), int(raw_date[6:8]))
            except ValueError:
                continue
            rate = cls._to_float(rate_text.split("/")[0])
            if rate > 0:
                prices.append(TallyStandardPrice(applicable_from=applicable_from, rate=rate))
        return prices

    @staticmethod
    def _read_quantity(text: str) -> tuple[float, str]:
        """' 100 pkt' -> (100.0, 'pkt'); '' -> (0.0, '')."""
        found = _QUANTITY.match(text or "")
        if not found:
            return 0.0, ""
        return float(found.group(1).replace(",", "")), found.group(2)

    def _is_sales_order(self, voucher: ET.Element) -> bool:
        return self._text(voucher, "VOUCHERTYPENAME") == self.SALES_ORDER

    def _read_order(self, voucher: ET.Element) -> TallyOrder:
        raw_date = self._text(voucher, "DATE")
        try:
            order_date = date(int(raw_date[0:4]), int(raw_date[4:6]), int(raw_date[6:8]))
        except ValueError:
            order_date = None
        lines = []
        for entry in voucher.findall("ALLINVENTORYENTRIES.LIST"):
            item_name = self._text(entry, "STOCKITEMNAME")
            if not item_name:  # a cancelled order has an empty entry
                continue
            quantity, unit = self._read_quantity(self._text(entry, "BILLEDQTY"))
            rate_text = self._text(entry, "RATE")  # '10.00/pkt'
            lines.append(
                TallyOrderedItem(
                    item_name=item_name,
                    quantity=quantity,
                    unit=unit,
                    rate=self._to_float(rate_text.split("/")[0]) if rate_text else None,
                    amount=self._to_float(self._text(entry, "AMOUNT")) if self._text(entry, "AMOUNT") else None,
                )
            )
        return TallyOrder(
            voucher_number=self._text(voucher, "VOUCHERNUMBER"),
            order_date=order_date,
            party_name=self._text(voucher, "PARTYLEDGERNAME"),
            is_cancelled=self._text(voucher, "ISCANCELLED").lower() == "yes",
            guid=self._text(voucher, "GUID") or None,
            master_id=self._text(voucher, "MASTERID") or None,
            lines=lines,
        )

    # ------------------------------------------------------- building requests

    @staticmethod
    def _xml_text(value: str) -> str:
        """Text safe to put inside an XML element: control characters removed, & < > escaped."""
        return escape(_FORBIDDEN_CHARS.sub("", value))

    @classmethod
    def _xml_attr(cls, value: str) -> str:
        return escape(_FORBIDDEN_CHARS.sub("", value), {'"': "&quot;"})

    @staticmethod
    def _tally_date(day: date) -> str:
        """1-Apr-2026 (written by hand: strftime would depend on the locale)."""
        return f"{day.day}-{_MONTHS[day.month - 1]}-{day.year}"

    @staticmethod
    def _amount(value: float | Decimal) -> str:
        return f"{value:.2f}"

    @staticmethod
    def _quantity(value: float) -> str:
        return f"{value:f}".rstrip("0").rstrip(".")

    @classmethod
    def _company_tag(cls) -> str:
        company = config.TALLY_COMPANY.strip()
        return f"<SVCURRENTCOMPANY>{cls._xml_text(company)}</SVCURRENTCOMPANY>" if company else ""

    @classmethod
    def _collection_request(cls, name: str, object_type: str, fields: str) -> str:
        period_from = cls._tally_date(date.fromisoformat(config.TALLY_PERIOD_FROM))
        period_to = cls._tally_date(date.fromisoformat(config.TALLY_PERIOD_TO))
        return (
            "<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE>"
            f"<ID>{name}</ID></HEADER><BODY><DESC><STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>"
            f'<SVFROMDATE TYPE="Date">{period_from}</SVFROMDATE><SVTODATE TYPE="Date">{period_to}</SVTODATE>'
            f"{cls._company_tag()}</STATICVARIABLES><TDL><TDLMESSAGE>"
            f'<COLLECTION NAME="{name}" ISMODIFY="No"><TYPE>{object_type}</TYPE><FETCH>{fields}</FETCH></COLLECTION>'
            "</TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>"
        )

    @classmethod
    def _import_envelope(cls, voucher_xml: str) -> str:
        return (
            "<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Import</TALLYREQUEST><TYPE>Data</TYPE>"
            f"<ID>Vouchers</ID></HEADER><BODY><DESC><STATICVARIABLES>{cls._company_tag()}</STATICVARIABLES></DESC>"
            f'<DATA><TALLYMESSAGE xmlns:UDF="TallyUDF">{voucher_xml}</TALLYMESSAGE></DATA></BODY></ENVELOPE>'
        )

    @classmethod
    def _create_voucher_xml(cls, draft: TallyOrderDraft) -> str:
        """The Sales Order voucher, in the shape Tally itself exports (docs/TALLY-FINDINGS.md section 4)."""
        number = cls._xml_text(draft.voucher_number)
        party = cls._xml_text(draft.party_name)
        sales_ledger = cls._xml_text(config.TALLY_SALES_LEDGER)
        order_date = draft.order_date.strftime("%Y%m%d")
        due = cls._tally_date(draft.due_date or draft.order_date)

        entries = []
        total = Decimal("0")
        for line in draft.lines:
            # Tally keeps amounts to the paisa. Exact decimal arithmetic, half up: 2.5 x 10.33 is 25.83, where binary
            # floats would give 25.82. The party amount below is the sum of these same line amounts, so it balances.
            amount = (Decimal(str(line.quantity)) * Decimal(str(line.rate))).quantize(Decimal("0.01"), ROUND_HALF_UP)
            total += amount
            quantity = f" {cls._quantity(line.quantity)} {cls._xml_text(line.unit)}"
            entries.append(
                "<ALLINVENTORYENTRIES.LIST>"
                f"<STOCKITEMNAME>{cls._xml_text(line.item_name)}</STOCKITEMNAME>"
                "<ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>"
                f"<RATE>{cls._amount(line.rate)}/{cls._xml_text(line.unit)}</RATE>"
                f"<AMOUNT>{cls._amount(amount)}</AMOUNT>"
                f"<ACTUALQTY>{quantity}</ACTUALQTY><BILLEDQTY>{quantity}</BILLEDQTY>"
                f"<BATCHALLOCATIONS.LIST><BATCHNAME>{cls.BATCH_NAME}</BATCHNAME><ORDERNO>{number}</ORDERNO>"
                f"<AMOUNT>{cls._amount(amount)}</AMOUNT><ACTUALQTY>{quantity}</ACTUALQTY>"
                f"<BILLEDQTY>{quantity}</BILLEDQTY><ORDERDUEDATE>{due}</ORDERDUEDATE></BATCHALLOCATIONS.LIST>"
                f"<ACCOUNTINGALLOCATIONS.LIST><LEDGERNAME>{sales_ledger}</LEDGERNAME>"
                f"<ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>{cls._amount(amount)}</AMOUNT>"
                "</ACCOUNTINGALLOCATIONS.LIST></ALLINVENTORYENTRIES.LIST>"
            )

        return (
            f'<VOUCHER VCHTYPE="{cls.SALES_ORDER}" ACTION="Create" OBJVIEW="{cls.ORDER_VIEW}">'
            f"<DATE>{order_date}</DATE><VOUCHERTYPENAME>{cls.SALES_ORDER}</VOUCHERTYPENAME>"
            f"<VOUCHERNUMBER>{number}</VOUCHERNUMBER><REFERENCE>{number}</REFERENCE>"
            f"<PARTYLEDGERNAME>{party}</PARTYLEDGERNAME><PERSISTEDVIEW>{cls.ORDER_VIEW}</PERSISTEDVIEW>"
            f"<ISINVOICE>No</ISINVOICE>{''.join(entries)}"
            f"<LEDGERENTRIES.LIST><LEDGERNAME>{party}</LEDGERNAME><ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>"
            f"<ISPARTYLEDGER>Yes</ISPARTYLEDGER><AMOUNT>-{cls._amount(total)}</AMOUNT></LEDGERENTRIES.LIST>"
            "</VOUCHER>"
        )

    @classmethod
    def _cancel_voucher_xml(cls, voucher_number: str, order_date: date) -> str:
        return (
            f'<VOUCHER DATE="{cls._tally_date(order_date)}" TAGNAME="VoucherNumber" '
            f'TAGVALUE="{cls._xml_attr(voucher_number)}" ACTION="Cancel" VCHTYPE="{cls.SALES_ORDER}">'
            "<NARRATION>Cancelled by Bolo Order</NARRATION></VOUCHER>"
        )
