"""
The Bolo Connector, end to end and without any mock of the link itself:

    TallyIntegration -> ConnectorHub -> a real uvicorn server (/ws/connector) -> a real websocket
        -> connector/bolo_connector.py (the real script) -> an HTTP server that answers like Tally (real saved answers)

Everything runs in the test's own event loop, because the hub's locks and futures belong to one loop.
"""

import asyncio
import base64
import contextlib
import importlib.util
import json
import logging
import socket
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

import config
import integrations.tally as tally_module
import services.connector_service as connector_service_module
from integrations.connector_hub import ConnectorHub
from integrations.tally import TallyIntegration
from routes.connector_routes import router as connector_router
from schemas.tally import TallyOrderDraft, TallyOrderLine
from tests.tally_fakes import fixture
from utils import circuit_breaker
from utils.errors import TallyUnavailableError

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("bolo_connector", ROOT / "connector" / "bolo_connector.py")
bolo_connector = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bolo_connector)

KEY = "k" * 40


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class TallyOnThisPC:
    """An HTTP server in a thread that answers like TallyPrime on port 9000, with the real saved answers."""

    def __init__(self):
        self.requests: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self._reply(200, b"<RESPONSE>TallyPrime Server is Running</RESPONSE>")

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8")
                outer.requests.append(body)
                if "<TALLYREQUEST>Import</TALLYREQUEST>" in body:
                    return self._reply(200, fixture("import_created.xml").encode("utf-8"))
                if "<TYPE>StockItem</TYPE>" in body:
                    return self._reply(200, fixture("stock_items.xml").encode("utf-8"))
                if "<TYPE>Voucher</TYPE>" in body:
                    return self._reply(200, fixture("orders_none.xml").encode("utf-8"))
                self._reply(404, b"")

            def _reply(self, status, content):
                self.send_response(status)
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class Stack:
    def __init__(self, hub: ConnectorHub, ws_url: str, tally: TallyOnThisPC):
        self.hub = hub
        self.ws_url = ws_url
        self.tally = tally
        self.tasks: list[asyncio.Task] = []

    async def start_connector(self, key: str = KEY, tally_url: str | None = None) -> asyncio.Task:
        task = asyncio.create_task(bolo_connector.run_once(self.ws_url, key, tally_url or self.tally.url, {}))
        self.tasks.append(task)
        return task

    async def wait_until_connected(self) -> None:
        for _ in range(100):
            if self.hub.connected:
                return
            await asyncio.sleep(0.05)
        raise AssertionError("the connector never attached")


@pytest.fixture(autouse=True)
def fresh_breakers(monkeypatch):
    monkeypatch.setattr(circuit_breaker, "_BREAKERS", {})


@pytest.fixture
async def stack(monkeypatch):
    hub = ConnectorHub()
    monkeypatch.setattr(tally_module, "connector_hub", hub)
    monkeypatch.setattr(connector_service_module, "connector_hub", hub)
    monkeypatch.setattr(config, "CONNECTOR_DEVICE_KEY", KEY)
    monkeypatch.setattr(config, "TALLY_VIA_CONNECTOR", True)

    app = FastAPI()
    app.include_router(connector_router)
    port = free_port()
    server = uvicorn.Server(
        # ws="auto" is what `uvicorn main:app` uses (today the sansio implementation): test what production runs
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off", ws="auto")
    )
    serving = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.02)

    tally = TallyOnThisPC()
    the_stack = Stack(hub, f"ws://127.0.0.1:{port}/ws/connector", tally)
    yield the_stack

    for task in the_stack.tasks:
        task.cancel()
        with contextlib.suppress(BaseException):
            await task
    server.should_exit = True
    await serving
    tally.stop()


def draft() -> TallyOrderDraft:
    return TallyOrderDraft(
        voucher_number="BO-CONN-1",
        order_date=date(2026, 4, 1),
        party_name="Sharma General Store",
        lines=[TallyOrderLine(item_name="Parle-G Carton", quantity=1, unit="pkt", rate=10)],
    )


# ------------------------------------------------------------------ the whole chain


async def test_tally_is_read_through_the_connector(stack):
    await stack.start_connector()
    await stack.wait_until_connected()

    items = await TallyIntegration("rid").get_stock_items()

    assert {item.name: item.quantity for item in items}["Parle-G Carton"] == 100.0
    assert len(stack.tally.requests) == 1  # it reached the Tally on "this PC" exactly once


async def test_an_order_is_created_through_the_connector_and_its_names_survive_the_trip(stack):
    await stack.start_connector()
    await stack.wait_until_connected()

    result = await TallyIntegration("rid").create_order(draft())

    assert result.outcome == "created"
    imports = [body for body in stack.tally.requests if "<TALLYREQUEST>Import</TALLYREQUEST>" in body]
    assert len(imports) == 1 and "<PARTYLEDGERNAME>Sharma General Store</PARTYLEDGERNAME>" in imports[0]
    # the look-up before the create went through the same link
    assert any("<TYPE>Voucher</TYPE>" in body for body in stack.tally.requests)


async def test_ping_works_through_the_connector(stack):
    await stack.start_connector()
    await stack.wait_until_connected()
    assert await TallyIntegration("rid").ping() is True


async def test_the_connector_never_prints_what_it_relays(stack, capsys):
    await stack.start_connector()
    await stack.wait_until_connected()
    await TallyIntegration("rid").create_order(draft())

    printed = capsys.readouterr().out
    assert "POST ->" in printed  # it does say what it did
    for secret in ("Sharma", "Parle", KEY):
        assert secret not in printed


async def test_no_connector_is_an_immediate_tally_unavailable_error(stack):
    with pytest.raises(TallyUnavailableError, match="not connected"):
        await TallyIntegration("rid").get_stock_items()


async def test_a_dead_tally_behind_the_connector_is_tally_unavailable(stack):
    await stack.start_connector(tally_url=f"http://127.0.0.1:{free_port()}")  # nothing listens there
    await stack.wait_until_connected()
    with pytest.raises(TallyUnavailableError, match="could not get an answer"):
        await TallyIntegration("rid").get_stock_items()


async def test_a_connector_that_goes_away_fails_the_next_call_at_once(stack):
    connector = await stack.start_connector()
    await stack.wait_until_connected()
    connector.cancel()
    with contextlib.suppress(BaseException):
        await connector
    for _ in range(100):
        if not stack.hub.connected:
            break
        await asyncio.sleep(0.05)
    with pytest.raises(TallyUnavailableError, match="not connected"):
        await TallyIntegration("rid").get_stock_items()


async def test_a_new_connector_replaces_the_old_one(stack):
    first = await stack.start_connector()
    await stack.wait_until_connected()
    await stack.start_connector()
    # the server closes the old connection with code 4000: the old connector's websocket ends with an error
    with pytest.raises(ConnectionClosed):
        await asyncio.wait_for(first, timeout=5)
    await stack.wait_until_connected()
    assert len(await TallyIntegration("rid").get_stock_items()) == 3


async def test_requests_are_made_one_at_a_time(stack):
    await stack.start_connector()
    await stack.wait_until_connected()
    results = await asyncio.gather(*(TallyIntegration(f"r{n}").get_stock_items() for n in range(5)))
    assert all(len(items) == 3 for items in results)


# ------------------------------------------------------------------ who may connect


async def test_a_wrong_key_is_refused_before_the_connection_is_accepted(stack):
    with pytest.raises(InvalidStatus) as refused:
        async with connect(stack.ws_url, additional_headers={"Authorization": "Bearer " + "x" * 40}):
            pass
    assert refused.value.response.status_code == 403
    assert not stack.hub.connected


async def test_no_key_at_all_is_refused(stack):
    with pytest.raises(InvalidStatus) as refused:
        async with connect(stack.ws_url):
            pass
    assert refused.value.response.status_code == 403


async def test_a_key_in_the_url_does_not_work(stack):
    with pytest.raises(InvalidStatus):
        async with connect(f"{stack.ws_url}?key={KEY}"):
            pass


async def test_every_connector_is_refused_while_the_server_has_no_usable_key(stack, monkeypatch):
    for server_key in ("", "short", "<LONG-RANDOM-SECRET>"):
        monkeypatch.setattr(config, "CONNECTOR_DEVICE_KEY", server_key)
        with pytest.raises(InvalidStatus):
            async with connect(stack.ws_url, additional_headers={"Authorization": f"Bearer {server_key}"}):
                pass
    assert not stack.hub.connected


async def test_the_key_is_never_logged(stack, caplog):
    # The connector script silences the websockets client library at DEBUG, which would print the Authorization header.
    # The test runs the client in this process, so it does what main() does.
    bolo_connector.keep_the_key_out_of_library_logs()
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(InvalidStatus):
            async with connect(stack.ws_url, additional_headers={"Authorization": "Bearer " + "z" * 40}):
                pass
        await stack.start_connector()
        await stack.wait_until_connected()
    text = " ".join(record.getMessage() for record in caplog.records)
    assert "z" * 40 not in text and KEY not in text
    assert "refused" in text


# ------------------------------------------------------------------ a connector that misbehaves


async def silent_connector(stack: Stack):
    """Attaches with the right key and then never answers."""
    websocket = await connect(stack.ws_url, additional_headers={"Authorization": f"Bearer {KEY}"})
    await stack.wait_until_connected()
    return websocket


async def test_a_connector_that_leaves_does_not_make_the_server_log_an_error(stack, caplog):
    """A real run showed it: closing a websocket the client has already left raises WebSocketDisconnect in Starlette,
    and an uncaught one makes uvicorn log 'Exception in ASGI application' with a stack trace."""
    with caplog.at_level(logging.ERROR):
        websocket = await silent_connector(stack)
        websocket.transport.abort()  # the connection drops with no closing handshake: a lost network, a killed script
        for _ in range(100):
            if not stack.hub.connected:
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.3)  # time for the server to finish the route
    errors = [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]
    assert errors == []


async def test_a_connector_that_never_answers_times_out(stack, monkeypatch):
    monkeypatch.setattr("integrations.connector_hub.ANSWER_MARGIN_SECONDS", 0)
    monkeypatch.setattr(config, "TALLY_TIMEOUT_SECONDS", 0.3)
    websocket = await silent_connector(stack)
    try:
        with pytest.raises(TallyUnavailableError, match="did not answer in time"):
            await TallyIntegration("rid").get_stock_items()
    finally:
        await websocket.close()


async def test_a_late_answer_after_a_timeout_is_ignored_and_the_next_call_works(stack, monkeypatch):
    monkeypatch.setattr("integrations.connector_hub.ANSWER_MARGIN_SECONDS", 0)
    monkeypatch.setattr(config, "TALLY_TIMEOUT_SECONDS", 0.3)
    websocket = await silent_connector(stack)
    try:
        with pytest.raises(TallyUnavailableError):
            await TallyIntegration("rid").get_stock_items()
        late = json.loads(await asyncio.wait_for(websocket.recv(), timeout=2))
        await websocket.send(json.dumps({"type": "response", "id": late["id"], "status": 200, "body_b64": ""}))
        await websocket.send("this is not json")  # garbage is ignored too
        await asyncio.sleep(0.1)
        assert stack.hub.connected  # none of that broke the connection
    finally:
        await websocket.close()


async def test_an_error_code_from_the_connector_is_tally_unavailable(stack):
    websocket = await silent_connector(stack)
    try:
        call = asyncio.create_task(TallyIntegration("rid").get_stock_items())
        request = json.loads(await asyncio.wait_for(websocket.recv(), timeout=2))
        await websocket.send(json.dumps({"type": "response", "id": request["id"], "error": "tally_timeout"}))
        with pytest.raises(TallyUnavailableError, match="could not get an answer"):
            await call
    finally:
        await websocket.close()


async def test_an_http_error_status_from_tally_is_tally_unavailable(stack):
    websocket = await silent_connector(stack)
    try:
        call = asyncio.create_task(TallyIntegration("rid").get_stock_items())
        request = json.loads(await asyncio.wait_for(websocket.recv(), timeout=2))
        reply = {"type": "response", "id": request["id"], "status": 500, "body_b64": base64.b64encode(b"x").decode()}
        await websocket.send(json.dumps(reply))
        with pytest.raises(TallyUnavailableError, match="HTTP 500"):
            await call
    finally:
        await websocket.close()


async def test_utf16_answers_survive_the_relay(stack):
    """Tally may answer in UTF-16: the bytes travel as base64 and the integration decodes them as before."""
    websocket = await silent_connector(stack)
    try:
        call = asyncio.create_task(TallyIntegration("rid").get_stock_items())
        request = json.loads(await asyncio.wait_for(websocket.recv(), timeout=2))
        answer = fixture("stock_items.xml").encode("utf-16")  # with a byte-order mark
        reply = {"type": "response", "id": request["id"], "status": 200, "body_b64": base64.b64encode(answer).decode()}
        await websocket.send(json.dumps(reply))
        assert len(await call) == 3
    finally:
        await websocket.close()


async def test_the_request_the_connector_receives_is_exactly_what_the_integration_built(stack):
    websocket = await silent_connector(stack)
    try:
        call = asyncio.create_task(TallyIntegration("rid").get_stock_items())
        request = json.loads(await asyncio.wait_for(websocket.recv(), timeout=2))
        assert set(request) == {"type", "id", "method", "body", "timeout_s"}
        assert request["type"] == "request" and request["method"] == "POST"
        assert request["body"].startswith("<ENVELOPE>") and "<TYPE>StockItem</TYPE>" in request["body"]
        assert request["timeout_s"] == config.TALLY_TIMEOUT_SECONDS
        call.cancel()
    finally:
        await websocket.close()


# ------------------------------------------------------------------ the breaker counts a missing connector


async def test_a_missing_connector_opens_the_tally_breaker_and_stops_calls(stack):
    from integrations.tally import BREAKER_FAILURE_THRESHOLD, BREAKER_NAME

    for _ in range(BREAKER_FAILURE_THRESHOLD):
        with pytest.raises(TallyUnavailableError):
            await TallyIntegration("rid").get_stock_items()
    assert circuit_breaker.get_breaker(BREAKER_NAME).state() == "open"
    with pytest.raises(TallyUnavailableError, match="paused"):
        await TallyIntegration("rid").get_stock_items()


# ------------------------------------------------------------------ the script's own checks


@pytest.mark.parametrize(
    "url", ["wss://bolo.example.run.app/ws/connector", "ws://localhost:8000/ws/connector", "ws://192.168.1.20:8000/x"]
)
def test_the_connector_accepts_encrypted_or_private_server_addresses(url):
    bolo_connector.check_server_url(url)


@pytest.mark.parametrize("url", ["ws://bolo.example.com/ws/connector", "ws://8.8.8.8/x", "http://x/y", "nonsense", ""])
def test_the_connector_refuses_to_send_its_key_unencrypted_across_the_internet(url):
    with pytest.raises(SystemExit):
        bolo_connector.check_server_url(url)


@pytest.mark.parametrize("url", ["http://localhost:9000", "http://127.0.0.1:9000"])
def test_the_connector_talks_only_to_a_tally_on_its_own_pc(url):
    bolo_connector.check_tally_url(url)


@pytest.mark.parametrize("url", ["http://192.168.1.5:9000", "http://tally.example.com:9000", "https://localhost:9000"])
def test_the_connector_refuses_a_tally_on_another_machine(url):
    with pytest.raises(SystemExit):
        bolo_connector.check_tally_url(url)


def request_text(**fields) -> str:
    return json.dumps(
        {"type": "request", "id": "abc", "method": "POST", "body": "<ENVELOPE/>", "timeout_s": 5, **fields}
    )


def test_the_connector_accepts_a_valid_request():
    assert bolo_connector.read_request(request_text()) == {
        "id": "abc",
        "method": "POST",
        "body": "<ENVELOPE/>",
        "timeout_s": 5.0,
    }
    assert bolo_connector.read_request(request_text(method="GET", body=None))["method"] == "GET"


@pytest.mark.parametrize(
    "fields",
    [
        {"method": "DELETE"},
        {"method": "POST", "body": "<script>alert(1)</script>"},
        {"method": "POST", "body": None},
        {"timeout_s": "soon"},
    ],
)
def test_the_connector_rejects_requests_that_are_not_tally_xml_over_get_or_post(fields):
    assert bolo_connector.read_request(request_text(**fields)) == {"id": "abc", "invalid": True}


@pytest.mark.parametrize(
    "text", ["not json", "[]", json.dumps({"type": "response", "id": "x"}), json.dumps({"type": "request"})]
)
def test_the_connector_ignores_messages_that_are_not_requests(text):
    assert bolo_connector.read_request(text) is None


def test_the_timeout_the_server_asks_for_is_kept_within_limits():
    assert bolo_connector.read_request(request_text(timeout_s=0.001))["timeout_s"] == 1.0
    assert bolo_connector.read_request(request_text(timeout_s=99999))["timeout_s"] == 120.0


async def test_an_invalid_request_is_answered_with_bad_request_and_never_reaches_tally(stack):
    reply = json.loads(await bolo_connector.answer(request_text(body="<not-an-envelope>"), stack.tally.url))
    assert reply == {"type": "response", "id": "abc", "error": "bad_request"}
    assert stack.tally.requests == []


async def test_an_oversized_answer_is_refused_by_the_connector(stack, monkeypatch):
    export = "<ENVELOPE><TYPE>StockItem</TYPE></ENVELOPE>"  # the stand-in Tally answers it with the whole stock list
    assert "body_b64" in bolo_connector.call_tally(stack.tally.url, "POST", export, 5)
    monkeypatch.setattr(bolo_connector, "MAX_ANSWER_BYTES", 100)
    assert bolo_connector.call_tally(stack.tally.url, "POST", export, 5) == {"error": "too_large"}
