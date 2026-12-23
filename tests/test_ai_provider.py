"""
Tests for src/ai_provider.py — execution mode resolution and the guards that
stop a mode from running dishonestly.
"""

from pathlib import Path

import pytest

from src import ai_provider

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_phase_1_mode_names_still_work():
    # Existing .env files say APP_MODE=mock; that must keep meaning local mode.
    assert ai_provider.normalize_mode("mock") == ai_provider.MODE_LOCAL
    assert ai_provider.normalize_mode("local") == ai_provider.MODE_LOCAL
    assert ai_provider.normalize_mode("live") == ai_provider.MODE_CMA


def test_gemini_aliases_resolve_to_gemini_mode():
    for alias in ("gemini", "GEMINI", " Gemini ", "ai", "google"):
        assert ai_provider.normalize_mode(alias) == ai_provider.MODE_GEMINI


def test_empty_mode_defaults_to_local():
    assert ai_provider.normalize_mode(None) == ai_provider.MODE_LOCAL
    assert ai_provider.normalize_mode("") == ai_provider.MODE_LOCAL


def test_unknown_mode_is_rejected_rather_than_guessed():
    with pytest.raises(ai_provider.UnknownModeError):
        ai_provider.normalize_mode("gpt4")


def test_mode_labels_name_the_actual_provider():
    assert "Regex" in ai_provider.mode_label("local")
    assert "Gemini" in ai_provider.mode_label("gemini")
    assert "Access Pending" in ai_provider.mode_label("cma")


def test_cma_mode_is_always_reported_unavailable():
    info = ai_provider.describe_mode(ai_provider.MODE_CMA)
    assert info["available"] is False
    assert "access has not been provided" in info["unavailable_reason"]


def test_cma_mode_refuses_to_run():
    with pytest.raises(ai_provider.ModeUnavailableError):
        ai_provider.ensure_mode_runnable(ai_provider.MODE_CMA)


def test_local_mode_always_runs_without_credentials():
    assert ai_provider.ensure_mode_runnable(ai_provider.MODE_LOCAL) == ai_provider.MODE_LOCAL


def test_gemini_mode_blocked_without_authorization(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "FAKE-TEST-KEY")
    monkeypatch.setenv("ALLOW_EXTERNAL_AI", "false")
    info = ai_provider.describe_mode(ai_provider.MODE_GEMINI)
    assert info["available"] is False
    assert "not authorized" in info["unavailable_reason"]
    with pytest.raises(ai_provider.ModeUnavailableError):
        ai_provider.ensure_mode_runnable(ai_provider.MODE_GEMINI)


def test_gemini_mode_blocked_without_api_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("ALLOW_EXTERNAL_AI", "true")
    info = ai_provider.describe_mode(ai_provider.MODE_GEMINI)
    assert info["available"] is False
    assert "GEMINI_API_KEY is not set" in info["unavailable_reason"]


def test_gemini_mode_available_when_fully_configured(gemini_env):
    info = ai_provider.describe_mode(ai_provider.MODE_GEMINI)
    assert info["available"] is True
    assert info["provider"] == "Google Gemini"
    assert info["model"] == gemini_env["model"]
    assert info["uses_external_api"] is True


def test_all_three_modes_are_always_described():
    modes = {m["mode"] for m in ai_provider.available_modes()}
    assert modes == {ai_provider.MODE_LOCAL, ai_provider.MODE_GEMINI, ai_provider.MODE_CMA}


# ----------------------------------------------------------------------
# Frontend navigation robustness
# ----------------------------------------------------------------------

def test_an_unknown_page_name_falls_back_to_home():
    """
    Streamlit keeps session state across a code reload, so a renamed or removed
    page can leave a stale `nav_page` value behind. Indexing PAGES directly
    took the whole app down with a bare KeyError; it must fall back instead.
    """
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=120)
    app.session_state["nav_page"] = "A Page That No Longer Exists"
    app.run()

    assert not app.exception, f"the app crashed on a stale page name: {app.exception}"
    assert app.session_state["nav_page"] == "Home"
