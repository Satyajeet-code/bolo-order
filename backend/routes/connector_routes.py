"""
Connector Routes

WebSocket /ws/connector  the Bolo Connector, the script on the Windows PC that runs TallyPrime. It dials out to this
route and the backend sends its Tally requests through the connection (integrations/connector_hub.py).

The key travels in the Authorization header ("Bearer <device key>"), never in the URL (a URL is logged). A connector
is not a browser: there is no Origin and no cookie. A wrong key is refused BEFORE the connection is accepted (the
handshake fails with HTTP 403), so an unauthenticated caller never gets an open socket.
"""

import uuid

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from controllers.connector_controller import ConnectorController
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

router = APIRouter(tags=["Connector"])


@router.websocket("/ws/connector")
async def tally_connector(websocket: WebSocket):
    """The connector's connection: Tally requests go out over it, Tally's answers come back."""
    request_id = str(uuid.uuid4())
    controller = ConnectorController(request_id=request_id)

    outcome = controller.check(websocket.headers.get("authorization"))
    if outcome != "ok":
        logger.warning("request_id: '%s' WebSocket /ws/connector refused (%s)", request_id, outcome)
        await websocket.close(code=4401)  # before accept(): the handshake is answered with HTTP 403
        return

    await websocket.accept()
    try:
        await controller.attach(websocket)
    except Exception as e:
        logger.error("request_id: '%s' Error in the connector route", request_id, exc_info=safe_exc_info(e))
    try:
        await websocket.close(code=1000)
    except (RuntimeError, WebSocketDisconnect):
        pass  # already closed, or the connector has already left (a dropped connection is how most of them end)
