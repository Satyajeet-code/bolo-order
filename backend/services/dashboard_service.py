"""
Dashboard Service

What the owner's dashboard shows, in one answer: the day's numbers, how fast the agent starts to answer, how fast the
tools answer, and the latest tool calls. Everything is read from our own database; nothing is written and Tally is not
called. Only counts, money, milliseconds, tool names and order numbers are read: never what was said.

The rules:
- The day is the distributor's day: midnight to midnight in TIME_ZONE (India). Speeds cover the last RECENT_HOURS hours.
- The speeds are medians (p50) and slow ends (p95), computed by the database. A turn whose transcript arrived late is
  left out of the answer speeds (its number is too low), and so is a turn under MIN_MEASURABLE_MS (the end-of-speech
  signal came together with the first sound: no real time can be told). request_approval is left out of the tool
  speeds (it waits for the admin, which takes minutes).
- A distribution sees only its own rows.
"""

from uuid import UUID

import asyncpg

from database import Database, db
from repository.dashboard_repository import DashboardRepository
from schemas.dashboard import AnswerSpeed, Dashboard, DashboardTiles, Speed, ToolSpeed, TraceRow
from utils.errors import DashboardUnavailable
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


class DashboardService:
    """
    Service for the owner's dashboard (route -> DashboardController -> DashboardService -> DashboardRepository).

    Attributes:
        request_id: Unique identifier for tracking the request across log lines
        database: Where the connection is borrowed from (tests pass their own)
    """

    TIME_ZONE = "Asia/Kolkata"
    RECENT_HOURS = 24  # how far back the speeds look
    MIN_MEASURABLE_MS = 100  # a turn faster than this is not a real answer time (its end-of-speech signal came late)
    TRACE_ROWS = 20  # how many tool calls the live trace shows

    def __init__(self, request_id: str, database: Database | None = None):
        """
        Args:
            request_id: Unique request identifier
            database: The database (tests pass one connected to a test database)
        """
        self.request_id = request_id
        self.database = database or db

    async def get(self, distributor_id: UUID) -> Dashboard:
        """
        The dashboard of one distribution.

        Raises:
            DashboardUnavailable: the database did not answer
        """
        try:
            async with self.database.acquire() as conn:
                repository = DashboardRepository(self.request_id, conn)
                tiles = await repository.tiles(distributor_id, self.TIME_ZONE)
                answers = await repository.answer_speed(distributor_id, self.RECENT_HOURS, self.MIN_MEASURABLE_MS)
                tools = await repository.tool_speed(distributor_id, self.RECENT_HOURS)
                trace = await repository.latest_tool_calls(distributor_id, self.TRACE_ROWS)
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.error("request_id: '%s' The dashboard could not be read", self.request_id, exc_info=safe_exc_info(e))
            raise DashboardUnavailable("The dashboard could not be read") from None

        dashboard = Dashboard(
            tiles=DashboardTiles(
                posted_today=tiles["posted_today"],
                needed_approval_today=tiles["needed_approval_today"],
                cancelled_today=tiles["cancelled_today"],
                held_now=tiles["held_now"],
                value_today=round(float(tiles["value_today"]), 2),
            ),
            answer_speed=AnswerSpeed(
                without_tools=self._speed(answers["plain_count"], answers["plain_p50"], answers["plain_p95"]),
                with_tools=self._speed(answers["tools_count"], answers["tools_p50"], answers["tools_p95"]),
                turns_total=answers["turns_total"],
                turns_late=answers["turns_late"],
                turns_unmeasurable=answers["turns_unmeasurable"],
            ),
            tool_speed=ToolSpeed(
                speed=self._speed(tools["tool_calls"], tools["p50"], tools["p95"]),
                tool_calls=tools["tool_calls"],
                tool_errors=tools["tool_errors"],
            ),
            trace=[TraceRow(**dict(row)) for row in trace],
        )
        logger.debug(
            "request_id: '%s' Dashboard read (posted today: %d, trace rows: %d)",
            self.request_id,
            dashboard.tiles.posted_today,
            len(dashboard.trace),
        )
        return dashboard

    @staticmethod
    def _speed(count: int, p50: float | None, p95: float | None) -> Speed:
        """A speed from the database's numbers: whole milliseconds, or None when nothing was measured."""
        return Speed(
            count=count,
            p50_ms=round(p50) if p50 is not None else None,
            p95_ms=round(p95) if p95 is not None else None,
        )
