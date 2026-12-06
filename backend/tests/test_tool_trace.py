"""
Tests of the tool trace: every tool call of a voice call is timed and saved (tool, status, error code, duration, order
number) and nothing else, without ever changing a tool's answer or failing a call.

The hooks are tested alone (fake service), against ADK itself (a real agent whose model is scripted to call a tool),
and against a real throwaway database (TEST_DATABASE_URL, skipped without it).
"""

import asyncio
import logging
import os
import re
import uuid
from types import SimpleNamespace

import pytest
from google.adk.agents import Agent
from google.adk.models import BaseLlm, LlmResponse
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.adk.tools.tool_context import ToolContext
from google.genai import types

import config
from database import Database
from services.tool_trace_service import ToolTraceService
from tools import tool_trace as tool_trace_module
from tools.session_state import DISTRIBUTOR_ID_KEY, SALESMAN_ID_KEY
from tools.tool_trace import ToolTrace

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
needs_database = pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL is not set")


class FakeService:
    """Stands in for ToolTraceService: keeps what it was asked to save."""

    def __init__(self, delay: float = 0.0, error: Exception | None = None):
        self.saved: list[tuple] = []
        self.delay = delay
        self.error = error

    async def record(self, *call):
        await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        self.saved.append(call)
        return True


def context(call_id: str = "call-1", with_caller: bool = True):
    """What ADK gives a hook: the function call id, the session (its id) and the state the call set up."""
    state = {DISTRIBUTOR_ID_KEY: str(uuid.uuid4()), SALESMAN_ID_KEY: str(uuid.uuid4())} if with_caller else {}
    return SimpleNamespace(function_call_id=call_id, state=state, session=SimpleNamespace(id=str(uuid.uuid4())))


def tool(name: str = "post_order"):
    return SimpleNamespace(name=name)


async def traced_call(trace: ToolTrace, response, name="post_order", ctx=None):
    ctx = ctx or context()
    assert await trace.before(tool(name), {}, ctx) is None
    assert await trace.after(tool(name), {}, ctx, response) is None  # the hooks never change the tool's answer
    await trace.flush()
    return ctx


# ------------------------------------------------------------------ the hooks alone


async def test_a_successful_call_is_saved_with_its_tool_status_duration_and_order_number():
    service = FakeService()
    trace = ToolTrace("test", service)

    ctx = await traced_call(trace, {"status": "success", "order_number": "BO-1001", "order_total": 1620.0})

    ((distributor_id, salesman_id, session_id, name, status, code, duration_ms, order_number),) = service.saved
    assert (str(distributor_id), str(salesman_id), str(session_id)) == (
        ctx.state[DISTRIBUTOR_ID_KEY],
        ctx.state[SALESMAN_ID_KEY],
        ctx.session.id,
    )
    assert (name, status, code, order_number) == ("post_order", "success", None, "BO-1001")
    assert isinstance(duration_ms, int) and duration_ms >= 0


async def test_an_error_result_is_saved_as_an_error_with_the_tools_own_short_code():
    service = FakeService()

    await traced_call(ToolTrace("test", service), {"status": "error", "error_message": "not_read_back"})

    assert service.saved[0][3:8] == ("post_order", "error", "not_read_back", service.saved[0][6], None)


async def test_the_duration_is_the_time_between_before_and_after_in_milliseconds(monkeypatch):
    service = FakeService()
    trace = ToolTrace("test", service)
    clock = iter([100.0, 100.25])
    monkeypatch.setattr(tool_trace_module.time, "perf_counter", lambda: next(clock))

    await traced_call(trace, {"status": "success"})

    assert service.saved[0][6] == 250


async def test_a_tool_that_raised_is_saved_as_an_exception_without_the_errors_text():
    service = FakeService()
    trace = ToolTrace("test", service)
    ctx = context()
    await trace.before(tool(), {}, ctx)

    assert await trace.on_error(tool(), {}, ctx, ValueError("Sharma General Store 12 packets")) is None
    await trace.flush()

    assert service.saved[0][4:6] == ("error", "exception")
    assert "Sharma" not in repr(service.saved)


async def test_only_our_own_short_codes_are_kept_never_an_odd_order_number_or_a_long_text():
    service = FakeService()
    trace = ToolTrace("test", service)

    await traced_call(trace, {"status": "success", "order_number": "BO-1001; DROP TABLE orders"}, ctx=context("a"))
    await traced_call(trace, {"status": "error", "error_message": "x" * 200}, ctx=context("b"))
    await traced_call(trace, "not a dict", ctx=context("c"))

    odd_number, long_code, not_a_dict = service.saved
    assert odd_number[7] is None
    assert len(long_code[5]) == tool_trace_module.MAX_CODE_LENGTH
    assert not_a_dict[4] == "error"


async def test_arguments_and_results_never_reach_the_service():
    service = FakeService()
    trace = ToolTrace("test", service)
    ctx = context()
    await trace.before(tool("set_line"), {"item_name": "Parle-G Carton", "packets": 3}, ctx)
    await trace.after(tool("set_line"), {"item_name": "Parle-G Carton"}, ctx, {"status": "success", "shop": "Sharma"})
    await trace.flush()

    assert "Parle" not in repr(service.saved) and "Sharma" not in repr(service.saved)


async def test_a_call_without_a_salesman_or_without_a_start_is_left_out():
    service = FakeService()
    trace = ToolTrace("test", service)

    await traced_call(trace, {"status": "success"}, ctx=context(with_caller=False))
    await trace.after(tool(), {}, context("never-started"), {"status": "success"})
    await trace.flush()

    assert service.saved == []


async def test_two_calls_at_the_same_time_are_timed_apart_by_their_call_ids(monkeypatch):
    service = FakeService()
    trace = ToolTrace("test", service)
    clock = iter([0.0, 1.0, 2.0, 5.0])
    monkeypatch.setattr(tool_trace_module.time, "perf_counter", lambda: next(clock))
    first, second = context("one"), context("two")

    await trace.before(tool("check_stock"), {}, first)  # t = 0
    await trace.before(tool("check_credit"), {}, second)  # t = 1
    await trace.after(tool("check_credit"), {}, second, {"status": "success"})  # t = 2: took 1000 ms
    await trace.after(tool("check_stock"), {}, first, {"status": "success"})  # t = 5: took 5000 ms
    await trace.flush()

    assert {(call[3], call[6]) for call in service.saved} == {("check_credit", 1000), ("check_stock", 5000)}


async def test_a_trace_that_cannot_save_never_raises_and_is_logged(caplog):
    trace = ToolTrace("test", FakeService(error=RuntimeError("database exploded")))

    with caplog.at_level(logging.ERROR):
        await traced_call(trace, {"status": "success"})

    assert "A tool call was not traced" in caplog.text


async def test_the_end_of_a_call_waits_for_a_write_that_is_still_under_way():
    service = FakeService(delay=0.05)
    trace = ToolTrace("test", service)
    ctx = context()
    await trace.before(tool(), {}, ctx)
    await trace.after(tool(), {}, ctx, {"status": "success"})
    assert service.saved == []  # the tool answered first: the write is not in its way

    await trace.flush()

    assert len(service.saved) == 1


# ------------------------------------------------------------------ inside ADK


class ScriptedLlm(BaseLlm):
    """A model that calls one tool and then says it is done: just enough to run ADK's own tool path."""

    model: str = "scripted"
    tool_name: str

    async def generate_content_async(self, llm_request, stream=False):
        answered = any(part.function_response for content in llm_request.contents for part in (content.parts or []))
        part = (
            types.Part(text="done")
            if answered
            else types.Part(function_call=types.FunctionCall(name=self.tool_name, args={}))
        )
        yield LlmResponse(content=types.Content(role="model", parts=[part]))


async def ping(tool_context: ToolContext) -> dict:
    """A tool that answers with an error code, like ours do."""
    return {"status": "error", "error_message": "not_read_back"}


async def explode(tool_context: ToolContext) -> dict:
    """A tool that raises."""
    raise ValueError("Sharma General Store")


async def run_adk(tool_function, trace: ToolTrace) -> list:
    """Runs a real ADK agent (scripted model) that calls the tool once; returns the events."""
    agent = Agent(
        name="traced",
        model=ScriptedLlm(tool_name=tool_function.__name__),
        instruction="Call the tool.",
        tools=[tool_function],
        before_tool_callback=trace.before,
        after_tool_callback=trace.after,
        on_tool_error_callback=trace.on_error,
    )
    sessions = InMemorySessionService()
    runner = Runner(app_name="trace_test", agent=agent, session_service=sessions)
    salesman_id, session_id = str(uuid.uuid4()), str(uuid.uuid4())
    await sessions.create_session(
        app_name="trace_test",
        user_id=salesman_id,
        session_id=session_id,
        state={DISTRIBUTOR_ID_KEY: str(uuid.uuid4()), SALESMAN_ID_KEY: salesman_id},
    )
    message = types.Content(role="user", parts=[types.Part(text="go")])
    return [event async for event in runner.run_async(user_id=salesman_id, session_id=session_id, new_message=message)]


async def test_adk_calls_the_hooks_around_a_real_tool_call_and_the_model_still_gets_the_tools_answer():
    service = FakeService()
    trace = ToolTrace("test", service)

    events = await run_adk(ping, trace)
    await trace.flush()

    assert [call[3:6] for call in service.saved] == [("ping", "error", "not_read_back")]
    answers = [
        part.function_response.response
        for event in events
        for part in (event.content.parts or [])
        if part.function_response
    ]
    assert answers == [{"status": "error", "error_message": "not_read_back"}]  # the hooks changed nothing


async def test_adk_reports_a_tool_that_raised_to_the_error_hook():
    service = FakeService()
    trace = ToolTrace("test", service)

    with pytest.raises(ValueError):  # the hook watches only: ADK still fails the call as it always did
        await run_adk(explode, trace)
    await trace.flush()

    assert [call[3:6] for call in service.saved] == [("explode", "error", "exception")]
    assert "Sharma" not in repr(service.saved)


# ------------------------------------------------------------------ the database


@pytest.fixture
async def database(monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", TEST_DATABASE_URL)
    test_database = Database()
    await test_database.connect()
    yield test_database
    await test_database.disconnect()


@pytest.fixture
async def salesman(database):
    async with database.acquire() as conn:
        distributor_id = await conn.fetchval(
            "INSERT INTO distributors (name) VALUES ('Trace Distributors') RETURNING id"
        )
        salesman_id = await conn.fetchval(
            "INSERT INTO users (distributor_id, email, password_hash, role) "
            "VALUES ($1, $2, 'x', 'salesman') RETURNING id",
            distributor_id,
            f"{uuid.uuid4()}@example.com",
        )
    return distributor_id, salesman_id


@needs_database
async def test_a_tool_call_is_written_to_the_table_with_exactly_these_columns(database, salesman):
    session_id = uuid.uuid4()

    saved = await ToolTraceService("test", database).record(
        *salesman, session_id, "post_order", "success", None, 210, "BO-1001"
    )

    assert saved is True
    async with database.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM tool_calls WHERE session_id = $1", session_id)
    assert (row["distributor_id"], row["salesman_id"], row["tool"], row["status"]) == (
        *salesman,
        "post_order",
        "success",
    )
    assert (row["error_message"], row["duration_ms"], row["order_number"]) == (None, 210, "BO-1001")
    assert row["created_at"] is not None
    assert set(row.keys()) == {
        "id", "distributor_id", "salesman_id", "session_id", "tool", "status", "error_message",
        "duration_ms", "order_number", "created_at",
    }  # fmt: skip


@needs_database
async def test_the_database_refuses_what_the_trace_must_never_hold(database, salesman):
    service = ToolTraceService("test", database)

    assert await service.record(*salesman, uuid.uuid4(), "post_order", "maybe", None, 1, None) is False  # not a status
    assert await service.record(*salesman, uuid.uuid4(), "post_order", "error", "x" * 61, 1, None) is False
    assert await service.record(*salesman, uuid.uuid4(), "post_order", "success", None, -5, None) is False


async def test_saving_while_the_database_is_down_returns_false_and_does_not_raise():
    down = Database()  # never connected: the pool is not open

    assert (
        await ToolTraceService("test", down).record(
            uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), "post_order", "success", None, 5, None
        )
        is False
    )


@needs_database
async def test_the_trace_logs_hold_no_order_contents(database, salesman, caplog):
    with caplog.at_level(logging.DEBUG):
        await ToolTraceService("test", database).record(*salesman, uuid.uuid4(), "set_line", "success", None, 9, None)

    text = re.sub(r"request_id: '[^']*'", "", caplog.text)
    assert "Tool call traced" in text and "Parle" not in text and "Sharma" not in text
