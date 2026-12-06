"""Cloud Tasks pushes the outbox jobs: the task, the queue fallback, the token check and the dispatch route."""

import json
import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from google.cloud import tasks_v2

import config
from controllers.outbox_task_controller import OutboxTaskController
from integrations.cloud_tasks import CloudTasksError, CloudTasksIntegration
from integrations.google_oidc import GoogleOidcVerifier
from main import app
from services.outbox_dispatch_service import DispatchResult, OutboxUnavailable
from services.outbox_enqueuer import OutboxEnqueuer
from services.outbox_worker import OutboxWorker

SERVICE = "https://bolo-order-abc-el.a.run.app"
ACCOUNT = "queue-caller@my-project.iam.gserviceaccount.com"


@pytest.fixture
def queue_on(monkeypatch):
    monkeypatch.setattr(config, "GOOGLE_CLOUD_PROJECT", "my-project")
    monkeypatch.setattr(config, "CLOUD_TASKS_QUEUE", "bolo-outbox")
    monkeypatch.setattr(config, "CLOUD_TASKS_LOCATION", "asia-south1")
    monkeypatch.setattr(config, "CLOUD_TASKS_SERVICE_ACCOUNT", ACCOUNT)
    monkeypatch.setattr(config, "PUBLIC_BASE_URL", SERVICE)


class FakeQueueClient:
    """What the async Cloud Tasks client does for us: make the queue's path and create a task."""

    def __init__(self, fail: bool = False):
        self.fail = fail
        self.created: list[tasks_v2.CreateTaskRequest] = []

    def queue_path(self, project, location, queue):
        return f"projects/{project}/locations/{location}/queues/{queue}"

    async def create_task(self, request):
        if self.fail:
            # built in pieces: a traceback prints the source line, and the number must not appear in the log
            raise RuntimeError("the queue is down: " + "+91" + "98765" + "43210")
        self.created.append(request)


class FakeWorker:
    def __init__(self):
        self.woken: list = []

    async def enqueue(self, outbox_id):
        self.woken.append(outbox_id)


# ------------------------------------------------------------------ settings


def test_cloud_tasks_is_on_when_the_project_queue_account_and_address_are_all_set(queue_on):
    assert config.cloud_tasks_enabled() is True


@pytest.mark.parametrize(
    "missing", ["CLOUD_TASKS_QUEUE", "CLOUD_TASKS_SERVICE_ACCOUNT", "PUBLIC_BASE_URL", "GOOGLE_CLOUD_PROJECT"]
)
def test_cloud_tasks_stays_off_when_any_one_setting_is_missing(monkeypatch, queue_on, missing):
    monkeypatch.setattr(config, missing, "")

    assert config.cloud_tasks_enabled() is False


def test_with_the_queue_on_the_worker_only_sweeps_and_looks_less_often(monkeypatch, queue_on):
    monkeypatch.setattr(config, "OUTBOX_POLL_SECONDS", 2)
    monkeypatch.setattr(config, "OUTBOX_SWEEP_SECONDS", 30)

    assert OutboxWorker().poll_seconds == 30.0
    monkeypatch.setattr(config, "PUBLIC_BASE_URL", "")
    assert OutboxWorker().poll_seconds == 2.0


# ------------------------------------------------------------------ the task


def test_the_task_posts_only_the_outbox_id_to_our_dispatch_address_signed_as_the_queue_account(queue_on):
    outbox_id = uuid4()

    task = CloudTasksIntegration.build_task(outbox_id)

    request = task.http_request
    assert request.url == f"{SERVICE}/internal/outbox/dispatch"
    assert request.http_method == tasks_v2.HttpMethod.POST
    assert json.loads(request.body) == {"outbox_id": str(outbox_id)}  # no phone number, no message
    assert request.headers["Content-Type"] == "application/json"
    assert request.oidc_token.service_account_email == ACCOUNT
    assert request.oidc_token.audience == SERVICE
    assert not task.name  # no name: a retried job needs a new task, and a name blocks the same name for a day
    assert not task.schedule_time  # now


def test_a_failed_job_waits_for_its_backoff_in_the_task_schedule(queue_on):
    task = CloudTasksIntegration.build_task(uuid4(), delay_seconds=30)

    assert task.schedule_time.timestamp() > time.time() + 25


async def test_the_task_goes_to_the_queue_of_the_settings(queue_on):
    client = FakeQueueClient()
    outbox_id = uuid4()

    await CloudTasksIntegration("test", client=client).enqueue(outbox_id)

    (created,) = client.created
    assert created.parent == "projects/my-project/locations/asia-south1/queues/bolo-outbox"
    assert json.loads(created.task.http_request.body)["outbox_id"] == str(outbox_id)


async def test_a_queue_that_refuses_is_an_error_whose_text_is_not_logged(queue_on, caplog):
    with pytest.raises(CloudTasksError):
        await CloudTasksIntegration("test", client=FakeQueueClient(fail=True)).enqueue(uuid4())

    assert "9876543210" not in caplog.text


# ------------------------------------------------------------------ the enqueuer


async def test_without_the_queue_the_worker_is_woken():
    worker, outbox_id = FakeWorker(), uuid4()

    await OutboxEnqueuer(worker=worker).enqueue(outbox_id)

    assert worker.woken == [outbox_id]


async def test_with_the_queue_the_task_is_created_and_the_worker_is_left_alone(queue_on):
    worker, client = FakeWorker(), FakeQueueClient()

    await OutboxEnqueuer(worker=worker, tasks=CloudTasksIntegration("test", client=client)).enqueue(uuid4(), 5)

    assert len(client.created) == 1 and client.created[0].task.schedule_time
    assert worker.woken == []


async def test_when_the_queue_refuses_the_worker_is_woken_so_the_job_is_not_left_waiting(queue_on):
    worker, outbox_id = FakeWorker(), uuid4()
    enqueuer = OutboxEnqueuer(worker=worker, tasks=CloudTasksIntegration("test", client=FakeQueueClient(fail=True)))

    await enqueuer.enqueue(outbox_id)  # does not raise

    assert worker.woken == [outbox_id]


# ------------------------------------------------------------------ the token


def _claims(monkeypatch, claims=None, error=None):
    seen = {}

    def fake_verify(token, request, audience=None, **_):
        seen.update(token=token, audience=audience)
        if error:
            raise error
        return claims

    monkeypatch.setattr("integrations.google_oidc.id_token.verify_oauth2_token", fake_verify)
    return seen


async def test_the_token_of_the_queue_account_for_our_own_address_is_accepted(monkeypatch, queue_on):
    seen = _claims(monkeypatch, {"email": ACCOUNT, "aud": SERVICE})

    assert await GoogleOidcVerifier("test").verify("Bearer abc.def.ghi") is True
    assert seen == {"token": "abc.def.ghi", "audience": SERVICE}  # checked against our address, not any address


@pytest.mark.parametrize("header", [None, "", "abc.def.ghi", "Basic abc", "Bearer ", "Bearer"])
async def test_a_call_without_a_bearer_token_is_refused_before_anything_is_checked(monkeypatch, queue_on, header):
    seen = _claims(monkeypatch, {"email": ACCOUNT})

    assert await GoogleOidcVerifier("test").verify(header) is False
    assert seen == {}


async def test_a_token_of_another_account_or_a_bad_token_is_refused(monkeypatch, queue_on):
    _claims(monkeypatch, {"email": "someone-else@my-project.iam.gserviceaccount.com"})
    assert await GoogleOidcVerifier("test").verify("Bearer abc") is False

    _claims(monkeypatch, error=ValueError("Token expired"))
    assert await GoogleOidcVerifier("test").verify("Bearer abc") is False


async def test_nobody_is_the_queue_when_cloud_tasks_is_not_set_up(monkeypatch):
    _claims(monkeypatch, {"email": ACCOUNT})

    assert await GoogleOidcVerifier("test").verify("Bearer abc") is False


# ------------------------------------------------------------------ the route


class FakeVerifier:
    def __init__(self, allowed: bool):
        self.allowed = allowed

    async def verify(self, authorization):
        return self.allowed


class FakeDispatcher:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.ran = result, error, []

    async def dispatch(self, outbox_id):
        self.ran.append(outbox_id)
        if self.error:
            raise self.error
        return self.result


class FakeEnqueuer:
    def __init__(self):
        self.calls = []

    async def enqueue(self, outbox_id, delay_seconds=0.0):
        self.calls.append((outbox_id, delay_seconds))


async def test_a_job_that_failed_is_put_back_on_the_queue_for_its_backoff_time():
    dispatcher = FakeDispatcher(DispatchResult("retry", retry_in_seconds=8.0))
    enqueuer, outbox_id = FakeEnqueuer(), uuid4()
    controller = OutboxTaskController("test", FakeVerifier(True), dispatcher, enqueuer)

    result = await controller.dispatch(outbox_id)

    assert result.outcome == "retry" and enqueuer.calls == [(outbox_id, 8.0)]


@pytest.mark.parametrize("outcome", ["done", "dead", "skipped"])
async def test_a_job_that_is_finished_or_taken_is_not_put_back(outcome):
    enqueuer = FakeEnqueuer()
    controller = OutboxTaskController("test", FakeVerifier(True), FakeDispatcher(DispatchResult(outcome)), enqueuer)

    await controller.dispatch(uuid4())

    assert enqueuer.calls == []


def _client(monkeypatch, verifier, dispatcher, enqueuer=None):
    def make(request_id):
        return OutboxTaskController(request_id, verifier, dispatcher, enqueuer or FakeEnqueuer())

    monkeypatch.setattr("routes.internal_routes.OutboxTaskController", make)
    return TestClient(app)  # no lifespan: nothing here touches the database


def test_the_route_runs_the_job_for_the_queue_and_answers_200_with_the_outcome(monkeypatch):
    dispatcher, outbox_id = FakeDispatcher(DispatchResult("done")), uuid4()
    client = _client(monkeypatch, FakeVerifier(True), dispatcher)

    response = client.post("/internal/outbox/dispatch", json={"outbox_id": str(outbox_id)})

    assert response.status_code == 200 and response.json() == {"outcome": "done"}
    assert dispatcher.ran == [outbox_id]


def test_the_route_answers_401_and_runs_nothing_for_anyone_but_the_queue(monkeypatch):
    dispatcher = FakeDispatcher(DispatchResult("done"))
    client = _client(monkeypatch, FakeVerifier(False), dispatcher)

    response = client.post("/internal/outbox/dispatch", json={"outbox_id": str(uuid4())})

    assert response.status_code == 401
    assert dispatcher.ran == []


def test_the_route_answers_503_when_the_database_is_down_so_the_queue_calls_again(monkeypatch):
    client = _client(monkeypatch, FakeVerifier(True), FakeDispatcher(error=OutboxUnavailable()))

    response = client.post("/internal/outbox/dispatch", json={"outbox_id": str(uuid4())})

    assert response.status_code == 503


def test_the_route_refuses_a_body_that_is_not_an_outbox_id(monkeypatch):
    client = _client(monkeypatch, FakeVerifier(True), FakeDispatcher(DispatchResult("done")))

    assert client.post("/internal/outbox/dispatch", json={"outbox_id": "not-a-uuid"}).status_code == 422


def test_the_real_route_refuses_a_call_with_no_token():
    """No fakes: the app as it runs. Cloud Tasks is not set up here, so nobody is the queue."""
    response = TestClient(app).post("/internal/outbox/dispatch", json={"outbox_id": str(uuid4())})

    assert response.status_code == 401


def test_the_web_app_never_answers_an_internal_address_with_its_page():
    assert TestClient(app).get("/internal/anything").status_code in (404, 405)
