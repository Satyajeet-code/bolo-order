"""
Connector Service

One connection of the Bolo Connector (the script on the Windows PC that runs Tally): checks the device key, then hands
the websocket to the hub, which keeps it until it closes.

The key is a secret: it is compared in constant time and never logged. The logs say only whether it was right.
"""

import hmac
import time

from fastapi import WebSocket, WebSocketDisconnect

import config
from integrations.connector_hub import ConnectorHub, connector_hub
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


class ConnectorService:
    """
    Service for one connector connection (route -> ConnectorController -> ConnectorService).

    Attributes:
        request_id: Unique identifier for tracking the connection across log lines
        hub: The hub that sends Tally requests through the connected connector
    """

    def __init__(self, request_id: str, hub: ConnectorHub | None = None):
        """
        Args:
            request_id: Unique request identifier
            hub: The hub to attach to (tests pass their own; the default is the one of the process)
        """
        self.request_id = request_id
        self.hub = hub or connector_hub

    @staticmethod
    def is_configured() -> bool:
        """True when a device key of enough length is set. Without one every connector is refused."""
        key = config.CONNECTOR_DEVICE_KEY
        return len(key) >= config.CONNECTOR_KEY_MIN_LENGTH and not key.startswith("<")

    def key_is_right(self, presented: str | None) -> bool:
        """Compares the key the connector presented with the configured one, in constant time."""
        if not self.is_configured() or not presented:
            return False
        return hmac.compare_digest(presented.encode("utf-8"), config.CONNECTOR_DEVICE_KEY.encode("utf-8"))

    async def run(self, websocket: WebSocket) -> None:
        """Keeps the connector attached until it disconnects (the websocket is already accepted)."""
        started = time.monotonic()
        logger.info("request_id: '%s' Tally connector connected", self.request_id)
        try:
            await self.hub.serve(websocket, self.request_id)
        except WebSocketDisconnect:
            pass  # the normal end: the connector left, or Cloud Run cut the connection at its timeout
        except Exception as e:
            logger.error("request_id: '%s' The connector connection failed", self.request_id, exc_info=safe_exc_info(e))
        logger.info(
            "request_id: '%s' Tally connector disconnected (connected for %.0f s)",
            self.request_id,
            time.monotonic() - started,
        )
