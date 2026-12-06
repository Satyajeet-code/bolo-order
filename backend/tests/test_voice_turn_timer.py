"""
Tests of the turn timer: how long the agent takes to start answering, from the end of the salesman's speech to the first
agent audio.

The timer is fed scripted events with a clock the test controls, so every number is exact. The service that saves a turn
is a fake; a few tests use a real throwaway database (TEST_DATABASE_URL, skipped without it).
"""

import asyncio
import logging
import os
import re
import uuid
from types import SimpleNamespace

import pytest
from google.genai import types

import config
from database import Database
from services import voice_turn_timer
from services.voice_turn_service import VoiceTurnService
from services.voice_turn_timer import VoiceTurnTimer

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
needs_database = pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL is not set")

START, END = types.VoiceActivityType.ACTIVITY_START, types.VoiceActivityType.ACTIVITY_END


class Clock:
    """The time the timer sees. A test sets .now before each event."""

    now = 0.0


@pytest.fixture
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(voice_turn_timer.time, "perf_counter", lambda: fake.now)
    return fake


class FakeService:
    """Stands in for VoiceTurnService: keeps what it was asked to save."""

    def __init__(self, error: Exception | None = None):
        self.saved: list[tuple] = []
        self.error = error

    async def record(self, *turn):
        if self.error is not None:
            raise self.error
        self.saved.append(turn)
        return True


# ------------------------------------------------------------------ the events of the model


def said(text: str = "do packet", final: bool = False):
    return SimpleNamespace(input_transcription=SimpleNamespace(text=text, finished=final))


def heard(data: bytes = b"\x01\x02"):
    part = SimpleNamespace(inline_data=SimpleNamespace(data=data, mime_type="audio/pcm;rate=24000"))
    return SimpleNamespace(content=SimpleNamespace(parts=[part]))


def activity(kind):
    return SimpleNamespace(voice_activity=types.VoiceActivity(voice_activity_type=kind))


def tool_called():
    return SimpleNamespace(content=SimpleNamespace(parts=[SimpleNamespace(function_call=SimpleNamespace(name="x"))]))


def tool_answered():
    return SimpleNamespace(content=SimpleNamespace(parts=[SimpleNamespace(function_response=SimpleNamespace(id="1"))]))


def turn_complete():
    return SimpleNamespace(turn_complete=True)


def cut_in():
    return SimpleNamespace(interrupted=True)


def new_timer(service=None):
    ids = (uuid.uuid4(), uuid.uuid4(), uuid.uuid4())
    return VoiceTurnTimer("test", *ids, service=service or FakeService()), ids


async def play(clock, steps, service=None):
    """Feeds (time, event) steps to a new timer, ends the call, and returns what was saved: (turns, ids)."""
    service = service or FakeService()
    timer, ids = new_timer(service)
    for moment, event in steps:
        clock.now = moment
        timer.observe(event)
    await timer.flush()
    return service.saved, ids


# ------------------------------------------------------------------ the measure


async def test_with_no_end_of_speech_signal_the_last_transcript_fragment_is_where_his_speech_ended(clock):
    saved, ids = await play(
        clock, [(1.0, said("do")), (1.2, said("do packet")), (1.9, heard()), (3.0, turn_complete())]
    )

    assert saved == [
        (*ids, 700, "transcript", False, False)
    ]  # from the last fragment (1.2 s) to the first audio (1.9 s)


async def test_only_the_first_audio_chunk_of_an_answer_is_timed(clock):
    saved, _ = await play(
        clock, [(1.0, said()), (1.5, heard()), (1.6, heard()), (1.7, heard()), (2.5, turn_complete())]
    )

    assert [turn[3] for turn in saved] == [500]


async def test_the_end_of_speech_signal_of_gemini_is_the_anchor_and_the_transcript_is_then_ignored(clock):
    saved, ids = await play(
        clock,
        [
            (0.0, activity(START)),
            (0.5, said()),
            (1.0, activity(END)),
            (1.1, said("late words")),
            (1.6, heard()),
            (2, turn_complete()),
        ],
    )

    assert saved == [(*ids, 600, "activity_end", False, False)]


async def test_a_signal_that_he_started_again_clears_the_anchor_until_he_finishes(clock):
    saved, _ = await play(
        clock,
        [(1.0, activity(END)), (1.2, activity(START)), (2.0, activity(END)), (2.4, heard()), (3, turn_complete())],
    )

    assert [(turn[3], turn[4]) for turn in saved] == [(400, "activity_end")]


async def test_once_a_call_has_shown_the_signal_later_turns_ignore_the_transcript_too(clock):
    saved, _ = await play(
        clock,
        [
            (1.0, activity(END)), (1.5, heard()), (2.0, turn_complete()),
            (5.0, said("second turn")), (5.4, heard()), (6.0, turn_complete()),  # no signal this turn: nothing to time
        ],
    )  # fmt: skip

    assert [(turn[3], turn[4]) for turn in saved] == [(500, "activity_end")]


async def test_a_turn_where_the_agent_called_a_tool_before_speaking_says_so(clock):
    saved, _ = await play(
        clock, [(1.0, said()), (1.1, tool_called()), (2.0, tool_answered()), (2.4, heard()), (3.0, turn_complete())]
    )

    assert [(turn[3], turn[5]) for turn in saved] == [(1400, True)]


async def test_a_tool_called_after_the_agent_started_to_speak_does_not_mark_the_turn(clock):
    saved, _ = await play(clock, [(1.0, said()), (1.4, heard()), (1.5, tool_called()), (2.0, turn_complete())])

    assert [(turn[3], turn[5]) for turn in saved] == [(400, False)]


async def test_more_of_his_words_after_the_agent_started_mark_the_turn_late_and_never_start_another(clock):
    saved, ids = await play(
        clock,
        [
            (1.0, said()), (1.4, heard()), (1.6, said("the rest of his sentence")), (2.0, turn_complete()),
            (3.0, heard()), (4.0, turn_complete()),  # the agent speaks again: no new speech of his, so nothing to time
        ],
    )  # fmt: skip

    assert saved == [(*ids, 400, "transcript", False, True)]


async def test_a_voice_with_nothing_before_it_is_not_timed(clock):
    saved, _ = await play(clock, [(0.5, heard()), (1.0, turn_complete())])  # the agent spoke first: no speech of his

    assert saved == []


async def test_a_turn_that_ends_without_the_agent_making_sound_keeps_the_anchor_for_the_next_sound(clock):
    saved, _ = await play(clock, [(1.0, said()), (1.5, turn_complete()), (2.0, heard()), (2.5, turn_complete())])

    assert [turn[3] for turn in saved] == [1000]


async def test_he_cutting_in_ends_the_turn_and_his_new_words_start_the_next_one(clock):
    saved, _ = await play(
        clock,
        [
            (1.0, said()), (1.3, heard()), (1.8, cut_in()),
            (2.0, said("nahi, chhe")), (2.6, heard()), (3.0, turn_complete()),
        ],
    )  # fmt: skip

    assert [turn[3] for turn in saved] == [300, 600]


async def test_the_turn_under_way_is_saved_when_the_call_ends_without_a_turn_complete(clock):
    saved, _ = await play(clock, [(1.0, said()), (1.5, heard())])

    assert [turn[3] for turn in saved] == [500]


async def test_a_second_flush_saves_nothing_more(clock):
    service = FakeService()
    timer, _ = new_timer(service)
    clock.now = 1.0
    timer.observe(said())
    clock.now = 1.5
    timer.observe(heard())

    await timer.flush()
    await timer.flush()

    assert len(service.saved) == 1


async def test_events_with_none_of_the_fields_are_fine(clock):
    saved, _ = await play(
        clock, [(1.0, SimpleNamespace()), (2.0, SimpleNamespace(content=None, input_transcription=None))]
    )

    assert saved == []


async def test_a_signal_of_another_kind_or_an_empty_fragment_changes_nothing(clock):
    unspecified = SimpleNamespace(voice_activity=types.VoiceActivity(voice_activity_type=None))
    saved, _ = await play(clock, [(1.0, unspecified), (1.1, said("")), (1.5, heard()), (2.0, turn_complete())])

    assert saved == []


# ------------------------------------------------------------------ it only watches


async def test_a_service_that_fails_is_logged_and_never_raises(clock, caplog):
    with caplog.at_level(logging.ERROR):
        saved, _ = await play(
            clock, [(1.0, said()), (1.5, heard()), (2.0, turn_complete())], FakeService(error=RuntimeError("down"))
        )

    assert saved == [] and "A voice turn was not saved" in caplog.text


def test_an_event_that_breaks_the_timer_is_logged_and_never_raises(caplog):
    timer, _ = new_timer()

    class Broken:
        @property
        def voice_activity(self):
            raise RuntimeError("boom")

    with caplog.at_level(logging.ERROR):
        timer.observe(Broken())

    assert "A voice turn event was not timed" in caplog.text


async def test_the_end_of_call_line_has_counts_and_nothing_that_was_said(clock, caplog):
    with caplog.at_level(logging.INFO):
        await play(
            clock,
            [(1.0, said("secret words about Sharma")), (1.4, heard()), (1.6, said("more")), (2.0, turn_complete())],
        )

    text = re.sub(r"request_id: '[^']*'", "", caplog.text)
    assert "turns: 1" in text and "late fragments: 1" in text
    assert "secret" not in text and "Sharma" not in text


async def test_what_is_saved_holds_ids_numbers_and_flags_only(clock):
    saved, ids = await play(clock, [(1.0, said("Parle-G das carton")), (1.5, heard()), (2.0, turn_complete())])

    assert "Parle" not in repr(saved)
    assert len(saved[0]) == 7 and saved[0][:3] == ids


# ------------------------------------------------------------------ inside the call


async def test_a_call_times_the_turn_and_saves_it_before_it_ends(monkeypatch):
    """Through VoiceSessionService: the events of the model reach the timer and the turn is saved at the end."""
    from services.voice_session_service import VoiceSessionService
    from tests.test_voice import FakeRunner, FakeWebSocket, _event, _salesman

    service = FakeService()
    monkeypatch.setattr(voice_turn_timer, "VoiceTurnService", lambda request_id: service)
    events = [
        _event(input_transcription=SimpleNamespace(text="do packet", finished=True)),
        _event(content=SimpleNamespace(parts=[SimpleNamespace(inline_data=SimpleNamespace(data=b"\x01\x02"))])),
        _event(turn_complete=True),
    ]
    call = VoiceSessionService(request_id="test", runner_factory=lambda agent: FakeRunner(events, []))
    salesman = _salesman()

    await asyncio.wait_for(call.run(FakeWebSocket([{"type": "websocket.disconnect"}]), salesman), timeout=5)

    assert len(service.saved) == 1
    distributor_id, salesman_id, _, ttft_ms, anchor, had_tools, late = service.saved[0]
    assert (distributor_id, salesman_id) == (salesman.distributor_id, salesman.id)
    assert (anchor, had_tools, late) == ("transcript", False, False) and ttft_ms >= 0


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
            "INSERT INTO distributors (name) VALUES ('Turn Distributors') RETURNING id"
        )
        salesman_id = await conn.fetchval(
            "INSERT INTO users (distributor_id, email, password_hash, role) "
            "VALUES ($1, $2, 'x', 'salesman') RETURNING id",
            distributor_id,
            f"{uuid.uuid4()}@example.com",
        )
    return distributor_id, salesman_id


@needs_database
async def test_a_turn_is_written_to_the_table_with_exactly_these_columns(database, salesman):
    session_id = uuid.uuid4()

    saved = await VoiceTurnService("test", database).record(*salesman, session_id, 640, "activity_end", True, False)

    assert saved is True
    async with database.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM voice_turns WHERE session_id = $1", session_id)
    assert (row["distributor_id"], row["salesman_id"], row["ttft_ms"], row["anchor"]) == (
        *salesman,
        640,
        "activity_end",
    )
    assert (row["had_tools"], row["late_transcript"]) == (True, False)
    assert set(row.keys()) == {
        "id", "distributor_id", "salesman_id", "session_id", "ttft_ms", "anchor", "had_tools",
        "late_transcript", "created_at",
    }  # fmt: skip


@needs_database
async def test_the_database_refuses_a_negative_time_or_an_unknown_anchor(database, salesman):
    service = VoiceTurnService("test", database)

    assert await service.record(*salesman, uuid.uuid4(), -1, "transcript", False, False) is False
    assert await service.record(*salesman, uuid.uuid4(), 100, "guess", False, False) is False


async def test_saving_while_the_database_is_down_returns_false_and_does_not_raise():
    down = Database()  # never connected: the pool is not open

    saved = await VoiceTurnService("test", down).record(
        uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), 100, "transcript", False, False
    )

    assert saved is False
