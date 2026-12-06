"""
Settings every test starts from.

backend/.env is a developer's real configuration (it can switch Tally to the connector, name a company, hold a key),
and a test must not depend on it. These are put back to their defaults before each test; a test that needs another
value sets it itself with monkeypatch.
"""

import pytest

import config


@pytest.fixture(autouse=True)
def pin_tally_settings(monkeypatch):
    monkeypatch.setattr(config, "TALLY_VIA_CONNECTOR", False)  # tests use a fake Tally unless they build the connector
    monkeypatch.setattr(config, "TALLY_COMPANY", "")
    monkeypatch.setattr(config, "TALLY_VOUCHER_DATE", "")  # a developer's .env may fix it (TallyPrime EDU)
    monkeypatch.setattr(config, "CONNECTOR_DEVICE_KEY", "")
    # a developer's .env may switch the outbox to Cloud Tasks; a test turns it on itself (see test_cloud_tasks.py)
    monkeypatch.setattr(config, "CLOUD_TASKS_QUEUE", "")
    monkeypatch.setattr(config, "CLOUD_TASKS_SERVICE_ACCOUNT", "")
    monkeypatch.setattr(config, "PUBLIC_BASE_URL", "")
