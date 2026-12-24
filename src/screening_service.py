"""
screening_service.py

The single orchestrator for the whole screening workflow. Every entry point
into this application — the Streamlit frontend (app.py), the command-line
tool (main.py), and the automated tests — calls into this module instead of
re-implementing the pipeline. This is what keeps the screening logic in one
place.

Workflow (see docs/ARCHITECTURE.md for the full diagram):
    read documents -> extract fields -> check completeness ->
    evaluate eligibility -> identify risks -> decide overall flag ->
    mask sensitive data -> return structured result

Only the *extraction* step changes between execution modes:

    Local mode   -> mock_extractor.py        (regular expressions, offline)
    Gemini mode  -> gemini_extractor.py      (a real Gemini API call, verified)
    CMA mode     -> claude_agent.py          (not implemented; raises)

Everything after extraction is identical in every mode. The completeness
check, the EMI arithmetic, the three eligibility thresholds, the screening
precedence, the citation requirements, the masking and the reports are all
plain Python, driven by config/eligibility_rules.json. **The model never
decides anything.** It reads documents; the rule engine judges them.

That split is deliberate: an LLM is good at understanding a document written
in unfamiliar wording, and is the wrong tool for arithmetic that must be
exactly reproducible and auditable.
"""

import json
import shutil
import tempfile
import uuid
from pathlib import Path

from dotenv import load_dotenv

from src import (
    ai_provider,
    claude_agent,
    completeness_checker,
    document_reader,
    eligibility_checker,
    mock_extractor,
    risk_checker,
)
from src.masking import mask_structure

load_dotenv()

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RULES_PATH = PROJECT_ROOT / "config" / "eligibility_rules.json"
DATA_DIR = PROJECT_ROOT / "data"
OUTPUTS_DIR = PROJECT_ROOT / "outputs"

# The extra document-layout application used to compare regex extraction with
# AI extraction. It is kept OUTSIDE data/ on purpose, so the original eight
# fictional applications — and every test that counts them — stay untouched.
AI_TEST_DATA_DIR = PROJECT_ROOT / "ai_test_data"

REQUIRED_UPLOAD_FILES = {
    "applicant_details": "applicant_details.json",
    "salary_slip": "salary_slip.pdf",
    "bank_statement": "bank_statement.pdf",
}

INCONSISTENCY_RISK_TYPES = {
    risk_checker.RISK_SALARY_MISMATCH,
    risk_checker.RISK_NAME_INCONSISTENCY,
    risk_checker.RISK_EMI_INCONSISTENCY,
    risk_checker.RISK_TENURE_INCONSISTENCY,
}


def load_rules(rules_path: Path = RULES_PATH) -> dict:
    with open(rules_path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _determine_overall_flag(completeness: dict, eligibility_results: list, risks: list,
                            unverified_evidence_fields: list | None = None) -> tuple:
    """
    Apply the screening precedence from SKILL.md Section 9 and
    config/eligibility_rules.json's screening_flag_definitions:
        Refer > Not eligible > Eligible
    Returns (flag, reason).

    `unverified_evidence_fields` carries fields that an AI extraction returned
    but whose citation this application could NOT verify against the source
    document. Those always force "Refer": information this tool could not
    confirm must go to a human, never into a pass/fail outcome.
    """
    if completeness["document_status"] == "Incomplete":
        return "Refer", (
            "One or more required documents, or mandatory fields within them, are missing or unreadable. "
            "Reliable automated verification could not be completed."
        )

    if unverified_evidence_fields:
        field_names = ", ".join(sorted(set(unverified_evidence_fields)))
        return "Refer", (
            "Extracted information could not be verified against its cited source document "
            f"for the following field(s): {field_names}. Reliable automated verification "
            "could not be completed."
        )

    invalid_value_risks = [r for r in risks if r["risk_type"] == risk_checker.RISK_INVALID_VALUE]
    inconsistency_risks = [r for r in risks if r["risk_type"] in INCONSISTENCY_RISK_TYPES]
    if invalid_value_risks or inconsistency_risks:
        return "Refer", (
            "A material inconsistency or an invalid financial value was found across the submitted documents. "
            "Reliable automated verification could not be completed."
        )

    not_evaluated_rules = [r for r in eligibility_results if r["status"] == "Not evaluated"]
    if not_evaluated_rules:
        rule_names = ", ".join(r["rule"] for r in not_evaluated_rules)
        return "Refer", f"The following eligibility rule(s) could not be reliably evaluated: {rule_names}."

    failed_rules = [r for r in eligibility_results if r["status"] == "Fail"]
    if failed_rules:
        rule_names = ", ".join(r["rule"] for r in failed_rules)
        return "Not eligible", f"The following configured eligibility rule(s) were not satisfied: {rule_names}."

    return "Eligible", (
        "All required documents are available and readable, information is consistent across documents, "
        "and all configured eligibility rules passed."
    )


def _run_extraction(documents: dict, rules: dict, mode: str, client=None) -> tuple:
    """
    Run the extraction step for the requested mode.

    Returns (fields, ai_extraction) where `ai_extraction` is None in local mode
    and the full gemini_extractor result in Gemini mode.

    No mode ever falls back to another. If Gemini extraction fails, the
    exception propagates and the caller reports a failed AI run — this
    application never returns regex output under an AI label.
    """
    if mode == ai_provider.MODE_LOCAL:
        return mock_extractor.extract_application_fields(documents), None

    if mode == ai_provider.MODE_GEMINI:
        from src import gemini_extractor

        ai_extraction = gemini_extractor.extract_with_gemini(documents, rules, client=client)
        return ai_extraction["fields"], ai_extraction

    if mode == ai_provider.MODE_CMA:
        # Raises ClaudeManagedAgentsNotAvailableError with an actionable message.
        return claude_agent.extract_application_fields(documents), None

    raise ai_provider.UnknownModeError(f"Unknown execution mode '{mode}'.")


def _build_ai_insights(ai_extraction: dict, fields: dict) -> dict:
    """
    Assemble the "AI Screening Insights" block, keeping three things strictly
    apart so nothing unproven is ever shown as a fact:

      verified_values      — extracted AND citation-checked against the source
      unverified_values    — extracted but the citation did not check out
      observed_discrepancies — the model's own observations, always flagged as
                               needing human verification
    """
    verified_values = {}
    unverified_values = {}

    for field_name, field in fields.items():
        record = {
            "value": field.get("value"),
            "source_document": field.get("source_document"),
            "page_number": field.get("page_number"),
            "json_path": field.get("json_path"),
            "supporting_text": field.get("supporting_text"),
            "verification_note": field.get("verification_note"),
        }
        if field.get("available") and field.get("verified"):
            verified_values[field_name] = record
        elif field.get("verification_note"):
            unverified_values[field_name] = record

    blocking_issues = [i for i in ai_extraction["validation_issues"] if i["severity"] == "blocking"]
    advisory_issues = [i for i in ai_extraction["validation_issues"] if i["severity"] == "advisory"]

    return {
        "provider": ai_extraction["ai_metadata"]["provider"],
        "model_configured": ai_extraction["ai_metadata"]["model_configured"],
        "model_responded": ai_extraction["ai_metadata"]["model_responded"],
        "extraction_method": ai_extraction["ai_metadata"]["extraction_method"],
        "verified_values": verified_values,
        "unverified_values": unverified_values,
        "observed_discrepancies": ai_extraction["observed_discrepancies"],
        "model_reported_missing_fields": ai_extraction["model_reported_missing_fields"],
        "unreadable_or_ambiguous_sections": ai_extraction["unreadable_or_ambiguous_sections"],
        "blocking_validation_issues": blocking_issues,
        "advisory_validation_issues": advisory_issues,
        "validation_summary": ai_extraction["ai_metadata"]["validation_summary"],
        "human_review_required": bool(blocking_issues) or bool(ai_extraction["observed_discrepancies"]),
        "disclaimer": (
            "AI observations listed here are unverified model output and must be "
            "confirmed by a human credit officer. Only values under "
            "'verified_values' were independently checked against their cited "
            "source document. The screening flag itself was determined by this "
            "application's Python rule engine, not by the model."
        ),
    }


def blocking_evidence_fields(ai_extraction: dict | None) -> list:
    """
    Fields the AI returned but whose citation failed verification. Local mode
    has none by construction (its "citations" are the regex match itself).
    """
    return [
        issue["field"]
        for issue in (ai_extraction["validation_issues"] if ai_extraction else [])
        if issue["severity"] == "blocking"
    ]


def assemble_result(application_dir: Path, rules: dict, resolved_mode: str, fields: dict,
                    ai_extraction: dict | None, completeness: dict,
                    eligibility_results: list, risks: list) -> dict:
    """
    Decide the screening flag with the Python rule engine and build the
    structured, masked result. Shared by the fixed workflow and the agent, so
    both produce exactly the same result for the same evidence.
    """
    overall_flag, overall_reason = _determine_overall_flag(
        completeness, eligibility_results, risks, blocking_evidence_fields(ai_extraction)
    )

    application_id = fields.get("application_id", {}).get("value") or Path(application_dir).name

    result = {
        "execution_mode": ai_provider.mode_label(resolved_mode),
        "execution_mode_key": resolved_mode,
        "application_id": application_id,
        "applicant_name": fields.get("applicant_name_declared", {}).get("value"),
        "loan_type": fields.get("loan_type", {}).get("value"),
        "requested_loan_amount": fields.get("requested_loan_amount", {}).get("value"),
        "currency": rules.get("currency", "INR"),
        "fields": fields,
        "document_completeness": completeness,
        "eligibility_assessment": eligibility_results,
        "risks": risks,
        "overall_screening_flag": overall_flag,
        "overall_screening_reason": overall_reason,
        "policy_version": rules.get("policy_version"),
        "policy_approval_status": rules.get("approval_status"),
    }

    if ai_extraction:
        result["ai_metadata"] = ai_extraction["ai_metadata"]
        result["ai_insights"] = _build_ai_insights(ai_extraction, fields)

    return mask_structure(result)


def screen_application(application_dir: Path, rules: dict | None = None,
                       mode: str | None = None, client=None, progress=None) -> dict:
    """
    Run the full screening pipeline for one application folder, which should
    contain applicant_details.json, salary_slip.pdf and bank_statement.pdf
    (any of the three may be missing).

    mode:     "local" / "mock" (default), "gemini", "agent", or "cma" / "live".
              Defaults to APP_MODE from .env when not given.
    client:   an existing GeminiClient to reuse across several applications, so
              one usage tracker covers the whole batch.
    progress: optional callable(str), told about each agent step as it happens
              (agent mode only).

    Returns a fully structured, masked screening result dict.
    """
    application_dir = Path(application_dir)
    rules = rules or load_rules()
    if mode is None:
        resolved_mode = ai_provider.get_configured_mode()
    else:
        resolved_mode = ai_provider.normalize_mode(mode)

    if resolved_mode == ai_provider.MODE_AGENT:
        from src import screening_agent

        return screening_agent.screen_with_agent(application_dir, rules=rules, client=client,
                                                 progress=progress)

    documents = document_reader.read_application_documents(application_dir)
    fields, ai_extraction = _run_extraction(documents, rules, resolved_mode, client=client)

    completeness = completeness_checker.check_completeness(documents, rules)
    eligibility_results = eligibility_checker.check_eligibility(fields, rules)
    risks = risk_checker.check_risks(fields, completeness, eligibility_results, rules)

    return assemble_result(application_dir, rules, resolved_mode, fields, ai_extraction,
                           completeness, eligibility_results, risks)


def screen_uploaded_files(uploaded_files: dict, rules: dict | None = None,
                          mode: str | None = None, client=None, progress=None) -> dict:
    """
    Screen an application submitted as in-memory uploaded files instead of
    an existing folder (used by the Streamlit frontend).

    uploaded_files: a dict that may contain any of the keys
        "applicant_details", "salary_slip", "bank_statement"
    each mapped to a file-like object (anything with .getvalue() / .read(),
    e.g. a Streamlit UploadedFile) or None if that document was not provided.

    Uploaded files are written to a fresh, randomly named temporary directory
    under fixed canonical file names — the original uploaded file name is
    never used as a path, and sample application folders are never touched.
    The temporary directory is deleted again before this function returns, so
    one session's uploads are never visible to the next.
    """
    temp_dir = Path(tempfile.mkdtemp(prefix=f"loan_screen_{uuid.uuid4().hex[:8]}_"))
    try:
        for upload_key, canonical_name in REQUIRED_UPLOAD_FILES.items():
            uploaded_file = uploaded_files.get(upload_key)
            if uploaded_file is None:
                continue
            content = uploaded_file.getvalue() if hasattr(uploaded_file, "getvalue") else uploaded_file.read()
            (temp_dir / canonical_name).write_bytes(content)

        return screen_application(temp_dir, rules=rules, mode=mode, client=client, progress=progress)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def list_sample_applications() -> list:
    """Return the sorted list of application folder names under data/."""
    if not DATA_DIR.exists():
        return []
    return sorted(p.name for p in DATA_DIR.iterdir() if p.is_dir())


def list_ai_test_applications() -> list:
    """
    Return the sorted folder names under ai_test_data/ — the additional
    document-layout applications used to compare regex extraction against AI
    extraction. Kept separate from list_sample_applications() so the original
    eight applications remain exactly eight.
    """
    if not AI_TEST_DATA_DIR.exists():
        return []
    return sorted(p.name for p in AI_TEST_DATA_DIR.iterdir() if p.is_dir())
