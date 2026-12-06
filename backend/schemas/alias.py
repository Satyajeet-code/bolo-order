"""
Alias Schemas

The nicknames a distributor gives to shops and products ("parle" for "Parle-G Carton").
"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

AliasKind = Literal["shop", "product"]


class AddAliasRequest(BaseModel):
    """A new nickname. `target` must be a name that Tally holds right now, exactly."""

    kind: AliasKind
    alias: str = Field(min_length=1, max_length=100)
    target: str = Field(min_length=1, max_length=200)


class AliasResponse(BaseModel):
    """One nickname."""

    id: UUID
    kind: AliasKind
    alias: str
    target: str


class AliasTargets(BaseModel):
    """The names Tally holds for one kind, for the admin to pick from."""

    kind: AliasKind
    names: list[str]
