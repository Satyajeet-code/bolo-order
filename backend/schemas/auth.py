"""
Auth Schemas

The bodies of the login, registration and salesman endpoints.
"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, EmailStr, Field, StringConstraints

MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 128  # a limit keeps a huge body from making the hash slow


def _lower(value: str) -> str:
    return value.strip().lower()


# An email address, trimmed and in lower case (the database stores and compares it that way).
Email = Annotated[EmailStr, AfterValidator(_lower)]


class RegisterRequest(BaseModel):
    """A new distribution and its admin (the person who is registering)."""

    distribution_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    email: Email
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)


class LoginRequest(BaseModel):
    """An email and a password. The length limit is only there to protect the hash from a huge body."""

    email: Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, min_length=1, max_length=254)]
    password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)


class UserResponse(BaseModel):
    """The signed-in person."""

    id: UUID
    email: str
    role: Literal["admin", "salesman"]
    distributor_id: UUID
    distributor_name: str


class CreateSalesmanRequest(BaseModel):
    """The email address of a new salesman. The password is made by the server."""

    email: Email


class SalesmanResponse(BaseModel):
    """A salesman of the admin's distribution."""

    id: UUID
    email: str
    active: bool
    created_at: datetime


class SalesmanCreatedResponse(SalesmanResponse):
    """
    A salesman that was just added. `password` is shown this once, so the admin can pass it on: only its hash is
    stored, so it cannot be shown again.
    """

    password: str
