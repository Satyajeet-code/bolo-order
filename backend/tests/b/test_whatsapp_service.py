import logging
import uuid
from datetime import UTC, datetime

import pytest

import config
from integrations.whatsapp_client import (
    SendResult,
    WhatsAppPermanentError,
    WhatsAppRateLimited,
    WhatsAppTemporaryError,
)
from services import whatsapp_service
from services.outbox.types import Ok, OutboxRow, Permanent, Retryable
from services.whatsapp_service import WhatsAppService, handle_confirm
from utils.circuit_breaker import CircuitOpen

API_KEY = "test-key-not-a-real-secret"  # the same as in conftest.py
PHONE = "+919876543210"
OVERRIDE = "+911111111111"
SHOP = "Sharma General Store"
LOGGER_NAME = "whatsapp_service"

PAYLOAD = {
    "to_e164": PHONE,
    "language": "en",
    "shop_name": SHOP,
    "order_number": "BO-1043",
    "items_display": "Parle-G Carton x10, Surf Excel 1 Kg x4",
    "qty_display": "10, 4",
    "price_display": "₹5,000, ₹3,690",
    "total_display": "₹8,690",
    "opted_in": True,
}


class Tracker:
    """Counts the database connections that are open at this moment, and records the order of events."""

    def __init__(self):
        self.open_connections = 0
        self.events: list[str] = []


class FakeAcquire:
    def __init__(self, tracker: Tracker):
        self.tracker = tracker

    async def __aenter__(self):
        self.tracker.open_connections += 1
        return object()

    async def __aexit__(self, exc_type, exc, tb):
        self.tracker.open_connections -= 1
        return False


class FakeMessageRepository:
    """The same rules as WhatsAppMessageRepository, in a dict."""

    def __init__(self, tracker: Tracker, *, fail_on: tuple[str, ...] = ()):
        self.tracker = tracker
        self.fail_on = fail_on
        self.rows: dict[uuid.UUID, dict] = {}

    def _check(self, method: str):
        self.tracker.events.append(method)
        if method in self.fail_on:
            raise ConnectionError(f"database is down ({PHONE})")

    async def get_by_outbox_id(self, outbox_id):
        self._check("get")
        return self.rows.get(outbox_id)

    async def ensure_queued(self, outbox_id, order_id):
        self._check("ensure_queued")
        row = self.rows.get(outbox_id)
        if row is None:
            self.rows[outbox_id] = {"status": "queued", "wamid": None, "error": None}
        elif row["status"] == "failed":
            row.update(status="queued", error=None)

    async def mark_sent(self, outbox_id, wamid):
        self._check("mark_sent")
        row = self.rows[outbox_id]
        row["wamid"] = wamid
        if row["status"] in ("queued", "failed"):
            row["status"] = "sent_to_api"

    async def mark_failed(self, outbox_id, error_title):
        self._check("mark_failed")
        row = self.rows[outbox_id]
        if row["status"] in ("queued", "failed"):
            row.update(status="failed", error=error_title)


class FakeClient:
    """Stands in for WhatsAppClient. It notes whether a database connection was open when the call happened."""

    def __init__(self, tracker: Tracker, outcome=None):
        self.tracker = tracker
        self.outcome = outcome if outcome is not None else SendResult(message_id="wamid.ABC")
        self.calls: list[dict] = []
        self.connections_open_during_send: list[int] = []

    async def send_template(self, **kwargs):
        self.tracker.events.append("send")
        self.calls.append(kwargs)
        self.connections_open_during_send.append(self.tracker.open_connections)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def make_row(**payload_overrides) -> OutboxRow:
    payload = {**PAYLOAD, **payload_overrides}
    payload = {k: v for k, v in payload.items() if v is not None}
    return OutboxRow(
        id=uuid.uuid4(),
        distributor_id=uuid.uuid4(),
        order_id=uuid.uuid4(),
        target="whatsapp",
        action="confirm",
        payload=payload,
        status="in_progress",
        attempts=1,
        max_attempts=8,
        created_at=datetime.now(UTC),
        last_error=None,
    )


def make_service(
    whatsapp_config, outcome=None, *, fail_on=()
) -> tuple[WhatsAppService, FakeClient, FakeMessageRepository, Tracker]:
    tracker = Tracker()
    repo = FakeMessageRepository(tracker, fail_on=fail_on)
    client = FakeClient(tracker, outcome)
    service = WhatsAppService(request_id="test-request")
    service.client = client  # type: ignore[assignment]
    service.acquire = lambda: FakeAcquire(tracker)
    service.make_message_repo = lambda conn: repo  # type: ignore[assignment,return-value]
    return service, client, repo, tracker


# ---- a good send ----


async def test_a_send_checks_then_sends_then_records_and_returns_the_wamid(whatsapp_config):
    service, client, repo, tracker = make_service(whatsapp_config)
    row = make_row()

    result = await service.send_order_confirmation(row)

    assert result == Ok("wamid.ABC")
    assert tracker.events == ["get", "ensure_queued", "send", "mark_sent"]
    assert repo.rows[row.id] == {"status": "sent_to_api", "wamid": "wamid.ABC", "error": None}


async def test_no_database_connection_is_held_while_the_gateway_is_called(whatsapp_config):
    service, client, _, tracker = make_service(whatsapp_config)
    await service.send_order_confirmation(make_row())

    assert client.connections_open_during_send == [0]
    assert tracker.open_connections == 0  # and everything borrowed was given back


async def test_the_template_call_gets_the_right_template_recipient_and_six_values(whatsapp_config):
    service, client, _, _ = make_service(whatsapp_config)
    await service.send_order_confirmation(make_row())

    (call,) = client.calls
    assert call["to"] == PHONE
    assert (call["template_name"], call["language_code"]) == ("order_cmf_bolo", "en")
    assert list(call["parameters"]) == ["items", "order_number", "price", "qty", "shop_name", "total"]
    assert call["parameters"]["total"] == "₹8,690"


async def test_hindi_orders_use_the_hindi_template(whatsapp_config):
    service, client, _, _ = make_service(whatsapp_config)
    await service.send_order_confirmation(make_row(language="hi"))
    assert (client.calls[0]["template_name"], client.calls[0]["language_code"]) == ("hi_cmf_bolo_order", "hi")


# ---- never sending twice ----


@pytest.mark.parametrize("status", ["sent_to_api", "sent", "delivered", "read"])
async def test_a_job_that_was_already_sent_is_answered_ok_without_sending_again(whatsapp_config, status):
    service, client, repo, tracker = make_service(whatsapp_config)
    row = make_row()
    repo.rows[row.id] = {"status": status, "wamid": "wamid.EARLIER", "error": None}

    result = await service.send_order_confirmation(row)

    assert result == Ok("wamid.EARLIER")
    assert client.calls == []
    assert tracker.events == ["get"]  # not even re-queued


async def test_a_retry_after_a_successful_send_does_not_send_a_second_message(whatsapp_config):
    service, client, _, _ = make_service(whatsapp_config)
    row = make_row()
    assert await service.send_order_confirmation(row) == Ok("wamid.ABC")
    assert await service.send_order_confirmation(row) == Ok("wamid.ABC")
    assert len(client.calls) == 1


async def test_a_job_that_crashed_before_sending_is_sent_on_the_next_try(whatsapp_config):
    service, client, repo, _ = make_service(whatsapp_config)
    row = make_row()
    repo.rows[row.id] = {"status": "queued", "wamid": None, "error": None}

    assert await service.send_order_confirmation(row) == Ok("wamid.ABC")
    assert len(client.calls) == 1


async def test_a_failed_job_that_an_admin_retries_is_sent_again(whatsapp_config):
    service, client, repo, _ = make_service(whatsapp_config)
    row = make_row()
    repo.rows[row.id] = {"status": "failed", "wamid": None, "error": "http_400"}

    assert await service.send_order_confirmation(row) == Ok("wamid.ABC")
    assert repo.rows[row.id]["status"] == "sent_to_api" and repo.rows[row.id]["error"] is None


# ---- the payload, the recipient and the opt-in ----


async def test_a_payload_that_is_not_valid_is_permanent_and_the_log_names_only_the_fields(whatsapp_config, caplog):
    service, client, _, _ = make_service(whatsapp_config)
    with caplog.at_level(logging.DEBUG, logger=LOGGER_NAME):
        result = await service.send_order_confirmation(make_row(total_display="", to_e164="+12"))

    assert result == Permanent("invalid_payload")
    assert client.calls == []
    assert "total_display" in caplog.text and "to_e164" in caplog.text
    assert SHOP not in caplog.text and "+12" not in caplog.text  # the bad value itself is never logged


async def test_a_shop_that_has_not_opted_in_is_permanent(whatsapp_config):
    service, client, _, _ = make_service(whatsapp_config)
    assert await service.send_order_confirmation(make_row(opted_in=False)) == Permanent("no_opt_in")
    assert client.calls == []


async def test_a_payload_without_opt_in_is_refused_because_it_defaults_to_false(whatsapp_config):
    service, client, _, _ = make_service(whatsapp_config)
    row = make_row()
    del row.payload["opted_in"]
    assert await service.send_order_confirmation(row) == Permanent("no_opt_in")


async def test_no_number_anywhere_is_permanent(whatsapp_config):
    service, client, _, _ = make_service(whatsapp_config)
    assert await service.send_order_confirmation(make_row(to_e164=None)) == Permanent("no_recipient")
    assert client.calls == []


async def test_the_demo_override_replaces_the_shops_number_and_needs_no_opt_in(whatsapp_config, monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_RECIPIENT_OVERRIDE", OVERRIDE)
    service, client, _, _ = make_service(whatsapp_config)

    result = await service.send_order_confirmation(make_row(opted_in=False))

    assert result == Ok("wamid.ABC")
    assert client.calls[0]["to"] == OVERRIDE  # never the shop's own number


async def test_the_demo_override_also_supplies_a_missing_number(whatsapp_config, monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_RECIPIENT_OVERRIDE", OVERRIDE)
    service, client, _, _ = make_service(whatsapp_config)
    assert await service.send_order_confirmation(make_row(to_e164=None)) == Ok("wamid.ABC")
    assert client.calls[0]["to"] == OVERRIDE


async def test_without_an_api_key_it_is_permanent_and_says_why(whatsapp_config, monkeypatch, caplog):
    monkeypatch.setattr(config, "WAAUTO_API_KEY", "")
    service, client, _, _ = make_service(whatsapp_config)
    with caplog.at_level(logging.DEBUG, logger=LOGGER_NAME):
        assert await service.send_order_confirmation(make_row()) == Permanent("not_configured")
    assert "WAAUTO_API_KEY is not set" in caplog.text
    assert client.calls == []


# ---- errors from the gateway ----


async def test_an_open_circuit_breaker_is_retryable_with_the_wait_time(whatsapp_config):
    service, _, repo, _ = make_service(whatsapp_config, CircuitOpen("whatsapp", 17.5))
    row = make_row()
    assert await service.send_order_confirmation(row) == Retryable("circuit_open", retry_after_s=17.5)
    assert repo.rows[row.id]["status"] == "queued"  # nothing was sent, nothing failed


async def test_a_rate_limit_is_retryable_with_the_hint(whatsapp_config):
    service, *_ = make_service(whatsapp_config, WhatsAppRateLimited(6.0))
    assert await service.send_order_confirmation(make_row()) == Retryable("rate_limited", retry_after_s=6.0)


@pytest.mark.parametrize("reason", ["timeout", "connection_error", "http_503"])
async def test_a_temporary_error_is_retryable_and_leaves_the_row_queued(whatsapp_config, reason):
    service, _, repo, _ = make_service(whatsapp_config, WhatsAppTemporaryError(reason))
    row = make_row()
    assert await service.send_order_confirmation(row) == Retryable(reason)
    assert repo.rows[row.id]["status"] == "queued"


async def test_a_permanent_refusal_is_permanent_and_is_written_on_the_row(whatsapp_config):
    service, _, repo, _ = make_service(whatsapp_config, WhatsAppPermanentError("http_400"))
    row = make_row()
    assert await service.send_order_confirmation(row) == Permanent("http_400")
    assert repo.rows[row.id] == {"status": "failed", "wamid": None, "error": "http_400"}


async def test_a_rejected_key_is_permanent_and_logs_a_clear_error_without_the_key(whatsapp_config, caplog):
    service, *_ = make_service(whatsapp_config, WhatsAppPermanentError("api_key_rejected", auth=True))
    with caplog.at_level(logging.DEBUG, logger=LOGGER_NAME):
        result = await service.send_order_confirmation(make_row())

    assert result == Permanent("api_key_rejected")
    assert "API key rejected" in caplog.text
    assert API_KEY not in caplog.text


async def test_an_unexpected_exception_is_retryable(whatsapp_config):
    service, *_ = make_service(whatsapp_config, RuntimeError("something odd"))
    assert await service.send_order_confirmation(make_row()) == Retryable("unexpected_error")


# ---- the database failing ----


@pytest.mark.parametrize("failing_call", ["get", "ensure_queued"])
async def test_a_database_failure_before_sending_is_retryable_and_nothing_is_sent(whatsapp_config, failing_call):
    service, client, _, _ = make_service(whatsapp_config, fail_on=(failing_call,))
    assert await service.send_order_confirmation(make_row()) == Retryable("database_error")
    assert client.calls == []


async def test_if_recording_fails_after_a_good_send_the_answer_is_still_ok_so_it_is_not_sent_twice(
    whatsapp_config, caplog
):
    service, client, _, _ = make_service(whatsapp_config, fail_on=("mark_sent",))
    with caplog.at_level(logging.DEBUG, logger=LOGGER_NAME):
        result = await service.send_order_confirmation(make_row())

    assert result == Ok("wamid.ABC")
    assert "Sent, but the result could not be recorded" in caplog.text


async def test_if_noting_a_permanent_failure_fails_the_answer_is_still_permanent(whatsapp_config):
    service, *_ = make_service(whatsapp_config, WhatsAppPermanentError("http_400"), fail_on=("mark_failed",))
    assert await service.send_order_confirmation(make_row()) == Permanent("http_400")


# ---- what is never logged ----


@pytest.mark.parametrize(
    "outcome",
    [
        None,
        WhatsAppTemporaryError("timeout"),
        WhatsAppRateLimited(3.0),
        WhatsAppPermanentError("http_400"),
        WhatsAppPermanentError("api_key_rejected", auth=True),
        CircuitOpen("whatsapp", 5.0),
        RuntimeError(f"boom {PHONE} {API_KEY}"),
    ],
)
async def test_the_logs_never_hold_the_number_the_key_or_the_message(whatsapp_config, caplog, outcome):
    service, *_ = make_service(whatsapp_config, outcome)
    with caplog.at_level(logging.DEBUG):
        await service.send_order_confirmation(make_row())

    for secret in (PHONE, API_KEY, SHOP, "Parle-G", "₹8,690"):
        assert secret not in caplog.text


async def test_the_first_log_line_ties_the_request_id_to_the_outbox_row(whatsapp_config, caplog):
    service, *_ = make_service(whatsapp_config)
    row = make_row()
    with caplog.at_level(logging.INFO, logger=LOGGER_NAME):
        await service.send_order_confirmation(row)

    first = caplog.records[0].getMessage()
    assert first.startswith("request_id: 'test-request'") and str(row.id) in first and "attempt: 1" in first


# ---- the handler A registers ----


async def test_handle_confirm_runs_the_service_with_the_request_id(monkeypatch):
    seen = {}

    class FakeService:
        def __init__(self, request_id):
            seen["request_id"] = request_id

        async def send_order_confirmation(self, row):
            seen["row"] = row
            return Ok("wamid.Z")

    monkeypatch.setattr(whatsapp_service, "WhatsAppService", FakeService)
    row = make_row()

    assert await handle_confirm(row, "req-1") == Ok("wamid.Z")
    assert seen == {"request_id": "req-1", "row": row}
