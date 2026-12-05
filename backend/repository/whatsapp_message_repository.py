"""
WhatsApp Message Repository Module

Database queries of the whatsapp_messages table (service -> WhatsAppMessageRepository). One row per outbox job: that
row is what stops a retried job from sending the same message twice.
"""

from uuid import UUID

import asyncpg

from repository.base_repository import BaseRepository

_COLUMNS = "outbox_id, order_id, wamid, status, status_at, error_code, error_title, created_at"


class WhatsAppMessageRepository(BaseRepository):
    """Queries for the whatsapp_messages table."""

    table = "whatsapp_messages"

    async def get_by_outbox_id(self, outbox_id: UUID) -> asyncpg.Record | None:
        """The message of this outbox job, or None when nothing was tried yet."""
        return await self.fetch_one(f"SELECT {_COLUMNS} FROM whatsapp_messages WHERE outbox_id = $1", outbox_id)

    async def ensure_queued(self, outbox_id: UUID, order_id: UUID) -> None:
        """
        Makes sure the job has a row that says 'queued'. A first try inserts it. A job that is tried again after a
        permanent failure ('failed', for example after an admin's retry) is put back to 'queued'. A row in any other
        state is left alone.
        """
        await self.execute(
            """
            INSERT INTO whatsapp_messages (outbox_id, order_id, status)
            VALUES ($1, $2, 'queued')
            ON CONFLICT (outbox_id) DO UPDATE SET
                status      = 'queued',
                status_at   = now(),
                error_code  = NULL,
                error_title = NULL
            WHERE whatsapp_messages.status = 'failed'
            """,
            outbox_id,
            order_id,
        )

    async def mark_sent(self, outbox_id: UUID, wamid: str | None) -> None:
        """
        Records that the gateway accepted the message, with WhatsApp's id when it gave one. Only a 'queued' or
        'failed' row moves to 'sent_to_api': a status that the webhook already moved further is kept.
        """
        await self.execute(
            """
            UPDATE whatsapp_messages
            SET wamid       = $2,
                status      = CASE WHEN status IN ('queued', 'failed') THEN 'sent_to_api' ELSE status END,
                status_at   = now(),
                error_code  = NULL,
                error_title = NULL
            WHERE outbox_id = $1
            """,
            outbox_id,
            wamid,
        )

    async def mark_failed(self, outbox_id: UUID, error_title: str) -> None:
        """Records a send that failed for good. Only a row that was never sent can fail this way."""
        await self.execute(
            """
            UPDATE whatsapp_messages
            SET status = 'failed', status_at = now(), error_title = $2
            WHERE outbox_id = $1 AND status IN ('queued', 'failed')
            """,
            outbox_id,
            error_title,
        )
