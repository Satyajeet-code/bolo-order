"""
The SQL of the whatsapp_messages and webhook_events tables, against a real PostgreSQL.

Needs TEST_DATABASE_URL (an empty database that has had `python -m scripts.migrate` run on it, so 0101 is in) and
skips itself without it. It never uses DATABASE_URL. Every test runs inside a transaction that is rolled back, so
nothing is left behind.
"""

import json
import os
import uuid

import asyncpg
import pytest

from repository.whatsapp_message_repository import WhatsAppMessageRepository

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


async def _order(conn) -> uuid.UUID:
    """A real order (whatsapp_messages.order_id is a foreign key to orders), with its distribution and salesman."""
    distributor = await conn.fetchval("INSERT INTO distributors (name) VALUES ('Test Distributors') RETURNING id")
    salesman = await conn.fetchval(
        "INSERT INTO users (distributor_id, email, password_hash, role) VALUES ($1, $2, 'x', 'salesman') RETURNING id",
        distributor,
        f"{uuid.uuid4().hex[:12]}@example.com",
    )
    return await conn.fetchval(
        """
        INSERT INTO orders (distributor_id, salesman_id, session_id, shop_name, idempotency_key)
        VALUES ($1, $2, $3, 'Sharma General Store', $4) RETURNING id
        """,
        distributor,
        salesman,
        uuid.uuid4(),
        uuid.uuid4(),
    )


def _repo(conn) -> WhatsAppMessageRepository:
    return WhatsAppMessageRepository(request_id="test", conn=conn)


async def _state(conn, outbox_id):
    return await conn.fetchrow(
        "SELECT status, wamid, error_title FROM whatsapp_messages WHERE outbox_id = $1", outbox_id
    )


async def test_a_first_try_creates_one_queued_row_and_a_second_call_changes_nothing(conn):
    repo, order, job = _repo(conn), await _order(conn), uuid.uuid4()

    assert await repo.get_by_outbox_id(job) is None
    await repo.ensure_queued(job, order)
    await repo.ensure_queued(job, order)

    assert await conn.fetchval("SELECT count(*) FROM whatsapp_messages WHERE outbox_id = $1", job) == 1
    assert (await _state(conn, job))["status"] == "queued"


async def test_mark_sent_moves_queued_to_sent_to_api_and_stores_the_wamid(conn):
    repo, order, job = _repo(conn), await _order(conn), uuid.uuid4()
    await repo.ensure_queued(job, order)

    await repo.mark_sent(job, "wamid.ABC")

    state = await _state(conn, job)
    assert (state["status"], state["wamid"]) == ("sent_to_api", "wamid.ABC")


async def test_mark_sent_without_an_id_still_marks_the_row_as_sent_so_a_retry_cannot_send_again(conn):
    repo, order, job = _repo(conn), await _order(conn), uuid.uuid4()
    await repo.ensure_queued(job, order)

    await repo.mark_sent(job, None)

    state = await _state(conn, job)
    assert (state["status"], state["wamid"]) == ("sent_to_api", None)


async def test_mark_sent_keeps_a_status_that_the_webhook_already_moved_further(conn):
    repo, order, job = _repo(conn), await _order(conn), uuid.uuid4()
    await repo.ensure_queued(job, order)
    await conn.execute("UPDATE whatsapp_messages SET status = 'delivered' WHERE outbox_id = $1", job)

    await repo.mark_sent(job, "wamid.LATE")

    state = await _state(conn, job)
    assert (state["status"], state["wamid"]) == ("delivered", "wamid.LATE")


async def test_a_failed_row_goes_back_to_queued_when_the_job_is_tried_again(conn):
    repo, order, job = _repo(conn), await _order(conn), uuid.uuid4()
    await repo.ensure_queued(job, order)
    await repo.mark_failed(job, "http_400")
    assert (await _state(conn, job))["status"] == "failed"

    await repo.ensure_queued(job, order)

    state = await _state(conn, job)
    assert (state["status"], state["error_title"]) == ("queued", None)


async def test_ensure_queued_never_touches_a_row_that_was_sent(conn):
    repo, order, job = _repo(conn), await _order(conn), uuid.uuid4()
    await repo.ensure_queued(job, order)
    await repo.mark_sent(job, "wamid.ABC")

    await repo.ensure_queued(job, order)

    assert (await _state(conn, job))["status"] == "sent_to_api"


async def test_mark_failed_cannot_fail_a_message_that_was_already_sent(conn):
    repo, order, job = _repo(conn), await _order(conn), uuid.uuid4()
    await repo.ensure_queued(job, order)
    await repo.mark_sent(job, "wamid.ABC")

    await repo.mark_failed(job, "http_400")

    assert (await _state(conn, job))["status"] == "sent_to_api"


async def test_two_messages_cannot_share_a_wamid(conn):
    repo, order = _repo(conn), await _order(conn)
    first, second = uuid.uuid4(), uuid.uuid4()
    await repo.ensure_queued(first, order)
    await repo.ensure_queued(second, order)
    await repo.mark_sent(first, "wamid.SAME")

    with pytest.raises(asyncpg.UniqueViolationError):
        await repo.mark_sent(second, "wamid.SAME")


async def test_a_status_outside_the_list_is_refused(conn):
    repo, order, job = _repo(conn), await _order(conn), uuid.uuid4()
    await repo.ensure_queued(job, order)

    with pytest.raises(asyncpg.CheckViolationError):
        await conn.execute("UPDATE whatsapp_messages SET status = 'teleported' WHERE outbox_id = $1", job)


async def test_the_same_webhook_event_can_be_stored_only_once(conn):
    insert = """
        INSERT INTO webhook_events (source, event_id, payload) VALUES ('whatsapp', $1, $2::jsonb)
        ON CONFLICT (source, event_id) DO NOTHING RETURNING id
    """
    first = await conn.fetchval(insert, "wamid.ABC:delivered", json.dumps({"n": 1}))
    again = await conn.fetchval(insert, "wamid.ABC:delivered", json.dumps({"n": 2}))
    other_status = await conn.fetchval(insert, "wamid.ABC:read", json.dumps({"n": 3}))

    assert first is not None and again is None  # the repeat is recognised as a duplicate
    assert other_status is not None  # one message produces several statuses, so the wamid alone is not the key
