"""
Tests of the read-back sentence: exact wording, because the voice agent says it word for word.
"""

import pytest

from schemas.order import ReadBackLine
from utils.readback import build_readback, rupees_in_words


def line(name: str, packets: int, unit: str = "pkt") -> ReadBackLine:
    return ReadBackLine(item_name=name, unit=unit, packets=packets)


def test_the_sentence_has_the_shop_every_product_with_its_packets_and_the_total():
    text = build_readback(
        "Sharma General Store", [line("Parle-G Carton", 10), line("Surf Excel Easy Wash 1 Kg", 2)], 5640.0
    )
    assert text == (
        "Sharma General Store ke liye: Parle-G Carton 10 packet, Surf Excel Easy Wash 1 Kg 2 packet. "
        "Total 5640 rupaye. Sab theek hai?"
    )


def test_one_product_has_no_comma():
    assert build_readback("Sharma General Store", [line("Parle-G Carton", 1)], 540.0) == (
        "Sharma General Store ke liye: Parle-G Carton 1 packet. Total 540 rupaye. Sab theek hai?"
    )


def test_the_products_come_in_the_order_given():
    text = build_readback("Shop", [line("B", 1), line("A", 2)], 3.0)
    assert text.index("B 1") < text.index("A 2")


def test_a_unit_that_is_not_pkt_is_said_as_tally_has_it():
    assert "Rice 5 kg" in build_readback("Shop", [line("Rice", 5, unit="kg")], 100.0)


@pytest.mark.parametrize(
    ("amount", "words"),
    [
        (5640.0, "5640 rupaye"),
        (5640.5, "5640 rupaye 50 paise"),
        (0.3, "0 rupaye 30 paise"),
        (0.1 * 3, "0 rupaye 30 paise"),  # 0.30000000000000004 as a float
        (10.05, "10 rupaye 5 paise"),
        (125000.0, "125000 rupaye"),  # no separators: it is spoken plainly
        (0.0, "0 rupaye"),
    ],
)
def test_the_total_is_said_in_rupees_and_paise(amount, words):
    assert rupees_in_words(amount) == words


def test_an_empty_order_is_never_read_back():
    with pytest.raises(ValueError):
        build_readback("Sharma General Store", [], 0.0)
