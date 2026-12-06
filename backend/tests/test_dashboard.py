"""
Tests of the owner's dashboard: the day's numbers, how fast the agent answers, how fast the tools answer, and the live
trace, read from a real throwaway database (TEST_DATABASE_URL, skipped without it).

Every test makes its own distributions and seeds known rows, so each number below is worked out by hand. Percentiles
are the database's (continuous): for 100, 200, 300, 400, 1000 the median is 300 and p95 is 400 + 0.8 x 600 = 880.
"""

import logging
import os
import re
import uuid
from uuid import UUID

import httpx
import pytest

import config
from database import Database
from main import app
from schemas.dashboard import Dashboard
from services.dashboard_service import DashboardService
from utils.errors import DashboardUnavailable

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
needs_database = pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL is not set")


@pytest.fixture
async def database(monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", TEST_DATABASE_URL)
    test_database = Database()
    await test_database.connect()
    yield test_database
    await test_database.disconnect()


async def make_distribution(database) -> tuple[UUID, UUID, UUID]:
    """A distribution with an owner and a salesman: (distributor_id, owner_id, salesman_id)."""
    async with database.acquire() as conn:
        distributor_id = await conn.fetchval(
            "INSERT INTO distributors (name) VALUES ('Dash Distributors') RETURNING id"
        )
        owner_id = await conn.fetchval(
            "INSERT INTO users (distributor_id, email, password_hash, role) VALUES ($1, $2, 'x', 'admin') RETURNING id",
            distributor_id,
            f"{uuid.uuid4()}@example.com",
        )
        salesman_id = await conn.fetchval(
            "INSERT INTO users (distributor_id, email, password_hash, role) "
            "VALUES ($1, $2, 'x', 'salesman') RETURNING id",
            distributor_id,
            f"{uuid.uuid4()}@example.com",
        )
    return distributor_id, owner_id, salesman_id


async def add_order(database, team, status: str, number: str | None, total: float, posted_hours_ago: float | None):
    """One order of one line of this total. posted_hours_ago sets when it was posted (None: never). Returns its id."""
    distributor_id, _, salesman_id = team
    async with database.acquire() as conn:
        order_id = await conn.fetchval(
            """
            INSERT INTO orders (distributor_id, salesman_id, session_id, shop_name, status, idempotency_key, number,
                                posted_at)
            VALUES ($1, $2, $3, 'Sharma General Store', $4, $5, $6, now() - make_interval(secs => $7))
            RETURNING id
            """,
            distributor_id,
            salesman_id,
            uuid.uuid4(),
            status,
            uuid.uuid4(),
            number,
            None if posted_hours_ago is None else posted_hours_ago * 3600,
        )
        await conn.execute(
            "INSERT INTO order_lines (order_id, item_name, unit, packets, unit_price, line_total) "
            "VALUES ($1, 'Parle-G Carton', 'pkt', 1, $2, $2)",
            order_id,
            total,
        )
    return order_id


async def add_approval(database, team, order_id, status: str, expires_in_minutes: float):
    distributor_id, owner_id, salesman_id = team
    decided = status in ("approved", "rejected")
    async with database.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO approvals (distributor_id, order_id, requested_by, reason, status, credit_limit, credit_used,
                                   order_total, decided_by, decided_at, expires_at)
            VALUES ($1, $2, $3, 'credit_limit', $4, 45000, 40000, 5400,
                    $5, CASE WHEN $6 THEN now() END, now() + make_interval(mins => $7))
            """,
            distributor_id,
            order_id,
            salesman_id,
            status,
            owner_id if decided else None,
            decided,
            expires_in_minutes,
        )


async def add_tool_call(database, team, tool, status, duration_ms, seconds_ago, code=None, number=None):
    distributor_id, _, salesman_id = team
    async with database.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO tool_calls (distributor_id, salesman_id, session_id, tool, status, error_message, duration_ms,
                                    order_number, created_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, now() - make_interval(secs => $9))
            """,
            distributor_id,
            salesman_id,
            uuid.uuid4(),
            tool,
            status,
            code,
            duration_ms,
            number,
            float(seconds_ago),
        )


async def add_turn(database, team, ttft_ms, had_tools=False, late=False, hours_ago=0.0):
    distributor_id, _, salesman_id = team
    async with database.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO voice_turns (distributor_id, salesman_id, session_id, ttft_ms, anchor, had_tools,
                                     late_transcript, created_at)
            VALUES ($1, $2, $3, $4, 'transcript', $5, $6, now() - make_interval(secs => $7))
            """,
            distributor_id,
            salesman_id,
            uuid.uuid4(),
            ttft_ms,
            had_tools,
            late,
            hours_ago * 3600,
        )


async def seed_busy_day(database, team):
    """
    The day of the first distribution:
      orders  BO-1001 posted today 1620; BO-1002 posted today 5400 and approved by the owner; BO-1003 posted today 100
              then cancelled; BO-1000 posted 36 hours ago 999; a draft; an order held for the owner (and one whose
              approval ran out)
      tools   100, 200, 300, 400 and 1000 ms (one of them an error), a 60 s wait of request_approval, and one 5 s call
              from 30 hours ago
      turns   no tools 400/500/600/700/1500; with tools 2000/3000; one late (100); one from 30 hours ago (9000)
    """
    await add_order(database, team, "posted", "BO-1001", 1620, 1)
    approved = await add_order(database, team, "posted", "BO-1002", 5400, 1)
    await add_approval(database, team, approved, "approved", 10)
    cancelled = await add_order(database, team, "reversed", "BO-1003", 100, 1)
    async with database.acquire() as conn:
        await conn.execute(
            "INSERT INTO order_reversals (distributor_id, order_id, cancelled_by, number, reason) "
            "VALUES ($1, $2, $3, 'BO-1003', '')",
            team[0],
            cancelled,
            team[2],
        )
    await add_order(database, team, "posted", "BO-1000", 999, 36)
    await add_order(database, team, "draft", None, 50, None)
    held = await add_order(database, team, "pending_approval", None, 7000, None)
    await add_approval(database, team, held, "pending", 10)
    ran_out = await add_order(database, team, "pending_approval", None, 8000, None)
    await add_approval(database, team, ran_out, "pending", -5)

    for seconds_ago, (tool, status, duration, code, number) in enumerate(
        [
            ("find_shop", "success", 100, None, None),
            ("check_stock", "success", 200, None, None),
            ("check_credit", "success", 300, None, None),
            ("post_order", "error", 400, "not_read_back", None),
            ("post_order", "success", 1000, None, "BO-1001"),
            ("request_approval", "success", 60000, None, "BO-1002"),
        ],
        start=1,
    ):
        await add_tool_call(database, team, tool, status, duration, 100 - seconds_ago, code, number)
    await add_tool_call(database, team, "set_line", "success", 5000, 30 * 3600)

    for ttft in (400, 500, 600, 700, 1500):
        await add_turn(database, team, ttft)
    for ttft in (2000, 3000):
        await add_turn(database, team, ttft, had_tools=True)
    await add_turn(database, team, 100, late=True)
    await add_turn(database, team, 9000, hours_ago=30)


# ------------------------------------------------------------------ the numbers


@needs_database
async def test_the_day_in_numbers(database):
    team = await make_distribution(database)
    await seed_busy_day(database, team)

    tiles = (await DashboardService("test", database).get(team[0])).tiles

    assert tiles.model_dump() == {
        "posted_today": 3,  # BO-1001, 1002 and 1003: the one cancelled today was still posted today
        "needed_approval_today": 1,  # BO-1002
        "cancelled_today": 1,  # BO-1003
        "held_now": 1,  # the one still open; the one that ran out is not waiting any more
        "value_today": 7020.0,  # 1620 + 5400; the cancelled one and the one from 36 hours ago do not count
    }


@needs_database
async def test_how_fast_the_agent_answers_leaves_out_late_turns_and_old_ones_and_splits_tools(database):
    team = await make_distribution(database)
    await seed_busy_day(database, team)

    answers = (await DashboardService("test", database).get(team[0])).answer_speed

    assert (answers.without_tools.count, answers.without_tools.p50_ms, answers.without_tools.p95_ms) == (5, 600, 1340)
    assert (answers.with_tools.count, answers.with_tools.p50_ms, answers.with_tools.p95_ms) == (2, 2500, 2950)
    assert (answers.turns_total, answers.turns_late) == (8, 1)  # the turn from 30 hours ago is not counted at all
    assert answers.turns_unmeasurable == 0


@needs_database
async def test_turns_under_100_ms_are_not_real_answer_times_so_they_are_counted_but_not_averaged(database):
    """The end-of-speech signal came in the same burst as the first sound: a 1 ms 'median' told nothing."""
    team = await make_distribution(database)
    await seed_busy_day(database, team)
    for ttft in (1, 1, 1, 99):
        await add_turn(database, team, ttft)
    await add_turn(database, team, 1, had_tools=True)
    await add_turn(database, team, 1, late=True)  # late, and also tiny: it is counted as late only

    answers = (await DashboardService("test", database).get(team[0])).answer_speed

    assert (answers.without_tools.count, answers.without_tools.p50_ms, answers.without_tools.p95_ms) == (5, 600, 1340)
    assert (answers.with_tools.count, answers.with_tools.p50_ms) == (2, 2500)  # the numbers did not move
    assert (answers.turns_unmeasurable, answers.turns_late, answers.turns_total) == (5, 2, 14)


@needs_database
async def test_when_every_turn_is_unmeasurable_there_is_no_speed_rather_than_a_fake_one(database):
    team = await make_distribution(database)
    for _ in range(3):
        await add_turn(database, team, 1)

    answers = (await DashboardService("test", database).get(team[0])).answer_speed

    assert (answers.without_tools.count, answers.without_tools.p50_ms) == (0, None)
    assert answers.turns_unmeasurable == 3


@needs_database
async def test_how_fast_the_tools_answer_leaves_out_the_owners_wait_and_old_calls(database):
    team = await make_distribution(database)
    await seed_busy_day(database, team)

    tools = (await DashboardService("test", database).get(team[0])).tool_speed

    assert (tools.speed.count, tools.speed.p50_ms, tools.speed.p95_ms) == (5, 300, 880)
    assert (tools.tool_calls, tools.tool_errors) == (5, 1)


@needs_database
async def test_an_order_sent_to_the_admin_is_not_counted_as_a_refused_call_but_a_real_failure_is(database):
    """needs_approval is the rules doing their job: it must not look like a failure on the dashboard."""
    team = await make_distribution(database)
    await add_tool_call(database, team, "post_order", "error", 400, 10, "needs_approval")
    await add_tool_call(database, team, "post_order", "error", 400, 20, "needs_approval")
    await add_tool_call(database, team, "post_order", "error", 400, 30, "not_read_back")
    await add_tool_call(database, team, "post_order", "error", 400, 40)  # an error with no code

    tools = (await DashboardService("test", database).get(team[0])).tool_speed

    assert (tools.tool_calls, tools.tool_errors) == (4, 2)


@needs_database
async def test_the_trace_is_the_latest_calls_newest_first_with_the_owners_wait_in_it(database):
    team = await make_distribution(database)
    await seed_busy_day(database, team)

    trace = (await DashboardService("test", database).get(team[0])).trace

    assert [row.tool for row in trace] == [
        "request_approval",  # the newest: its wait is shown, it is only left out of the speed
        "post_order",
        "post_order",
        "check_credit",
        "check_stock",
        "find_shop",
        "set_line",  # 30 hours ago: the trace is the latest calls, not the last day
    ]
    assert (trace[1].status, trace[1].order_number, trace[1].duration_ms) == ("success", "BO-1001", 1000)
    assert (trace[2].status, trace[2].error_message) == ("error", "not_read_back")


@needs_database
async def test_the_trace_shows_at_most_twenty_calls(database):
    team = await make_distribution(database)
    for second in range(25):
        await add_tool_call(database, team, "find_shop", "success", 50, second)

    assert len((await DashboardService("test", database).get(team[0])).trace) == DashboardService.TRACE_ROWS == 20


@needs_database
async def test_a_distribution_with_nothing_yet_shows_zeros_and_no_speeds(database):
    team = await make_distribution(database)

    dashboard = await DashboardService("test", database).get(team[0])

    assert dashboard.tiles.model_dump() == {
        "posted_today": 0,
        "needed_approval_today": 0,
        "cancelled_today": 0,
        "held_now": 0,
        "value_today": 0.0,
    }
    assert (dashboard.answer_speed.without_tools.p50_ms, dashboard.answer_speed.with_tools.p95_ms) == (None, None)
    assert (dashboard.tool_speed.speed.count, dashboard.tool_speed.speed.p50_ms) == (0, None)
    assert dashboard.trace == []


@needs_database
async def test_a_distribution_never_sees_the_rows_of_another(database):
    mine, other = await make_distribution(database), await make_distribution(database)
    await seed_busy_day(database, other)

    dashboard = await DashboardService("test", database).get(mine[0])

    assert dashboard == await DashboardService("test", database).get((await make_distribution(database))[0])
    assert dashboard.tiles.posted_today == 0 and dashboard.trace == []


@needs_database
async def test_the_day_starts_at_midnight_in_india_not_at_the_servers_midnight(database, monkeypatch):
    """An order posted 20 minutes ago is today's unless midnight (Asia/Kolkata) was less than 20 minutes ago."""
    team = await make_distribution(database)
    await add_order(database, team, "posted", "BO-1", 100, 36)  # long before today began in any time zone
    async with database.acquire() as conn:
        minutes_since_midnight = await conn.fetchval(
            "SELECT extract(epoch FROM now() - (date_trunc('day', now() AT TIME ZONE 'Asia/Kolkata') "
            "AT TIME ZONE 'Asia/Kolkata')) / 60"
        )
    await add_order(database, team, "posted", "BO-2", 200, (minutes_since_midnight - 1) / 60)  # 1 minute after midnight
    await add_order(database, team, "posted", "BO-3", 400, (minutes_since_midnight + 1) / 60)  # 1 minute before it

    tiles = (await DashboardService("test", database).get(team[0])).tiles

    assert (tiles.posted_today, tiles.value_today) == (1, 200.0)


@needs_database
async def test_the_dashboard_logs_hold_counts_only(database, caplog):
    team = await make_distribution(database)
    await seed_busy_day(database, team)

    with caplog.at_level(logging.DEBUG):
        await DashboardService("test", database).get(team[0])

    text = re.sub(r"request_id: '[^']*'", "", caplog.text)
    assert "Dashboard read" in text and "Sharma" not in text and "Parle" not in text and "@example.com" not in text


async def test_a_database_that_does_not_answer_is_one_clear_error():
    with pytest.raises(DashboardUnavailable):
        await DashboardService("test", Database()).get(uuid.uuid4())  # a pool that was never opened


# ------------------------------------------------------------------ the route


@pytest.fixture
async def client(database, monkeypatch):
    from database import db

    monkeypatch.setattr(config, "DATABASE_URL", TEST_DATABASE_URL)
    await db.connect()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http
    await db.disconnect()


async def register(http: httpx.AsyncClient) -> dict:
    response = await http.post(
        "/api/auth/register",
        json={
            "distribution_name": "Dashboard Route Distributors",
            "email": f"{uuid.uuid4().hex[:12]}@example.com",
            "password": "a long enough password",
        },
    )
    assert response.status_code == 201
    return response.json()


@needs_database
async def test_the_route_needs_a_login_and_an_admin(client):
    assert (await client.get("/api/dashboard")).status_code == 401

    await register(client)
    created = await client.post("/api/salesmen", json={"email": f"{uuid.uuid4().hex[:12]}@example.com"})
    await client.post("/api/auth/logout")
    await client.post(
        "/api/auth/login", json={"email": created.json()["email"], "password": created.json()["password"]}
    )

    assert (await client.get("/api/dashboard")).status_code == 403


@needs_database
async def test_the_admin_gets_his_own_dashboard_through_the_route(client, database):
    admin = await register(client)
    team = (UUID(admin["distributor_id"]), UUID(admin["id"]), UUID(admin["id"]))
    await add_order(database, team, "posted", "BO-1001", 1620, 1)
    await add_tool_call(database, team, "post_order", "success", 210, 1, number="BO-1001")

    response = await client.get("/api/dashboard")

    assert response.status_code == 200
    body = Dashboard.model_validate(response.json())
    assert body.tiles.posted_today == 1 and body.tiles.value_today == 1620.0
    assert [(row.tool, row.order_number) for row in body.trace] == [("post_order", "BO-1001")]
    assert set(response.json()) == {"tiles", "answer_speed", "tool_speed", "trace"}


@needs_database
async def test_a_database_that_does_not_answer_is_a_503_and_any_other_failure_a_500(client, monkeypatch):
    await register(client)

    async def unavailable(self, distributor_id):
        raise DashboardUnavailable("down")

    monkeypatch.setattr(DashboardService, "get", unavailable)
    assert (await client.get("/api/dashboard")).status_code == 503

    async def broken(self, distributor_id):
        raise ValueError("a bug")

    monkeypatch.setattr(DashboardService, "get", broken)
    response = await client.get("/api/dashboard")
    assert response.status_code == 500 and "bug" not in response.text
