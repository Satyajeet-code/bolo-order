"""
The waauto client against a fake gateway (httpx.MockTransport): no real request is ever made.

Tests marked UNCONFIRMED pin what the client ASSUMES about waauto's API (the template request body, where the message
id sits). They pass because the client does what it was written to do, not because waauto was checked: when the real
API reference is read, they are the tests to correct.
"""

import json

import httpx
import pytest

from integrations.whatsapp_client import (
    WhatsAppClient,
    WhatsAppPermanentError,
    WhatsAppRateLimited,
    WhatsAppTemporaryError,
    get_whatsapp_breaker,
)
from utils.circuit_breaker import CircuitOpen

API_KEY = "test-key-not-a-real-secret"  # the same as in conftest.py
PHONE = "+919876543210"

PARAMETERS = {
    "shop_name": "Sharma General Store",
    "order_number": "BO-1043",
    "items": "Parle-G Carton x10",
    "qty": "10",
    "price": "₹5,000",
    "total": "₹8,690",
}


class Gateway:
    """A fake waauto. `respond` builds the answer; `requests` records what the client sent."""

    def __init__(self, respond):
        self.respond = respond
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        result = self.respond(request)
        if isinstance(result, Exception):
            raise result
        return result

    @property
    def client(self) -> WhatsAppClient:
        return WhatsAppClient(transport=httpx.MockTransport(self))


def answering(status: int, body=None, headers=None) -> Gateway:
    return Gateway(lambda request: httpx.Response(status, json=body if body is not None else {}, headers=headers))


async def send(client: WhatsAppClient):
    return await client.send_template(
        to=PHONE, template_name="order_cmf_bolo", language_code="en", parameters=PARAMETERS
    )


# ---- a good send ----


async def test_a_send_posts_to_the_gateway_with_the_key_in_the_header(whatsapp_config):
    gateway = answering(200, {"data": {"id": "wamid.ABC"}})
    result = await send(gateway.client)

    assert result.message_id == "wamid.ABC"
    (request,) = gateway.requests
    assert request.method == "POST"
    assert str(request.url) == "https://gateway.test/api/v1/messages"
    assert request.headers["Authorization"] == f"Bearer {API_KEY}"


async def test_the_template_request_body_has_waautos_shape(whatsapp_config):
    """The shape of waauto's own curl examples: a plain-string language and a flat positional `params` list."""
    gateway = answering(200, {"data": {"id": "wamid.ABC"}})
    await send(gateway.client)

    body = json.loads(gateway.requests[0].content)
    assert body == {
        "to": PHONE,
        "type": "template",
        "template": {
            "name": "order_cmf_bolo",
            "language": "en",
            "params": list(PARAMETERS.values()),  # by position: no names are sent
        },
    }


@pytest.mark.parametrize(
    "body, expected",
    [
        ({"data": {"id": "wamid.1"}}, "wamid.1"),
        ({"data": {"message_id": "wamid.2"}}, "wamid.2"),
        ({"id": "wamid.3"}, "wamid.3"),
        ({"message_id": "wamid.4"}, "wamid.4"),
        ({"messages": [{"id": "wamid.5"}]}, "wamid.5"),
        ({"data": {}}, None),
        ({"messages": []}, None),
        ({"data": {"id": ""}}, None),
        ({"data": {"id": 12345}}, None),
        ([], None),
    ],
)
async def test_UNCONFIRMED_where_the_message_id_is_looked_for(whatsapp_config, body, expected):
    result = await send(answering(200, body).client)
    assert result.message_id == expected


async def test_an_answer_that_is_not_json_is_still_a_successful_send(whatsapp_config):
    gateway = Gateway(lambda request: httpx.Response(200, text="OK"))
    assert (await send(gateway.client)).message_id is None


# ---- the three kinds of failure ----


@pytest.mark.parametrize("status", [500, 502, 503, 504, 408])
async def test_a_server_error_or_a_request_timeout_status_is_temporary(whatsapp_config, status):
    with pytest.raises(WhatsAppTemporaryError) as info:
        await send(answering(status).client)
    assert info.value.reason == f"http_{status}"


@pytest.mark.parametrize(
    "exception, reason",
    [
        (httpx.ReadTimeout("slow"), "timeout"),
        (httpx.ConnectTimeout("slow"), "timeout"),
        (httpx.ConnectError("refused"), "connection_error"),
        (httpx.ReadError("reset"), "connection_error"),
    ],
)
async def test_a_timeout_or_a_connection_error_is_temporary(whatsapp_config, exception, reason):
    with pytest.raises(WhatsAppTemporaryError) as info:
        await send(Gateway(lambda request: exception).client)
    assert info.value.reason == reason


async def test_a_rate_limit_carries_the_retry_after_hint(whatsapp_config):
    with pytest.raises(WhatsAppRateLimited) as info:
        await send(answering(429, headers={"Retry-After": "12"}).client)
    assert info.value.retry_after_s == 12.0


@pytest.mark.parametrize("headers", [None, {"Retry-After": "soon"}])
async def test_a_rate_limit_without_a_usable_hint_has_none(whatsapp_config, headers):
    with pytest.raises(WhatsAppRateLimited) as info:
        await send(answering(429, headers=headers).client)
    assert info.value.retry_after_s is None


@pytest.mark.parametrize("status", [401, 403])
async def test_a_rejected_key_is_permanent_and_flagged_as_an_auth_problem(whatsapp_config, status):
    with pytest.raises(WhatsAppPermanentError) as info:
        await send(answering(status).client)
    assert info.value.auth is True and info.value.reason == "api_key_rejected"


def meta_error(code: int, text: str = "Something Meta said") -> dict:
    """The answer waauto gave for a Meta refusal (seen on a real send): HTTP 502 and this body."""
    return {"error": {"code": "meta_error", "message": f"Meta API error: (#{code}) {text}"}}


@pytest.mark.parametrize(
    "code", [100, 131008, 131009, 131026, 131030, 131031, 131047, 131050, 130403, 132000, 132001, 190, 368]
)
async def test_a_meta_refusal_that_cannot_be_fixed_by_retrying_is_permanent_even_though_waauto_says_502(
    whatsapp_config, code
):
    gateway = answering(502, meta_error(code))
    with pytest.raises(WhatsAppPermanentError) as info:
        await send(gateway.client)
    assert info.value.reason == f"meta_{code}"
    assert get_whatsapp_breaker().state() == "closed"  # the gateway answered, so it is up


async def test_the_real_recipient_not_allowed_answer_is_permanent(whatsapp_config):
    """The exact answer seen on the first real send: Meta 131030, the recipient is not on the test number's list."""
    gateway = answering(502, meta_error(131030, "Recipient phone number not in allowed list"))
    with pytest.raises(WhatsAppPermanentError) as info:
        await send(gateway.client)
    assert info.value.reason == "meta_131030" and info.value.auth is False


async def test_an_expired_meta_token_is_flagged_as_an_auth_problem(whatsapp_config):
    with pytest.raises(WhatsAppPermanentError) as info:
        await send(answering(502, meta_error(190)).client)
    assert info.value.auth is True


@pytest.mark.parametrize("code, hint", [(4, None), (80007, None), (130429, None), (131056, 6.0)])
async def test_a_meta_rate_limit_is_retryable_with_the_hint_and_does_not_open_the_breaker(whatsapp_config, code, hint):
    with pytest.raises(WhatsAppRateLimited) as info:
        await send(answering(502, meta_error(code)).client)
    assert info.value.retry_after_s == hint


@pytest.mark.parametrize("code", [2, 131000, 131016, 131057, 133004])
async def test_a_temporary_meta_problem_is_retryable_and_counts_towards_the_breaker(whatsapp_config, code):
    gateway = answering(502, meta_error(code))
    for _ in range(5):
        with pytest.raises(WhatsAppTemporaryError) as info:
            await send(gateway.client)
        assert info.value.reason == f"meta_{code}"
    assert get_whatsapp_breaker().state() == "open"


@pytest.mark.parametrize(
    "body",
    [
        meta_error(999999),  # a Meta number that is not on the list
        {"error": {"code": "meta_error", "message": "Meta API error: no number in this one"}},
        {"error": {"code": "something_else", "message": "Meta API error: (#131030) not from Meta"}},
        {"error": "plain text"},
        {"error": {"code": "meta_error"}},
        ["not", "an", "object"],
    ],
)
async def test_an_error_answer_that_is_not_understood_falls_back_to_the_http_status(whatsapp_config, body):
    with pytest.raises(WhatsAppTemporaryError) as info:
        await send(answering(502, body).client)
    assert info.value.reason == "http_502"


async def test_a_502_that_is_not_json_is_temporary(whatsapp_config):
    gateway = Gateway(lambda request: httpx.Response(502, text="<html>Bad Gateway</html>"))
    with pytest.raises(WhatsAppTemporaryError):
        await send(gateway.client)


async def test_a_meta_refusal_never_leaks_its_text_into_the_error(whatsapp_config):
    leaky = meta_error(131030, f"Recipient {PHONE} not in allowed list, key {API_KEY}")
    with pytest.raises(WhatsAppPermanentError) as info:
        await send(answering(502, leaky).client)
    text = f"{info.value!s} {info.value!r} {info.value.reason}"
    assert PHONE not in text and API_KEY not in text and "allowed list" not in text


@pytest.mark.parametrize("status", [400, 404, 422, 302])
async def test_UNCONFIRMED_any_other_refusal_is_permanent(whatsapp_config, status):
    with pytest.raises(WhatsAppPermanentError) as info:
        await send(answering(status).client)
    assert info.value.auth is False and info.value.reason == f"http_{status}"


async def test_without_an_api_key_nothing_is_sent(monkeypatch, whatsapp_config):
    import config

    monkeypatch.setattr(config, "WAAUTO_API_KEY", "")
    gateway = answering(200, {"data": {"id": "wamid.X"}})
    with pytest.raises(WhatsAppPermanentError) as info:
        await send(gateway.client)
    assert info.value.reason == "not_configured" and gateway.requests == []


# ---- nothing secret in an error ----


@pytest.mark.parametrize("status", [400, 401, 429, 500])
async def test_an_error_never_repeats_the_key_the_number_or_the_response_body(whatsapp_config, status):
    leaky = {"error": f"bad number {PHONE} for key {API_KEY}", "echo": PARAMETERS["shop_name"]}
    with pytest.raises(Exception) as info:
        await send(answering(status, leaky).client)
    text = f"{info.value!s} {info.value!r}"
    for secret in (API_KEY, PHONE, PARAMETERS["shop_name"]):
        assert secret not in text


# ---- the circuit breaker ----


async def test_five_server_errors_in_a_row_open_the_breaker_and_the_sixth_call_is_not_made(whatsapp_config):
    gateway = answering(503)
    for _ in range(5):
        with pytest.raises(WhatsAppTemporaryError):
            await send(gateway.client)
    assert get_whatsapp_breaker().state() == "open"

    with pytest.raises(CircuitOpen):
        await send(gateway.client)
    assert len(gateway.requests) == 5  # the sixth never left the machine


@pytest.mark.parametrize("status", [400, 401, 429])
async def test_refusals_and_rate_limits_never_open_the_breaker_because_the_gateway_answered(whatsapp_config, status):
    gateway = answering(status)
    for _ in range(10):
        with pytest.raises((WhatsAppPermanentError, WhatsAppRateLimited)):
            await send(gateway.client)
    assert get_whatsapp_breaker().state() == "closed"
    assert len(gateway.requests) == 10


async def test_timeouts_count_towards_the_breaker(whatsapp_config):
    gateway = Gateway(lambda request: httpx.ReadTimeout("slow"))
    for _ in range(5):
        with pytest.raises(WhatsAppTemporaryError):
            await send(gateway.client)
    assert get_whatsapp_breaker().state() == "open"


async def test_a_success_resets_the_run_of_failures(whatsapp_config):
    statuses = iter([503, 503, 503, 503, 200, 503, 503, 503, 503])
    gateway = Gateway(lambda request: httpx.Response(next(statuses), json={"data": {"id": "wamid.1"}}))
    for _ in range(9):
        try:
            await send(gateway.client)
        except WhatsAppTemporaryError:
            pass
    assert get_whatsapp_breaker().state() == "closed"  # four failures, a success, four more: never five in a row


def test_the_breaker_is_the_shared_one_named_whatsapp(whatsapp_config):
    assert get_whatsapp_breaker() is get_whatsapp_breaker()
    assert get_whatsapp_breaker().name == "whatsapp"
