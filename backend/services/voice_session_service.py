"""
Voice Session Service

One voice call between a salesman's browser and the Gemini Live agent, through ADK's run_live:
- upload: the browser's microphone chunks go into ADK's LiveRequestQueue;
- download: the model's audio and the transcript of both sides go back to the browser.

The model has four tools that read Tally on demand (find_shop and find_product in tools/catalog_tools.py, check_stock
in tools/stock_tools.py, check_credit in tools/credit_tools.py), and seven in tools/order_tools.py: start_order,
set_line and remove_line change the draft order of the call, get_readback reads it back, get_last_order reads the
shop's last order from Tally, post_order sends the order to Tally, cancel_order cancels a posted one.
request_approval (tools/approval_tools.py) waits for the owner. The call itself never holds a database connection: a
tool borrows one for its own short write. Nothing from the conversation (transcript, audio) is saved. Each tool
call is timed and saved for the owner's dashboard (tools/tool_trace.py): its name, result status and duration only.
So is how long the agent takes to start answering each turn (services/voice_turn_timer.py): milliseconds and flags.
And what the call used (services/usage_meter.py): token counts and the call's length, for the cost math.
Transcripts and audio are personal data: never logged.
"""

import asyncio
import uuid
from collections.abc import Callable
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect
from google.adk.agents import Agent
from google.adk.agents.live_request_queue import LiveRequestQueue
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

import config
from integrations.gemini_live import GeminiLiveIntegration
from prompts import typed_correction
from schemas.auth import UserResponse
from schemas.voice import VoiceClientMessage, VoiceServerEvent
from services.usage_meter import UsageMeter
from services.voice_turn_timer import VoiceTurnTimer
from tools.approval_tools import request_approval_tool
from tools.catalog_tools import find_product, find_shop
from tools.credit_tools import check_credit
from tools.order_tools import (
    cancel_order,
    get_last_order,
    get_readback,
    post_order,
    remove_line,
    set_line,
    start_order,
)
from tools.session_state import DISTRIBUTOR_ID_KEY, SALESMAN_ID_KEY
from tools.stock_tools import check_stock
from tools.tool_trace import ToolTrace
from utils.helpers import safe_exc_info
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


class VoiceSessionService:
    """
    Service for one voice call (route -> VoiceController -> VoiceSessionService).

    Attributes:
        request_id: Unique identifier for tracking the call across log lines
        integration: Builds the ADK agent and the Live session settings
    """

    # The functions the model may call. Five only read (get_readback also saves which sentence he heard); start_order,
    # set_line and remove_line change the draft order; post_order and cancel_order write to Tally; request_approval
    # holds an over-limit order for the owner and waits for him, so it is the one tool declared non-blocking
    # (tools/approval_tools.py).
    TOOLS = (
        find_shop,
        find_product,
        check_stock,
        check_credit,
        start_order,
        set_line,
        remove_line,
        get_readback,
        get_last_order,
        post_order,
        cancel_order,
        request_approval_tool,
    )

    def __init__(self, request_id: str, runner_factory: Callable[[Agent], Any] | None = None):
        """
        Args:
            request_id: Unique request identifier
            runner_factory: Builds the object whose run_live() talks to the model. Defaults to an ADK Runner;
                tests pass a fake.
        """
        self.request_id = request_id
        self.integration = GeminiLiveIntegration(request_id=request_id)
        self._runner_factory = runner_factory or self._default_runner

    @staticmethod
    def is_configured() -> bool:
        """True when a Google Cloud project is set, so the model can be reached."""
        project = config.GOOGLE_CLOUD_PROJECT
        return bool(project) and not project.startswith("<")

    async def run(self, websocket: WebSocket, salesman: UserResponse) -> None:
        """Runs the call until the browser leaves or ends it, or the model stops."""
        session_id = str(uuid.uuid4())  # names the call in the logs and in ADK
        logger.info("request_id: '%s' Voice call started (session_id: %s)", self.request_id, session_id)
        queue = LiveRequestQueue()
        tool_trace = ToolTrace(self.request_id)  # times each tool call of this call and saves it (they only watch)
        runner = self._runner_factory(
            self.integration.build_agent(salesman.distributor_name, tools=self.TOOLS, tool_trace=tool_trace)
        )
        await self._create_session(runner, salesman, session_id)

        turn_timer = VoiceTurnTimer(self.request_id, salesman.distributor_id, salesman.id, uuid.UUID(session_id))
        usage_meter = UsageMeter(self.request_id, salesman.distributor_id, salesman.id, uuid.UUID(session_id))
        upload = asyncio.create_task(self._upload(websocket, queue))
        download = asyncio.create_task(
            self._download(websocket, runner, queue, str(salesman.id), session_id, turn_timer, usage_meter)
        )
        done, pending = await asyncio.wait({upload, download}, return_when=asyncio.FIRST_COMPLETED)

        queue.close()
        for task in pending:
            task.cancel()
        await tool_trace.flush()  # the last tool calls are saved before the call is over
        await turn_timer.flush()  # and the turn under way, if the agent had started to answer it
        await usage_meter.flush()  # and what the call used, for the cost math
        for task in done:
            error = task.exception()
            # A browser that closes the connection mid-send is the normal end of a call, not an error.
            if error and not isinstance(error, WebSocketDisconnect | RuntimeError):
                logger.error(
                    "request_id: '%s' The voice call failed (session_id: %s)",
                    self.request_id,
                    session_id,
                    exc_info=safe_exc_info(error),
                )
        logger.info("request_id: '%s' Voice call ended (session_id: %s)", self.request_id, session_id)

    @staticmethod
    async def _create_session(runner: Any, salesman: UserResponse, session_id: str) -> None:
        """
        Makes ADK's session for this call with the salesman's ids in its state, so a tool knows who is calling
        (tools/session_state.py). They come from the login, never from the model. A fake runner without a session
        service (tests) is left alone.
        """
        session_service = getattr(runner, "session_service", None)
        if session_service is None:
            return
        await session_service.create_session(
            app_name=runner.app_name,
            user_id=str(salesman.id),
            session_id=session_id,
            state={DISTRIBUTOR_ID_KEY: str(salesman.distributor_id), SALESMAN_ID_KEY: str(salesman.id)},
        )

    async def _upload(self, websocket: WebSocket, queue: LiveRequestQueue) -> None:
        """
        Browser -> model. A binary frame is microphone audio, dropped while the salesman is muted (the browser stops
        sending too; this covers chunks already on the way). A text frame is JSON (schemas/voice.py): end the call,
        mute or unmute, or a line he corrected by typing.
        """
        muted = False
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return
            if message.get("text") is not None:
                try:
                    command = VoiceClientMessage.model_validate_json(message["text"])
                except ValueError:
                    logger.warning(
                        "request_id: '%s' A message from the browser was ignored: not valid", self.request_id
                    )
                    continue
                if command.type == "end":
                    return
                if command.type == "mute":
                    muted = command.muted is True
                    if muted:
                        queue.send_audio_stream_end()  # the model takes what it has heard so far and waits
                    logger.info("request_id: '%s' Microphone muted: %s", self.request_id, muted)
                elif command.text and command.text.strip():
                    logger.info(
                        "request_id: '%s' A typed correction was sent (chars: %d)", self.request_id, len(command.text)
                    )
                    queue.send_content(
                        types.Content(
                            role="user",
                            parts=[types.Part(text=typed_correction(command.text.strip(), command.replaces))],
                        )
                    )
            elif message.get("bytes") and not muted:
                queue.send_realtime(
                    types.Blob(data=message["bytes"], mime_type=GeminiLiveIntegration.INPUT_AUDIO_MIME_TYPE)
                )

    async def _download(
        self,
        websocket: WebSocket,
        runner: Any,
        queue: LiveRequestQueue,
        user_id: str,
        session_id: str,
        turn_timer: VoiceTurnTimer | None = None,
        usage_meter: UsageMeter | None = None,
    ) -> None:
        """Model -> browser: audio as binary frames, transcripts and turn signals as JSON events."""
        async for event in runner.run_live(
            user_id=user_id,
            session_id=session_id,
            live_request_queue=queue,
            run_config=self.integration.build_run_config(),
        ):
            if turn_timer is not None:
                turn_timer.observe(event)  # times how fast the agent starts to answer; never raises
            if usage_meter is not None:
                usage_meter.observe(event)  # counts the tokens of the call for the cost math; never raises

            if event.error_code or event.error_message:
                logger.error(
                    "request_id: '%s' The model reported an error (code: %s)", self.request_id, event.error_code
                )
                await self._send(websocket, VoiceServerEvent(type="error", message="The voice service had a problem."))

            for part in event.content.parts if event.content and event.content.parts else []:
                if part.inline_data and part.inline_data.data:
                    await websocket.send_bytes(part.inline_data.data)

            # A fragment (final=False) is appended by the browser; the final one carries the whole text.
            for speaker, transcription in (
                ("salesman", event.input_transcription),
                ("agent", event.output_transcription),
            ):
                if transcription and transcription.text:
                    await self._send(
                        websocket,
                        VoiceServerEvent(
                            type="transcript",
                            speaker=speaker,
                            text=transcription.text,
                            final=bool(transcription.finished),
                        ),
                    )

            if event.interrupted:
                await self._send(websocket, VoiceServerEvent(type="interrupted"))
            if event.turn_complete:
                await self._send(websocket, VoiceServerEvent(type="turn_complete"))

    def _default_runner(self, agent: Agent) -> Runner:
        """The real ADK runner. ADK's conversation state is in memory: this call is all it ever holds."""
        return Runner(
            app_name="bolo_order",
            agent=agent,
            session_service=InMemorySessionService(),
            auto_create_session=True,
        )

    @staticmethod
    async def _send(websocket: WebSocket, event: VoiceServerEvent) -> None:
        await websocket.send_json(event.model_dump(exclude_none=True))
