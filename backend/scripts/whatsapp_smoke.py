"""
Sends ONE real order confirmation through waauto, to the number in WHATSAPP_RECIPIENT_OVERRIDE.

Run it from the backend folder, with the virtualenv active and backend/.env filled in:
    python -m scripts.whatsapp_smoke        the English template
    python -m scripts.whatsapp_smoke hi     the Hindi template (the sample values stay in English)

It needs WAAUTO_API_KEY and WHATSAPP_RECIPIENT_OVERRIDE in backend/.env. It does not touch the database. It uses the
same template code and the same client as the real send, so what it shows is what the real send will do.

It checks three things that the code could not know until a real message went out:
    1. the ORDER of the six template values: read the message on the phone and see whether each value sits on the
       right line (waauto takes the values by position, not by name)
    2. where the message id sits in waauto's answer (it prints the SHAPE of the answer: keys and types, no values)
    3. that the template name and language code are accepted

It never prints the API key, the phone number or the message values. It sends a real message and may cost a little.
"""

import asyncio
import json
import sys
from typing import Any

import httpx

import config
from integrations.whatsapp_client import (
    WhatsAppClient,
    WhatsAppPermanentError,
    WhatsAppRateLimited,
    WhatsAppTemporaryError,
)
from schemas.whatsapp import OrderConfirmationPayload
from services.whatsapp_service import build_parameters, template_for


def _sample(language: str) -> OrderConfirmationPayload:
    return OrderConfirmationPayload(
        language=language,
        shop_name="Sharma General Store",
        order_number="BO-TEST",
        items_display="Parle-G Carton x10, Surf Excel 1 Kg x4",
        qty_display="10, 4",
        price_display="₹5,000, ₹3,690",
        total_display="₹8,690",
        opted_in=True,
    )


class _Recorder(httpx.AsyncHTTPTransport):
    """The real transport, plus a copy of the answer's body so its shape can be shown."""

    body: bytes | None = None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await super().handle_async_request(request)
        await response.aread()
        self.body = response.content
        return response


def _shape(value: Any) -> Any:
    """The structure of a JSON value with every value replaced by its type: keys are shown, contents are not."""
    if isinstance(value, dict):
        return {key: _shape(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_shape(value[0])] if value else []
    return type(value).__name__


async def main() -> int:
    if not config.WAAUTO_API_KEY:
        print("WAAUTO_API_KEY is not set. Put it in backend/.env (never in the code, never in chat).")
        return 2
    if not config.WHATSAPP_RECIPIENT_OVERRIDE:
        print("WHATSAPP_RECIPIENT_OVERRIDE is not set. Put your own number in backend/.env, e.g. +919XXXXXXXXX.")
        return 2

    sample = _sample(sys.argv[1] if len(sys.argv) > 1 else "en")
    template_name, language_code = template_for(sample.language)
    parameters = build_parameters(sample)
    print(f"Sending template '{template_name}' (language '{language_code}') to the override number...")
    print(f"The six values go in this order: {', '.join(parameters)}")

    recorder = _Recorder()
    client = WhatsAppClient(transport=recorder)
    try:
        result = await client.send_template(
            to=config.WHATSAPP_RECIPIENT_OVERRIDE,
            template_name=template_name,
            language_code=language_code,
            parameters=parameters,
        )
    except WhatsAppPermanentError as e:
        print(f"REFUSED (permanent): {e.reason}" + ("  <- check WAAUTO_API_KEY" if e.auth else ""))
        _print_shape(recorder)
        return 1
    except WhatsAppRateLimited as e:
        print(f"RATE LIMITED, retry after: {e.retry_after_s}")
        return 1
    except WhatsAppTemporaryError as e:
        print(f"TEMPORARY failure: {e.reason}")
        _print_shape(recorder)
        return 1

    print("ACCEPTED by the gateway.")
    print(
        f"message id found by the client: {result.message_id or 'NONE (the id is somewhere the client does not look)'}"
    )
    _print_shape(recorder)
    print("Now look at your phone: is each value on the right line? If they are mixed up, the order is wrong.")
    return 0


def _print_shape(recorder: _Recorder) -> None:
    if recorder.body is None:
        return
    try:
        body = json.loads(recorder.body)
    except ValueError:
        print("answer shape: (not JSON)")
        return
    print("answer shape (keys and types only):", json.dumps(_shape(body)))
    _print_error(body)


def _print_error(body: Any) -> None:
    """
    The error code and message of a refusal, so the cause can be read. These go to YOUR terminal only: a message can
    repeat a detail of the request, so look at it before pasting it anywhere. A good answer never reaches this.
    """
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return
    for field in ("code", "message"):
        value = error.get(field)
        if isinstance(value, str):
            print(f"error {field}: {value[:300]}")


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
