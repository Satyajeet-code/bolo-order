import pytest

import config
from utils import circuit_breaker

API_KEY = "test-key-not-a-real-secret"
PHONE = "+919876543210"


@pytest.fixture(autouse=True)
def fresh_breakers(monkeypatch):
    """Every test gets its own empty registry, so one test's open breaker cannot leak into the next."""
    monkeypatch.setattr(circuit_breaker, "_BREAKERS", {})


@pytest.fixture
def whatsapp_config(monkeypatch):
    """WhatsApp settings as if .env were filled in, with no demo override."""
    monkeypatch.setattr(config, "WAAUTO_API_KEY", API_KEY)
    monkeypatch.setattr(config, "WAAUTO_BASE_URL", "https://gateway.test/api/v1")
    monkeypatch.setattr(config, "WHATSAPP_TEMPLATE_NAME_EN", "order_cmf_bolo")
    monkeypatch.setattr(config, "WHATSAPP_TEMPLATE_NAME_HI", "hi_cmf_bolo_order")
    monkeypatch.setattr(config, "WHATSAPP_LANGUAGE_CODE_EN", "en")
    monkeypatch.setattr(config, "WHATSAPP_LANGUAGE_CODE_HI", "hi")
    monkeypatch.setattr(config, "WHATSAPP_RECIPIENT_OVERRIDE", "")
    monkeypatch.setattr(config, "WHATSAPP_TIMEOUT_SECONDS", 5)
