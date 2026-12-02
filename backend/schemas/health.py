"""
Pydantic schemas of the health check.
"""

from typing import Literal

from pydantic import BaseModel


class HealthResponse(BaseModel):
    """
    status:
        ok        the database answers and pg_trgm is installed
        degraded  the database answers but pg_trgm is missing (the migrations were not run)
        error     the database did not answer
    """

    status: Literal["ok", "degraded", "error"]
    database: Literal["connected", "disconnected"]
    pg_trgm: bool
    server_version: str | None = None
