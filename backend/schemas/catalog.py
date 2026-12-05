"""
Catalog Schemas

What a lookup of a shop or a product returns. The names are Tally's own, exact: the model must pass them on unchanged.
"""

from typing import Literal

from pydantic import BaseModel, Field


class MatchCandidate(BaseModel):
    """One name from Tally that resembles what the salesman said."""

    name: str  # exactly as Tally has it
    score: float = Field(ge=0, le=1)
    unit: str | None = None  # products only: Tally's base unit, e.g. "pkt"


class MatchResult(BaseModel):
    """
    The outcome of matching a spoken name.

    accept  one clear winner: use it without asking
    ask     one or more plausible names: the agent asks the salesman which one (candidates, best first)
    retry   nothing is close enough: the agent asks him to say the name again
    """

    decision: Literal["accept", "ask", "retry"]
    candidates: list[MatchCandidate] = []
