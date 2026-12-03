"""
Security helpers for login: password hashing, generated passwords and session tokens.

- Passwords are hashed with Argon2id (argon2-cffi, its default cost settings: 64 MiB, 3 passes), the algorithm OWASP
  lists first. A hash takes tens of milliseconds of CPU, so it runs in a worker thread and never blocks the event
  loop (every function that hashes or verifies is async).
- A session token is 32 random bytes. The browser keeps the token; the database keeps only its SHA-256 hash. A
  token is already random, so a fast hash is right for it (a slow one is for human-chosen passwords).
- Nothing in here logs, and no secret is ever returned except the generated password and the new token, once.
"""

import asyncio
import hashlib
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

# No ambiguous characters (0 O 1 l I), because the admin passes the password on by message or by voice.
_PASSWORD_ALPHABET = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
GENERATED_PASSWORD_LENGTH = 14  # about 80 bits of randomness

_hasher = PasswordHasher()

# A real hash of a random password. Logging in with an unknown email verifies against it, so a wrong email takes as
# long as a wrong password and the answer does not reveal which emails exist.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


async def hash_password(password: str) -> str:
    """The Argon2id hash of a password (the string to store)."""
    return await asyncio.to_thread(_hasher.hash, password)


async def verify_password(password: str, password_hash: str | None) -> bool:
    """
    True when the password matches the stored hash. Never raises for a wrong password or a damaged hash.

    Args:
        password: What the person typed
        password_hash: The stored hash, or None when there is no such user (a dummy check is done instead)
    """
    try:
        return await asyncio.to_thread(_hasher.verify, password_hash or _DUMMY_HASH, password) and bool(password_hash)
    except (VerificationError, InvalidHashError):
        return False


def generate_password() -> str:
    """A random password for a salesman, from a cryptographically secure source."""
    return "".join(secrets.choice(_PASSWORD_ALPHABET) for _ in range(GENERATED_PASSWORD_LENGTH))


def new_session_token() -> str:
    """A new random login token (URL-safe text) for the cookie."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """The SHA-256 hash of a session token, as stored in auth_sessions.token_hash."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
