"""
ai_summary_generator.py

Asks Gemini to write the narrative credit-officer summary — from facts this
application has ALREADY validated, never from the raw model output.

The order matters and is the whole point:

    documents -> Gemini extraction -> citation verification -> PYTHON RULES
    -> screening flag -> *then* Gemini writes the summary

By the time the model is asked to write, the numbers are verified, the rules
are evaluated and the flag is decided. The model's job is prose, not
judgement. It is given the finished result and told to restate it.

Two independent guards run on whatever it writes back:

  1. **No new numbers.** Every number in the generated summary must already
     appear in the validated facts that were sent. If an unknown figure shows
     up, the summary is rejected. This is a concrete, mechanical check against
     the most dangerous failure mode — a plausible-looking invented amount.

  2. **No changed outcome.** The summary must not contain a screening flag
     other than the one Python decided, and must not contain approval or
     rejection language.

If either guard trips, or the request fails, the caller falls back to the
existing deterministic template summary and the application says so in plain
words. An AI summary is never shown unless it passed both guards.
"""

import json
import re

from src import prompt_builder
from src.gemini_client import GeminiClient, GeminiRequestError
from src.response_schema import CREDIT_SUMMARY_JSON_SCHEMA, CreditSummarySections

PURPOSE = "credit_summary"

SUMMARY_TEMPERATURE = 0.2

# Words that would amount to a lending decision. The model is told not to use
# them; this checks that it did not.
FORBIDDEN_DECISION_PHRASES = [
    "approve", "approved", "approval",
    "reject", "rejected", "rejection",
    "sanction", "sanctioned",
    "disburse", "disbursed",
    "we recommend granting", "grant the loan", "deny the loan",
    "fraud", "fraudulent",
]

ALL_FLAGS = ["Eligible", "Not eligible", "Refer"]

# Phrases that count as the prose ASSERTING a screening outcome. This needs
# care, because two of the three flag words are also ordinary English:
#
#   "refer"    — "the credit officer should refer to the source documents" is
#                a perfectly good recommended action, not a claim that the
#                outcome is Refer. A plain substring match on "refer" rejects
#                almost every correct summary, so only an explicit outcome
#                assertion counts.
#   "eligible" — a substring of "not eligible", so a correct "Not eligible"
#                summary must not be read as claiming "Eligible".
#
# The flag itself is carried structurally in `screening_flag_restated` and
# checked exactly; this is the defence-in-depth check on the surrounding prose.
_OUTCOME_ASSERTION_PREFIX = (
    r"(?:screening\s+flag|flag|outcome|status|result|classification|verdict)"
    r"\s*(?:is|was|:|of|as|=)\s*[\"'\u2018\u201c]?"
)

# The prose sections, in display order. `screening_flag_restated` is
# deliberately NOT here: it is a verbatim copy of the Python-determined flag,
# checked structurally, not prose to be rendered or scanned for numbers.
SECTION_ORDER = [
    ("financial_overview", "Financial Overview"),
    ("eligibility_assessment", "Eligibility Assessment"),
    ("key_risks", "Key Risks"),
    ("document_completeness", "Document Completeness"),
    ("evidence_references", "Evidence References"),
    ("recommended_human_review_action", "Recommended Human Review Action"),
]


class AISummaryRejectedError(RuntimeError):
    """The generated summary failed validation and must not be displayed."""


def build_validated_facts(result: dict) -> dict:
    """
    Reduce a finished screening result to just the validated facts the summary
    writer is allowed to see.

    Deliberately excluded: the raw model reply, unverified field values, and
    anything the citation check rejected. The writer cannot restate a figure
    this application could not confirm, because it is never shown one.
    """
    fields = result.get("fields", {})

    def verified_value(name):
        field = fields.get(name, {})
        if not field.get("available"):
            return "Not available"
        return field["value"]

    def evidence_for(name):
        field = fields.get(name, {})
        if not field.get("available"):
            return None
        if field.get("page_number") is not None:
            return {
                "document": field.get("source_document"),
                "page": field.get("page_number"),
                "supporting_text": field.get("supporting_text"),
            }
        if field.get("json_path"):
            return {"document": field.get("source_document"), "json_path": field.get("json_path")}
        return None

    completeness = result.get("document_completeness", {})

    return {
        "application_id": result.get("application_id"),
        "applicant_name": result.get("applicant_name"),
        "loan_type": result.get("loan_type"),
        "requested_loan_amount": result.get("requested_loan_amount"),
        "currency": result.get("currency", "INR"),
        "verified_monthly_net_income": verified_value("monthly_net_salary"),
        "existing_monthly_emi": verified_value("existing_monthly_emi"),
        "proposed_monthly_emi": verified_value("proposed_monthly_emi"),
        "employment_tenure_months": verified_value("employment_tenure_months_declared"),
        "employment_type": verified_value("employment_type"),
        "document_completeness": {
            "status": completeness.get("document_status"),
            "required_documents": completeness.get("required_documents"),
            "available_documents": completeness.get("available_documents"),
            "missing_documents": completeness.get("missing_documents", []),
            "unreadable_documents": [d.get("document") for d in completeness.get("unreadable_documents", [])],
            "missing_fields": completeness.get("missing_fields", []),
        },
        "eligibility_rule_results": [
            {
                "rule": r["rule"],
                "required_value": r["required_value"],
                "actual_value": r["actual_value"],
                "status": r["status"],
                "reason": r["reason"],
            }
            for r in result.get("eligibility_assessment", [])
        ],
        "confirmed_risk_flags": [
            {
                "risk_type": r["risk_type"],
                "description": r["description"],
                "recommended_action": r["recommended_action"],
            }
            for r in result.get("risks", [])
        ],
        "verified_evidence_references": {
            name: evidence_for(name)
            for name in ("monthly_net_salary", "existing_monthly_emi",
                         "proposed_monthly_emi", "employment_tenure_months_declared",
                         "bank_salary_credit")
            if evidence_for(name)
        },
        "unverified_ai_observations_requiring_human_check": [
            {"type": o.get("discrepancy_type"), "description": o.get("description")}
            for o in result.get("ai_insights", {}).get("observed_discrepancies", [])
        ],
        "overall_screening_flag": result.get("overall_screening_flag"),
        "overall_screening_reason": result.get("overall_screening_reason"),
        "policy_version": result.get("policy_version"),
        "decision_authority": (
            "This screening flag was determined by this application's Python rule "
            "engine from the configured policy. It is not a credit decision."
        ),
    }


def _prose_asserts_flag(text_lower: str, flag: str) -> bool:
    """
    Does this prose assert `flag` as the screening outcome?

    See _OUTCOME_ASSERTION_PREFIX for why this is not a substring search.
    """
    if flag == "Not eligible":
        return bool(re.search(r"\bnot\s+eligible\b", text_lower))

    if flag == "Eligible":
        # Any "eligible" that is not the tail of "not eligible".
        for match in re.finditer(r"\beligible\b", text_lower):
            preceding = text_lower[max(0, match.start() - 12):match.start()]
            if not re.search(r"\bnot\s+$", preceding):
                return True
        return False

    if flag == "Refer":
        return bool(re.search(_OUTCOME_ASSERTION_PREFIX + r"refer\b", text_lower))

    return False


def _numbers_in(text: str) -> set:
    """
    Every digit-group in a piece of text, as a set of strings.

    Thousands separators and decimal points are stripped so that '45,000',
    '45000' and '45000.0' all compare equal — a summary may reformat a figure
    for readability, but it may not change it.
    """
    found = set()
    for match in re.findall(r"\d[\d,]*(?:\.\d+)?", text or ""):
        cleaned = match.replace(",", "")
        cleaned = cleaned.rstrip("0").rstrip(".") if "." in cleaned else cleaned
        found.add(cleaned or "0")
    return found


def validate_generated_summary(sections: dict, validated_facts: dict,
                               expected_flag: str) -> list:
    """
    Check a generated summary against the facts it was given.

    Returns a list of problem strings; an empty list means the summary passed
    and may be displayed.
    """
    problems = []
    combined_text = "\n".join(str(sections.get(key, "")) for key, _label in SECTION_ORDER)
    lowered = combined_text.lower()

    # Guard 1 — no number that was not supplied.
    allowed_numbers = _numbers_in(json.dumps(validated_facts, default=str))
    used_numbers = _numbers_in(combined_text)
    invented = sorted(used_numbers - allowed_numbers)
    if invented:
        problems.append(
            "The summary contains figures that were not in the validated screening "
            f"result: {', '.join(invented[:8])}. A generated summary may only restate "
            "validated numbers."
        )

    # Guard 2a — the model must restate the determined flag verbatim in the
    # dedicated schema field. This is structural: the flag has its own field,
    # so correctness does not depend on the model happening to mention it in
    # prose. (An earlier version scanned the prose for the flag string and
    # rejected an otherwise-good live summary that simply did not repeat the
    # word — the check was right in spirit and wrong in mechanism.)
    restated = str(sections.get("screening_flag_restated", "")).strip()
    if not restated:
        problems.append("The summary did not restate the determined screening flag.")
    elif restated.lower() != expected_flag.lower():
        problems.append(
            f"The summary restated the screening flag as '{restated}', but the Python "
            f"rule engine determined '{expected_flag}'. The summary may not change the "
            "screening status."
        )

    # Guard 2b — and its prose must not assert a different outcome either.
    for flag in ALL_FLAGS:
        if flag == expected_flag:
            continue
        if _prose_asserts_flag(lowered, flag):
            problems.append(
                f"The summary states a screening outcome of '{flag}', but the Python "
                f"rule engine determined '{expected_flag}'. The summary may not change "
                "the screening status."
            )
            break

    # Guard 3 — no lending decision or fraud language.
    for phrase in FORBIDDEN_DECISION_PHRASES:
        if re.search(rf"\b{re.escape(phrase)}\b", lowered):
            problems.append(
                f"The summary uses decision or fraud language ('{phrase}'), which this "
                "application must never produce."
            )
            break

    # Guard 4 — every section must actually have been written.
    for key, label in SECTION_ORDER:
        if not str(sections.get(key, "")).strip():
            problems.append(f"The summary section '{label}' is empty.")

    return problems


def generate_ai_credit_summary(result: dict, client: GeminiClient | None = None) -> dict:
    """
    Generate and validate the AI credit summary for a finished screening result.

    Returns:
        {
          "available": True/False,
          "source": "Google Gemini (validated)" | "Deterministic template",
          "sections": {...} or None,
          "text": "...rendered summary..." or None,
          "problems": [...],            # why an AI summary was not used
          "usage": {...} or None,
        }

    This function never raises on a provider failure: a missing AI summary is
    a degraded feature, not a broken screening. The caller shows the existing
    template summary instead and says explicitly that it is the template.
    """
    rejected = {
        "available": False,
        "source": "Deterministic template",
        "sections": None,
        "text": None,
        "problems": [],
        "usage": None,
    }

    try:
        client = client or GeminiClient()
    except Exception as exc:  # noqa: BLE001 - configuration/authorization errors
        rejected["problems"] = [f"Gemini is not available for summary generation: {exc}"]
        return rejected

    validated_facts = build_validated_facts(result)
    expected_flag = result.get("overall_screening_flag", "")

    try:
        api_result = client.generate_structured(
            purpose=PURPOSE,
            system_instructions=prompt_builder.load_credit_summary_system_instructions(),
            prompt=prompt_builder.build_credit_summary_prompt(validated_facts),
            json_schema=CREDIT_SUMMARY_JSON_SCHEMA,
            temperature=SUMMARY_TEMPERATURE,
        )
    except GeminiRequestError as exc:
        rejected["problems"] = [f"The AI summary request failed: {exc}"]
        rejected["usage"] = client.usage.to_dict()
        return rejected

    try:
        sections = CreditSummarySections.model_validate(api_result["data"]).model_dump()
    except Exception as exc:  # noqa: BLE001 - pydantic validation
        rejected["problems"] = [
            f"The AI summary did not match the required schema and was discarded: {exc}"
        ]
        rejected["usage"] = client.usage.to_dict()
        return rejected

    problems = validate_generated_summary(sections, validated_facts, expected_flag)
    if problems:
        rejected["problems"] = problems
        rejected["usage"] = client.usage.to_dict()
        return rejected

    return {
        "available": True,
        "source": f"Google Gemini ({client.model}) — validated against the screening result",
        "sections": sections,
        "text": render_summary_text(sections),
        "problems": [],
        "usage": client.usage.to_dict(),
    }


def render_summary_text(sections: dict) -> str:
    """Flatten the structured summary into plain text for the PDF and the UI."""
    parts = []
    for key, label in SECTION_ORDER:
        body = str(sections.get(key, "")).strip()
        if body:
            parts.append(f"{label}: {body}")
    return "\n\n".join(parts)


def build_template_summary(result: dict) -> dict:
    """
    The deterministic fallback: a summary assembled from the screening result
    by plain Python, with no model involved.

    Returned in the same shape as the AI summary so the frontend and the PDF
    can render either one, and labelled so a reader is never left guessing
    which they are looking at.
    """
    facts = build_validated_facts(result)
    currency = facts["currency"]
    completeness = facts["document_completeness"]
    ratio_rule = next(
        (r for r in facts["eligibility_rule_results"] if r["rule"] == "Maximum EMI-to-income ratio"),
        {},
    )

    risks = facts["confirmed_risk_flags"]
    sections = {
        "screening_flag_restated": facts["overall_screening_flag"],
        "financial_overview": (
            f"Verified monthly net income is {currency} {facts['verified_monthly_net_income']}. "
            f"Existing monthly EMI is {currency} {facts['existing_monthly_emi']} and the proposed "
            f"monthly EMI is {currency} {facts['proposed_monthly_emi']}. The EMI-to-income ratio "
            f"is {ratio_rule.get('actual_value', 'Not evaluated')}%."
        ),
        "eligibility_assessment": " ".join(
            f"{r['rule']}: {r['status']} (required {r['required_value']}, actual {r['actual_value']})."
            for r in facts["eligibility_rule_results"]
        ),
        "key_risks": (
            " ".join(f"{r['risk_type']}: {r['description']}" for r in risks)
            if risks else "No risks were identified by the configured checks."
        ),
        "document_completeness": (
            f"{completeness['available_documents']} of {completeness['required_documents']} required "
            f"documents were available and readable. Status: {completeness['status']}."
            + (f" Missing: {', '.join(completeness['missing_documents'])}." if completeness["missing_documents"] else "")
        ),
        "evidence_references": (
            "; ".join(
                f"{name}: {reference.get('document')}"
                + (f" page {reference['page']}" if reference.get("page") else "")
                + (f" {reference['json_path']}" if reference.get("json_path") else "")
                for name, reference in facts["verified_evidence_references"].items()
            ) or "No document evidence was available."
        ),
        "recommended_human_review_action": (
            "Manual credit officer review of the full JSON report and the source documents "
            f"before any decision. Screening flag: {facts['overall_screening_flag']}."
        ),
    }

    return {
        "available": True,
        "source": "Deterministic template (no AI model was used for this summary)",
        "sections": sections,
        "text": render_summary_text(sections),
        "problems": [],
        "usage": None,
    }
