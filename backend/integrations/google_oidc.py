"""
Google OIDC verifier

Checks the token Cloud Tasks puts in the Authorization header of a task call ("Bearer <token>"): Google signed it, it
was made for this service's address (the audience), it has not expired, and the service account named in it is the one
we gave the queue. Anything else is refused. The token itself is never logged.
"""

import asyncio

from google.auth.transport import requests as google_requests
from google.oauth2 import id_token

import config
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


class GoogleOidcVerifier:
    """Verifies a Google-signed ID token against our own address and the queue's service account."""

    def __init__(self, request_id: str):
        self.request_id = request_id

    async def verify(self, authorization: str | None) -> bool:
        """
        Args:
            authorization: The value of the Authorization header

        Returns:
            True only for a valid token of the configured service account for our own address.
        """
        if not config.cloud_tasks_enabled():
            return False  # without the settings nobody can be the queue
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            return False
        try:
            # The check reads Google's public keys over the network (blocking code): not on the event loop.
            claims = await asyncio.to_thread(
                id_token.verify_oauth2_token,
                token.strip(),
                google_requests.Request(),
                config.PUBLIC_BASE_URL,
            )
        except Exception as e:  # a bad, expired or foreign token raises ValueError; a network failure raises too
            logger.warning(
                "request_id: '%s' The task token was refused (%s)", self.request_id, type(e).__name__, exc_info=False
            )
            logger.debug("request_id: '%s' Token check detail", self.request_id, exc_info=safe_exc_info(e))
            return False
        return claims.get("email") == config.CLOUD_TASKS_SERVICE_ACCOUNT
