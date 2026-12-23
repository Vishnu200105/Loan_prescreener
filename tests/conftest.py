"""
conftest.py

Shared pytest setup.

The automated suite must produce the same result on every machine, whatever
the developer happens to have in their local .env. Two fixtures guarantee
that:

  * `_force_local_mode` (autouse) pins APP_MODE to local for every test and
    clears the external-AI authorization, so no test can accidentally make a
    real API call or pick up someone's personal mode setting.

  * `gemini_env` lets an individual test opt into a fake Gemini
    configuration, with a fake key, for testing configuration handling — still
    without any network access, because those tests use mocked clients.

Tests that need real AI behaviour are the live integration tests in
tests/test_gemini_live.py, which skip themselves unless a real key, quota and
explicit authorization are all present. Everything else in this suite is
fully mocked and offline.
"""

import pytest


@pytest.fixture(autouse=True)
def _force_local_mode(monkeypatch):
    """Pin every test to local mode with no external-AI authorization."""
    monkeypatch.setenv("APP_MODE", "mock")
    monkeypatch.setenv("ALLOW_EXTERNAL_AI", "false")
    monkeypatch.setenv("GEMINI_SEND_NATIVE_PDF", "false")


@pytest.fixture(autouse=True)
def _isolate_dashboard_dir(monkeypatch, tmp_path):
    """Send every dashboard CSV write to a temporary folder, never the real dashboard/."""
    monkeypatch.setenv("DASHBOARD_DIR", str(tmp_path / "dashboard"))


@pytest.fixture(autouse=True)
def _never_reach_a_real_database(monkeypatch):
    """
    Pin dashboard storage to CSV, whatever .env says, so no test can write to
    the real reporting database. PostgreSQL tests opt in with fake settings
    and a fake connection.
    """
    monkeypatch.setenv("DASHBOARD_STORAGE", "csv")


@pytest.fixture
def gemini_env(monkeypatch):
    """A fake, authorized Gemini configuration for offline configuration tests."""
    monkeypatch.setenv("APP_MODE", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "FAKE-TEST-KEY-not-a-real-credential")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setenv("ALLOW_EXTERNAL_AI", "true")
    return {
        "api_key": "FAKE-TEST-KEY-not-a-real-credential",
        "model": "gemini-3.5-flash-lite",
    }
