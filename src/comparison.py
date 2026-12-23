"""
comparison.py

Runs the same application through BOTH extraction engines and reports what
each one actually produced.

This is a measurement tool, not a marketing tool. It does not assume the AI
is better. It runs local regex extraction and Gemini extraction over
identical documents and puts the two results side by side, including the
cases where they agree, where regex wins on speed, and where the AI returns
nothing.

What gets compared (per requirement):
    extracted income, existing EMI, proposed EMI, employment tenure,
    missing fields, citation correctness, overall screening flag,
    execution duration.

Cost note: the Gemini side of a comparison is a real API request, so one
comparison consumes one application's worth of free-tier quota.
"""

import time

from src import ai_provider, screening_service
from src.evidence_manager import verify_supporting_text
from src.masking import mask_text

# The fields a credit officer would actually compare between the two engines.
COMPARED_FIELDS = [
    ("monthly_net_salary", "Verified monthly net income"),
    ("existing_monthly_emi", "Existing monthly EMI"),
    ("proposed_monthly_emi", "Proposed monthly EMI"),
    ("employment_tenure_months_declared", "Employment tenure (declared)"),
    ("employment_tenure_months_salary_slip", "Employment tenure (salary slip)"),
    ("bank_salary_credit", "Bank salary credit"),
    ("monthly_gross_salary", "Gross monthly salary"),
]


def _check_citation_against_documents(field: dict, documents: dict) -> str:
    """
    Re-check one field's citation directly against the raw document text.

    This runs independently of whatever either extractor claimed, so the
    comparison's "citation correct?" column is its own verdict and not a
    restatement of the extractor's own opinion of itself.
    """
    if not field.get("available"):
        return "n/a (no value)"

    document_name = field.get("source_document")
    document = documents.get(document_name) if document_name else None
    if document is None:
        return "INVALID (document not in inventory)"

    if field.get("json_path"):
        key = field["json_path"][2:] if field["json_path"].startswith("$.") else None
        data = document.get("data") or {}
        if key and key in data:
            expected = mask_text(str(data[key]))
            if str(field["value"]) == expected or str(field["value"]) == str(data[key]):
                return "correct (JSON path verified)"
            return "INVALID (value does not match the JSON field)"
        return "INVALID (JSON path not found)"

    pages = [p for p in document.get("pages", []) if p["page_number"] == field.get("page_number")]
    if not pages:
        return "INVALID (cited page does not exist)"
    masked_pages = [{"text": mask_text(p.get("text") or "")} for p in pages]
    if verify_supporting_text(masked_pages, field.get("supporting_text")):
        return "correct (quote found on cited page)"
    if verify_supporting_text(pages, field.get("supporting_text")):
        return "correct (quote found on cited page)"
    return "INVALID (quote not found on the cited page)"


def _field_row(label: str, field_name: str, local_result: dict, ai_result: dict,
               documents: dict) -> dict:
    local_field = local_result.get("fields", {}).get(field_name, {})
    ai_field = (ai_result or {}).get("fields", {}).get(field_name, {})

    local_value = local_field.get("value") if local_field.get("available") else None
    ai_value = ai_field.get("value") if ai_field.get("available") else None

    if local_value is None and ai_value is None:
        agreement = "Neither extracted a value"
    elif local_value is None:
        agreement = "Only Gemini extracted a value"
    elif ai_value is None:
        agreement = "Only local regex extracted a value"
    elif local_value == ai_value:
        agreement = "Agree"
    else:
        agreement = "DISAGREE"

    return {
        "Field": label,
        "Local (regex)": local_value if local_value is not None else "Not available",
        "Gemini (AI)": ai_value if ai_value is not None else "Not available",
        "Agreement": agreement,
        "Local citation": _check_citation_against_documents(local_field, documents),
        "Gemini citation": _check_citation_against_documents(ai_field, documents),
    }


def compare_extraction_modes(application_dir, rules: dict | None = None,
                             client=None) -> dict:
    """
    Screen one application twice — once locally, once with Gemini — and return
    a structured comparison.

    Returns:
        {
          "application_dir": str,
          "local": {"result":..., "duration_seconds":..., "error": None},
          "gemini": {"result":..., "duration_seconds":..., "error": str|None},
          "field_comparison": [row, ...],
          "flag_comparison": {...},
          "missing_fields_comparison": {...},
          "notes": [...]
        }

    If the Gemini run fails, the local result is still returned and the AI
    side carries the error. The comparison never presents a failed AI run as
    a successful one.
    """
    from src import document_reader

    rules = rules or screening_service.load_rules()
    documents = document_reader.read_application_documents(application_dir)

    local_started = time.monotonic()
    local_result = screening_service.screen_application(
        application_dir, rules=rules, mode=ai_provider.MODE_LOCAL
    )
    local_duration = time.monotonic() - local_started

    ai_result, ai_error = None, None
    ai_started = time.monotonic()
    try:
        ai_result = screening_service.screen_application(
            application_dir, rules=rules, mode=ai_provider.MODE_GEMINI, client=client
        )
    except Exception as exc:  # noqa: BLE001 - any AI failure is reported, not hidden
        ai_error = str(exc)
    ai_duration = time.monotonic() - ai_started

    field_rows = [
        _field_row(label, name, local_result, ai_result, documents)
        for name, label in COMPARED_FIELDS
    ]

    notes = [
        "Both runs used the same documents and the same Python rule engine. Only the "
        "extraction step differed.",
        "A 'Not available' result is not automatically a failure: returning nothing is "
        "the correct answer when a document genuinely does not state a value.",
        "Durations are wall-clock. The Gemini run includes network round-trip time, so "
        "local extraction is expected to be faster — that is a property of calling a "
        "remote API, not a quality measure.",
    ]
    if ai_error:
        notes.append("The Gemini run did not complete, so no AI values are shown for this comparison.")

    return {
        "application_dir": str(application_dir),
        "local": {
            "result": local_result,
            "duration_seconds": round(local_duration, 3),
            "error": None,
        },
        "gemini": {
            "result": ai_result,
            "duration_seconds": round(ai_duration, 3),
            "error": ai_error,
        },
        "field_comparison": field_rows,
        "flag_comparison": {
            "local_flag": local_result["overall_screening_flag"],
            "local_reason": local_result["overall_screening_reason"],
            "gemini_flag": ai_result["overall_screening_flag"] if ai_result else "Not produced",
            "gemini_reason": ai_result["overall_screening_reason"] if ai_result else ai_error,
            "flags_match": bool(ai_result) and
                           ai_result["overall_screening_flag"] == local_result["overall_screening_flag"],
        },
        "missing_fields_comparison": {
            "local_unavailable_fields": sorted(
                name for name, field in local_result["fields"].items() if not field.get("available")
            ),
            "gemini_unavailable_fields": sorted(
                name for name, field in (ai_result or {}).get("fields", {}).items()
                if not field.get("available")
            ) if ai_result else [],
            "model_reported_missing_fields": (
                ai_result.get("ai_insights", {}).get("model_reported_missing_fields", [])
                if ai_result else []
            ),
        },
        "duration_comparison": {
            "local_seconds": round(local_duration, 3),
            "gemini_seconds": round(ai_duration, 3),
        },
        "notes": notes,
    }
