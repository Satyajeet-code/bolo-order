"""Checks the database guarantees (unique keys, append-only audit log) against a real PostgreSQL.

Needs TEST_DATABASE_URL pointing to an EMPTY database; skips itself when it is not set. The test applies the
migrations, then drops everything it created.
"""

import os
import uuid

import asyncpg
import pytest

import config
from scripts import migrate

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL is not set")


@pytest.fixture
async def conn(monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", TEST_DATABASE_URL)
    await migrate.run()
    connection = await asyncpg.connect(TEST_DATABASE_URL)
    tx = connection.transaction()
    await tx.start()
    yield connection
    await tx.rollback()
    await connection.close()


async def _order(conn) -> uuid.UUID:
    dist = await conn.fetchval("INSERT INTO distributors (name, tally_company_name) VALUES ('D', 'D') RETURNING id")
    user = await conn.fetchval(
        "INSERT INTO users (distributor_id, name, role, phone) VALUES ($1, 'R', 'salesman', '+911') RETURNING id", dist
    )
    shop = await conn.fetchval(
        "INSERT INTO shops (distributor_id, tally_ledger_name, display_name) VALUES ($1, 'S', 'S') RETURNING id", dist
    )
    return await conn.fetchval(
        "INSERT INTO orders (distributor_id, shop_id, salesman_id, idempotency_key) "
        "VALUES ($1, $2, $3, $4) RETURNING id",
        dist,
        shop,
        user,
        uuid.uuid4(),
    )


async def _fails(conn, sql: str, *args, exc=asyncpg.PostgresError) -> None:
    await conn.execute("SAVEPOINT s")
    with pytest.raises(exc):
        await conn.execute(sql, *args)
    await conn.execute("ROLLBACK TO SAVEPOINT s")


async def test_duplicate_outbox_and_erp_commit_are_rejected(conn):
    order_id = await _order(conn)
    dist = await conn.fetchval("SELECT distributor_id FROM orders WHERE id = $1", order_id)
    outbox = "INSERT INTO outbox (distributor_id, order_id, target, action) VALUES ($1, $2, 'tally', 'create')"
    await conn.execute(outbox, dist, order_id)
    await _fails(conn, outbox, dist, order_id, exc=asyncpg.UniqueViolationError)

    commit = "INSERT INTO erp_commits (distributor_id, order_id, target, external_id) VALUES ($1, $2, 'tally', 'BO-1')"
    await conn.execute(commit, dist, order_id)
    await _fails(conn, commit, dist, order_id, exc=asyncpg.UniqueViolationError)


async def test_duplicate_idempotency_key_is_rejected(conn):
    order_id = await _order(conn)
    key = await conn.fetchval("SELECT idempotency_key FROM orders WHERE id = $1", order_id)
    await _fails(
        conn,
        "INSERT INTO orders (distributor_id, shop_id, salesman_id, idempotency_key) "
        "SELECT distributor_id, shop_id, salesman_id, $1 FROM orders WHERE id = $2",
        key,
        order_id,
        exc=asyncpg.UniqueViolationError,
    )


async def test_audit_log_is_append_only(conn):
    await conn.execute("INSERT INTO audit_log (actor, kind) VALUES ('system', 'state_change')")
    await _fails(conn, "UPDATE audit_log SET actor = 'x'")
    await _fails(conn, "DELETE FROM audit_log")
    await _fails(conn, "TRUNCATE audit_log")


async def test_chat_history_keeps_salesman_and_turn_unique(conn):
    order_id = await _order(conn)
    order = await conn.fetchrow("SELECT distributor_id, salesman_id FROM orders WHERE id = $1", order_id)
    session_id = await conn.fetchval(
        "INSERT INTO voice_sessions (distributor_id, salesman_id) VALUES ($1, $2) RETURNING id",
        order["distributor_id"],
        order["salesman_id"],
    )
    insert = (
        "INSERT INTO chat_history (distributor_id, session_id, salesman_id, turn_no, speaker, message_text) "
        "VALUES ($1, $2, $3, $4, $5, 'text')"
    )
    await conn.execute(insert, order["distributor_id"], session_id, order["salesman_id"], 1, "salesman")
    await conn.execute(insert, order["distributor_id"], session_id, order["salesman_id"], 1, "agent")

    # the same speaker twice in one turn
    await _fails(
        conn,
        insert,
        order["distributor_id"],
        session_id,
        order["salesman_id"],
        1,
        "salesman",
        exc=asyncpg.UniqueViolationError,
    )
    # a salesman who does not own the session
    other = await conn.fetchval(
        "INSERT INTO users (distributor_id, name, role, phone) VALUES ($1, 'Other', 'salesman', '+912') RETURNING id",
        order["distributor_id"],
    )
    await _fails(
        conn,
        insert,
        order["distributor_id"],
        session_id,
        other,
        2,
        "salesman",
        exc=asyncpg.ForeignKeyViolationError,
    )
