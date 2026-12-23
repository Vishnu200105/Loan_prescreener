"""
Tests for src/gemini_client.py configuration handling.

None of these tests makes a network call: they check how credentials, model
names and authorization are read and reported, and that the API key never
leaks into any string this application produces.
"""

import pytest

from src import gemini_client


def test_api_key_is_read_from_the_environment(gemini_env):
    assert gemini_client.get_api_key() == gemini_env["api_key"]


def test_missing_api_key_returns_none_not_a_default(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert gemini_client.get_api_key() is None


def test_blank_api_key_counts_as_missing(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "   ")
    assert gemini_client.get_api_key() is None


def test_model_defaults_to_the_project_model(monkeypatch):
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    assert gemini_client.get_model_name() == "gemini-3.5-flash-lite"


def test_model_can_be_overridden_so_no_paid_model_is_forced(monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.1-flash-lite")
    assert gemini_client.get_model_name() == "gemini-3.1-flash-lite"


def test_external_ai_requires_explicit_true(monkeypatch):
    for value in ("false", "0", "yes", "", "TRUE_ISH"):
        monkeypatch.setenv("ALLOW_EXTERNAL_AI", value)
        assert gemini_client.external_ai_allowed() is False
    monkeypatch.setenv("ALLOW_EXTERNAL_AI", "true")
    assert gemini_client.external_ai_allowed() is True
    monkeypatch.setenv("ALLOW_EXTERNAL_AI", "TRUE")
    assert gemini_client.external_ai_allowed() is True


def test_native_pdf_is_off_unless_explicitly_enabled(monkeypatch):
    monkeypatch.delenv("GEMINI_SEND_NATIVE_PDF", raising=False)
    assert gemini_client.native_pdf_allowed() is False
    monkeypatch.setenv("GEMINI_SEND_NATIVE_PDF", "true")
    assert gemini_client.native_pdf_allowed() is True


def test_configuration_status_never_exposes_the_key(gemini_env):
    status = gemini_client.configuration_status()
    assert status["api_key_configured"] is True
    assert status["api_key_length"] == len(gemini_env["api_key"])
    assert gemini_env["api_key"] not in str(status)


def test_client_refuses_to_start_without_authorization(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "FAKE-TEST-KEY")
    monkeypatch.setenv("ALLOW_EXTERNAL_AI", "false")
    with pytest.raises(gemini_client.GeminiConfigurationError) as exc_info:
        gemini_client.GeminiClient()
    assert "not authorized" in str(exc_info.value)


def test_client_refuses_to_start_without_an_api_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("ALLOW_EXTERNAL_AI", "true")
    with pytest.raises(gemini_client.GeminiConfigurationError) as exc_info:
        gemini_client.GeminiClient()
    assert "GEMINI_API_KEY is not configured" in str(exc_info.value)


def test_error_messages_redact_the_api_key(gemini_env):
    leaked = RuntimeError(f"request failed with key={gemini_env['api_key']} in the URL")
    message = gemini_client._safe_error_message(leaked)
    assert gemini_env["api_key"] not in message
    assert "<redacted>" in message


def test_error_messages_are_truncated(gemini_env):
    message = gemini_client._safe_error_message(RuntimeError("x" * 5000))
    assert len(message) < 700
    assert message.endswith("...(truncated)")


def test_invalid_api_key_error_is_explained_actionably():
    message = gemini_client.GeminiClient._describe_client_error(403, RuntimeError("permission denied"))
    assert "rejected the API key" in message
    assert "aistudio.google.com/apikey" in message


def test_rate_limit_error_never_suggests_enabling_billing():
    message = gemini_client.GeminiClient._describe_client_error(429, RuntimeError("quota exceeded"))
    assert "429" in message
    assert "will not enable billing" in message
    assert "midnight Pacific time" in message


def test_model_not_found_error_points_at_the_model_list():
    message = gemini_client.GeminiClient._describe_client_error(404, RuntimeError("not found"))
    assert "GEMINI_MODEL" in message
    assert "docs/models" in message


def test_invalid_key_is_detected_whatever_status_code_carries_it():
    """
    The Gemini API returns HTTP 400 INVALID_ARGUMENT for a bad key, not 401/403.
    Classifying that as a malformed request (or as a bad model name) would send
    the user to fix the wrong setting.
    """
    from google.genai import errors

    bad_key = errors.ClientError(400, {"error": {
        "code": 400, "status": "INVALID_ARGUMENT",
        "message": "API key not valid. Please pass a valid API key.",
        "details": [{"reason": "API_KEY_INVALID"}],
    }})
    assert gemini_client._is_invalid_api_key_error(bad_key) is True

    message = gemini_client.GeminiClient._describe_client_error(400, bad_key)
    assert "rejected the API key" in message
    assert "aistudio.google.com/apikey" in message
    assert "malformed" not in message


def test_a_genuinely_malformed_request_is_still_reported_as_malformed():
    from google.genai import errors

    malformed = errors.ClientError(400, {"error": {
        "code": 400, "status": "INVALID_ARGUMENT",
        "message": "Invalid JSON payload received.",
    }})
    assert gemini_client._is_invalid_api_key_error(malformed) is False
    assert "malformed" in gemini_client.GeminiClient._describe_client_error(400, malformed)


# ----------------------------------------------------------------------
# Telling a network failure apart from a configuration failure
# ----------------------------------------------------------------------

def test_a_dns_failure_is_reported_as_a_network_problem(gemini_env, monkeypatch):
    """
    A DNS failure says nothing about the model name or the API key.

    Reporting it as "could not verify the model" sends the user to fix the
    wrong setting -- the same mistake this project made once with
    API_KEY_INVALID, caught again when a real DNS blip happened mid-session.
    """
    import socket

    client = gemini_client.GeminiClient()

    class Models:
        def get(self, **_kwargs):
            raise socket.gaierror(11001, "getaddrinfo failed")

    client._client = type("FakeClient", (), {"models": Models()})()
    outcome = client.verify_model()

    assert outcome["available"] is False
    assert "network" in outcome["error"].lower()
    # It must NOT blame the model name or the key.
    assert "check the model name" not in outcome["error"].lower()
    assert "api key" not in outcome["error"].lower() or "neither" in outcome["error"].lower()


def test_a_connection_reset_is_also_a_network_problem(gemini_env, monkeypatch):
    client = gemini_client.GeminiClient()

    class Models:
        def get(self, **_kwargs):
            raise ConnectionError("Connection aborted: max retries exceeded")

    client._client = type("FakeClient", (), {"models": Models()})()
    assert "network" in client.verify_model()["error"].lower()


def test_an_unrelated_error_is_not_mislabelled_as_a_network_problem(gemini_env, monkeypatch):
    """The classifier must not swallow genuine programming errors."""
    client = gemini_client.GeminiClient()

    class Models:
        def get(self, **_kwargs):
            raise TypeError("get() got an unexpected keyword argument 'modle'")

    client._client = type("FakeClient", (), {"models": Models()})()
    error = client.verify_model()["error"]
    assert "network" not in error.lower()
    assert "could not verify the model" in error.lower()


def test_network_classifier_recognises_the_real_dns_message():
    import socket

    assert gemini_client._is_network_error(socket.gaierror(11001, "getaddrinfo failed"))
    assert gemini_client._is_network_error(Exception("[Errno 11001] getaddrinfo failed"))
    assert gemini_client._is_network_error(TimeoutError("timed out"))
    assert not gemini_client._is_network_error(ValueError("bad schema field"))
