"""
Voice Schemas

The messages of the /ws/voice websocket.

Wire format:
- client -> server: a binary frame is one chunk of 16 kHz 16-bit mono PCM microphone audio (50-100 ms).
  Any text frame (the app sends {"type": "end"}) ends the call.
- server -> client: a binary frame is 24 kHz 16-bit mono PCM audio of the agent. A text frame is JSON
  (VoiceServerEvent).
"""

from typing import Literal

from pydantic import BaseModel


class VoiceServerEvent(BaseModel):
    """A text frame to the browser."""

    type: Literal["transcript", "interrupted", "turn_complete", "error"]
    speaker: Literal["salesman", "agent"] | None = None
    # For a transcript: a fragment to append to this speaker's line (final=False), or, when final=True, the whole line
    # of this turn, which replaces what was appended.
    text: str | None = None
    final: bool | None = None
    message: str | None = None
