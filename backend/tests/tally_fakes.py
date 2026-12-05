"""
A fake TallyPrime for tests: a transport that answers with the real responses saved in tests/fixtures/tally/.
Test helper, not a test.
"""

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx

from integrations.tally import TallyIntegration

FIXTURES = Path(__file__).parent / "fixtures" / "tally"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class FakeTally:
    """Answers the way TallyPrime does. Voucher exports are served in turn from order_exports (the last one repeats)."""

    # The master exports it serves; a test may point these at the older captures that have a nameless first entry.
    stock_fixture = "stock_items.xml"
    ledger_fixture = "ledgers.xml"
    ledger_text: str | None = None  # when set, served instead of the ledger fixture (a test's changed copy)
    stock_text: str | None = None  # the same for the stock items

    def __init__(self, order_exports: list[str], import_answer: str | None = None):
        self.order_exports = list(order_exports)
        self.import_answers = [import_answer] if import_answer else []
        self.requests: list[str] = []
        self.down = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("Tally is not running")
        if request.method == "GET":
            return httpx.Response(200, text="<RESPONSE>TallyPrime Server is Running</RESPONSE>")
        body = request.content.decode("utf-8")
        ET.fromstring(body)  # whatever we send must be well-formed XML
        self.requests.append(body)
        if "<TALLYREQUEST>Import</TALLYREQUEST>" in body:
            answers = self.import_answers
            return httpx.Response(200, text=answers.pop(0) if len(answers) > 1 else answers[0])
        if "<TYPE>Voucher</TYPE>" in body:
            export = self.order_exports.pop(0) if len(self.order_exports) > 1 else self.order_exports[0]
            return httpx.Response(200, text=export)
        if "<TYPE>StockItem</TYPE>" in body:
            return httpx.Response(200, text=self.stock_text or fixture(self.stock_fixture))
        if "<TYPE>Ledger</TYPE>" in body:
            return httpx.Response(200, text=self.ledger_text or fixture(self.ledger_fixture))
        return httpx.Response(404)

    def imports(self) -> list[str]:
        return [body for body in self.requests if "<TALLYREQUEST>Import</TALLYREQUEST>" in body]

    def integration(self) -> TallyIntegration:
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
        return TallyIntegration(request_id="test-request", client=client)


class RememberingTally(FakeTally):
    """
    A Tally that keeps what it was sent. The first create of a number answers 'created'; the same number again is
    refused (EXCEPTIONS=1, no reason), as the real Tally does. Once something is created, the order export holds it
    (a copy of the saved order of Sharma with that number), so a lookup finds it.
    """

    def __init__(self, held_numbers: tuple[str, ...] = (), import_answer: str | None = None):
        super().__init__([fixture("orders_one_live.xml")], import_answer=import_answer or fixture("import_created.xml"))
        self.created: list[str] = list(held_numbers)
        self.packets: dict[str, int] = {}  # the packets of the Parle-G line each created order was sent with
        self.import_error: Exception | None = None  # when set, a create dies with it (Tally stops answering)
        self.cancelled: list[str] = []  # the numbers cancelled; Tally then blanks the order, as the real one does
        self.cancel_takes_effect = True  # False: a cancel is answered but the order stays live

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and not self.down:
            body = request.content.decode("utf-8")
            if 'ACTION="Cancel"' in body:
                if self.import_error is not None:
                    raise self.import_error
                self.requests.append(body)
                number = re.search(r'TAGVALUE="([^"]*)"', body).group(1)
                if self.cancel_takes_effect and number not in self.cancelled:
                    self.cancelled.append(number)
                return httpx.Response(200, text=fixture("import_cancelled.xml"))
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
                self.packets[number] = int(re.search(r"<ACTUALQTY> (\d+) pkt</ACTUALQTY>", body).group(1))
                return httpx.Response(200, text=self.import_answers[0])
            if "<TYPE>Voucher</TYPE>" in body:
                self.requests.append(body)
                return httpx.Response(200, text=self.export())
        return super().handler(request)

    def export(self) -> str:
        """
        Tally's one live order of Sharma (number 1: Parle-G Carton, 1 packet, 10.00, so 4,990 of credit room is left),
        and after it a copy of that order under each number created since (with the packets it was sent with), or held
        from the start (with 1 packet, another shop's order that happens to use our number).
        """
        text = fixture("orders_one_live.xml")
        start = text.index("<VOUCHER ")
        end = text.index("</VOUCHER>", start) + len("</VOUCHER>")
        block = text[start:end]
        blank = self._blank_cancelled_order()
        copies = "".join(
            "\n"
            + (
                blank.replace("BO-TEST-1", number)
                if number in self.cancelled
                else block.replace(
                    "<VOUCHERNUMBER>1</VOUCHERNUMBER>", f"<VOUCHERNUMBER>{number}</VOUCHERNUMBER>"
                ).replace(" 1 pkt<", f" {self.packets.get(number, 1)} pkt<")
            )
            for number in self.created
        )
        return text[:end] + copies + text[end:]

    @staticmethod
    def _blank_cancelled_order() -> str:
        """A cancelled order as Tally really returns it: only number, date and GUID are left (number BO-TEST-1)."""
        vouchers = re.findall(r"<VOUCHER .*?</VOUCHER>", fixture("orders_live_and_cancelled.xml"), re.DOTALL)
        return next(voucher for voucher in vouchers if "BO-TEST-1" in voucher)
