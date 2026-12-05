"""
Tests of finding a shop or a product: the matcher, the service (against the fake Tally with the real master lists)
and the two tool functions the model calls.
"""

import logging

import httpx
import pytest
from google.adk.tools import FunctionTool

from integrations.tally import TallyIntegration
from services.catalog_service import CatalogService
from tests.tally_fakes import FakeTally, fixture
from tools import catalog_tools
from utils import circuit_breaker
from utils.errors import TallyUnavailableError
from utils.matching import match_name, normalise

PRODUCTS = [("Parle-G Carton", "pkt"), ("Surf Excel Easy Wash 1 Kg", "pkt"), ("Surf Excel Easy Wash 500g", "pkt")]
SHOPS = [("Sharma General Store", None), ("Sharma Medical Hall", None), ("Verma Traders", None)]


@pytest.fixture(autouse=True)
def fresh_breakers(monkeypatch):
    monkeypatch.setattr(circuit_breaker, "_BREAKERS", {})


# ------------------------------------------------------------------ normalising


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Surf Excel Easy Wash 500g", "surf excel easy wash 500 g"),
        ("Parle-G", "parle g"),
        ("surf excel 1 kilo", "surf excel 1 kg"),
        ("Surf Excel Easy Wash 1 Kg", "surf excel easy wash 1 kg"),
        ("500 gram", "500 g"),
        ("१ किलो", "1 किलो"),  # Devanagari digits become ASCII; Hindi letters stay whole
        ("  Dal   &  Sons ", "dal sons"),
        ("", ""),
    ],
)
def test_normalise(text, expected):
    assert normalise(text) == expected


# ------------------------------------------------------------------ matching


def decided(spoken, names):
    result = match_name(spoken, names)
    return result.decision, [candidate.name for candidate in result.candidates]


def test_a_clear_name_is_accepted():
    assert decided("parle g", PRODUCTS) == ("accept", ["Parle-G Carton"])
    assert decided("Parle G carton", PRODUCTS) == ("accept", ["Parle-G Carton"])
    assert decided("sharma general store", SHOPS) == ("accept", ["Sharma General Store"])


def test_a_small_spelling_mistake_is_accepted():
    assert decided("sharama general", SHOPS)[0] == "accept"


def test_the_size_picks_the_right_pack():
    assert decided("surf excel 1 kilo", PRODUCTS) == ("accept", ["Surf Excel Easy Wash 1 Kg"])
    assert decided("surf excel 500 gram", PRODUCTS) == ("accept", ["Surf Excel Easy Wash 500g"])


def test_a_name_that_fits_two_products_equally_makes_the_agent_ask():
    decision, names = decided("surf excel", PRODUCTS)
    assert decision == "ask"
    assert set(names) == {"Surf Excel Easy Wash 1 Kg", "Surf Excel Easy Wash 500g"}


def test_two_shops_with_the_same_first_word_make_the_agent_ask():
    decision, names = decided("sharma", SHOPS)
    assert decision == "ask"
    assert set(names) == {"Sharma General Store", "Sharma Medical Hall"}


def test_a_weak_match_is_asked_not_accepted():
    assert decided("varma", SHOPS) == ("ask", ["Verma Traders"])


@pytest.mark.parametrize(
    ("spoken", "shop"),
    [
        (
            "woh sharma general store ke liye order karna tha",
            "Sharma General Store",
        ),  # the phrase that failed in a call
        ("yaar mujhe sharma general store ka order lena hai", "Sharma General Store"),
        ("sharma general store ji ka dukan", "Sharma General Store"),
        ("ok to verma traders ko order do", "Verma Traders"),
    ],
)
def test_words_around_a_name_that_are_only_talk_do_not_stop_the_match(spoken, shop):
    assert decided(spoken, SHOPS) == ("accept", [shop])


def test_the_same_filler_words_around_a_product_do_not_stop_the_match():
    assert decided("woh parle g carton ke liye", PRODUCTS) == ("accept", ["Parle-G Carton"])
    assert decided("surf excel 1 kilo wala", PRODUCTS) == ("accept", ["Surf Excel Easy Wash 1 Kg"])


def test_a_different_name_is_not_hidden_by_the_filler_words_being_ignored():
    """Only talk is ignored. An unknown name, or a wrong size, still lowers the score as before."""
    assert decided("gupta general store ke liye order karna tha", SHOPS)[0] != "accept"
    assert decided("surf excel 2 kg ke liye", PRODUCTS)[0] != "accept"  # 2 kg is not 1 kg, and not 500 g


def test_a_filler_word_that_is_part_of_a_name_is_kept():
    names = [("Ji Traders", None), ("Sharma Traders", None)]
    assert decided("ji traders", names) == ("accept", ["Ji Traders"])


def test_only_filler_words_mean_retry():
    assert match_name("woh yaar ke liye", SHOPS).decision == "retry"


@pytest.mark.parametrize("spoken", ["biscuit", "xyz", "", "   ", "!!!"])
def test_nothing_close_means_retry(spoken):
    assert match_name(spoken, PRODUCTS).decision == "retry"
    assert match_name(spoken, PRODUCTS).candidates == []


def test_an_empty_list_means_retry():
    assert match_name("parle g", []).decision == "retry"


def test_a_tie_keeps_the_order_of_the_list():
    names = [("Surf Excel Easy Wash 500g", "pkt"), ("Surf Excel Easy Wash 1 Kg", "pkt")]
    assert decided("surf excel", names)[1] == ["Surf Excel Easy Wash 500g", "Surf Excel Easy Wash 1 Kg"]


def test_at_most_three_candidates_are_returned_and_scores_are_between_0_and_1():
    names = [(f"Sharma Store {n}", None) for n in range(8)]
    result = match_name("sharma store", names)
    assert len(result.candidates) == 3
    assert all(0 <= candidate.score <= 1 for candidate in result.candidates)


def test_the_candidate_carries_the_exact_tally_name_and_unit():
    result = match_name("parle g", PRODUCTS)
    assert (result.candidates[0].name, result.candidates[0].unit) == ("Parle-G Carton", "pkt")


# ------------------------------------------------------------------ the service, against the fake Tally


async def test_find_product_reads_the_stock_items_from_tally():
    service = CatalogService("test-request", tally=FakeTally([fixture("orders_none.xml")]).integration())
    result = await service.find_product("surf excel 1 kilo")
    assert result.decision == "accept"
    assert result.candidates[0].name == "Surf Excel Easy Wash 1 Kg"
    assert result.candidates[0].unit == "pkt"


async def test_find_shop_offers_customers_only():
    """Cash, Sales Account and the like are ledgers too: they must never be offered as a shop."""
    service = CatalogService("test-request", tally=FakeTally([fixture("orders_none.xml")]).integration())
    assert (await service.find_shop("sharma general store")).decision == "accept"
    assert (await service.find_shop("sales account")).decision == "retry"
    assert (await service.find_shop("cash")).decision == "retry"


async def test_find_product_raises_when_tally_is_down():
    tally = FakeTally([fixture("orders_none.xml")])
    tally.down = True
    with pytest.raises(TallyUnavailableError):
        await CatalogService("test-request", tally=tally.integration()).find_product("parle g")


# ------------------------------------------------------------------ the tools


@pytest.fixture
def fake_tally(monkeypatch):
    tally = FakeTally([fixture("orders_none.xml")])

    def service_for(request_id):
        return CatalogService(request_id, tally=tally.integration())

    monkeypatch.setattr(catalog_tools, "CatalogService", service_for)
    return tally


async def test_find_product_tool_returns_a_plain_dict(fake_tally):
    result = await catalog_tools.find_product("parle g")
    assert result == {
        "status": "success",
        "decision": "accept",
        "candidates": [{"name": "Parle-G Carton", "score": result["candidates"][0]["score"], "unit": "pkt"}],
    }
    assert result["candidates"][0]["score"] > 0.85


async def test_find_shop_tool_returns_a_plain_dict(fake_tally):
    result = await catalog_tools.find_shop("sharma store")
    assert result["status"] == "success"
    assert result["decision"] == "accept"
    assert result["candidates"][0]["name"] == "Sharma General Store"


@pytest.mark.parametrize("spoken", ["", "   ", "x" * 101])
async def test_a_blank_or_huge_name_is_an_error_and_never_reaches_tally(fake_tally, spoken):
    for tool in (catalog_tools.find_shop, catalog_tools.find_product):
        assert await tool(spoken) == {"status": "error", "error_message": "invalid_name", "retryable": False}
    assert fake_tally.requests == []


async def test_a_dead_tally_is_a_retryable_error(fake_tally):
    fake_tally.down = True
    assert await catalog_tools.find_product("parle g") == {
        "status": "error",
        "error_message": "tally_unreachable",
        "retryable": True,
    }


async def test_a_tally_that_cannot_run_the_export_is_a_non_retryable_error(monkeypatch):
    """Tally answered, but its header says the export failed (STATUS 0): it is up, so retrying will not help."""
    failed = "<ENVELOPE><HEADER><STATUS>0</STATUS></HEADER></ENVELOPE>"
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, text=failed)))

    def service_for(request_id):
        return CatalogService(request_id, tally=TallyIntegration(request_id, client=client))

    monkeypatch.setattr(catalog_tools, "CatalogService", service_for)
    assert await catalog_tools.find_shop("sharma") == {
        "status": "error",
        "error_message": "tally_error",
        "retryable": False,
    }


async def test_nothing_the_salesman_said_or_tally_named_is_logged(fake_tally, caplog):
    with caplog.at_level(logging.DEBUG):
        await catalog_tools.find_product("surf excel 1 kilo")
        await catalog_tools.find_shop("sharma general store")
        fake_tally.down = True
        await catalog_tools.find_product("parle g")
    text = " ".join(record.getMessage() for record in caplog.records).casefold()
    for secret in ("surf", "excel", "sharma", "parle", "kilo"):
        assert secret not in text
    assert "tool find_product called" in text


async def test_the_session_id_is_in_the_first_log_line(fake_tally, caplog):
    class Session:
        id = "session-123"

    class Context:
        session = Session()

    with caplog.at_level(logging.INFO):
        await catalog_tools.find_shop("sharma", tool_context=Context())
    first = [r.getMessage() for r in caplog.records if "Tool find_shop called" in r.getMessage()][0]
    assert "session_id: session-123" in first
    assert first.startswith("request_id: '")


def test_the_model_sees_only_the_spoken_name():
    """tool_context is ADK's, hidden from the model: the declaration may list nothing but spoken_name."""
    for tool in (catalog_tools.find_shop, catalog_tools.find_product):
        declaration = FunctionTool(tool)._get_declaration()
        assert list(declaration.parameters_json_schema["properties"]) == ["spoken_name"]
        assert declaration.parameters_json_schema["required"] == ["spoken_name"]
