"""
screening_agent.py

A Gemini agent that screens one loan application with native function calling.

How it differs from the fixed workflow (screening_service.screen_application
in "gemini" mode):

    workflow  Python calls each step in a fixed order and asks Gemini for two
              things only: structured extraction and the credit summary.
    agent     Gemini is given a goal, instructions from SKILL.md and the
              policy, and seven tools. It decides which tool to call next,
              reads each result, and carries on until the screening is
              complete. Python runs the tools.

What the agent can NOT do, whatever it asks for (Python guardrails):

* skip a mandatory step: every tool has prerequisites, and the run is only
  complete when every mandatory tool has run;
* switch off evidence validation: it runs inside extraction automatically;
* decide or change the screening flag: determine_screening_outcome calls the
  same Python rule engine as the workflow, and the agent's text is never read
  for a decision;
* change a threshold: no tool takes a threshold, they come only from
  config/eligibility_rules.json;
* run unbounded: turns, tool calls and wall-clock time are all capped.

Each run has its own session ID and state (AgentSession). Nothing is shared
between runs. The model's private reasoning is never requested or stored: the
trace records tool calls, their status and short results, time and tokens.

If the agent fails before the outcome is determined (API error, limits,
repeated invalid calls), the fixed workflow runs as a fallback and the result
says so plainly. This is not Claude Managed Agents: it runs on the Gemini API.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from src import (
    ai_provider,
    ai_summary_generator,
    completeness_checker,
    document_reader,
    eligibility_checker,
    prompt_builder,
    risk_checker,
    screening_service,
)
from src.masking import mask_structure

AGENT_PROMPT_VERSION = "3.0 (agent)"
AGENT_FALLBACK_PROMPT_VERSION = "3.0 (agent fallback)"
PURPOSE_ORCHESTRATION = "agent_orchestration"

# Bounds. A normal run needs about 5-7 model turns and 7 tool calls.
MAX_MODEL_TURNS = 10
MAX_TOOL_CALLS = 14
MAX_CALLS_PER_TOOL = 3          # a repeated call is answered from the session, but not forever
MAX_TOOL_FAILURES = 2           # e.g. extraction may be retried once after a failure
MAX_CONSECUTIVE_INVALID = 3     # unknown tool / bad arguments / missing prerequisite
MAX_COMPLETION_NUDGES = 2       # "you have not finished" reminders before giving up
RUN_TIMEOUT_SECONDS = 180

STATUS_OK = "ok"
STATUS_ERROR = "error"
STATUS_REFUSED = "refused"

# The SKILL.md sections the agent works from. The rest of SKILL.md is
# enforced by the tools themselves, so it is not repeated in every turn.
AGENT_SKILL_SECTIONS = ["## 1. Business Objective"]

# Financial fields worth showing the agent. Account numbers are never sent.
REPORTED_FIELDS = [
    "applicant_name_declared", "applicant_name_salary_slip", "applicant_name_bank_statement",
    "declared_monthly_income", "monthly_net_salary", "bank_salary_credit",
    "existing_monthly_emi", "proposed_monthly_emi",
    "employment_tenure_months_declared", "employment_tenure_months_salary_slip",
]


class AgentError(RuntimeError):
    """The agent could not complete the screening within its guardrails."""


class ToolExecutionError(RuntimeError):
    """A tool could not complete (for example the extraction request failed)."""


# ----------------------------------------------------------------------
# Tool arguments (validated with pydantic; unknown arguments are refused)
# ----------------------------------------------------------------------

class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ValidateEvidenceArguments(BaseModel):
    """Which fields to report in detail. Validation itself always covers every field."""

    model_config = ConfigDict(extra="forbid")
    field_names: list[str] | None = None

    @field_validator("field_names")
    @classmethod
    def _known_fields_only(cls, value):
        unknown = [name for name in (value or []) if name not in REPORTED_FIELDS]
        if unknown:
            raise ValueError(f"Unknown field name(s): {', '.join(unknown)}. "
                             f"Known fields: {', '.join(REPORTED_FIELDS)}.")
        return value


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    handler: Callable
    arguments: type = NoArguments
    requires: tuple = ()
    parameters_schema: dict | None = None


# ----------------------------------------------------------------------
# Session state
# ----------------------------------------------------------------------

@dataclass
class AgentSession:
    """Everything one screening run owns. Never shared between runs."""

    application_dir: Path
    rules: dict
    client: object
    progress: Callable | None = None
    session_id: str = field(default_factory=lambda: f"AGENT-{uuid.uuid4().hex[:12].upper()}")
    started: float = field(default_factory=time.monotonic)
    completed: dict = field(default_factory=dict)      # tool name -> its last OK result
    calls_per_tool: dict = field(default_factory=dict)
    failures_per_tool: dict = field(default_factory=dict)
    tool_calls: int = 0
    invalid_streak: int = 0
    trace: list = field(default_factory=list)
    # working state, filled in by the tools
    documents: dict | None = None
    completeness: dict | None = None
    ai_extraction: dict | None = None
    fields: dict | None = None
    eligibility: list | None = None
    risks: list | None = None
    result: dict | None = None
    ai_summary: dict | None = None

    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def check_deadline(self) -> None:
        if self.elapsed() > RUN_TIMEOUT_SECONDS:
            raise AgentError(f"The agent run exceeded its {RUN_TIMEOUT_SECONDS}s time limit.")

    def record(self, kind: str, name: str, status: str, detail: str,
               duration: float, usage: dict | None = None) -> dict:
        tokens = None
        if usage and usage.get("api_requests_total"):
            tokens = {key: usage.get(key) for key in
                      ("input_tokens", "output_tokens", "thinking_tokens", "total_tokens")}
            tokens["requests"] = usage.get("api_requests_total")
        step = {
            "step": len(self.trace) + 1,
            "type": kind,
            "name": name,
            "status": status,
            "detail": detail,
            "duration_seconds": round(duration, 3),
            "tokens": tokens,
        }
        self.trace.append(step)
        if self.progress:
            try:
                self.progress(step)
            except Exception:  # noqa: BLE001 - a display problem must never break a screening
                pass
        return step


# ----------------------------------------------------------------------
# The tools. Each returns a SHORT dict for the model; the full data stays in
# the session, so documents are never pasted back into the conversation.
# ----------------------------------------------------------------------

def _tool_read_documents(session: AgentSession, _args) -> dict:
    session.documents = document_reader.read_application_documents(session.application_dir)
    inventory = []
    for name, doc in session.documents.items():
        entry = {"document": name, "status": doc.get("status")}
        if doc.get("pages") is not None:
            entry["pages"] = len(doc["pages"])
        if doc.get("error"):
            entry["error"] = str(doc["error"])[:120]
        inventory.append(entry)
    return {"documents": inventory}


def _tool_check_completeness(session: AgentSession, _args) -> dict:
    session.completeness = completeness_checker.check_completeness(session.documents, session.rules)
    c = session.completeness
    return {
        "document_status": c["document_status"],
        "available_documents": c["available_documents"],
        "required_documents": c["required_documents"],
        "missing_documents": c["missing_documents"],
        "unreadable_documents": [u["document"] for u in c["unreadable_documents"]],
        "missing_fields": c["missing_fields"],
    }


def _tool_extract(session: AgentSession, _args) -> dict:
    from src import gemini_extractor

    try:
        session.ai_extraction = gemini_extractor.extract_with_gemini(
            session.documents, session.rules, client=session.client
        )
    except gemini_extractor.GeminiExtractionError as exc:
        raise ToolExecutionError(f"Extraction failed: {exc}") from exc
    session.fields = session.ai_extraction["fields"]
    summary = session.ai_extraction["ai_metadata"]["validation_summary"]
    return {
        "fields_returned": summary.get("total_fields"),
        "verified_fields": summary.get("verified_fields"),
        "rejected_fields": summary.get("rejected_fields"),
        "not_found_fields": summary.get("null_fields"),
        "note": "Every citation was checked against its source page automatically. "
                "Call validate_extracted_evidence for the verified values and any problems.",
    }


def _field_view(field_value: dict) -> dict:
    view = {"value": field_value.get("value"), "verified": bool(field_value.get("verified"))}
    if field_value.get("source_document"):
        view["source"] = field_value["source_document"]
        if field_value.get("page_number"):
            view["source"] += f" p.{field_value['page_number']}"
    if field_value.get("verification_note"):
        view["note"] = str(field_value["verification_note"])[:160]
    return view


def _tool_validate_evidence(session: AgentSession, args: ValidateEvidenceArguments) -> dict:
    issues = session.ai_extraction["validation_issues"]
    names = args.field_names or REPORTED_FIELDS
    return {
        "fields": {name: _field_view(session.fields.get(name) or {}) for name in names},
        "blocking_issues": [
            {"field": i["field"], "issue": str(i.get("note") or "")[:160]}
            for i in issues if i["severity"] == "blocking"
        ],
        "advisory_issue_count": len([i for i in issues if i["severity"] == "advisory"]),
        "model_observations_needing_review": len(session.ai_extraction["observed_discrepancies"]),
        "note": "Fields with a blocking issue are withheld from the rules and send the "
                "application to Refer. This cannot be overridden.",
    }


def _tool_check_eligibility(session: AgentSession, _args) -> dict:
    session.eligibility = eligibility_checker.check_eligibility(session.fields, session.rules)
    session.risks = risk_checker.check_risks(session.fields, session.completeness,
                                             session.eligibility, session.rules)
    return {
        "eligibility_rules": [
            {"rule": r["rule"], "status": r["status"], "actual": r.get("actual_value"),
             "required": r.get("required_value")}
            for r in session.eligibility
        ],
        "risks": [{"type": r["risk_type"], "description": str(r.get("description") or "")[:160]}
                  for r in session.risks],
    }


def _tool_determine_outcome(session: AgentSession, _args) -> dict:
    session.result = screening_service.assemble_result(
        session.application_dir, session.rules, ai_provider.MODE_AGENT, session.fields,
        session.ai_extraction, session.completeness, session.eligibility, session.risks,
    )
    return {
        "screening_flag": session.result["overall_screening_flag"],
        "reason": session.result["overall_screening_reason"],
        "note": "Decided by the Python rule engine from the approved policy. "
                "It is final for this run and cannot be changed by the agent.",
    }


def _tool_generate_summary(session: AgentSession, _args) -> dict:
    summary = ai_summary_generator.generate_ai_credit_summary(session.result, client=session.client)
    if not summary["available"]:
        problems = summary.get("problems") or []
        summary = ai_summary_generator.build_template_summary(session.result)
        session.ai_summary = summary
        return {"summary_source": summary.get("source"), "ai_summary_used": False,
                "reason": str(problems[0])[:200] if problems else "unknown"}
    session.ai_summary = summary
    return {"summary_source": summary.get("source"), "ai_summary_used": True}


TOOLS = {spec.name: spec for spec in [
    ToolSpec(
        "read_application_documents",
        "Open the applicant's three documents (applicant_details.json, salary_slip.pdf, "
        "bank_statement.pdf) and report which are present and readable.",
        _tool_read_documents,
    ),
    ToolSpec(
        "check_document_completeness",
        "Check that every required document is present and readable and that the "
        "applicant form has its mandatory fields.",
        _tool_check_completeness, requires=("read_application_documents",),
    ),
    ToolSpec(
        "extract_financial_information",
        "Extract the income, EMI, tenure and name fields from the documents, each with a "
        "citation. Citations are verified against the source pages automatically.",
        _tool_extract, requires=("read_application_documents",),
    ),
    ToolSpec(
        "validate_extracted_evidence",
        "Report the extracted values, whether each was verified against its source, and "
        "any blocking evidence problems.",
        _tool_validate_evidence, arguments=ValidateEvidenceArguments,
        requires=("extract_financial_information",),
        parameters_schema={
            "type": "object",
            "properties": {"field_names": {
                "type": "array", "items": {"type": "string", "enum": REPORTED_FIELDS},
                "description": "Optional: only these fields in detail. Default: all.",
            }},
        },
    ),
    ToolSpec(
        "check_eligibility_and_consistency",
        "Apply the approved eligibility rules (income, EMI-to-income ratio, tenure) to the "
        "verified values and check consistency across documents (salary, name, EMI, tenure).",
        _tool_check_eligibility,
        requires=("check_document_completeness", "validate_extracted_evidence"),
    ),
    ToolSpec(
        "determine_screening_outcome",
        "Get the preliminary screening flag (Eligible / Not eligible / Refer) decided by the "
        "Python rule engine from everything checked so far.",
        _tool_determine_outcome, requires=("check_eligibility_and_consistency",),
    ),
    ToolSpec(
        "generate_credit_summary",
        "Write the credit officer summary for the determined outcome. It is checked against "
        "the verified facts before it is used.",
        _tool_generate_summary, requires=("determine_screening_outcome",),
    ),
]}

MANDATORY_TOOLS = tuple(TOOLS)  # every step is mandatory; the agent chooses order and grouping


def function_declarations(types_module) -> list:
    declarations = []
    for spec in TOOLS.values():
        kwargs = {"name": spec.name, "description": spec.description}
        if spec.parameters_schema:
            kwargs["parameters_json_schema"] = spec.parameters_schema
        declarations.append(types_module.FunctionDeclaration(**kwargs))
    return declarations


def build_system_instructions(rules: dict) -> str:
    skill = prompt_builder.extract_skill_sections(prompt_builder.load_skill_text(), AGENT_SKILL_SECTIONS)
    return "\n\n".join([
        "You are a loan pre-screening agent for a bank / NBFC. You work only on fictional "
        "applications.",
        "GOAL: produce a complete, evidence-backed preliminary screening of one application "
        "by using the tools. Every tool must be used once; you decide the order and may call "
        "independent tools in the same turn. Typical order: read documents; check "
        "completeness and extract information; validate the evidence; check eligibility and "
        "consistency; determine the outcome; generate the credit summary.",
        "RULES: Tools run the bank's approved policy in code. You never approve or reject a "
        "loan, never decide or restate a different screening flag, and never invent values. "
        "If a tool reports an error or a missing step, read it and act on it. When every "
        "tool has run, reply with one short plain sentence saying the screening is complete. "
        "Do not include personal data in that sentence.",
        _policy_context(rules),
        skill,
    ])


def _policy_context(rules: dict) -> str:
    """The approved policy, read from config/eligibility_rules.json, for context only."""
    return (
        f"POLICY (applied by the tools, not by you; version {rules.get('policy_version')}, "
        f"{rules.get('approval_status')}): minimum monthly income {rules.get('currency', 'INR')} "
        f"{rules.get('minimum_monthly_income')}; maximum EMI-to-income ratio "
        f"{rules.get('maximum_emi_to_income_ratio')}%; minimum employment tenure "
        f"{rules.get('minimum_employment_tenure_months')} months; required documents: "
        f"{', '.join(rules.get('required_documents', []))}."
    )


def _task_prompt(session: AgentSession) -> str:
    return (f"Screen the loan application in session {session.session_id}. "
            "Its documents are already attached to the session; use the tools.")


# ----------------------------------------------------------------------
# Executing one tool call, with argument validation and guardrails
# ----------------------------------------------------------------------

def _refuse(session: AgentSession, name: str, reason: str, message: str) -> dict:
    session.invalid_streak += 1
    session.record("tool", name or "(no name)", STATUS_REFUSED, f"{reason}: {message}", 0.0)
    return {"status": STATUS_REFUSED, "reason": reason, "message": message}


def execute_tool_call(session: AgentSession, name: str, args: dict | None) -> dict:
    session.tool_calls += 1
    if session.tool_calls > MAX_TOOL_CALLS:
        raise AgentError(f"The agent exceeded its limit of {MAX_TOOL_CALLS} tool calls.")
    session.check_deadline()

    spec = TOOLS.get(name)
    if spec is None:
        return _refuse(session, name, "unknown_tool",
                       f"There is no tool named '{name}'. Available tools: {', '.join(TOOLS)}.")
    try:
        parsed = spec.arguments.model_validate(args or {})
    except ValidationError as exc:
        detail = "; ".join(f"{'.'.join(str(x) for x in e.get('loc', ())) or 'arguments'}: {e.get('msg', '')}"
                           for e in exc.errors())
        return _refuse(session, name, "invalid_arguments", detail[:300])

    missing = [required for required in spec.requires if required not in session.completed]
    if missing:
        return _refuse(session, name, "prerequisite_missing",
                       f"Run {', '.join(missing)} first.")

    session.calls_per_tool[name] = session.calls_per_tool.get(name, 0) + 1
    if session.calls_per_tool[name] > MAX_CALLS_PER_TOOL:
        return _refuse(session, name, "repeated_call",
                       f"{name} has already been called {MAX_CALLS_PER_TOOL} times.")
    if name in session.completed and spec.arguments is NoArguments:
        session.invalid_streak = 0
        session.record("tool", name, STATUS_OK, "Already done; the earlier result was returned.", 0.0)
        return {"status": STATUS_OK, "already_done": True, "result": session.completed[name]}
    if session.failures_per_tool.get(name, 0) >= MAX_TOOL_FAILURES:
        return _refuse(session, name, "tool_failed_repeatedly",
                       f"{name} has failed {MAX_TOOL_FAILURES} times and will not be retried.")

    mark = session.client.usage.mark()
    started = time.monotonic()
    try:
        output = spec.handler(session, parsed)
    except ToolExecutionError as exc:
        session.failures_per_tool[name] = session.failures_per_tool.get(name, 0) + 1
        session.record("tool", name, STATUS_ERROR, str(exc)[:300], time.monotonic() - started,
                       session.client.usage.to_dict(since=mark))
        retry = session.failures_per_tool[name] < MAX_TOOL_FAILURES
        return {"status": STATUS_ERROR, "message": str(exc)[:500], "may_retry": retry}

    session.invalid_streak = 0
    session.completed[name] = output
    session.record("tool", name, STATUS_OK, _short(output), time.monotonic() - started,
                   session.client.usage.to_dict(since=mark))
    return {"status": STATUS_OK, "result": output}


def _short(output: dict) -> str:
    """One readable line for the trace."""
    if "documents" in output:
        return ", ".join(f"{d['document']}: {d['status']}" for d in output["documents"])
    if "document_status" in output:
        return (f"{output['document_status']} ({output['available_documents']}/"
                f"{output['required_documents']} documents)")
    if "verified_fields" in output and "fields_returned" in output:
        return (f"{output['verified_fields']} verified, {output['rejected_fields']} rejected, "
                f"{output['not_found_fields']} not found")
    if "blocking_issues" in output:
        return (f"{len(output['blocking_issues'])} blocking issue(s), "
                f"{output['advisory_issue_count']} advisory")
    if "eligibility_rules" in output:
        rules = ", ".join(f"{r['rule']}: {r['status']}" for r in output["eligibility_rules"])
        return f"{rules}; {len(output['risks'])} risk(s)"
    if "screening_flag" in output:
        return f"Flag: {output['screening_flag']} (Python rule engine)"
    if "summary_source" in output:
        return f"Summary: {output['summary_source']}"
    return "done"


# ----------------------------------------------------------------------
# The agent loop
# ----------------------------------------------------------------------

def _run_loop(session: AgentSession) -> str:
    from google.genai import types

    client = session.client
    system_instructions = build_system_instructions(session.rules)
    declarations = function_declarations(types)
    contents = [types.Content(role="user", parts=[types.Part(text=_task_prompt(session))])]
    nudges = 0

    for turn in range(1, MAX_MODEL_TURNS + 1):
        session.check_deadline()
        mark = client.usage.mark()
        started = time.monotonic()
        try:
            reply = client.generate_with_tools(
                purpose=PURPOSE_ORCHESTRATION, system_instructions=system_instructions,
                contents=contents, function_declarations=declarations,
            )
        except Exception as exc:  # noqa: BLE001 - GeminiRequestError and anything unexpected
            session.record("model", f"turn {turn}", STATUS_ERROR, str(exc)[:300],
                           time.monotonic() - started, client.usage.to_dict(since=mark))
            raise AgentError(f"The agent's model request failed: {exc}") from exc

        calls = reply["function_calls"]
        detail = (f"Called {', '.join(c['name'] for c in calls)}" if calls
                  else "Replied without a tool call")
        session.record("model", f"turn {turn}", STATUS_OK, detail, time.monotonic() - started,
                       client.usage.to_dict(since=mark))
        contents.append(reply["content"])  # unchanged: keeps Gemini's thought signatures

        if calls:
            parts = []
            for call in calls:
                output = execute_tool_call(session, call["name"], call["args"])
                parts.append(types.Part(function_response=types.FunctionResponse(
                    id=call.get("id"), name=call["name"] or "unknown", response=output,
                )))
            contents.append(types.Content(role="user", parts=parts))
            if session.invalid_streak >= MAX_CONSECUTIVE_INVALID:
                raise AgentError(f"The agent made {MAX_CONSECUTIVE_INVALID} invalid tool calls in a row.")
            continue

        missing = [name for name in MANDATORY_TOOLS if name not in session.completed]
        if not missing:
            return reply["text"]
        nudges += 1
        session.record("guardrail", "completion check", STATUS_REFUSED,
                       f"Not finished: {', '.join(missing)} still required.", 0.0)
        if nudges > MAX_COMPLETION_NUDGES:
            raise AgentError(f"The agent stopped before completing: {', '.join(missing)}.")
        contents.append(types.Content(role="user", parts=[types.Part(
            text=f"The screening is not complete. Mandatory steps still required: {', '.join(missing)}."
        )]))

    raise AgentError(f"The agent reached its limit of {MAX_MODEL_TURNS} model turns.")


def screen_with_agent(application_dir, rules: dict | None = None, client=None,
                      progress: Callable | None = None, allow_fallback: bool = True) -> dict:
    """
    Screen one application folder with the Gemini agent.

    Returns the same masked result structure as the workflow, plus
    result["agent_run"]: session ID, status ("completed" / "completed_by_guardrail"
    / "fallback"), the trace, and the credit summary when the agent produced one.
    """
    from src import gemini_client

    rules = rules or screening_service.load_rules()
    client = client or gemini_client.GeminiClient()
    session = AgentSession(Path(application_dir), rules, client, progress)
    session_mark = client.usage.mark()
    final_message = None
    status = "completed"
    failure = None

    try:
        final_message = _run_loop(session)
    except AgentError as exc:
        failure = str(exc)
        if session.result is None:
            if not allow_fallback:
                raise
            return _fallback(session, session_mark, failure)
        status = "completed_by_guardrail"

    if session.ai_summary is None:
        # The outcome exists but the agent never asked for the summary: Python
        # writes the deterministic template rather than call the model again.
        session.ai_summary = ai_summary_generator.build_template_summary(session.result)
        session.record("guardrail", "credit summary", STATUS_OK,
                       "The agent did not generate the summary; the template summary was used.", 0.0)
        status = "completed_by_guardrail"

    result = session.result
    metadata = result.setdefault("ai_metadata", {})
    metadata["extraction_prompt_version"] = metadata.get("prompt_version")
    metadata["prompt_version"] = AGENT_PROMPT_VERSION
    metadata["usage_mark"] = session_mark
    metadata["usage"] = client.usage.to_dict(since=session_mark)
    metadata["total_duration_seconds"] = round(session.elapsed(), 3)
    result["agent_run"] = _agent_run_record(session, status, final_message, failure,
                                            ai_summary=session.ai_summary)
    return result


def _fallback(session: AgentSession, session_mark: int, failure: str) -> dict:
    """Run the fixed workflow instead, and say so in the result."""
    session.record("fallback", "fixed workflow", STATUS_OK,
                   f"Agent stopped ({failure[:200]}); running the fixed workflow instead.", 0.0)
    result = screening_service.screen_application(
        session.application_dir, rules=session.rules, mode=ai_provider.MODE_GEMINI,
        client=session.client,
    )
    metadata = result.setdefault("ai_metadata", {})
    metadata["extraction_prompt_version"] = metadata.get("prompt_version")
    metadata["prompt_version"] = AGENT_FALLBACK_PROMPT_VERSION
    # Count the failed agent attempt too: it was real usage.
    metadata["usage_mark"] = session_mark
    metadata["usage"] = session.client.usage.to_dict(since=session_mark)
    result["execution_mode"] = (f"{ai_provider.mode_label(ai_provider.MODE_GEMINI)} "
                                "— fallback after the agent stopped")
    result["agent_run"] = _agent_run_record(session, "fallback", None, failure, ai_summary=None)
    return result


def _agent_run_record(session: AgentSession, status: str, final_message, failure, ai_summary) -> dict:
    tool_steps = [s for s in session.trace if s["type"] == "tool"]
    return mask_structure({
        "engine": "Gemini function-calling agent",
        "session_id": session.session_id,
        "status": status,
        "failure": failure,
        "final_message": (final_message or "")[:300] or None,
        "model_turns": len([s for s in session.trace if s["type"] == "model"]),
        "tool_calls": len(tool_steps),
        "refused_calls": len([s for s in tool_steps if s["status"] == STATUS_REFUSED]),
        "duration_seconds": round(session.elapsed(), 3),
        "limits": {"max_model_turns": MAX_MODEL_TURNS, "max_tool_calls": MAX_TOOL_CALLS,
                   "timeout_seconds": RUN_TIMEOUT_SECONDS},
        "trace": session.trace,
        "ai_summary": ai_summary,
    })
