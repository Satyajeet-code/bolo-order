"""
Dashboard Repository Module

The reads behind the owner's dashboard. SQL only: no transactions, no logging, nothing is written. Every query is
limited to one distribution, and returns counts, sums, milliseconds and the trace: never what was said.
"""

from uuid import UUID

import asyncpg

from repository.base_repository import BaseRepository

# Start of the distributor's day as a point in time: midnight in $2's time zone, today.
_DAY_START = "(date_trunc('day', now() AT TIME ZONE $2) AT TIME ZONE $2)"


class DashboardRepository(BaseRepository):
    """Reads for the dashboard, over orders, approvals, reversals, tool calls and voice turns."""

    table = "orders"

    async def tiles(self, distributor_id: UUID, time_zone: str) -> asyncpg.Record:
        """The day's numbers in one row (see schemas.dashboard.DashboardTiles)."""
        return await self.fetch_one(
            f"""
            SELECT
              (SELECT count(*) FROM orders
                WHERE distributor_id = $1 AND status IN ('posted', 'reversed') AND posted_at >= {_DAY_START}
              ) AS posted_today,
              (SELECT count(*) FROM orders o
                WHERE o.distributor_id = $1 AND o.status IN ('posted', 'reversed') AND o.posted_at >= {_DAY_START}
                  AND EXISTS (SELECT 1 FROM approvals a WHERE a.order_id = o.id AND a.status = 'approved')
              ) AS needed_approval_today,
              (SELECT count(*) FROM order_reversals
                WHERE distributor_id = $1 AND created_at >= {_DAY_START}
              ) AS cancelled_today,
              (SELECT count(*) FROM approvals
                WHERE distributor_id = $1 AND status = 'pending' AND expires_at > now()
              ) AS held_now,
              (SELECT coalesce(sum(l.line_total), 0) FROM order_lines l JOIN orders o ON o.id = l.order_id
                WHERE o.distributor_id = $1 AND o.status = 'posted' AND o.posted_at >= {_DAY_START}
              ) AS value_today
            """,
            distributor_id,
            time_zone,
        )

    async def answer_speed(self, distributor_id: UUID, hours: int, min_measurable_ms: int) -> asyncpg.Record:
        """
        The turns of the last `hours` hours: how many, how many were late, how many could not be measured, and the
        median and p95 of the others, with and without tools. A turn whose transcript arrived late is not in the
        speeds. Neither is a turn under `min_measurable_ms`: the model's end-of-speech signal reached us in the same
        burst as its first sound, so the 1 ms or so it shows is not a time the salesman waited.
        """
        return await self.fetch_one(
            """
            SELECT
              count(*) AS turns_total,
              count(*) FILTER (WHERE late_transcript) AS turns_late,
              count(*) FILTER (WHERE NOT late_transcript AND ttft_ms < $3) AS turns_unmeasurable,
              count(*) FILTER (WHERE NOT late_transcript AND ttft_ms >= $3 AND NOT had_tools) AS plain_count,
              percentile_cont(0.5) WITHIN GROUP (ORDER BY ttft_ms)
                FILTER (WHERE NOT late_transcript AND ttft_ms >= $3 AND NOT had_tools) AS plain_p50,
              percentile_cont(0.95) WITHIN GROUP (ORDER BY ttft_ms)
                FILTER (WHERE NOT late_transcript AND ttft_ms >= $3 AND NOT had_tools) AS plain_p95,
              count(*) FILTER (WHERE NOT late_transcript AND ttft_ms >= $3 AND had_tools) AS tools_count,
              percentile_cont(0.5) WITHIN GROUP (ORDER BY ttft_ms)
                FILTER (WHERE NOT late_transcript AND ttft_ms >= $3 AND had_tools) AS tools_p50,
              percentile_cont(0.95) WITHIN GROUP (ORDER BY ttft_ms)
                FILTER (WHERE NOT late_transcript AND ttft_ms >= $3 AND had_tools) AS tools_p95
            FROM voice_turns
            WHERE distributor_id = $1 AND created_at > now() - make_interval(hours => $2)
            """,
            distributor_id,
            hours,
            min_measurable_ms,
        )

    async def tool_speed(self, distributor_id: UUID, hours: int) -> asyncpg.Record:
        """The tool calls of the last `hours` hours, without request_approval (it waits for the owner)."""
        return await self.fetch_one(
            """
            SELECT
              count(*) AS tool_calls,
              -- needs_approval is the rules sending an over-limit order to the admin, not a failure
              count(*) FILTER (
                WHERE status = 'error' AND error_message IS DISTINCT FROM 'needs_approval'
              ) AS tool_errors,
              percentile_cont(0.5) WITHIN GROUP (ORDER BY duration_ms) AS p50,
              percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms) AS p95
            FROM tool_calls
            WHERE distributor_id = $1 AND tool <> 'request_approval' AND created_at > now() - make_interval(hours => $2)
            """,
            distributor_id,
            hours,
        )

    async def latest_tool_calls(self, distributor_id: UUID, limit: int) -> list[asyncpg.Record]:
        """The latest tool calls, newest first (the live trace). request_approval is shown: its wait is the point."""
        return await self.fetch_all(
            """
            SELECT created_at, tool, status, error_message, duration_ms, order_number
            FROM tool_calls
            WHERE distributor_id = $1
            ORDER BY created_at DESC, id DESC
            LIMIT $2
            """,
            distributor_id,
            limit,
        )
