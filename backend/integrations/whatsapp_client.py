"""
Client of the waauto gateway (https://waauto.qd.je), which sends WhatsApp messages over Meta's WhatsApp Business
Platform. This is the ONLY file that knows what waauto's API looks like: the service above it works with the three
exceptions below and nothing else, so changing the provider means changing this file.

What it does: one HTTPS request per message, with a timeout, inside the circuit breaker 'whatsapp'.

What it never does: log. It raises, and the service logs (ids only). The API key, the phone number and the message
values never appear in a log line or an exception text.

How errors are told apart (the breaker counts only the first kind):
    WhatsAppTemporaryError   a timeout, a connection error or an HTTP 5xx/408: worth trying again, and a sign that
                             the gateway may be down
    WhatsAppRateLimited      HTTP 429: try again after a while, the gateway is up
    WhatsAppPermanentError   any other refusal (a bad request, a rejected key, a missing template): trying again
                             cannot help, and the gateway is up

Known from waauto's own examples: the request body of a template message (_template_body).
Known from a real answer: a Meta refusal comes back as HTTP 502 with {"error": {"code": "meta_error", "message":
"Meta API error: (#131030) ..."}}. The Meta number is read out and classified (see _META_* below).
UNCONFIRMED until a message has been accepted and the answer seen:
    * where the message id sits in the answer (_message_id)
    * what waauto answers for its own errors (a bad request, a missing template), which are not Meta's
    * the language code of each template (their examples show "en" even for the Hindi one, which may be a typo)
Each one is isolated in a single function, and the tests that pin them are marked, so the fix is one place.
"""

import re
from dataclasses import dataclass
from typing import Any

import httpx

import config
from utils.circuit_breaker import CircuitBreaker, get_breaker

BREAKER_NAME = "whatsapp"


class WhatsAppTemporaryError(Exception):
    """Worth trying again, and counted by the circuit breaker."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class WhatsAppRateLimited(Exception):
    """HTTP 429. Not counted by the circuit breaker: the gateway answered."""

    def __init__(self, retry_after_s: float | None = None):
        self.retry_after_s = retry_after_s
        super().__init__("rate_limited")


class WhatsAppPermanentError(Exception):
    """Trying again cannot help. `auth` is True when the gateway rejected the API key."""

    def __init__(self, reason: str, *, auth: bool = False):
        self.reason = reason
        self.auth = auth
        super().__init__(reason)


@dataclass(frozen=True)
class SendResult:
    message_id: str | None  # WhatsApp's id of the message (the wamid), when the answer carried one


def get_whatsapp_breaker() -> CircuitBreaker:
    """The shared breaker of this gateway. A rate limit or a refusal means the gateway answered, so neither counts."""
    return get_breaker(
        BREAKER_NAME,
        failure_threshold=5,
        reset_timeout_s=30.0,
        ignored=(WhatsAppRateLimited, WhatsAppPermanentError),
    )


class WhatsAppClient:
    """
    Sends template messages through waauto.

    Args:
        transport: only for tests (httpx.MockTransport), so no real request is made.
    """

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None):
        self._transport = transport

    async def send_template(
        self, *, to: str, template_name: str, language_code: str, parameters: dict[str, str]
    ) -> SendResult:
        """
        Sends one template message.

        Args:
            to: the recipient, in international form (+countrycode...)
            template_name: the approved template
            language_code: the language the template was approved in (it must match exactly)
            parameters: the named parameters of the body, in the template's order

        Raises:
            WhatsAppTemporaryError, WhatsAppRateLimited, WhatsAppPermanentError
            CircuitOpen (utils.circuit_breaker): the breaker is open, nothing was sent
        """
        if not config.WAAUTO_API_KEY:
            raise WhatsAppPermanentError("not_configured")

        async with get_whatsapp_breaker():
            response = await self._post(_template_body(to, template_name, language_code, parameters))
            _raise_for_status(response)
        return SendResult(message_id=_message_id(response))

    async def _post(self, body: dict[str, Any]) -> httpx.Response:
        try:
            async with httpx.AsyncClient(timeout=config.WHATSAPP_TIMEOUT_SECONDS, transport=self._transport) as http:
                return await http.post(
                    f"{config.WAAUTO_BASE_URL.rstrip('/')}/messages",
                    json=body,
                    headers={"Authorization": f"Bearer {config.WAAUTO_API_KEY}"},
                )
        except httpx.TimeoutException:
            raise WhatsAppTemporaryError("timeout") from None
        except httpx.TransportError:
            raise WhatsAppTemporaryError("connection_error") from None


def _template_body(to: str, template_name: str, language_code: str, parameters: dict[str, str]) -> dict[str, Any]:
    """
    A template message, in the shape of waauto's own examples: `language` is a plain string and the values go in a flat
    `params` list BY POSITION (the n-th value fills the n-th variable of the template). waauto does not take the
    parameter names, so the ORDER of `parameters` must be the order of the template's variables
    (services/whatsapp_service.py: TEMPLATE_PARAMETER_NAMES). That order was checked on a real message.
    """
    return {
        "to": to,
        "type": "template",
        "template": {
            "name": template_name,
            "language": language_code,
            "params": list(parameters.values()),
        },
    }


def _message_id(response: httpx.Response) -> str | None:
    """UNCONFIRMED: where the id sits. It tries the places a gateway like this usually puts it, and gives up quietly."""
    try:
        body = response.json()
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    data = body.get("data")
    candidates = [
        data.get("id") if isinstance(data, dict) else None,
        data.get("message_id") if isinstance(data, dict) else None,
        body.get("id"),
        body.get("message_id"),
    ]
    messages = body.get("messages")
    if isinstance(messages, list) and messages and isinstance(messages[0], dict):
        candidates.append(messages[0].get("id"))
    for candidate in candidates:
        if isinstance(candidate, str) and candidate:
            return candidate
    return None


# What Meta's own error numbers mean, as waauto passes them on (waauto answers HTTP 502 for all of them, with
# {"error": {"code": "meta_error", "message": "Meta API error: (#131030) ..."}}). Checked against Meta's error-code
# list in the TEAM-B brief; a code that is not listed falls through to the HTTP status below.
_META_PERMANENT = frozenset(
    {100, 131008, 131009, 131026, 131030, 131031, 131047, 131050, 130403, 132000, 132001, 132012, 132015, 132016}
    | {190, 368}
)  # 131030: the recipient is not on the allowed list of a test number. 131031: the account is locked.
_META_RATE_LIMITED = {4: None, 80007: None, 130429: None, 131056: 6.0}  # Meta code -> seconds to wait, if known
_META_TEMPORARY = frozenset({2, 131000, 131016, 131057, 133004})
_META_CODE_IN_MESSAGE = re.compile(r"\(#(\d{1,7})\)")


def _meta_error_code(response: httpx.Response) -> int | None:
    """
    Meta's error number out of waauto's error answer, or None. Only the number is taken: the text around it is
    never kept, because Meta's wording can repeat details of the request.
    """
    try:
        body = response.json()
    except ValueError:
        return None
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict) or error.get("code") != "meta_error":
        return None
    message = error.get("message")
    match = _META_CODE_IN_MESSAGE.search(message) if isinstance(message, str) else None
    return int(match.group(1)) if match else None


def _raise_for_meta_code(code: int) -> None:
    """Raises the right error for a Meta error number that we know, and returns for one that we do not."""
    if code in _META_PERMANENT:
        raise WhatsAppPermanentError(f"meta_{code}", auth=code == 190)  # 190: the Meta access token has expired
    if code in _META_RATE_LIMITED:
        raise WhatsAppRateLimited(_META_RATE_LIMITED[code])
    if code in _META_TEMPORARY:
        raise WhatsAppTemporaryError(f"meta_{code}")


def _raise_for_status(response: httpx.Response) -> None:
    """
    Turns an answer into one of the three errors. A Meta error number that we know wins over the HTTP status, because
    waauto answers 502 even when retrying can never help. The body is otherwise never read into an error text.
    """
    status = response.status_code
    if 200 <= status < 300:
        return
    meta_code = _meta_error_code(response)
    if meta_code is not None:
        _raise_for_meta_code(meta_code)
    if status == 429:
        raise WhatsAppRateLimited(_retry_after(response))
    if status in (401, 403):
        raise WhatsAppPermanentError("api_key_rejected", auth=True)
    if status == 408 or status >= 500:
        raise WhatsAppTemporaryError(f"http_{status}")
    raise WhatsAppPermanentError(f"http_{status}")


def _retry_after(response: httpx.Response) -> float | None:
    try:
        return max(0.0, float(response.headers["Retry-After"]))
    except (KeyError, ValueError):
        return None
