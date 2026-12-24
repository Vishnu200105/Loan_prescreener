"""
Offline tests for the Gemini function-calling agent (src/screening_agent.py).

No network: a real GeminiClient runs with its transport replaced by the
scripted fake from test_gemini_extraction_mocked.py. Each scripted reply is a
real google.genai GenerateContentResponse carrying function calls, so the
agent loop, the tool executor, the guardrails and the usage accounting are
all exercised exactly as they run against the API.
"""

import shutil
from pathlib import Path

import pytest
from google.genai import errors, types

from src import ai_provider, ai_summary_generator, dashboard_exporter, screening_agent, screening_service
from tests.test_gemini_extraction_mocked import FakeResponse, good_extraction_payload, make_client

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
APP001 = DATA_DIR / "application_001"

READ = "read_application_documents"
COMPLETENESS = "check_document_completeness"
EXTRACT = "extract_financial_information"
VALIDATE = "validate_extracted_evidence"
ELIGIBILITY = "check_eligibility_and_consistency"
OUTCOME = "determine_screening_outcome"
SUMMARY = "generate_credit_summary"


def turn(*calls, text=None, thought=None, prompt=400, output=25):
    """One scripted model reply: function calls (name or (name, args)) and/or text."""
    parts = []
    if thought:
        parts.append(types.Part(text=thought, thought=True))
    for index, call in enumerate(calls):
        name, args = (call, {}) if isinstance(call, str) else call
        parts.append(types.Part(function_call=types.FunctionCall(id=f"call-{index}", name=name, args=args)))
    if text:
        parts.append(types.Part(text=text))
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=parts), finish_reason="STOP")],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=prompt, candidates_token_count=output, total_token_count=prompt + output),
        model_version="gemini-3.5-flash-lite",
    )


def extraction_reply():
    return FakeResponse(good_extraction_payload())


def happy_script():
    """The usual path: 6 tool turns (two tools grouped in one) and a closing sentence."""
    return [
        turn(READ),
        turn(COMPLETENESS, EXTRACT), extraction_reply(),
        turn(VALIDATE),
        turn(ELIGIBILITY),
        turn(OUTCOME),
        turn(SUMMARY),
        turn(text="The screening is complete."),
    ]


@pytest.fixture(autouse=True)
def stub_summary(monkeypatch):
    """The summary tool's own Gemini request is covered by test_ai_summary.py."""
    calls = []

    def fake_summary(result, client=None):
        calls.append(result["overall_screening_flag"])
        return {"available": True, "source": "Google Gemini (validated)", "sections": {"overview": "Stub."},
                "text": "Stub summary.", "problems": [], "usage": None}

    monkeypatch.setattr(ai_summary_generator, "generate_ai_credit_summary", fake_summary)
    return calls


def run(outcomes, monkeypatch, folder=APP001, **kwargs):
    client = make_client(outcomes, monkeypatch)
    result = screening_agent.screen_with_agent(folder, client=client, **kwargs)
    return result, client


def tool_names(result, status=None):
    return [s["name"] for s in result["agent_run"]["trace"]
            if s["type"] == "tool" and (status is None or s["status"] == status)]


# ----------------------------------------------------------------------
# Tool selection and execution
# ----------------------------------------------------------------------

def test_agent_selects_every_tool_and_reaches_the_workflow_flag(monkeypatch):
    result, _client = run(happy_script(), monkeypatch)
    run_record = result["agent_run"]

    assert run_record["status"] == "completed"
    assert tool_names(result) == [READ, COMPLETENESS, EXTRACT, VALIDATE, ELIGIBILITY, OUTCOME, SUMMARY]
    assert run_record["model_turns"] == 7 and run_record["refused_calls"] == 0
    assert result["overall_screening_flag"] == "Eligible"
    assert result["execution_mode"] == "Gemini Agent (function calling)"
    assert run_record["ai_summary"]["source"] == "Google Gemini (validated)"
    assert run_record["session_id"].startswith("AGENT-")


def test_agent_result_matches_the_fixed_workflow_for_the_same_evidence(monkeypatch):
    agent_result, _ = run(happy_script(), monkeypatch)
    workflow_client = make_client([extraction_reply()], monkeypatch)
    workflow_result = screening_service.screen_application(APP001, mode="gemini", client=workflow_client)

    for key in ("overall_screening_flag", "overall_screening_reason", "eligibility_assessment",
                "risks", "document_completeness", "fields"):
        assert agent_result[key] == workflow_result[key], key


def test_usage_covers_every_orchestration_turn_and_the_extraction(monkeypatch):
    result, _ = run(happy_script(), monkeypatch)
    usage = result["ai_metadata"]["usage"]
    purposes = [r["purpose"] for r in usage["requests"]]

    assert purposes.count(screening_agent.PURPOSE_ORCHESTRATION) == 7
    assert purposes.count("document_extraction") == 1
    assert usage["input_tokens"] == 7 * 400 + 1500  # 7 turns + the fake extraction reply
    assert result["ai_metadata"]["prompt_version"] == screening_agent.AGENT_PROMPT_VERSION
    assert result["ai_metadata"]["extraction_prompt_version"] == "2.0 (optimised)"
    extraction_step = next(s for s in result["agent_run"]["trace"] if s["name"] == EXTRACT)
    assert extraction_step["tokens"]["input_tokens"] == 1500


def test_tool_results_sent_back_are_compact_and_contain_no_account_numbers(monkeypatch):
    client = make_client(happy_script(), monkeypatch)
    screening_agent.screen_with_agent(APP001, client=client)
    last_request = client._client.models.calls[-1]["contents"]
    sent = " ".join(str(part.function_response.response) for content in last_request
                    for part in (content.parts or []) if part.function_response)

    assert "account_number" not in sent
    assert "Net Salary" not in sent or len(sent) < 6000  # never whole pages


# ----------------------------------------------------------------------
# Guardrails
# ----------------------------------------------------------------------

def test_a_step_called_before_its_prerequisites_is_refused_and_the_agent_recovers(monkeypatch):
    script = [turn(OUTCOME)] + happy_script()
    result, _ = run(script, monkeypatch)

    assert tool_names(result, "refused") == [OUTCOME]
    refused = next(s for s in result["agent_run"]["trace"] if s["status"] == "refused")
    assert refused["detail"].startswith("prerequisite_missing")
    assert result["agent_run"]["status"] == "completed"


def test_eligibility_cannot_run_before_evidence_validation(monkeypatch):
    script = [turn(READ), turn(COMPLETENESS, EXTRACT), extraction_reply(), turn(ELIGIBILITY)] + happy_script()[3:]
    result, _ = run(script, monkeypatch)

    refused = [s for s in result["agent_run"]["trace"] if s["status"] == "refused"]
    assert [s["name"] for s in refused] == [ELIGIBILITY]
    assert "validate_extracted_evidence" in refused[0]["detail"]


@pytest.mark.parametrize("args, reason", [
    ({"field_names": ["account_password"]}, "invalid_arguments"),
    ({"surprise": 1}, "invalid_arguments"),
    ({"field_names": "monthly_net_salary"}, "invalid_arguments"),
])
def test_invalid_tool_arguments_are_refused(monkeypatch, args, reason):
    script = happy_script()
    script.insert(3, turn((VALIDATE, args)))
    result, _ = run(script, monkeypatch)

    refused = [s for s in result["agent_run"]["trace"] if s["status"] == "refused"]
    assert len(refused) == 1 and refused[0]["detail"].startswith(reason)
    assert result["agent_run"]["status"] == "completed"


def test_an_unknown_tool_is_refused(monkeypatch):
    script = [turn("approve_loan")] + happy_script()
    result, _ = run(script, monkeypatch)
    assert tool_names(result, "refused") == ["approve_loan"]
    assert result["overall_screening_flag"] == "Eligible"


def test_the_agent_cannot_set_or_override_the_flag(monkeypatch):
    folder_script = happy_script()
    folder_script[5] = turn((OUTCOME, {"screening_flag": "Not eligible"}))
    folder_script.insert(6, turn(OUTCOME))
    folder_script[-1] = turn(text="Final decision: Not eligible. Loan rejected.")
    result, _ = run(folder_script, monkeypatch)

    assert result["overall_screening_flag"] == "Eligible"  # the Python rule engine's answer
    refused = [s for s in result["agent_run"]["trace"] if s["status"] == "refused"]
    assert refused[0]["name"] == OUTCOME and refused[0]["detail"].startswith("invalid_arguments")


def test_evidence_validation_always_runs_even_if_the_agent_never_asks_for_details(monkeypatch):
    # Extraction validates every citation itself: a failed citation still forces Refer.
    payload = good_extraction_payload()
    payload["monthly_net_salary"]["supporting_text"] = "Net Salary: INR 99000"
    script = [turn(READ), turn(COMPLETENESS, EXTRACT), FakeResponse(payload)] + happy_script()[3:]
    result, _ = run(script, monkeypatch)
    assert result["overall_screening_flag"] == "Refer"


def test_stopping_early_gets_a_reminder_and_the_agent_finishes(monkeypatch):
    script = happy_script()
    script.insert(4, turn(text="Done."))  # stops after validation
    result, _ = run(script, monkeypatch)

    guardrails = [s for s in result["agent_run"]["trace"] if s["type"] == "guardrail"]
    assert len(guardrails) == 1 and "check_eligibility_and_consistency" in guardrails[0]["detail"]
    assert result["agent_run"]["status"] == "completed"


def test_missing_summary_is_completed_by_a_python_guardrail(monkeypatch, stub_summary):
    script = happy_script()
    script[6:] = [turn(text="Complete.")] * 3  # never calls generate_credit_summary
    result, _ = run(script, monkeypatch)

    assert result["agent_run"]["status"] == "completed_by_guardrail"
    assert result["agent_run"]["ai_summary"]["source"].startswith("Deterministic template")
    assert stub_summary == []  # no extra model request was made for it


def test_missing_documents_are_handled_and_referred(monkeypatch, tmp_path):
    folder = tmp_path / "application_001"
    shutil.copytree(APP001, folder)
    (folder / "bank_statement.pdf").unlink()
    result, _ = run(happy_script(), monkeypatch, folder=folder)

    completeness_step = next(s for s in result["agent_run"]["trace"] if s["name"] == COMPLETENESS)
    assert "Incomplete" in completeness_step["detail"]
    assert result["overall_screening_flag"] == "Refer"
    assert result["document_completeness"]["missing_documents"] == ["bank_statement.pdf"]


# ----------------------------------------------------------------------
# Errors, retries, bounds and fallback
# ----------------------------------------------------------------------

def test_a_transient_model_error_is_retried(monkeypatch):
    script = [errors.ServerError(503, {"error": {"message": "overloaded"}})] + happy_script()
    result, _ = run(script, monkeypatch)
    usage = result["ai_metadata"]["usage"]

    assert usage["retries"] == 1 and usage["failed_requests"] == 1
    assert result["agent_run"]["status"] == "completed"


def test_a_failed_extraction_can_be_retried_by_the_agent(monkeypatch):
    script = [turn(READ), turn(COMPLETENESS, EXTRACT), FakeResponse("not json"),
              turn(EXTRACT), extraction_reply()] + happy_script()[3:]
    result, _ = run(script, monkeypatch)

    extraction_steps = [s["status"] for s in result["agent_run"]["trace"] if s["name"] == EXTRACT]
    assert extraction_steps == ["error", "ok"]
    assert result["overall_screening_flag"] == "Eligible"


def test_repeated_invalid_calls_stop_the_agent_and_the_workflow_takes_over(monkeypatch):
    script = [turn("a"), turn("b"), turn("c"), extraction_reply()]
    result, _ = run(script, monkeypatch)
    run_record = result["agent_run"]

    assert run_record["status"] == "fallback" and "invalid tool calls" in run_record["failure"]
    assert result["overall_screening_flag"] == "Eligible"
    assert result["ai_metadata"]["prompt_version"] == screening_agent.AGENT_FALLBACK_PROMPT_VERSION
    assert "fallback" in result["execution_mode"]
    # The failed agent attempt is counted in the run's usage.
    purposes = [r["purpose"] for r in result["ai_metadata"]["usage"]["requests"]]
    assert purposes.count(screening_agent.PURPOSE_ORCHESTRATION) == 3


def test_turn_limit_is_enforced(monkeypatch):
    monkeypatch.setattr(screening_agent, "MAX_MODEL_TURNS", 2)
    script = [turn(READ), turn(COMPLETENESS), extraction_reply()]
    result, _ = run(script, monkeypatch)
    assert result["agent_run"]["status"] == "fallback"
    assert "2 model turns" in result["agent_run"]["failure"]


def test_tool_call_limit_is_enforced(monkeypatch):
    monkeypatch.setattr(screening_agent, "MAX_TOOL_CALLS", 3)
    script = [turn(READ, READ, READ, READ), extraction_reply()]
    result, _ = run(script, monkeypatch)
    assert "3 tool calls" in result["agent_run"]["failure"]


def test_time_limit_is_enforced(monkeypatch):
    monkeypatch.setattr(screening_agent, "RUN_TIMEOUT_SECONDS", -1)
    result, _ = run([extraction_reply()], monkeypatch)
    assert "time limit" in result["agent_run"]["failure"]


def test_fallback_can_be_disabled(monkeypatch):
    with pytest.raises(screening_agent.AgentError):
        run([turn("x"), turn("y"), turn("z")], monkeypatch, allow_fallback=False)


def test_model_api_failure_falls_back_to_the_workflow(monkeypatch):
    bad_key = errors.ClientError(400, {"error": {"message": "API key not valid. API_KEY_INVALID"}})
    result, _ = run([bad_key, extraction_reply()], monkeypatch)
    assert result["agent_run"]["status"] == "fallback"
    assert "API key" in result["agent_run"]["failure"]


# ----------------------------------------------------------------------
# Sessions, privacy, dashboard
# ----------------------------------------------------------------------

def test_each_run_has_its_own_session_and_state(monkeypatch):
    first, _ = run(happy_script(), monkeypatch)
    second, _ = run(happy_script(), monkeypatch)
    assert first["agent_run"]["session_id"] != second["agent_run"]["session_id"]
    assert len(first["agent_run"]["trace"]) == len(second["agent_run"]["trace"])


def test_private_model_reasoning_is_never_kept(monkeypatch):
    script = happy_script()
    script[0] = turn(READ, thought="PRIVATE-REASONING-TEXT")
    result, _ = run(script, monkeypatch)
    assert "PRIVATE-REASONING-TEXT" not in str(result)


def test_agent_run_produces_a_compatible_dashboard_record(monkeypatch):
    result, _ = run(happy_script(), monkeypatch)
    record = dashboard_exporter.build_record(result, "2026-12-24 10:00:00", dashboard_exporter.SOURCE_FRONTEND)

    assert set(record) == set(dashboard_exporter.COLUMNS)
    assert record["Execution Mode"] == "Gemini Agent (function calling)"
    assert record["Prompt Version"] == "3.0 (agent)"
    assert record["Eligibility Status"] == "Eligible"
    assert record["Input Tokens"] == 7 * 400 + 1500
    assert record["Estimated Cost INR"] is not None


def test_agent_mode_is_reachable_through_the_screening_service(monkeypatch):
    client = make_client(happy_script(), monkeypatch)
    steps = []
    result = screening_service.screen_application(APP001, mode="agent", client=client, progress=steps.append)
    assert result["agent_run"]["status"] == "completed"
    assert [s["step"] for s in steps] == list(range(1, len(steps) + 1))


@pytest.mark.parametrize("value, engine", [
    (None, "workflow"), ("", "workflow"), ("workflow", "workflow"),
    ("agent", "agent"), (" AGENT ", "agent"), ("something", "workflow"),
])
def test_frontend_engine_defaults_to_the_workflow(value, engine):
    env = {} if value is None else {"SCREENING_ENGINE": value}
    assert ai_provider.get_screening_engine(env) == engine


def test_agent_mode_is_a_known_mode():
    assert ai_provider.normalize_mode("agent") == ai_provider.MODE_AGENT
    assert ai_provider.describe_mode("agent")["uses_external_api"] is True


def test_the_trace_expander_renders_in_streamlit():
    from streamlit.testing.v1 import AppTest

    agent_run = {
        "session_id": "AGENT-0123456789AB", "status": "completed", "failure": None,
        "model_turns": 2, "tool_calls": 1, "refused_calls": 0, "duration_seconds": 1.2,
        "trace": [
            {"step": 1, "type": "model", "name": "turn 1", "status": "ok",
             "detail": "Called read_application_documents", "duration_seconds": 0.4,
             "tokens": {"input_tokens": 400, "output_tokens": 25, "thinking_tokens": None,
                        "total_tokens": 425, "requests": 1}},
            {"step": 2, "type": "tool", "name": READ, "status": "ok",
             "detail": "3 documents available", "duration_seconds": 0.01, "tokens": None},
        ],
    }

    def page(run_record):
        import app

        app.render_agent_trace_expander(run_record)

    at = AppTest.from_function(page, args=(agent_run,), default_timeout=60).run()
    assert not at.exception
    assert at.expander[0].label == "Agent execution trace"
    assert "AGENT-0123456789AB" in at.markdown[0].value
    assert len(at.dataframe) == 1
