import uuid
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dependencies import get_current_user, get_db
from routes import dead_letter_routes
from routes.dead_letter_routes import get_enqueue, router
from schemas.auth import UserResponse
from schemas.dead_letter import DeadLetterResponse, RetryResponse
from services.dead_letter_service import DeadLetterNotFound, DeadLetterNotRetryable, OutboxNotConnected

DISTRIBUTOR_ID = uuid.uuid4()
ADMIN = UserResponse(
    id=uuid.uuid4(), email="admin@example.com", role="admin", distributor_id=DISTRIBUTOR_ID, distributor_name="Sharma"
)
SALESMAN = ADMIN.model_copy(update={"role": "salesman"})


class FakeController:
    """Stands in for DeadLetterController. `behaviour` says what the retry does; `seen` records the calls."""

    behaviour: object = None
    seen: dict = {}

    def __init__(self, request_id, conn):
        self.request_id = request_id

    async def list_dead_letters(self, distributor_id, limit):
        FakeController.seen = {"distributor_id": distributor_id, "limit": limit, "request_id": self.request_id}
        return [
            DeadLetterResponse(
                id=uuid.uuid4(),
                outbox_id=uuid.uuid4(),
                distributor_id=distributor_id,
                order_id=uuid.uuid4(),
                target="whatsapp",
                action="confirm",
                attempts=8,
                final_error="token expired",
                moved_at=datetime.now(UTC),
            )
        ]

    async def retry_dead_letter(self, outbox_id, actor_id, enqueue, distributor_id):
        if isinstance(FakeController.behaviour, Exception):
            raise FakeController.behaviour
        await enqueue(outbox_id)
        FakeController.seen = {"actor_id": actor_id, "distributor_id": distributor_id}
        return RetryResponse(outbox_id=outbox_id)


@pytest.fixture
def enqueued() -> list[uuid.UUID]:
    return []


@pytest.fixture
def client(monkeypatch, enqueued):
    monkeypatch.setattr(dead_letter_routes, "DeadLetterController", FakeController)
    FakeController.behaviour = None
    FakeController.seen = {}

    async def fake_db():
        yield object()

    async def fake_enqueue_provider():
        async def enqueue(outbox_id):
            enqueued.append(outbox_id)

        return enqueue

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = fake_db
    app.dependency_overrides[get_current_user] = lambda: ADMIN  # the real require_admin still runs on top of it
    app.dependency_overrides[get_enqueue] = fake_enqueue_provider
    return TestClient(app)


def _as(client: TestClient, user: UserResponse) -> None:
    client.app.dependency_overrides[get_current_user] = lambda: user  # type: ignore[attr-defined]


def test_the_list_is_scoped_to_the_admins_own_distribution(client):
    response = client.get("/ops/dead-letters?limit=20", headers={"X-Request-ID": str(uuid.uuid4())})

    assert response.status_code == 200
    assert response.json()[0]["final_error"] == "token expired"
    assert "payload" not in response.json()[0]  # a payload can hold a phone number
    assert FakeController.seen["distributor_id"] == DISTRIBUTOR_ID
    assert FakeController.seen["limit"] == 20


@pytest.mark.parametrize("limit", [0, 501, "abc"])
def test_a_limit_outside_the_range_is_refused(client, limit):
    assert client.get(f"/ops/dead-letters?limit={limit}").status_code == 422


def test_only_the_admin_can_list_or_retry(client):
    _as(client, SALESMAN)
    assert client.get("/ops/dead-letters").status_code == 403
    assert client.post(f"/ops/dead-letters/{uuid.uuid4()}/retry").status_code == 403


def test_a_retry_enqueues_the_job_for_the_admins_distribution(client, enqueued):
    outbox_id = uuid.uuid4()
    response = client.post(f"/ops/dead-letters/{outbox_id}/retry")

    assert response.status_code == 200
    assert response.json() == {"status": "requeued", "outbox_id": str(outbox_id)}
    assert enqueued == [outbox_id]
    assert FakeController.seen == {"actor_id": ADMIN.id, "distributor_id": DISTRIBUTOR_ID}


@pytest.mark.parametrize(
    "error, expected",
    [
        (DeadLetterNotFound(), 404),
        (DeadLetterNotRetryable(), 409),
        (OutboxNotConnected(), 503),
        (RuntimeError("boom"), 500),
    ],
)
def test_each_failure_becomes_the_right_http_answer(client, error, expected):
    FakeController.behaviour = error
    response = client.post(f"/ops/dead-letters/{uuid.uuid4()}/retry")
    assert response.status_code == expected
    assert "boom" not in response.text  # the cause never reaches the browser


def test_a_malformed_outbox_id_is_refused(client):
    assert client.post("/ops/dead-letters/not-a-uuid/retry").status_code == 422


def test_until_a_connects_cloud_tasks_the_retry_answers_503(monkeypatch):
    monkeypatch.setattr(dead_letter_routes, "DeadLetterController", FakeController)
    FakeController.behaviour = None

    async def fake_db():
        yield object()

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = fake_db
    app.dependency_overrides[get_current_user] = lambda: ADMIN  # get_enqueue is NOT overridden: A has not wired it

    response = TestClient(app).post(f"/ops/dead-letters/{uuid.uuid4()}/retry")
    assert response.status_code == 503
