"""
Voice Routes

WebSocket /ws/voice  the salesman's voice call (see schemas/voice.py for the messages)

The browser sends its login cookie with the connection. Only a logged-in salesman may call.

Close codes: 4401 not logged in, 4403 the page that opened the connection is not in the origins list of main.py, or the
user is not a salesman, 1011 the voice service is not configured or failed.
"""

import uuid

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

import config
from controllers.voice_controller import VoiceController
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

router = APIRouter(tags=["Voice"])


@router.websocket("/ws/voice")
async def salesman_voice(websocket: WebSocket):
    """The salesman's voice call: microphone audio in, agent audio and transcripts out."""
    request_id = str(uuid.uuid4())

    # A browser always sends Origin on a websocket and CORS does not cover websockets, and the login cookie is sent
    # with it, so a page of another website must be refused here.
    origin = websocket.headers.get("origin")
    if origin not in websocket.app.state.allowed_origins:
        logger.warning("request_id: '%s' WebSocket /ws/voice refused: origin not allowed", request_id)
        await websocket.close(code=4403)
        return

    await websocket.accept()
    try:
        outcome = await VoiceController(request_id=request_id).run_call(
            websocket, websocket.cookies.get(config.SESSION_COOKIE_NAME)
        )
    except Exception as e:
        logger.error("request_id: '%s' Error in the voice call route", request_id, exc_info=safe_exc_info(e))
        await _close_quietly(websocket, code=1011, reason="The voice service failed.")
        return

    if outcome == "not_logged_in":
        await _close_quietly(websocket, code=4401, reason="Please log in.")
    elif outcome == "not_a_salesman":
        await _close_quietly(websocket, code=4403, reason="Only a salesman can start a call.")
    elif outcome == "not_configured":
        await _close_quietly(websocket, code=1011, reason="Voice is not configured on the server.")
    else:
        await _close_quietly(websocket, code=1000)


async def _close_quietly(websocket: WebSocket, code: int, reason: str = "") -> None:
    """Closes the websocket; the browser may already have left (Starlette raises WebSocketDisconnect then, or
    RuntimeError when the socket is already closed), which is not an error."""
    try:
        await websocket.close(code=code, reason=reason)
    except (RuntimeError, WebSocketDisconnect):
        pass
