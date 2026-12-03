"""Password hashing, generated passwords and session tokens. No database."""

import re

from utils.security import (
    GENERATED_PASSWORD_LENGTH,
    generate_password,
    hash_password,
    hash_token,
    new_session_token,
    verify_password,
)


async def test_a_password_verifies_against_its_hash_and_nothing_else():
    password_hash = await hash_password("correct horse battery")

    assert password_hash.startswith("$argon2id$")
    assert "correct horse" not in password_hash
    assert await verify_password("correct horse battery", password_hash)
    assert not await verify_password("correct horse batterx", password_hash)


async def test_the_same_password_gets_a_different_hash_each_time():
    assert await hash_password("same password") != await hash_password("same password")


async def test_verifying_without_a_hash_or_with_a_damaged_hash_is_simply_false():
    assert not await verify_password("anything at all", None)
    assert not await verify_password("anything at all", "not-a-hash")


def test_generated_passwords_are_long_random_and_easy_to_read_out():
    passwords = {generate_password() for _ in range(50)}

    assert len(passwords) == 50
    for password in passwords:
        assert len(password) == GENERATED_PASSWORD_LENGTH
        assert re.fullmatch(r"[A-Za-z2-9]+", password)
        assert not set(password) & set("0O1lI")


def test_session_tokens_are_random_and_only_their_hash_is_stored():
    first, second = new_session_token(), new_session_token()

    assert first != second and len(first) >= 40
    assert hash_token(first) == hash_token(first)
    assert hash_token(first) != hash_token(second)
    assert first not in hash_token(first) and len(hash_token(first)) == 64
