"""
Connector Controller

Decides whether a connector may attach, and attaches it.
"""

from typing import Literal

from fastapi import WebSocket

from services.connector_service import ConnectorService
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

BEARER = "bearer "


class ConnectorController:
    """
    Controller of the connector connection.

    Attributes:
        request_id: Unique identifier for tracking the connection across log lines
    """

    def __init__(self, request_id: str):
        self.request_id = request_id
        self.service = ConnectorService(request_id=request_id)

    def check(self, authorization: str | None) -> Literal["ok", "not_configured", "bad_key"]:
        """
        Checks the connector's key, before the websocket is accepted.

        Args:
            authorization: The Authorization header of the handshake: "Bearer <device key>"

        Returns:
            "ok", "not_configured" (the server has no usable key: every connector is refused) or "bad_key".
        """
        if not self.service.is_configured():
            return "not_configured"
        presented = (
            authorization[len(BEARER) :].strip() if authorization and authorization.lower().startswith(BEARER) else None
        )
        return "ok" if self.service.key_is_right(presented) else "bad_key"

    async def attach(self, websocket: WebSocket) -> None:
        """Keeps an accepted, authenticated connector attached until it disconnects."""
        await self.service.run(websocket)
