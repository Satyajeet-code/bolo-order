"""
Gemini Live Integration Module

Builds the voice agent and the session settings of one voice call (ADK run_live).

Facts checked against the ADK live docs (adk.dev/live) and the installed google-genai library on 2 Dec 2026:
- Python ADK ignores RunConfig.streaming_mode; calling Runner.run_live() is what makes a session live.
- For a live agent the response modality is always AUDIO. The text of both sides comes from transcription.
- Audio in is 16 kHz 16-bit mono PCM; audio out is 24 kHz.

Kept out for now, to add back when they are needed: speech-detection tuning, context-window compression and session
resumption (long calls), and custom vocabulary (shop and product names).
"""

from collections.abc import Callable, Sequence

from google.adk.agents import Agent
from google.adk.agents.run_config import RunConfig
from google.genai import types

import config
from prompts import salesman_agent_instruction
from tools.tool_trace import ToolTrace
from utils.logger import AppLogger

logger = AppLogger.get_logger(__file__)


class GeminiLiveIntegration:
    """
    Builds the ADK agent and RunConfig of one voice call.

    Attributes:
        request_id: Unique identifier for tracking the call across log lines
    """

    AGENT_NAME = "bolo_order_salesman"
    INPUT_AUDIO_MIME_TYPE = "audio/pcm;rate=16000"
    OUTPUT_AUDIO_SAMPLE_RATE = 24000

    def __init__(self, request_id: str):
        """
        Initialize the integration.

        Args:
            request_id: Unique request identifier
        """
        self.request_id = request_id
        logger.debug("request_id: '%s' GeminiLiveIntegration initialized", self.request_id)

    def build_run_config(self) -> RunConfig:
        """
        The session settings of one voice call: spoken answers, a transcript of both sides, and the voice.

        Returns:
            A RunConfig for Runner.run_live().
        """
        return RunConfig(
            response_modalities=["AUDIO"],
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=config.LIVE_VOICE_NAME)
                )
            ),
        )

    def build_agent(
        self, distributor_name: str, tools: Sequence[Callable] = (), tool_trace: ToolTrace | None = None
    ) -> Agent:
        """
        The voice agent of one distributor.

        Args:
            distributor_name: Used in the system prompt
            tools: The tool functions the model may call (async functions: ADK reads their signature and docstring)
            tool_trace: The hooks that time and save each tool call (they only watch, the tools answer as usual)

        Returns:
            An ADK Agent for Runner(...)
        """
        hooks = (
            {
                "before_tool_callback": tool_trace.before,
                "after_tool_callback": tool_trace.after,
                "on_tool_error_callback": tool_trace.on_error,
            }
            if tool_trace is not None
            else {}
        )
        agent = Agent(
            name=self.AGENT_NAME,
            model=config.LIVE_MODEL,
            instruction=salesman_agent_instruction(distributor_name),
            tools=list(tools),
            **hooks,
        )
        logger.debug("request_id: '%s' Agent built (tools: %d)", self.request_id, len(tools))
        return agent
