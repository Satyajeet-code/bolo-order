"""
Connector Hub Integration Module

The backend's end of the Bolo Connector: the script on the Windows PC that runs TallyPrime. The connector dials OUT to
/ws/connector and stays connected; the backend sends it one Tally request at a time over that connection and gets
Tally's raw answer back. Tally's port 9000 has no password and is never opened to a network.

Facts that shape the design:
- Tally serves one request at a time, so the hub does too: a lock lets one request be in flight.
- Cloud Run cuts a websocket at its request timeout (60 minutes at most) and may route a new one to another instance,
  so the connector reconnects by itself and the service runs with max-instances=1 (docs/PLAN.md 6.4). A request made
  while the connector is away fails at once with TallyUnavailableError (the Tally circuit breaker counts it).
- One connector at a time: a new connection replaces the old one (the old one may be a dead connection that Cloud Run
  or the network has not closed yet).
- Nothing in a message is logged: it holds order contents and shop names. Only ids, sizes and timings are.

The hub is one object for the whole process (connector_hub at the bottom), because the connector's websocket and a
tool's call run in different tasks.
"""

import asyncio
import base64
import binascii
import uuid
from dataclasses import dataclass

from fastapi import WebSocket
from pydantic import ValidationError

from schemas.connector import ConnectorRequest, ConnectorResponse
from utils.errors import TallyUnavailableError
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

# How much longer than Tally's own timeout the backend waits: the connector's timeout fires first and says why.
ANSWER_MARGIN_SECONDS = 5
REPLACED_CLOSE_CODE = 4000


@dataclass
class TallyAnswer:
    """What Tally answered, as the connector relayed it."""

    status: int
    content: bytes  # the raw bytes: the caller decodes them (UTF-8, or UTF-16 with a byte-order mark)


class ConnectorHub:
    """
    Holds the connected connector and sends Tally requests through it.

    Attributes:
        connected: True while a connector is attached
    """

    def __init__(self):
        self._websocket: WebSocket | None = None
        self._waiting: dict[str, asyncio.Future[ConnectorResponse]] = {}
        self._one_at_a_time = asyncio.Lock()

    @property
    def connected(self) -> bool:
        return self._websocket is not None

    # ------------------------------------------------------------ the connector's side

    async def serve(self, websocket: WebSocket, request_id: str) -> None:
        """
        Attach an accepted connector websocket and read its answers until it disconnects.

        Args:
            websocket: The accepted connection (the caller has already checked the device key)
            request_id: Unique identifier of this connection, for the log lines
        """
        previous = self._websocket
        self._websocket = websocket
        if previous is not None:
            logger.warning("request_id: '%s' A new connector replaced the old connection", request_id)
            self._fail_waiting("The Tally connector reconnected")
            await self._close_quietly(previous, REPLACED_CLOSE_CODE)
        try:
            while True:
                self._receive(await websocket.receive_text(), request_id)
        finally:
            if self._websocket is websocket:
                self._websocket = None
                self._fail_waiting("The Tally connector disconnected")

    def _receive(self, text: str, request_id: str) -> None:
        try:
            response = ConnectorResponse.model_validate_json(text)
        except ValidationError:
            logger.warning(
                "request_id: '%s' The connector sent a message that is not understood (size: %d)", request_id, len(text)
            )
            return
        waiting = self._waiting.get(response.id)
        if waiting is None or waiting.done():
            # Late: the request has already timed out. Nothing to do.
            logger.info("request_id: '%s' The connector answered a request that is no longer waiting", request_id)
            return
        waiting.set_result(response)

    def _fail_waiting(self, reason: str) -> None:
        for waiting in self._waiting.values():
            if not waiting.done():
                waiting.set_exception(TallyUnavailableError(reason))

    @staticmethod
    async def _close_quietly(websocket: WebSocket, code: int) -> None:
        try:
            await websocket.close(code=code)
        except RuntimeError:
            pass  # already closed

    # ------------------------------------------------------------ the backend's side

    async def request(self, method: str, body: str | None, timeout_s: float, request_id: str) -> TallyAnswer:
        """
        Send one request to Tally through the connector and wait for the answer.

        Args:
            method: "GET" (is the server up?) or "POST" (an XML request)
            body: The XML text for a POST, None for a GET
            timeout_s: How long Tally itself may take; the backend waits a few seconds longer
            request_id: Unique request identifier, for the log lines

        Returns:
            Tally's HTTP status and raw answer.

        Raises:
            TallyUnavailableError: no connector is attached, it did not answer in time, it could not reach Tally, or the
                connection broke. After a timeout the request may still have reached Tally: look an order up before
                sending it again (TallyIntegration already does).
        """
        async with self._one_at_a_time:
            websocket = self._websocket
            if websocket is None:
                logger.warning("request_id: '%s' No Tally connector is connected", request_id)
                raise TallyUnavailableError("The Tally connector is not connected")

            message_id = str(uuid.uuid4())
            waiting: asyncio.Future[ConnectorResponse] = asyncio.get_running_loop().create_future()
            self._waiting[message_id] = waiting
            try:
                message = ConnectorRequest(id=message_id, method=method, body=body, timeout_s=timeout_s)
                await websocket.send_text(message.model_dump_json())
                response = await asyncio.wait_for(waiting, timeout=timeout_s + ANSWER_MARGIN_SECONDS)
            except TimeoutError as error:
                logger.warning("request_id: '%s' The Tally connector did not answer in time", request_id)
                raise TallyUnavailableError("The Tally connector did not answer in time") from error
            except TallyUnavailableError:
                raise  # the connector went away while we waited (set by _fail_waiting)
            except Exception as error:  # the websocket broke while sending
                logger.warning(
                    "request_id: '%s' Sending to the Tally connector failed", request_id, exc_info=safe_exc_info(error)
                )
                raise TallyUnavailableError("The Tally connector connection is broken") from error
            finally:
                self._waiting.pop(message_id, None)

        return self._answer_of(response, request_id)

    @staticmethod
    def _answer_of(response: ConnectorResponse, request_id: str) -> TallyAnswer:
        if response.error is not None or response.status is None or response.body_b64 is None:
            logger.warning(
                "request_id: '%s' The Tally connector reported an error (code: %s)", request_id, response.error
            )
            raise TallyUnavailableError("The Tally connector could not get an answer from Tally")
        try:
            content = base64.b64decode(response.body_b64, validate=True)
        except binascii.Error as error:
            raise TallyUnavailableError("The Tally connector sent an answer that cannot be read") from error
        return TallyAnswer(status=response.status, content=content)


# The one hub of the process: the connector's websocket and the tools' calls meet here.
connector_hub = ConnectorHub()
