"""
Connector Schemas

The messages between the backend and the Bolo Connector (the script on the Windows PC that runs TallyPrime), over the
websocket /ws/connector. The frames are JSON text. The same shapes are written out by hand in
connector/bolo_connector.py, which is a standalone script and imports nothing from here: change both together.

backend -> connector
    {"type": "request", "id": ..., "method": "GET" | "POST", "body": <XML text or null>, "timeout_s": ...}
connector -> backend
    {"type": "response", "id": ..., "status": <Tally's HTTP status>, "body_b64": <Tally's raw answer, base64>}
    or {"type": "response", "id": ..., "error": <a code from CONNECTOR_ERRORS>}

The answer travels as base64 of the raw bytes, so the backend decodes it exactly as it would a direct answer (UTF-8, or
UTF-16 with a byte-order mark). Nothing in a message is ever logged: it holds order contents and shop names.
"""

from typing import Literal

from pydantic import BaseModel, Field

# What the connector says when it could not get an answer from Tally.
CONNECTOR_ERRORS = ("tally_unreachable", "tally_timeout", "bad_request", "too_large")


class ConnectorRequest(BaseModel):
    type: Literal["request"] = "request"
    id: str
    method: Literal["GET", "POST"]
    body: str | None = None
    timeout_s: float = Field(gt=0, le=120)


class ConnectorResponse(BaseModel):
    type: Literal["response"]
    id: str
    status: int | None = None
    body_b64: str | None = None
    error: str | None = None
