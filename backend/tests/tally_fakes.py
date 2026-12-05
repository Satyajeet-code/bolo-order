"""
A fake TallyPrime for tests: a transport that answers with the real responses saved in tests/fixtures/tally/.
Test helper, not a test.
"""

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
