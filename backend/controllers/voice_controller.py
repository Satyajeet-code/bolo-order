"""
Voice Controller Module

This module orchestrates the voice call workflow (route -> VoiceController -> AuthService / VoiceSessionService).
Handles:
- WebSocket /ws/voice
"""

from typing import Literal

from fastapi import WebSocket

from database import db
from services.auth_service import AuthService
from services.voice_session_service import VoiceSessionService
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

VoiceOutcome = Literal["ok", "not_configured", "not_logged_in", "not_a_salesman"]


class VoiceController:
    """
    Controller for the salesman's voice call.

    Orchestrates the workflow:
    1. Checks that the model can be reached (a Google Cloud project is set)
    2. Finds the logged-in user from the session token and checks that it is a salesman
    3. Runs the call until it ends

    Attributes:
        request_id: Unique identifier for tracking requests
        voice_service: Service instance sharing the same request_id
    """

    def __init__(self, request_id: str, voice_service: VoiceSessionService | None = None):
        """
        Initialize the Voice Controller.

        Args:
            request_id: Unique request identifier
            voice_service: Tests pass one with a fake model. Defaults to the real service.
        """
        self.request_id = request_id

        # Initialize services
        self.voice_service = voice_service or VoiceSessionService(request_id=request_id)

        logger.debug("request_id: '%s' VoiceController initialized", self.request_id)

    async def run_call(self, websocket: WebSocket, session_token: str | None) -> VoiceOutcome:
        """
        Run one voice call for the logged-in salesman.

        Args:
            websocket: The accepted websocket of the browser
            session_token: The login cookie of the browser (None when it has none)

        Returns:
            "ok" when a call ran and ended. Otherwise why none was started: "not_configured" (the model cannot be
            reached), "not_logged_in", or "not_a_salesman" (only salesmen use the voice call).

        Raises:
            Exception: If the database fails while the login is checked
        """
        logger.info("request_id: '%s' Processing voice call request", self.request_id)

        if not self.voice_service.is_configured():
            logger.warning("request_id: '%s' Voice call refused: GOOGLE_CLOUD_PROJECT is not set", self.request_id)
            return "not_configured"

        user = None
        if session_token:
            # A short borrow: the connection goes back before the call starts, because a call lasts minutes.
            async with db.acquire() as conn:
                user = await AuthService(request_id=self.request_id, conn=conn).user_for_token(session_token)
        if user is None:
            logger.info("request_id: '%s' Voice call refused: not logged in", self.request_id)
            return "not_logged_in"
        if user.role != "salesman":
            logger.info("request_id: '%s' Voice call refused: user %s is not a salesman", self.request_id, user.id)
            return "not_a_salesman"

        await self.voice_service.run(websocket, user)
        logger.info("request_id: '%s' Voice call request completed", self.request_id)
        return "ok"
