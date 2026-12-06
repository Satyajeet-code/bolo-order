"""
The SQL of the dead_letters table, against a real PostgreSQL.

Needs TEST_DATABASE_URL (an empty database that has had `python -m scripts.migrate` run on it, so 0100 is in) and
skips itself without it. It never uses DATABASE_URL. Every test runs inside a transaction that is rolled back, so
nothing is left behind.
"""

import os
import uuid
from dataclasses import replace
from datetime import UTC, datetime

import asyncpg
import pytest

from repository.dead_letter_repository import DeadLetterRepository
from services.outbox.types import OutboxRow

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL is not set")


@pytest.fixture
async def conn():
    connection = await asyncpg.connect(TEST_DATABASE_URL)
    transaction = connection.transaction()
    await transaction.start()
    try:
        yield connection
    finally:
        await transaction.rollback()
        await connection.close()


async def _distributor(conn) -> uuid.UUID:
    return await conn.fetchval("INSERT INTO distributors (name) VALUES ('Test Distributors') RETURNING id")


async def _user(conn, distributor_id: uuid.UUID, role: str) -> uuid.UUID:
    return await conn.fetchval(
        "INSERT INTO users (distributor_id, email, password_hash, role) VALUES ($1, $2, 'x', $3) RETURNING id",
        distributor_id,
        f"{uuid.uuid4().hex[:12]}@example.com",
        role,
    )


async def _admin(conn, distributor_id: uuid.UUID) -> uuid.UUID:
    """A distribution has exactly one admin (a unique index), so call this at most once per distribution."""
    return await _user(conn, distributor_id, "admin")


async def _row(conn, distributor_id: uuid.UUID, **overrides) -> OutboxRow:
    """An outbox job for a real order (dead_letters.order_id is a foreign key to orders)."""
    salesman = await _user(conn, distributor_id, "salesman")
    order_id = await conn.fetchval(
        """
        INSERT INTO orders (distributor_id, salesman_id, session_id, shop_name, idempotency_key)
        VALUES ($1, $2, $3, 'Sharma General Store', $4) RETURNING id
        """,
        distributor_id,
        salesman,
        uuid.uuid4(),
        uuid.uuid4(),
    )
    values = {
        "id": uuid.uuid4(),
        "distributor_id": distributor_id,
        "order_id": order_id,
        "target": "whatsapp",
        "action": "confirm",
        "payload": {},
        "status": "in_progress",
        "attempts": 8,
        "max_attempts": 8,
        "created_at": datetime.now(UTC),
        "last_error": None,
    }
    values.update(overrides)
    return OutboxRow(**values)


def _repo(conn) -> DeadLetterRepository:
    return DeadLetterRepository(request_id="test", conn=conn)


async def test_recording_the_same_job_twice_leaves_one_row(conn):
    distributor = await _distributor(conn)
    repo, row = _repo(conn), await _row(conn, distributor)

    assert await repo.record(row, "first") is True
    assert await repo.record(row, "second") is False

    rows = await conn.fetch("SELECT final_error, alerted_at FROM dead_letters WHERE outbox_id = $1", row.id)
    assert len(rows) == 1
    assert rows[0]["final_error"] == "first"  # the duplicate call changed nothing
    assert rows[0]["alerted_at"] is not None


async def test_a_retried_job_that_dies_again_is_recorded_as_a_new_failure(conn):
    distributor = await _distributor(conn)
    admin = await _admin(conn, distributor)
    repo, row = _repo(conn), await _row(conn, distributor)
    await repo.record(row, "first death")
    assert await repo.mark_retried(row.id, admin, distributor) is True

    again = replace(row, attempts=3)  # the same job, failing again
    assert await repo.record(again, "second death") is True  # the alert fires again

    stored = await conn.fetchrow("SELECT * FROM dead_letters WHERE outbox_id = $1", row.id)
    assert (stored["final_error"], stored["attempts"]) == ("second death", 3)
    assert stored["retried_at"] is None and stored["retried_by"] is None
    assert await conn.fetchval("SELECT count(*) FROM dead_letters WHERE outbox_id = $1", row.id) == 1


async def test_mark_retried_only_finds_the_same_distributions_dead_letters(conn):
    mine, other = await _distributor(conn), await _distributor(conn)
    admin = await _admin(conn, mine)
    repo, row = _repo(conn), await _row(conn, mine)
    await repo.record(row, "failed")

    assert await repo.mark_retried(row.id, admin, other) is False
    assert await repo.mark_retried(uuid.uuid4(), admin, mine) is False
    assert await repo.mark_retried(row.id, admin, mine) is True
    stored = await conn.fetchrow("SELECT retried_at, retried_by FROM dead_letters WHERE outbox_id = $1", row.id)
    assert stored["retried_at"] is not None and stored["retried_by"] == admin


async def test_the_list_is_newest_first_and_can_be_limited_to_one_distribution(conn):
    mine, other = await _distributor(conn), await _distributor(conn)
    repo = _repo(conn)
    first, second, foreign = await _row(conn, mine), await _row(conn, mine), await _row(conn, other)
    for row in (first, second, foreign):
        await repo.record(row, "failed")
        await conn.execute("SELECT pg_sleep(0.01)")  # moved_at = now() is the transaction start, so move it by hand
        await conn.execute("UPDATE dead_letters SET moved_at = clock_timestamp() WHERE outbox_id = $1", row.id)

    only_mine = await repo.list_recent(mine, 10)
    assert [r["outbox_id"] for r in only_mine] == [second.id, first.id]
    assert len(await repo.list_recent(None, 10)) == 3
    assert len(await repo.list_recent(mine, 1)) == 1
    assert "payload" not in only_mine[0].keys()
