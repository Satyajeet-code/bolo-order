"""
Usage Meter

Counts what one voice call used, for the cost math. Every event the model sends goes through observe(); when the call
ends, flush() writes one row (voice_calls): how long it lasted and the tokens of each kind.

What Google says (aistudio.google.com/api-reference/live.md; a reply of its staff on discuss.ai.google.dev, Oct 2026):
- Each server message may carry usage_metadata: prompt tokens (with a modality for each part), response tokens (with a
  modality), and thoughts tokens. ADK passes it on as its own event, just before the event of the turn it belongs to.
- "The turnComplete message carries the final token count for each turn": within a turn the latest usage is the final
  one, so the meter keeps the latest and adds it up when the turn ends (turn_complete, or interrupted).
- The Live API bills the whole conversation again every turn, so the sum over the turns is what is billed.
- Thoughts tokens are billed on top, at the text output rate.
The docs do not say whether a message is the increment or the total of its turn: this meter assumes the total of the
turn. It is an estimate until it has been compared with the billing report (the dashboard says so).

The meter only watches. observe() never raises, and the write never fails a call. Only counts and milliseconds are
kept and logged: never what was said.
"""

import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import asyncpg
from google.genai import types

from database import Database, db
from repository.voice_call_repository import VoiceCallRepository
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)

_TEXT, _AUDIO = types.MediaModality.TEXT, types.MediaModality.AUDIO


@dataclass
class UsageTokens:
    """Tokens of each kind. `*_other` are tokens Google counted without telling what kind they are."""

    prompt_text: int = 0
    prompt_audio: int = 0
    prompt_other: int = 0
    response_text: int = 0
    response_audio: int = 0
    response_other: int = 0
    thoughts: int = 0

    def add(self, other: "UsageTokens") -> None:
        for name, value in asdict(other).items():
            setattr(self, name, getattr(self, name) + value)


def _split(total: int | None, details: list[types.ModalityTokenCount] | None) -> tuple[int, int, int]:
    """(text, audio, other): the details by kind, and what the total says beyond them (all of it, with no details)."""
    text = audio = other_listed = 0
    for entry in details or []:
        count = entry.token_count or 0
        if entry.modality == _TEXT:
            text += count
        elif entry.modality == _AUDIO:
            audio += count
        else:
            other_listed += count
    gap = max((total or 0) - text - audio - other_listed, 0)
    return text, audio, other_listed + gap


def tokens_from_usage(usage: Any) -> UsageTokens:
    """The tokens of one turn from ADK's usage_metadata (a genai GenerateContentResponseUsageMetadata)."""
    prompt_text, prompt_audio, prompt_other = _split(usage.prompt_token_count, usage.prompt_tokens_details)
    response_text, response_audio, response_other = _split(
        usage.candidates_token_count, usage.candidates_tokens_details
    )
    return UsageTokens(
        prompt_text=prompt_text,
        prompt_audio=prompt_audio,
        prompt_other=prompt_other,
        response_text=response_text,
        response_audio=response_audio,
        response_other=response_other,
        thoughts=usage.thoughts_token_count or 0,
    )


class UsageMeter:
    """
    The meter of one voice call.

    Attributes:
        request_id: Unique identifier of the call, for the log lines
        database: Where the row is written (tests pass their own)
    """

    def __init__(
        self,
        request_id: str,
        distributor_id: UUID,
        salesman_id: UUID,
        session_id: UUID,
        database: Database | None = None,
    ):
        """
        Args:
            request_id: Unique request identifier
            distributor_id: The distribution the call belongs to
            salesman_id: The salesman on the call
            session_id: The call (also on its orders)
            database: The database (tests pass one connected to a test database)
        """
        self.request_id = request_id
        self.distributor_id = distributor_id
        self.salesman_id = salesman_id
        self.session_id = session_id
        self.database = database or db
        self._started_at = datetime.now(UTC)
        self._clock_start = time.perf_counter()
        self._latest: UsageTokens | None = None  # the latest usage of the turn under way
        self._total = UsageTokens()
        self._turns = 0
        self._turns_with_usage = 0
        self._flushed = False

    def observe(self, event: Any) -> None:
        """Looks at one event of the model. Never raises."""
        try:
            usage = getattr(event, "usage_metadata", None)
            if usage is not None:
                self._latest = tokens_from_usage(usage)
            if getattr(event, "turn_complete", None) or getattr(event, "interrupted", None):
                self._end_turn()
        except Exception as e:  # watching must never break a call
            logger.warning("request_id: '%s' Usage not counted (%s)", self.request_id, type(e).__name__, exc_info=False)

    def _end_turn(self) -> None:
        self._turns += 1
        if self._latest is not None:
            self._total.add(self._latest)
            self._turns_with_usage += 1
            self._latest = None

    async def flush(self) -> bool:
        """
        Ends the turn under way, if it had usage, and writes the call. Returns True when it was written; it never
        raises. A second call does nothing.
        """
        if self._flushed:
            return True
        self._flushed = True
        if self._latest is not None:
            self._end_turn()
        duration_ms = int((time.perf_counter() - self._clock_start) * 1000)
        try:
            async with self.database.acquire() as conn:
                await VoiceCallRepository(self.request_id, conn).save(
                    self.session_id,
                    self.distributor_id,
                    self.salesman_id,
                    self._started_at,
                    duration_ms,
                    self._turns,
                    self._turns_with_usage,
                    asdict(self._total),
                )
        except (asyncpg.PostgresError, OSError, TimeoutError, RuntimeError) as e:  # RuntimeError: the pool is not open
            logger.error("request_id: '%s' The call's usage was not saved", self.request_id, exc_info=safe_exc_info(e))
            return False
        logger.info(
            "request_id: '%s' Call usage saved (turns: %d, turns with usage: %d, duration ms: %d)",
            self.request_id,
            self._turns,
            self._turns_with_usage,
            duration_ms,
        )
        return True
