"""
The accounts flow through the real app and a real database: register, login, logout, adding salesmen.

Needs TEST_DATABASE_URL (an empty database that has had `python -m scripts.migrate` run on it) and skips itself
without it. It never uses DATABASE_URL, so it can never touch the development data.
"""

import os
import uuid

import asyncpg
import httpx
import pytest

import config
from database import db
from main import app

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL is not set")

PASSWORD = "a long enough password"


@pytest.fixture
async def pool(monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", TEST_DATABASE_URL)
    await db.connect()
    yield db.pool
    await db.disconnect()


@pytest.fixture
async def client(pool):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


def _email() -> str:
    return f"{uuid.uuid4().hex[:12]}@example.com"


async def _register(http: httpx.AsyncClient, email: str | None = None, name: str = "Sharma Distributors"):
    email = email or _email()
    response = await http.post(
        "/api/auth/register", json={"distribution_name": name, "email": email, "password": PASSWORD}
    )
    return email, response


async def test_registering_makes_the_person_the_admin_and_logs_them_in(client):
    email, response = await _register(client)

    assert response.status_code == 201
    body = response.json()
    assert body["role"] == "admin" and body["email"] == email and body["distributor_name"] == "Sharma Distributors"
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "samesite=lax" in cookie.lower()

    me = await client.get("/api/auth/me")
    assert me.status_code == 200 and me.json()["id"] == body["id"]


async def test_the_password_is_stored_only_as_a_hash_and_the_token_only_as_a_hash(client, pool):
    email, response = await _register(client)
    token = client.cookies.get(config.SESSION_COOKIE_NAME)

    async with pool.acquire() as conn:
        stored = await conn.fetchval("SELECT password_hash FROM users WHERE email = $1", email)
        session_rows = await conn.fetchval("SELECT count(*) FROM auth_sessions WHERE token_hash = $1", token)

    assert stored.startswith("$argon2id$") and PASSWORD not in stored
    assert session_rows == 0  # the raw token is not in the table: only its hash is


async def test_the_same_email_cannot_register_twice_whatever_its_case(client):
    email, _ = await _register(client)

    _, again = await _register(client, email=email.upper())

    assert again.status_code == 409


async def test_a_short_password_or_a_bad_email_is_refused(client):
    short = await client.post(
        "/api/auth/register", json={"distribution_name": "X", "email": _email(), "password": "short"}
    )
    bad_email = await client.post(
        "/api/auth/register", json={"distribution_name": "X", "email": "not-an-email", "password": PASSWORD}
    )

    assert short.status_code == 422 and bad_email.status_code == 422


async def test_login_works_with_the_right_password_and_gives_one_answer_for_every_failure(client):
    email, _ = await _register(client)
    await client.post("/api/auth/logout")

    wrong_password = await client.post("/api/auth/login", json={"email": email, "password": "wrong password!"})
    unknown_email = await client.post("/api/auth/login", json={"email": _email(), "password": PASSWORD})
    ok = await client.post("/api/auth/login", json={"email": email.upper(), "password": PASSWORD})

    assert wrong_password.status_code == unknown_email.status_code == 401
    assert wrong_password.json() == unknown_email.json()
    assert ok.status_code == 200 and (await client.get("/api/auth/me")).status_code == 200


async def test_logout_ends_the_session_on_the_server_too(client):
    await _register(client)
    token = client.cookies.get(config.SESSION_COOKIE_NAME)

    assert (await client.post("/api/auth/logout")).status_code == 204

    client.cookies.set(config.SESSION_COOKIE_NAME, token)  # a copy of the old cookie no longer works
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_no_login_means_401_everywhere(client):
    assert (await client.get("/api/auth/me")).status_code == 401
    assert (await client.get("/api/salesmen")).status_code == 401
    assert (await client.post("/api/salesmen", json={"email": _email()})).status_code == 401


async def test_an_expired_session_is_refused(client, pool):
    await _register(client)
    async with pool.acquire() as conn:
        await conn.execute("UPDATE auth_sessions SET expires_at = now() - interval '1 minute'")

    assert (await client.get("/api/auth/me")).status_code == 401


async def test_the_admin_adds_a_salesman_who_can_then_log_in_with_the_generated_password(client, pool):
    await _register(client)
    salesman_email = _email()

    added = await client.post("/api/salesmen", json={"email": salesman_email.upper()})

    assert added.status_code == 201
    created = added.json()
    assert created["email"] == salesman_email and created["active"] is True and len(created["password"]) >= 12
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT password_hash, role FROM users WHERE email = $1", salesman_email)
    assert row["role"] == "salesman" and created["password"] not in row["password_hash"]

    listed = (await client.get("/api/salesmen")).json()
    assert [s["email"] for s in listed] == [salesman_email] and "password" not in listed[0]

    await client.post("/api/auth/logout")
    login = await client.post("/api/auth/login", json={"email": salesman_email, "password": created["password"]})
    assert login.status_code == 200 and login.json()["role"] == "salesman"


async def test_a_salesman_cannot_add_or_list_salesmen(client):
    await _register(client)
    salesman_email = _email()
    password = (await client.post("/api/salesmen", json={"email": salesman_email})).json()["password"]
    await client.post("/api/auth/logout")
    await client.post("/api/auth/login", json={"email": salesman_email, "password": password})

    assert (await client.post("/api/salesmen", json={"email": _email()})).status_code == 403
    assert (await client.get("/api/salesmen")).status_code == 403


async def test_an_email_that_exists_cannot_be_added_as_a_salesman(client):
    admin_email, _ = await _register(client)

    assert (await client.post("/api/salesmen", json={"email": admin_email})).status_code == 409


async def test_an_admin_sees_only_the_salesmen_of_their_own_distribution(client):
    await _register(client, name="First")
    first_salesman = _email()
    await client.post("/api/salesmen", json={"email": first_salesman})
    await client.post("/api/auth/logout")

    await _register(client, name="Second")

    assert (await client.get("/api/salesmen")).json() == []


async def test_a_switched_off_account_cannot_log_in_and_its_session_stops_working(client, pool):
    email, _ = await _register(client)
    async with pool.acquire() as conn:
        await conn.execute("UPDATE users SET active = false WHERE email = $1", email)

    assert (await client.get("/api/auth/me")).status_code == 401
    assert (await client.post("/api/auth/login", json={"email": email, "password": PASSWORD})).status_code == 401


async def test_a_distribution_can_have_only_one_admin(pool):
    async with pool.acquire() as conn:
        distributor_id = await conn.fetchval("INSERT INTO distributors (name) VALUES ('One') RETURNING id")
        await conn.execute(
            "INSERT INTO users (distributor_id, email, password_hash, role) VALUES ($1, $2, 'x', 'admin')",
            distributor_id,
            _email(),
        )
        with pytest.raises(asyncpg.UniqueViolationError):
            await conn.execute(
                "INSERT INTO users (distributor_id, email, password_hash, role) VALUES ($1, $2, 'x', 'admin')",
                distributor_id,
                _email(),
            )
