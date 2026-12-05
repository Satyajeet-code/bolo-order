"""
WhatsApp order confirmation.

A's outbox dispatcher calls handle_confirm(row, request_id) for a job with target 'whatsapp' and action 'confirm'. It
answers Ok, Retryable or Permanent, and the dispatcher decides what that means (see services/outbox/types.py).

The send is three short steps, and NO database connection is held while the gateway is called:
    1. look at whatsapp_messages: a job that was already sent is answered Ok without sending again (the gateway has no
       idempotency key, so this row is the only protection against a second message when a job is retried). Otherwise
       the row is created as 'queued'. The connection is released.
    2. send, inside the circuit breaker 'whatsapp' (integrations/whatsapp_client.py).
    3. borrow a connection again and record the result.

One risk is accepted: a send that succeeded but whose answer never arrived (a timeout) looks like a failure, so a retry
can send a second message. The row cannot tell, because the id is only known from the answer.

Never logged: the API key, the retailer's phone number and the message text. Logged: the outbox id, the attempt, the
WhatsApp message id and our own short reasons ('http_400', 'timeout').
"""

import re
from collections.abc import Callable
from typing import Any

import asyncpg
from pydantic import ValidationError

import config
from database import db
from integrations.whatsapp_client import (
    SendResult,
    WhatsAppClient,
    WhatsAppPermanentError,
    WhatsAppRateLimited,
    WhatsAppTemporaryError,
)
from repository.whatsapp_message_repository import WhatsAppMessageRepository
from schemas.whatsapp import OrderConfirmationPayload
from services.outbox.types import HandlerResult, Ok, OutboxRow, Permanent, Retryable
from utils.circuit_breaker import CircuitOpen
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

# The statuses that mean the gateway has taken the message: it must never be sent again.
SENT_STATUSES = ("sent_to_api", "sent", "delivered", "read")
# The six values of both templates, in the order waauto fills the template's variables (it takes them by POSITION, not
# by name). This is NOT the order of the lines in the message: it was read off a real message sent on 6 Dec 2026, and
# it is the order of waauto's own example. Do not "tidy" it into the order of the body.
TEMPLATE_PARAMETER_NAMES = ("items", "order_number", "price", "qty", "shop_name", "total")
MAX_PARAMETER_LENGTH = 600

_WHITESPACE = re.compile(r"\s+")


def clean_parameter(value: str) -> str:
    """
    A template value as WhatsApp accepts it. A value may not hold a new line, a tab or a run of spaces, so every run
    of white space becomes one space. A value may not be empty either, and a very long one is cut.
    """
    cleaned = _WHITESPACE.sub(" ", value).strip()
    if len(cleaned) > MAX_PARAMETER_LENGTH:
        cleaned = cleaned[: MAX_PARAMETER_LENGTH - 3] + "..."
    return cleaned or "-"


def template_for(language: str) -> tuple[str, str]:
    """The (template name, language code) for the language. Hindi gets the Hindi template, anything else English."""
    if language.strip().lower().startswith("hi"):
        return config.WHATSAPP_TEMPLATE_NAME_HI, config.WHATSAPP_LANGUAGE_CODE_HI
    return config.WHATSAPP_TEMPLATE_NAME_EN, config.WHATSAPP_LANGUAGE_CODE_EN


def build_parameters(payload: OrderConfirmationPayload) -> dict[str, str]:
    """The six template values, cleaned, in the template's order."""
    values = {
        "shop_name": payload.shop_name,
        "order_number": payload.order_number,
        "items": payload.items_display,
        "qty": payload.qty_display,
        "price": payload.price_display,
        "total": payload.total_display,
    }
    return {name: clean_parameter(values[name]) for name in TEMPLATE_PARAMETER_NAMES}


async def handle_confirm(row: OutboxRow, request_id: str) -> HandlerResult:
    """The outbox handler. A registers it: register_handler("whatsapp", "confirm", handle_confirm)."""
    return await WhatsAppService(request_id).send_order_confirmation(row)


class WhatsAppService:
    """
    Service for the WhatsApp order confirmation. Background code: it has no request connection, so it borrows one
    for each short read or write.

    Attributes:
        request_id: Unique identifier of this job's run, for the logs
        client: the gateway client (tests put a fake here)
        acquire: how a connection is borrowed, `async with self.acquire() as conn` (tests put a fake here)
        make_message_repo: builds the message repository for a connection (tests put a fake here)
    """

    def __init__(self, request_id: str):
        """
        Initialize the WhatsApp Service.

        Args:
            request_id: Unique request identifier of the job's run
        """
        self.request_id = request_id
        self.client = WhatsAppClient()
        self.acquire: Callable[[], Any] = db.acquire
        self.make_message_repo: Callable[[asyncpg.Connection], WhatsAppMessageRepository] = lambda conn: (
            WhatsAppMessageRepository(request_id=request_id, conn=conn)
        )

        logger.debug("request_id: '%s' WhatsAppService initialized", self.request_id)

    async def send_order_confirmation(self, row: OutboxRow) -> HandlerResult:
        """
        Sends the order confirmation of one outbox job.

        Returns:
            Ok(wamid) when the gateway took the message (or already had it), Retryable for a problem that may go
            away, Permanent for one that will not.
        """
        # The first line of a worker job: it ties this request id to the outbox row.
        logger.info(
            "request_id: '%s' WhatsApp confirmation (outbox_id: %s, attempt: %s)", self.request_id, row.id, row.attempts
        )

        try:
            payload = OrderConfirmationPayload.model_validate(row.payload)
        except ValidationError as e:
            # Only the names of the bad fields: the error text repeats the values (a phone number, a shop name).
            fields = sorted({str(err["loc"][0]) for err in e.errors() if err["loc"]})
            logger.error(
                "request_id: '%s' The payload is not valid (outbox_id: %s, fields: %s)", self.request_id, row.id, fields
            )
            return Permanent("invalid_payload")

        override = config.WHATSAPP_RECIPIENT_OVERRIDE
        recipient = override or payload.to_e164
        if not recipient:
            logger.error("request_id: '%s' No recipient number (outbox_id: %s)", self.request_id, row.id)
            return Permanent("no_recipient")
        # The override is the developers' own number for the demo, so the shop's consent does not apply to it.
        if not override and not payload.opted_in:
            logger.warning("request_id: '%s' The shop has not opted in (outbox_id: %s)", self.request_id, row.id)
            return Permanent("no_opt_in")
        if not config.WAAUTO_API_KEY:
            logger.error("request_id: '%s' WhatsApp is not configured (WAAUTO_API_KEY is not set)", self.request_id)
            return Permanent("not_configured")

        # Step 1: has it been sent already? If not, make the row.
        try:
            async with self.acquire() as conn:
                repo = self.make_message_repo(conn)
                existing = await repo.get_by_outbox_id(row.id)
                if existing is not None and existing["status"] in SENT_STATUSES:
                    logger.info(
                        "request_id: '%s' Already sent, not sending again (outbox_id: %s, wamid: %s)",
                        self.request_id,
                        row.id,
                        existing["wamid"],
                    )
                    return Ok(existing["wamid"])
                await repo.ensure_queued(row.id, row.order_id)
        except Exception as e:
            logger.error(
                "request_id: '%s' Could not read or write the message row (outbox_id: %s)",
                self.request_id,
                row.id,
                exc_info=safe_exc_info(e),
            )
            return Retryable("database_error")  # nothing was sent, so trying again is safe

        # Step 2: send. No connection is held here.
        template_name, language_code = template_for(payload.language)
        try:
            result = await self.client.send_template(
                to=recipient,
                template_name=template_name,
                language_code=language_code,
                parameters=build_parameters(payload),
            )
        except CircuitOpen as e:
            logger.warning("request_id: '%s' WhatsApp circuit breaker is open (outbox_id: %s)", self.request_id, row.id)
            return Retryable("circuit_open", retry_after_s=e.retry_in_s)
        except WhatsAppRateLimited as e:
            logger.warning("request_id: '%s' WhatsApp rate limit (outbox_id: %s)", self.request_id, row.id)
            return Retryable("rate_limited", retry_after_s=e.retry_after_s)
        except WhatsAppTemporaryError as e:
            logger.warning(
                "request_id: '%s' WhatsApp send failed, will retry: %s (outbox_id: %s)",
                self.request_id,
                e.reason,
                row.id,
            )
            return Retryable(e.reason)
        except WhatsAppPermanentError as e:
            if e.auth:
                logger.error(
                    "request_id: '%s' WhatsApp API key rejected or token expired: check WAAUTO_API_KEY and the "
                    "Meta token behind it (outbox_id: %s)",
                    self.request_id,
                    row.id,
                )
            else:
                logger.error(
                    "request_id: '%s' WhatsApp refused the message: %s (outbox_id: %s)",
                    self.request_id,
                    e.reason,
                    row.id,
                )
            await self._record_failure(row.id, e.reason)
            return Permanent(e.reason)
        except Exception as e:
            logger.error(
                "request_id: '%s' Unexpected error while sending (outbox_id: %s)",
                self.request_id,
                row.id,
                exc_info=safe_exc_info(e),
            )
            return Retryable("unexpected_error")

        # Step 3: record the result.
        return await self._record_sent(row.id, result)

    async def _record_sent(self, outbox_id: Any, result: SendResult) -> HandlerResult:
        try:
            async with self.acquire() as conn:
                await self.make_message_repo(conn).mark_sent(outbox_id, result.message_id)
        except Exception as e:
            # The message HAS gone out. Answering Retryable would send it a second time, so the answer stays Ok.
            logger.error(
                "request_id: '%s' Sent, but the result could not be recorded (outbox_id: %s, wamid: %s)",
                self.request_id,
                outbox_id,
                result.message_id,
                exc_info=safe_exc_info(e),
            )
            return Ok(result.message_id)
        logger.info(
            "request_id: '%s' WhatsApp message accepted (outbox_id: %s, wamid: %s)",
            self.request_id,
            outbox_id,
            result.message_id,
        )
        return Ok(result.message_id)

    async def _record_failure(self, outbox_id: Any, reason: str) -> None:
        """Notes a permanent failure on the message row. If even that fails the job is still dead-lettered."""
        try:
            async with self.acquire() as conn:
                await self.make_message_repo(conn).mark_failed(outbox_id, reason)
        except Exception as e:
            logger.error(
                "request_id: '%s' Could not record the failure (outbox_id: %s)",
                self.request_id,
                outbox_id,
                exc_info=safe_exc_info(e),
            )
