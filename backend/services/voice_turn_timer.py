"""
Voice Turn Timer

Measures, for each turn of a voice call, how long the agent took to start answering: the time from the end of the
salesman's speech to the first agent audio (the "time to first token" of a model that speaks). Every event the model
sends goes through observe(); when a turn is over, one row is saved (services/voice_turn_service.py).

The end of his speech is not told to us for certain, so the measure is an estimate and says how it was found:
- 'activity_end': Gemini's own end-of-speech signal (event.voice_activity, ACTIVITY_END). Once a call has shown such a
  signal it is the only anchor used for the rest of that call: it is the more exact one.
- 'transcript': the arrival of the last fragment of the transcript of what he said. The transcript can arrive late.

Rules of the measure:
- A turn is timed only when he spoke first (there is an anchor) and the agent then made sound. Only the first audio
  chunk of an answer counts; the chunks after it are the same answer.
- If more of his transcript arrives after the agent has started to speak, the turn is saved with late_transcript set:
  its number is too low, so the statistics leave it out. It also never becomes the anchor of another turn.
- had_tools is set when the agent called a tool before it spoke: that turn includes the time of the tools.
- A turn is saved when it ends (turn_complete or interrupted) or when the call ends (flush).

The timer only watches. observe() never raises, and the write is done in the background. Only milliseconds, two flags
and ids are kept and logged: never what was said.
"""

import asyncio
import time
from typing import Any
from uuid import UUID

from google.genai import types

from services.voice_turn_service import VoiceTurnService
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


class VoiceTurnTimer:
    """
    The turn timer of one voice call.

    Attributes:
        request_id: Unique identifier of the call, for the log lines
        service: Where each turn is saved (tests pass a fake)
    """

    FLUSH_SECONDS = 5  # how long the end of a call waits for the writes still under way

    def __init__(
        self,
        request_id: str,
        distributor_id: UUID,
        salesman_id: UUID,
        session_id: UUID,
        service: VoiceTurnService | None = None,
    ):
        """
        Args:
            request_id: Unique request identifier
            distributor_id: The salesman's distribution (from the login)
            salesman_id: The salesman (from the login)
            session_id: The voice call
            service: The turn service (tests pass a fake)
        """
        self.request_id = request_id
        self._ids = (distributor_id, salesman_id, session_id)
        self.service = service or VoiceTurnService(request_id)
        self._writes: set[asyncio.Task] = set()
        # The call as a whole
        self._signals = False  # Gemini's end-of-speech signal has been seen in this call
        self._counts = {"turns": 0, "activity_events": 0, "fragments": 0, "late_fragments": 0}
        # The turn under way
        self._anchor: float | None = None  # when his speech ended (as far as we can tell)
        self._anchor_kind: str | None = None
        self._agent_speaking = False
        self._had_tools = False
        self._late = False
        self._sample: tuple[int, str, bool] | None = None  # (ttft_ms, anchor kind, had tools) of the turn under way

    def observe(self, event: Any) -> None:
        """Takes one event of the model. Never raises: a timer that failed must not end the call."""
        try:
            self._observe(event, time.perf_counter())
        except Exception as e:  # noqa: BLE001 - a watcher must never break what it watches
            logger.error(
                "request_id: '%s' A voice turn event was not timed", self.request_id, exc_info=safe_exc_info(e)
            )

    async def flush(self) -> None:
        """The call is over: saves the turn under way, waits (briefly) for the writes, and logs the counts."""
        self._finish_turn()
        if self._writes:
            await asyncio.wait(set(self._writes), timeout=self.FLUSH_SECONDS)
        logger.info(
            "request_id: '%s' Turns timed (turns: %d, end-of-speech signals: %d, transcript fragments: %d, "
            "late fragments: %d)",
            self.request_id,
            self._counts["turns"],
            self._counts["activity_events"],
            self._counts["fragments"],
            self._counts["late_fragments"],
        )

    # ------------------------------------------------------------------ the rules

    def _observe(self, event: Any, now: float) -> None:
        self._on_activity(getattr(event, "voice_activity", None), now)

        transcription = getattr(event, "input_transcription", None)
        if transcription is not None and getattr(transcription, "text", None):
            self._on_his_words(now)

        content = getattr(event, "content", None)
        for part in getattr(content, "parts", None) or []:
            if getattr(part, "function_call", None) or getattr(part, "function_response", None):
                self._had_tools = True
            inline_data = getattr(part, "inline_data", None)
            if inline_data is not None and getattr(inline_data, "data", None):
                self._on_agent_audio(now)

        if getattr(event, "interrupted", None):
            self._finish_turn()
            self._anchor = self._anchor_kind = None  # he cut in: whatever came before is not what the agent answers
        if getattr(event, "turn_complete", None):
            self._finish_turn()

    def _on_activity(self, activity: Any, now: float) -> None:
        """Gemini's own signal: the start (he is speaking again) or the end of his speech."""
        kind = getattr(activity, "voice_activity_type", None) if activity is not None else None
        if kind not in (types.VoiceActivityType.ACTIVITY_START, types.VoiceActivityType.ACTIVITY_END):
            return
        self._signals = True
        self._counts["activity_events"] += 1
        if self._agent_speaking:  # a signal during the answer is his cutting in: the 'interrupted' event follows
            return
        if kind == types.VoiceActivityType.ACTIVITY_START:
            self._anchor = self._anchor_kind = None
        else:
            self._set_anchor(now, "activity_end")

    def _on_his_words(self, now: float) -> None:
        """A fragment of the transcript of what he said."""
        self._counts["fragments"] += 1
        if self._agent_speaking:  # it arrived after the agent started to speak: the turn's number is too low
            self._late = True
            self._counts["late_fragments"] += 1
        elif not self._signals:  # with Gemini's own signal, the transcript is not needed to find the end
            self._set_anchor(now, "transcript")

    def _on_agent_audio(self, now: float) -> None:
        """A chunk of the agent's voice. Only the first of an answer is timed."""
        if self._agent_speaking:
            return
        self._agent_speaking = True
        if self._anchor is not None and self._anchor_kind is not None:
            self._sample = (max(0, round((now - self._anchor) * 1000)), self._anchor_kind, self._had_tools)
        self._anchor = self._anchor_kind = None

    def _set_anchor(self, now: float, kind: str) -> None:
        self._anchor, self._anchor_kind, self._had_tools = now, kind, False

    def _finish_turn(self) -> None:
        """The answer is over (or the call is): saves the turn if it was timed, then starts a fresh turn."""
        if self._sample is not None:
            ttft_ms, anchor_kind, had_tools = self._sample
            self._counts["turns"] += 1
            write = asyncio.create_task(self._write(ttft_ms, anchor_kind, had_tools, self._late))
            self._writes.add(write)  # a task nobody refers to can be dropped half way
            write.add_done_callback(self._writes.discard)
        self._sample = None
        self._agent_speaking = False
        self._had_tools = False
        self._late = False

    async def _write(self, ttft_ms: int, anchor_kind: str, had_tools: bool, late: bool) -> None:
        """The background write. Whatever goes wrong is logged here: the timer never fails the call."""
        try:
            await self.service.record(*self._ids, ttft_ms, anchor_kind, had_tools, late)
        except Exception as e:  # noqa: BLE001 - a watcher must never break what it watches
            logger.error("request_id: '%s' A voice turn was not saved", self.request_id, exc_info=safe_exc_info(e))
