"""
Voice Call Repository Module

Queries for voice_calls: one row per call with the tokens it used and how long it lasted. SQL only: no transactions, no
logging. Every read is limited to one distribution.
"""

from datetime import datetime
from uuid import UUID

import asyncpg

from repository.base_repository import BaseRepository


class VoiceCallRepository(BaseRepository):
    """Queries for voice_calls and the orders posted from those calls."""

    table = "voice_calls"

    async def save(
        self,
        session_id: UUID,
        distributor_id: UUID,
        salesman_id: UUID,
        started_at: datetime,
        duration_ms: int,
        turns: int,
        turns_with_usage: int,
        tokens: dict[str, int],
    ) -> None:
        """Writes the call. A second write for the same call replaces the first (a call is saved once; safety)."""
        await self.execute(
            """
            INSERT INTO voice_calls (
                session_id, distributor_id, salesman_id, started_at, duration_ms, turns, turns_with_usage,
                prompt_text_tokens, prompt_audio_tokens, prompt_other_tokens,
                response_text_tokens, response_audio_tokens, response_other_tokens, thoughts_tokens
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
            ON CONFLICT (session_id) DO UPDATE SET
                duration_ms = EXCLUDED.duration_ms, turns = EXCLUDED.turns,
                turns_with_usage = EXCLUDED.turns_with_usage,
                prompt_text_tokens = EXCLUDED.prompt_text_tokens, prompt_audio_tokens = EXCLUDED.prompt_audio_tokens,
                prompt_other_tokens = EXCLUDED.prompt_other_tokens,
                response_text_tokens = EXCLUDED.response_text_tokens,
                response_audio_tokens = EXCLUDED.response_audio_tokens,
                response_other_tokens = EXCLUDED.response_other_tokens, thoughts_tokens = EXCLUDED.thoughts_tokens
            """,
            session_id,
            distributor_id,
            salesman_id,
            started_at,
            duration_ms,
            turns,
            turns_with_usage,
            tokens["prompt_text"],
            tokens["prompt_audio"],
            tokens["prompt_other"],
            tokens["response_text"],
            tokens["response_audio"],
            tokens["response_other"],
            tokens["thoughts"],
        )

    async def totals(self, distributor_id: UUID, days: int) -> asyncpg.Record:
        """The calls of the last `days` days: how many, how many had usage, the token sums, the orders posted."""
        return await self.fetch_one(
            """
            WITH recent AS (
                SELECT * FROM voice_calls
                WHERE distributor_id = $1 AND started_at > now() - make_interval(days => $2)
            )
            SELECT
              (SELECT count(*) FROM recent)::int AS calls,
              (SELECT count(*) FROM recent WHERE turns_with_usage > 0)::int AS calls_with_usage,
              (SELECT coalesce(sum(prompt_text_tokens), 0) FROM recent)::bigint AS prompt_text,
              (SELECT coalesce(sum(prompt_audio_tokens), 0) FROM recent)::bigint AS prompt_audio,
              (SELECT coalesce(sum(prompt_other_tokens), 0) FROM recent)::bigint AS prompt_other,
              (SELECT coalesce(sum(response_text_tokens), 0) FROM recent)::bigint AS response_text,
              (SELECT coalesce(sum(response_audio_tokens), 0) FROM recent)::bigint AS response_audio,
              (SELECT coalesce(sum(response_other_tokens), 0) FROM recent)::bigint AS response_other,
              (SELECT coalesce(sum(thoughts_tokens), 0) FROM recent)::bigint AS thoughts,
              (SELECT count(*) FROM orders o
                WHERE o.distributor_id = $1 AND o.status IN ('posted', 'reversed')
                  AND o.session_id IN (SELECT session_id FROM recent))::int AS orders
            """,
            distributor_id,
            days,
        )

    async def capture_time(self, distributor_id: UUID, days: int) -> asyncpg.Record:
        """
        Seconds of call per order, over the calls of the last `days` days that posted at least one order: the median and
        the p90 (9 in 10 calls took less per order).
        """
        return await self.fetch_one(
            """
            WITH per_call AS (
                SELECT c.session_id, c.duration_ms, count(o.id) AS orders
                FROM voice_calls c
                JOIN orders o ON o.session_id = c.session_id AND o.distributor_id = c.distributor_id
                             AND o.status IN ('posted', 'reversed')
                WHERE c.distributor_id = $1 AND c.started_at > now() - make_interval(days => $2)
                GROUP BY c.session_id, c.duration_ms
            )
            SELECT
              count(*)::int AS calls,
              percentile_cont(0.5) WITHIN GROUP (ORDER BY duration_ms::float / orders / 1000) AS p50,
              percentile_cont(0.9) WITHIN GROUP (ORDER BY duration_ms::float / orders / 1000) AS p90
            FROM per_call
            """,
            distributor_id,
            days,
        )
