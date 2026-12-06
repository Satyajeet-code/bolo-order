"""
Voice Schemas

The messages of the /ws/voice websocket.

Wire format:
- client -> server: a binary frame is one chunk of 16 kHz 16-bit mono PCM microphone audio (50-100 ms).
  A text frame is JSON (VoiceClientMessage): {"type": "end"} ends the call, {"type": "mute", "muted": true} stops the
  model hearing the microphone (false lets it hear again), and {"type": "text", "text": "...", "replaces": "..."} is a
  line the salesman corrected by typing. A text frame that is none of these is ignored.
- server -> client: a binary frame is 24 kHz 16-bit mono PCM audio of the agent. A text frame is JSON
  (VoiceServerEvent).
"""

from typing import Literal

from pydantic import BaseModel, Field

MAX_TYPED_CHARS = 500


class VoiceClientMessage(BaseModel):
    """A text frame from the browser."""

    type: Literal["end", "mute", "text"]
    muted: bool | None = None  # for "mute"
    text: str | None = Field(default=None, max_length=MAX_TYPED_CHARS)  # for "text": what he really said
    replaces: str | None = Field(default=None, max_length=MAX_TYPED_CHARS)  # for "text": what the agent had heard


class VoiceServerEvent(BaseModel):
    """A text frame to the browser."""

    type: Literal["transcript", "interrupted", "turn_complete", "error"]
    speaker: Literal["salesman", "agent"] | None = None
    # For a transcript: a fragment to append to this speaker's line (final=False), or, when final=True, the whole line
    # of this turn, which replaces what was appended.
    text: str | None = None
    final: bool | None = None
    message: str | None = None
