"""
Cost Service

The cost math, in one answer: what the voice calls cost in Gemini tokens (tokens x Google's price), what that is per
order, how long capturing an order took, and what it saves against typing it into Tally by hand.

The rules:
- cost = sum over kinds of (tokens / 1,000,000 x price per million). Input audio and text, output audio and text;
  thinking tokens are priced as text output; tokens Google counted without a kind are priced as audio (the higher rate).
- cost per order = the cost of ALL the calls of the window / the orders posted from them. A call that posted nothing
  (a retry, a clarification, a test) still costs, so it is in the top of the fraction.
- manual cost per order = minutes x staff rate (the deck's vendor model); minutes saved = orders x (manual minutes -
  the median call minutes per order), never below 0; money saved = orders x manual cost - the Gemini cost.
- The prices and rates are settings (config.py), read at the call; the database holds tokens, not money.
Only counts, tokens, money and seconds: never what was said.
"""

from uuid import UUID

import asyncpg

import config
from database import Database, db
from repository.voice_call_repository import VoiceCallRepository
from schemas.cost import CaptureTime, CostLine, CostReport, ManualBaseline
from utils.errors import CostUnavailable
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

TOKENS_PER_MILLION = 1_000_000


def price_lines(tokens: dict[str, int]) -> list[CostLine]:
    """
    The working of the cost: one row per kind of token, with the price per million it is billed at.

    Args:
        tokens: The token sums by kind (prompt_text, prompt_audio, prompt_other, response_text, response_audio,
            response_other, thoughts)
    """
    audio_in, text_in = config.GEMINI_USD_PER_M_AUDIO_IN, config.GEMINI_USD_PER_M_TEXT_IN
    audio_out, text_out = config.GEMINI_USD_PER_M_AUDIO_OUT, config.GEMINI_USD_PER_M_TEXT_OUT
    rows = [
        ("Instructions and text sent to the model (input)", tokens["prompt_text"], text_in),
        ("Audio the salesman spoke (input)", tokens["prompt_audio"] + tokens["prompt_other"], audio_in),
        ("Audio the agent spoke (output)", tokens["response_audio"] + tokens["response_other"], audio_out),
        ("Text written by the model (output)", tokens["response_text"], text_out),
        ("Thinking (billed as text output)", tokens["thoughts"], text_out),
    ]
    return [
        CostLine(
            label=label,
            tokens=count,
            usd_per_million=rate,
            usd=round(count / TOKENS_PER_MILLION * rate, 6),
        )
        for label, count, rate in rows
    ]


def build_report(window_days: int, totals: dict, capture: dict) -> CostReport:
    """The cost report from the database's sums. Pure: no database, no clock."""
    tokens = {
        name: int(totals[name])
        for name in (
            "prompt_text",
            "prompt_audio",
            "prompt_other",
            "response_text",
            "response_audio",
            "response_other",
            "thoughts",
        )
    }
    lines = price_lines(tokens)
    gemini_usd = round(sum(line.usd for line in lines), 6)
    gemini_inr = round(gemini_usd * config.USD_INR, 2)
    orders = int(totals["orders"])

    manual_inr = round(config.MANUAL_MINUTES_PER_ORDER / 60 * config.STAFF_INR_PER_HOUR, 2)
    p50 = capture["p50"]
    minutes_saved = inr_saved = None
    if orders > 0:
        measured_minutes = (p50 / 60) if p50 is not None else config.MANUAL_MINUTES_PER_ORDER
        minutes_saved = round(orders * max(config.MANUAL_MINUTES_PER_ORDER - measured_minutes, 0), 1)
        inr_saved = round(orders * manual_inr - gemini_inr, 2)

    return CostReport(
        window_days=window_days,
        calls=int(totals["calls"]),
        calls_with_usage=int(totals["calls_with_usage"]),
        orders=orders,
        total_tokens=sum(tokens.values()),
        lines=lines,
        gemini_usd=gemini_usd,
        gemini_inr=gemini_inr,
        usd_inr=config.USD_INR,
        inr_per_order=round(gemini_inr / orders, 2) if orders > 0 else None,
        usd_per_order=round(gemini_usd / orders, 4) if orders > 0 else None,
        deck_inr_per_order_low=config.DECK_COST_PER_ORDER_INR_LOW,
        deck_inr_per_order_high=config.DECK_COST_PER_ORDER_INR_HIGH,
        capture_time=CaptureTime(
            calls=int(capture["calls"]),
            p50_seconds=round(p50, 1) if p50 is not None else None,
            p90_seconds=round(capture["p90"], 1) if capture["p90"] is not None else None,
        ),
        manual=ManualBaseline(
            minutes_per_order=config.MANUAL_MINUTES_PER_ORDER,
            inr_per_hour=config.STAFF_INR_PER_HOUR,
            inr_per_order=manual_inr,
        ),
        minutes_saved=minutes_saved,
        inr_saved=inr_saved,
    )


class CostService:
    """Service for the cost math (route -> CostController -> CostService -> VoiceCallRepository)."""

    WINDOW_DAYS = 30

    def __init__(self, request_id: str, database: Database | None = None):
        """
        Args:
            request_id: Unique request identifier
            database: The database (tests pass one connected to a test database)
        """
        self.request_id = request_id
        self.database = database or db

    async def get(self, distributor_id: UUID) -> CostReport:
        """
        The cost report of one distribution for the last WINDOW_DAYS days.

        Raises:
            CostUnavailable: the database did not answer
        """
        try:
            async with self.database.acquire() as conn:
                repository = VoiceCallRepository(self.request_id, conn)
                totals = await repository.totals(distributor_id, self.WINDOW_DAYS)
                capture = await repository.capture_time(distributor_id, self.WINDOW_DAYS)
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.error("request_id: '%s' The cost could not be read", self.request_id, exc_info=safe_exc_info(e))
            raise CostUnavailable("The cost could not be read") from None
        report = build_report(self.WINDOW_DAYS, dict(totals), dict(capture))
        logger.debug(
            "request_id: '%s' Cost read (calls: %d, orders: %d, tokens: %d)",
            self.request_id,
            report.calls,
            report.orders,
            report.total_tokens,
        )
        return report
