import pytest
from pydantic import ValidationError

from schemas.whatsapp import OrderConfirmationPayload
from services.whatsapp_service import (
    MAX_PARAMETER_LENGTH,
    TEMPLATE_PARAMETER_NAMES,
    build_parameters,
    clean_parameter,
    template_for,
)

GOOD = {
    "to_e164": "+919876543210",
    "language": "hi",
    "shop_name": "Sharma General Store",
    "order_number": "BO-1043",
    "items_display": "Parle-G Carton x10, Surf Excel 1 Kg x4",
    "qty_display": "10, 4",
    "price_display": "₹5,000, ₹3,690",
    "total_display": "₹8,690",
    "opted_in": True,
    "total_paise": 869000,  # a field this code does not use
}


# ---- clean_parameter: WhatsApp refuses a value with a new line, a tab or a run of spaces ----


@pytest.mark.parametrize(
    "raw, cleaned",
    [
        ("Parle-G x10,\nSurf Excel x4", "Parle-G x10, Surf Excel x4"),
        ("a\tb", "a b"),
        ("a      b", "a b"),
        ("  padded  ", "padded"),
        ("line one\r\nline two\n\nline three", "line one line two line three"),
    ],
)
def test_white_space_in_a_value_becomes_single_spaces(raw, cleaned):
    assert clean_parameter(raw) == cleaned


@pytest.mark.parametrize("raw", ["", "   ", "\n\t"])
def test_an_empty_value_becomes_a_dash_because_whatsapp_refuses_an_empty_parameter(raw):
    assert clean_parameter(raw) == "-"


def test_a_very_long_value_is_cut_with_dots():
    cleaned = clean_parameter("x" * 5000)
    assert len(cleaned) == MAX_PARAMETER_LENGTH and cleaned.endswith("...")


# ---- build_parameters ----


def test_every_value_lands_on_its_own_line_of_the_message():
    """
    Built from a real message (6 Dec 2026). waauto fills the template's variables by position, and the message showed
    that the line that says 'Hello ...' takes the 5th value, 'Your order ...' the 2nd, 'Items:' the 1st, 'Quantity:'
    the 4th, 'Price:' the 3rd and 'Total:' the 6th. This pins that, so nobody 'tidies' the order into the body's order.
    """
    values = list(build_parameters(OrderConfirmationPayload.model_validate(GOOD)).values())
    line_takes_position = {"hello": 4, "order": 1, "items": 0, "quantity": 3, "price": 2, "total": 5}
    message = {line: values[position] for line, position in line_takes_position.items()}

    assert message == {
        "hello": "Sharma General Store",
        "order": "BO-1043",
        "items": "Parle-G Carton x10, Surf Excel 1 Kg x4",
        "quantity": "10, 4",
        "price": "₹5,000, ₹3,690",
        "total": "₹8,690",
    }


def test_the_six_values_come_in_the_order_waauto_fills_the_variables():
    parameters = build_parameters(OrderConfirmationPayload.model_validate(GOOD))
    assert tuple(parameters) == TEMPLATE_PARAMETER_NAMES
    assert TEMPLATE_PARAMETER_NAMES == ("items", "order_number", "price", "qty", "shop_name", "total")
    assert parameters == {
        "shop_name": "Sharma General Store",
        "order_number": "BO-1043",
        "items": "Parle-G Carton x10, Surf Excel 1 Kg x4",
        "qty": "10, 4",
        "price": "₹5,000, ₹3,690",
        "total": "₹8,690",
    }


def test_quantity_and_price_fall_back_to_a_dash_while_a_does_not_send_them():
    payload = {k: v for k, v in GOOD.items() if k not in ("qty_display", "price_display")}
    parameters = build_parameters(OrderConfirmationPayload.model_validate(payload))
    assert (parameters["qty"], parameters["price"]) == ("-", "-")


def test_every_value_is_cleaned():
    payload = OrderConfirmationPayload.model_validate({**GOOD, "items_display": "Parle-G x10,\nSurf   Excel x4"})
    assert build_parameters(payload)["items"] == "Parle-G x10, Surf Excel x4"


# ---- template_for ----


@pytest.mark.parametrize("language", ["hi", "HI", "hi-IN", " hi "])
def test_hindi_gets_the_hindi_template(whatsapp_config, language):
    assert template_for(language) == ("hi_cmf_bolo_order", "hi")


@pytest.mark.parametrize("language", ["en", "EN", "mr", "", "gu"])
def test_every_other_language_gets_the_english_template(whatsapp_config, language):
    assert template_for(language) == ("order_cmf_bolo", "en")


def test_the_language_code_comes_from_the_settings_because_it_must_match_the_approved_template(
    whatsapp_config, monkeypatch
):
    import config

    monkeypatch.setattr(config, "WHATSAPP_LANGUAGE_CODE_EN", "en_US")
    assert template_for("en") == ("order_cmf_bolo", "en_US")


# ---- the payload ----


def test_fields_this_code_does_not_use_are_ignored():
    payload = OrderConfirmationPayload.model_validate(GOOD)
    assert not hasattr(payload, "total_paise")


def test_text_is_stripped_and_language_defaults_to_english():
    payload = OrderConfirmationPayload.model_validate(
        {**{k: v for k, v in GOOD.items() if k != "language"}, "shop_name": "  Sharma  "}
    )
    assert payload.shop_name == "Sharma" and payload.language == "en"


@pytest.mark.parametrize("missing", ["shop_name", "order_number", "items_display", "total_display"])
def test_a_missing_required_field_is_refused(missing):
    with pytest.raises(ValidationError):
        OrderConfirmationPayload.model_validate({k: v for k, v in GOOD.items() if k != missing})


@pytest.mark.parametrize("number", ["9876543210", "+0123456789", "+91 98765 43210", "+91abc", "+12345", ""])
def test_a_phone_number_that_is_not_international_form_is_refused(number):
    with pytest.raises(ValidationError):
        OrderConfirmationPayload.model_validate({**GOOD, "to_e164": number})


def test_no_recipient_number_is_allowed_in_the_payload_because_the_demo_override_can_supply_it():
    payload = OrderConfirmationPayload.model_validate({k: v for k, v in GOOD.items() if k != "to_e164"})
    assert payload.to_e164 is None


def test_opt_in_defaults_to_false():
    assert OrderConfirmationPayload.model_validate({k: v for k, v in GOOD.items() if k != "opted_in"}).opted_in is False
