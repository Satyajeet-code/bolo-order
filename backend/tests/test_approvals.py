"""
Tests of the owner's approval: an order over the shop's credit limit is held, only the owner lets it through, and an
approved order is posted to Tally once.

Real throwaway database (TEST_DATABASE_URL, skipped without it) and a fake Tally that remembers what it was sent.
Demo data: Sharma General Store has 4,990 of credit room, so 10 packets of Parle-G Carton (5,400) are over the limit
(by 410) and 3 packets (1,620) are within it.
"""

import asyncio
import os
import uuid
from uuid import UUID

import httpx
import pytest

import config
from database import Database
from main import app
from schemas.approval import ApprovalOutcome, ApprovalRequested
from services.approval_service import ApprovalService
from services.order_service import OrderService
from tests.tally_fakes import RememberingTally
from tools import approval_tools
from tools.session_state import DISTRIBUTOR_ID_KEY, SALESMAN_ID_KEY
from utils import circuit_breaker
from utils.errors import (
    ApprovalAlreadyDecided,
    ApprovalNotFound,
    ApprovalNotNeeded,
    ApprovalPending,
    EmptyOrder,
    NoOrderStarted,
    NotReadBack,
    OrderNotSaved,
    TallyResponseError,
    TallyUnavailableError,
    UnknownShop,
)

SHARMA = "Sharma General Store"
PARLE = "Parle-G Carton"
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
needs_database = pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL is not set")


@pytest.fixture(autouse=True)
def fresh_breakers_and_fast_polling(monkeypatch):
    monkeypatch.setattr(circuit_breaker, "_BREAKERS", {})
    monkeypatch.setattr(config, "APPROVAL_POLL_SECONDS", 0.01)


@pytest.fixture
async def database(monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", TEST_DATABASE_URL)
    test_database = Database()
    await test_database.connect()
    yield test_database
    await test_database.disconnect()


class Team:
    """A distribution made for one test: its salesman, its owner (the admin) and their ids."""

    def __init__(self, distributor_id: UUID, salesman_id: UUID, owner_id: UUID):
        self.distributor_id, self.salesman_id, self.owner_id = distributor_id, salesman_id, owner_id

    @property
    def salesman(self) -> tuple[UUID, UUID]:
        return self.distributor_id, self.salesman_id


async def new_team(database) -> Team:
    insert_user = "INSERT INTO users (distributor_id, email, password_hash, role) VALUES ($1, $2, 'x', $3) RETURNING id"
    async with database.acquire() as conn:
        distributor_id = await conn.fetchval(
            "INSERT INTO distributors (name) VALUES ('Approval Distributors') RETURNING id"
        )
        salesman_id = await conn.fetchval(insert_user, distributor_id, f"{uuid.uuid4()}@example.com", "salesman")
        owner_id = await conn.fetchval(insert_user, distributor_id, f"{uuid.uuid4()}@example.com", "admin")
    return Team(distributor_id, salesman_id, owner_id)


@pytest.fixture
async def team(database):
    return await new_team(database)


def services(database, tally: RememberingTally) -> tuple[OrderService, ApprovalService]:
    integration = tally.integration()
    return (
        OrderService("test-request", tally=integration, database=database),
        ApprovalService("test-request", tally=integration, database=database),
    )


async def held_order(database, team, tally, packets: int = 10, read_back: bool = True):
    """A call whose order has `packets` of Parle-G, read back unless told not to: (session id, orders, approvals)."""
    orders, approvals = services(database, tally)
    session_id = uuid.uuid4()
    await orders.start(*team.salesman, session_id, SHARMA)
    await orders.set_line(*team.salesman, session_id, PARLE, packets)
    if read_back:
        await orders.read_back(*team.salesman, session_id)
    return session_id, orders, approvals


async def order_row(database, session_id):
    async with database.acquire() as conn:
        return await conn.fetchrow("SELECT * FROM orders WHERE session_id = $1 ORDER BY created_at DESC", session_id)


async def approval_rows(database, distributor_id):
    async with database.acquire() as conn:
        return await conn.fetch("SELECT * FROM approvals WHERE distributor_id = $1 ORDER BY created_at", distributor_id)


# ------------------------------------------------------------------ asking


@needs_database
async def test_an_order_over_the_limit_is_held_for_the_owner_with_the_numbers_he_will_see(database, team):
    session_id, _, approvals = await held_order(database, team, RememberingTally())

    requested = await approvals.request(*team.salesman, session_id)

    assert isinstance(requested, ApprovalRequested) and requested.already_requested is False
    assert (await order_row(database, session_id))["status"] == "pending_approval"
    (row,) = await approval_rows(database, team.distributor_id)
    assert (row["status"], row["reason"], row["requested_by"]) == ("pending", "credit_limit", team.salesman_id)
    assert (row["credit_limit"], row["credit_used"], row["order_total"]) == (45000.0, 40010.0, 5400.0)
    assert row["decided_by"] is None


@needs_database
async def test_asking_again_for_the_same_order_gives_the_same_approval(database, team):
    session_id, _, approvals = await held_order(database, team, RememberingTally())
    first = await approvals.request(*team.salesman, session_id)

    again = await approvals.request(*team.salesman, session_id)

    assert (again.approval_id, again.already_requested) == (first.approval_id, True)
    assert len(await approval_rows(database, team.distributor_id)) == 1


@needs_database
async def test_an_order_that_fits_the_limit_needs_no_approval(database, team):
    session_id, _, approvals = await held_order(database, team, RememberingTally(), packets=3)

    with pytest.raises(ApprovalNotNeeded):
        await approvals.request(*team.salesman, session_id)

    assert (await order_row(database, session_id))["status"] == "draft"
    assert await approval_rows(database, team.distributor_id) == []


@needs_database
async def test_an_order_that_was_not_read_back_is_not_held(database, team):
    session_id, _, approvals = await held_order(database, team, RememberingTally(), read_back=False)

    with pytest.raises(NotReadBack):
        await approvals.request(*team.salesman, session_id)

    assert (await order_row(database, session_id))["status"] == "draft"


@needs_database
async def test_an_empty_order_and_a_call_without_an_order_are_not_held(database, team):
    orders, approvals = services(database, RememberingTally())
    session_id = uuid.uuid4()
    await orders.start(*team.salesman, session_id, SHARMA)

    with pytest.raises(EmptyOrder):
        await approvals.request(*team.salesman, session_id)
    with pytest.raises(NoOrderStarted):
        await approvals.request(*team.salesman, uuid.uuid4())


@needs_database
async def test_a_call_cannot_hold_the_order_of_another_call(database, team):
    session_id, _, approvals = await held_order(database, team, RememberingTally())

    with pytest.raises(NoOrderStarted):
        await approvals.request(team.distributor_id, team.salesman_id, uuid.uuid4())
    with pytest.raises(NoOrderStarted):
        await approvals.request(uuid.uuid4(), team.salesman_id, session_id)


@needs_database
async def test_while_held_the_order_cannot_be_changed_started_again_or_posted(database, team):
    session_id, orders, approvals = await held_order(database, team, RememberingTally())
    await approvals.request(*team.salesman, session_id)

    with pytest.raises(NoOrderStarted):
        await orders.set_line(*team.salesman, session_id, PARLE, 1)  # the order is not a draft any more
    with pytest.raises(NoOrderStarted):
        await orders.remove_line(*team.salesman, session_id, PARLE)
    with pytest.raises(ApprovalPending):
        await orders.start(*team.salesman, session_id, SHARMA)  # no second order while this one waits
    with pytest.raises(ApprovalPending):
        await orders.post(*team.salesman, session_id)


@needs_database
async def test_the_credit_check_that_failed_to_read_tally_holds_nothing(database, team):
    tally = RememberingTally()
    session_id, _, approvals = await held_order(database, team, tally)
    tally.down = True

    with pytest.raises(TallyUnavailableError):
        await approvals.request(*team.salesman, session_id)

    assert (await order_row(database, session_id))["status"] == "draft"


# ------------------------------------------------------------------ deciding


@needs_database
async def test_when_the_owner_approves_the_order_is_posted_to_tally_even_if_the_call_is_over(database, team):
    tally = RememberingTally()
    session_id, _, approvals = await held_order(database, team, tally)
    requested = await approvals.request(*team.salesman, session_id)
    # nobody is waiting any more: the salesman hung up

    response = await approvals.decide(team.distributor_id, team.owner_id, requested.approval_id, approve=True)

    assert (response.decision, response.posting, response.order_number) == ("approved", "posted", "BO-1001")
    assert tally.created == ["BO-1001"]
    row = await order_row(database, session_id)
    assert (row["status"], row["number"]) == ("posted", "BO-1001")
    (approval,) = await approval_rows(database, team.distributor_id)
    assert (approval["status"], approval["decided_by"]) == ("approved", team.owner_id)
    assert approval["decided_at"] is not None


@needs_database
async def test_the_call_that_waits_is_told_the_decision_and_the_number(database, team):
    tally = RememberingTally()
    session_id, _, approvals = await held_order(database, team, tally)
    requested = await approvals.request(*team.salesman, session_id)
    waiting = asyncio.create_task(approvals.wait(team.distributor_id, requested.approval_id))
    await asyncio.sleep(0.05)
    assert not waiting.done()  # nobody has decided: the call keeps waiting

    await approvals.decide(team.distributor_id, team.owner_id, requested.approval_id, approve=True)

    outcome = await asyncio.wait_for(waiting, timeout=5)
    assert outcome == ApprovalOutcome(decision="approved", order_number="BO-1001", posted=True)


@needs_database
async def test_when_the_owner_rejects_the_order_goes_back_to_a_draft_the_salesman_can_change(database, team):
    tally = RememberingTally()
    session_id, orders, approvals = await held_order(database, team, tally)
    requested = await approvals.request(*team.salesman, session_id)
    waiting = asyncio.create_task(approvals.wait(team.distributor_id, requested.approval_id))

    response = await approvals.decide(team.distributor_id, team.owner_id, requested.approval_id, approve=False)

    assert (response.decision, response.posting, response.order_number) == ("rejected", "not_needed", None)
    assert await asyncio.wait_for(waiting, timeout=5) == ApprovalOutcome(
        decision="rejected", order_number=None, posted=False
    )
    assert (await order_row(database, session_id))["status"] == "draft" and tally.imports() == []
    # he lowers the order to 3 packets, hears it again, and it is posted without the owner
    await orders.set_line(*team.salesman, session_id, PARLE, 3)
    await orders.read_back(*team.salesman, session_id)
    assert (await orders.post(*team.salesman, session_id)).order_total == 1620.0


@needs_database
async def test_an_approval_nobody_decided_in_time_expires_and_the_order_is_a_draft_again(database, team, monkeypatch):
    monkeypatch.setattr(config, "APPROVAL_WAIT_SECONDS", 0)  # the owner's time is up at once
    tally = RememberingTally()
    session_id, _, approvals = await held_order(database, team, tally)
    requested = await approvals.request(*team.salesman, session_id)

    outcome = await asyncio.wait_for(approvals.wait(team.distributor_id, requested.approval_id), timeout=5)

    assert outcome == ApprovalOutcome(decision="expired", order_number=None, posted=False)
    assert (await order_row(database, session_id))["status"] == "draft"
    with pytest.raises(ApprovalAlreadyDecided):
        await approvals.decide(team.distributor_id, team.owner_id, requested.approval_id, approve=True)
    assert tally.imports() == []


@needs_database
async def test_an_owner_who_answers_late_cannot_approve_and_the_order_goes_back_to_a_draft(database, team, monkeypatch):
    monkeypatch.setattr(config, "APPROVAL_WAIT_SECONDS", 0)
    tally = RememberingTally()
    session_id, _, approvals = await held_order(database, team, tally)
    requested = await approvals.request(*team.salesman, session_id)

    with pytest.raises(ApprovalAlreadyDecided):
        await approvals.decide(team.distributor_id, team.owner_id, requested.approval_id, approve=True)

    assert (await order_row(database, session_id))["status"] == "draft" and tally.imports() == []
    (approval,) = await approval_rows(database, team.distributor_id)
    assert (approval["status"], approval["decided_by"]) == ("expired", None)


@needs_database
async def test_a_rejection_is_final(database, team):
    session_id, _, approvals = await held_order(database, team, RememberingTally())
    requested = await approvals.request(*team.salesman, session_id)
    await approvals.decide(team.distributor_id, team.owner_id, requested.approval_id, approve=False)

    for approve in (True, False):
        with pytest.raises(ApprovalAlreadyDecided):
            await approvals.decide(team.distributor_id, team.owner_id, requested.approval_id, approve=approve)


@needs_database
async def test_an_owner_cannot_decide_or_see_the_approval_of_another_distribution(database, team):
    session_id, _, approvals = await held_order(database, team, RememberingTally())
    requested = await approvals.request(*team.salesman, session_id)
    stranger = await new_team(database)

    with pytest.raises(ApprovalNotFound):
        await approvals.decide(stranger.distributor_id, stranger.owner_id, requested.approval_id, approve=True)
    assert await approvals.list_pending(stranger.distributor_id) == []
    assert (await order_row(database, session_id))["status"] == "pending_approval"


@needs_database
async def test_an_approval_that_does_not_exist_is_not_found(database, team):
    _, approvals = services(database, RememberingTally())

    with pytest.raises(ApprovalNotFound):
        await approvals.decide(team.distributor_id, team.owner_id, uuid.uuid4(), approve=True)


@needs_database
async def test_when_tally_does_not_answer_the_approval_stands_and_pressing_approve_again_finishes_it(database, team):
    tally = RememberingTally()
    session_id, _, approvals = await held_order(database, team, tally)
    requested = await approvals.request(*team.salesman, session_id)
    tally.import_error = httpx.ReadTimeout("no answer")

    first = await approvals.decide(team.distributor_id, team.owner_id, requested.approval_id, approve=True)

    assert (first.decision, first.posting, first.order_number) == ("approved", "pending", None)
    assert (await order_row(database, session_id))["status"] == "posting"

    tally.import_error = None
    second = await approvals.decide(team.distributor_id, team.owner_id, requested.approval_id, approve=True)

    assert (second.posting, second.order_number) == ("posted", "BO-1001")
    assert tally.created == ["BO-1001"]  # one order in Tally, the number of the first try


@needs_database
async def test_two_approvals_at_the_same_moment_leave_one_order_in_tally(database, team):
    tally = RememberingTally()
    session_id, _, approvals = await held_order(database, team, tally)
    requested = await approvals.request(*team.salesman, session_id)

    first, second = await asyncio.gather(
        approvals.decide(team.distributor_id, team.owner_id, requested.approval_id, approve=True),
        approvals.decide(team.distributor_id, team.owner_id, requested.approval_id, approve=True),
    )

    assert first.order_number == second.order_number == "BO-1001"
    assert tally.created == ["BO-1001"]


@needs_database
async def test_an_approved_order_that_cannot_be_sent_as_it_is_says_so_and_stays_approved(database, team):
    tally = RememberingTally()
    session_id, _, approvals = await held_order(database, team, tally, packets=101)  # Tally has 100 packets
    requested = await approvals.request(*team.salesman, session_id)

    response = await approvals.decide(team.distributor_id, team.owner_id, requested.approval_id, approve=True)

    assert (response.decision, response.posting) == ("approved", "refused")
    assert tally.imports() == [] and (await order_row(database, session_id))["status"] == "approved"


# ------------------------------------------------------------------ the owner's list


@needs_database
async def test_the_owner_sees_the_waiting_orders_with_their_items_and_how_far_over_the_limit(database, team):
    session_id, _, approvals = await held_order(database, team, RememberingTally())
    await approvals.request(*team.salesman, session_id)

    (pending,) = await approvals.list_pending(team.distributor_id)

    assert (pending.shop_name, pending.order_total, pending.credit_limit) == (SHARMA, 5400.0, 45000.0)
    assert (pending.credit_used, pending.over_by) == (40010.0, 410.0)
    assert [(line.item_name, line.packets, line.line_total) for line in pending.lines] == [(PARLE, 10, 5400.0)]
    assert pending.salesman_email.endswith("@example.com")


@needs_database
async def test_the_list_closes_approvals_that_are_past_their_time_and_gives_the_orders_back(
    database, team, monkeypatch
):
    monkeypatch.setattr(config, "APPROVAL_WAIT_SECONDS", 0)
    session_id, _, approvals = await held_order(database, team, RememberingTally())
    await approvals.request(*team.salesman, session_id)

    assert await approvals.list_pending(team.distributor_id) == []
    assert (await order_row(database, session_id))["status"] == "draft"


@needs_database
async def test_decided_approvals_leave_the_list(database, team):
    session_id, _, approvals = await held_order(database, team, RememberingTally())
    requested = await approvals.request(*team.salesman, session_id)
    await approvals.decide(team.distributor_id, team.owner_id, requested.approval_id, approve=False)

    assert await approvals.list_pending(team.distributor_id) == []


@needs_database
async def test_an_approved_order_that_is_not_in_tally_yet_stays_on_the_list_until_it_is(database, team):
    tally = RememberingTally()
    session_id, _, approvals = await held_order(database, team, tally)
    requested = await approvals.request(*team.salesman, session_id)
    assert [item.status for item in await approvals.list_pending(team.distributor_id)] == ["pending"]
    tally.import_error = httpx.ReadTimeout("no answer")
    await approvals.decide(team.distributor_id, team.owner_id, requested.approval_id, approve=True)

    assert [item.status for item in await approvals.list_pending(team.distributor_id)] == ["approved"]

    tally.import_error = None
    await approvals.decide(team.distributor_id, team.owner_id, requested.approval_id, approve=True)

    assert await approvals.list_pending(team.distributor_id) == []  # it is in Tally now


@needs_database
async def test_the_logs_never_hold_the_shop_or_the_products(database, team, caplog):
    import logging
    import re

    tally = RememberingTally()
    session_id, _, approvals = await held_order(database, team, tally)
    with caplog.at_level(logging.DEBUG):
        requested = await approvals.request(*team.salesman, session_id)
        await approvals.list_pending(team.distributor_id)
        await approvals.decide(team.distributor_id, team.owner_id, requested.approval_id, approve=True)

    text = re.sub(r"request_id: '[^']*'", "", caplog.text)
    assert "Sharma" not in text and "Parle" not in text and "@example.com" not in text


# ------------------------------------------------------------------ the owner's routes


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
            "distribution_name": "Route Distributors",
            "email": f"{uuid.uuid4().hex[:12]}@example.com",
            "password": "a long enough password",
        },
    )
    assert response.status_code == 201
    return response.json()


async def held_order_in_sql(database, distributor_id: UUID, owner_id: UUID) -> UUID:
    """An approval waiting for this owner, written directly (the routes' own tests need no call and no Tally)."""
    async with database.acquire() as conn:
        salesman_id = await conn.fetchval(
            "INSERT INTO users (distributor_id, email, password_hash, role) "
            "VALUES ($1, $2, 'x', 'salesman') RETURNING id",
            distributor_id,
            f"{uuid.uuid4()}@example.com",
        )
        order_id = await conn.fetchval(
            """
            INSERT INTO orders (distributor_id, salesman_id, session_id, shop_name, status, idempotency_key)
            VALUES ($1, $2, $3, $4, 'pending_approval', $5) RETURNING id
            """,
            distributor_id,
            salesman_id,
            uuid.uuid4(),
            SHARMA,
            uuid.uuid4(),
        )
        await conn.execute(
            "INSERT INTO order_lines (order_id, item_name, unit, packets, unit_price, line_total) "
            "VALUES ($1, $2, 'pkt', 10, 540, 5400)",
            order_id,
            PARLE,
        )
        return await conn.fetchval(
            """
            INSERT INTO approvals (distributor_id, order_id, requested_by, reason, credit_limit, credit_used,
                                   order_total, expires_at)
            VALUES ($1, $2, $3, 'credit_limit', 45000, 40010, 5400, now() + interval '10 minutes') RETURNING id
            """,
            distributor_id,
            order_id,
            salesman_id,
        )


@needs_database
async def test_the_routes_need_a_login_and_an_admin(client):
    assert (await client.get("/api/approvals")).status_code == 401
    assert (await client.post(f"/api/approvals/{uuid.uuid4()}/decide", json={"decision": "approve"})).status_code == 401

    admin = await register(client)
    created = await client.post("/api/salesmen", json={"email": f"{uuid.uuid4().hex[:12]}@example.com"})
    assert created.status_code == 201 and admin["role"] == "admin"
    await client.post("/api/auth/logout")
    login = await client.post(
        "/api/auth/login", json={"email": created.json()["email"], "password": created.json()["password"]}
    )
    assert login.status_code == 200 and login.json()["role"] == "salesman"

    assert (await client.get("/api/approvals")).status_code == 403
    decide = await client.post(f"/api/approvals/{uuid.uuid4()}/decide", json={"decision": "approve"})
    assert decide.status_code == 403


@needs_database
async def test_the_owner_lists_and_rejects_through_the_routes(client, database):
    admin = await register(client)
    approval_id = await held_order_in_sql(database, UUID(admin["distributor_id"]), UUID(admin["id"]))

    listed = await client.get("/api/approvals")
    assert listed.status_code == 200
    (item,) = listed.json()
    assert (item["id"], item["shop_name"], item["over_by"]) == (str(approval_id), SHARMA, 410.0)
    assert item["lines"][0]["item_name"] == PARLE

    rejected = await client.post(f"/api/approvals/{approval_id}/decide", json={"decision": "reject"})
    assert rejected.status_code == 200 and rejected.json()["decision"] == "rejected"
    assert (await client.get("/api/approvals")).json() == []
    again = await client.post(f"/api/approvals/{approval_id}/decide", json={"decision": "reject"})
    assert again.status_code == 409


@needs_database
async def test_the_routes_refuse_an_unknown_approval_a_bad_decision_and_another_owners_approval(client, database):
    admin = await register(client)
    assert (await client.post(f"/api/approvals/{uuid.uuid4()}/decide", json={"decision": "reject"})).status_code == 404
    assert (await client.post(f"/api/approvals/{uuid.uuid4()}/decide", json={"decision": "maybe"})).status_code == 422
    assert (await client.post("/api/approvals/not-an-id/decide", json={"decision": "reject"})).status_code == 422

    other = await new_team(database)
    foreign = await held_order_in_sql(database, other.distributor_id, other.owner_id)
    assert (await client.post(f"/api/approvals/{foreign}/decide", json={"decision": "reject"})).status_code == 404
    assert admin["role"] == "admin"


# ------------------------------------------------------------------ the tool the model calls


class Context:
    """What ADK gives a tool: the session (its id) and the state the call set up."""

    def __init__(self):
        self.state = {DISTRIBUTOR_ID_KEY: str(uuid.uuid4()), SALESMAN_ID_KEY: str(uuid.uuid4())}
        self.session = type("Session", (), {"id": str(uuid.uuid4())})()


class FakeApprovalService:
    """Stands in for ApprovalService: remembers what it was asked and answers or raises as told."""

    calls: list = []
    request_outcome: object = None
    wait_outcome: object = None

    def __init__(self, request_id: str):
        pass

    async def request(self, *arguments):
        FakeApprovalService.calls.append(("request", arguments))
        if isinstance(FakeApprovalService.request_outcome, Exception):
            raise FakeApprovalService.request_outcome
        return FakeApprovalService.request_outcome

    async def wait(self, *arguments):
        FakeApprovalService.calls.append(("wait", arguments))
        if isinstance(FakeApprovalService.wait_outcome, Exception):
            raise FakeApprovalService.wait_outcome
        return FakeApprovalService.wait_outcome


@pytest.fixture
def fake_service(monkeypatch):
    FakeApprovalService.calls = []
    FakeApprovalService.request_outcome = ApprovalRequested(
        approval_id=uuid.uuid4(), already_requested=False, expires_at="2026-12-05T22:00:00+00:00"
    )
    FakeApprovalService.wait_outcome = ApprovalOutcome(decision="approved", order_number="BO-1001", posted=True)
    monkeypatch.setattr(approval_tools, "ApprovalService", FakeApprovalService)
    return FakeApprovalService


async def test_the_tool_asks_then_waits_and_returns_the_decision_as_a_plain_dict(fake_service):
    ctx = Context()

    result = await approval_tools.request_approval(tool_context=ctx)

    assert result == {"status": "success", "decision": "approved", "order_number": "BO-1001", "posted": True}
    (asked, waited) = fake_service.calls
    # who is calling comes from the call's session state, never from the model
    assert [str(value) for value in asked[1]] == [
        ctx.state[DISTRIBUTOR_ID_KEY],
        ctx.state[SALESMAN_ID_KEY],
        ctx.session.id,
    ]
    assert str(waited[1][1]) == str(fake_service.request_outcome.approval_id)


@pytest.mark.parametrize("decision", ["rejected", "expired"])
async def test_a_no_or_a_timeout_is_a_success_the_model_can_say(fake_service, decision):
    fake_service.wait_outcome = ApprovalOutcome(decision=decision, order_number=None, posted=False)

    result = await approval_tools.request_approval(tool_context=Context())

    assert result == {"status": "success", "decision": decision, "order_number": None, "posted": False}


@pytest.mark.parametrize(
    ("error", "message", "retryable"),
    [
        (NoOrderStarted(), "no_order_started", False),
        (EmptyOrder(), "order_is_empty", False),
        (NotReadBack(), "not_read_back", False),
        (ApprovalNotNeeded(), "approval_not_needed", False),
        (UnknownShop(), "unknown_shop", False),
        (TallyUnavailableError(), "tally_unreachable", True),
        (TallyResponseError(), "tally_error", False),
        (OrderNotSaved(), "order_not_saved", True),
    ],
)
async def test_each_failure_is_a_short_error_the_model_can_act_on(fake_service, error, message, retryable):
    fake_service.request_outcome = error

    result = await approval_tools.request_approval(tool_context=Context())

    assert result == {"status": "error", "error_message": message, "retryable": retryable}
    assert [name for name, _ in fake_service.calls] == ["request"]  # nothing is waited for


async def test_a_failure_while_waiting_is_an_error_too(fake_service):
    fake_service.wait_outcome = OrderNotSaved()

    result = await approval_tools.request_approval(tool_context=Context())

    assert result == {"status": "error", "error_message": "order_not_saved", "retryable": True}


async def test_a_call_without_a_salesman_asks_nothing(fake_service):
    ctx = Context()
    ctx.state = {}

    result = await approval_tools.request_approval(tool_context=ctx)

    assert result == {"status": "error", "error_message": "no_session", "retryable": False}
    assert fake_service.calls == []
