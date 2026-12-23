"""
evidence_manager.py

Turns the raw extraction output from mock_extractor.py into small, traceable
"evidence" records that other modules (eligibility_checker, risk_checker,
summary_generator) can attach to every rule result and every risk.

Every evidence record always points at a real source:
  - for a PDF-derived value: the document name, the page number, and the
    exact line of text the value was read from.
  - for a JSON-derived value: the document name, the JSON field path, and
    the value itself.

This module never invents a citation. If a field was not available, the
corresponding evidence is simply left out — a missing document gets its own
"missing document" evidence record instead, pointing at the required
documents configuration.
"""


def evidence_from_field(field: dict | None) -> dict | None:
    """
    Build one evidence record from a mock_extractor field dict, or return
    None if that field was never available (nothing to cite).
    """
    if not field or not field.get("available"):
        return None

    if field.get("page_number") is not None:
        return {
            "document": field["source_document"],
            "page": field["page_number"],
            "supporting_text": field["supporting_text"],
        }

    if field.get("json_path"):
        return {
            "document": field["source_document"],
            "json_path": field["json_path"],
            "value": field["value"],
        }

    return None


def evidence_list_from_fields(*fields: dict | None) -> list:
    """Build an evidence list from several fields, skipping unavailable ones."""
    evidence = []
    for field in fields:
        record = evidence_from_field(field)
        if record:
            evidence.append(record)
    return evidence


def missing_field_evidence(field_name: str, document_name: str = "applicant_details.json") -> dict:
    """
    Evidence record for a mandatory field that is absent or invalid in the
    applicant form. Cites the form and the exact key that was looked for,
    so even a "missing information" flag points at its document.
    """
    return {
        "document": document_name,
        "status": "field_missing",
        "json_path": f"$.{field_name}",
        "note": (
            f"{document_name} has no valid value at $.{field_name}, which the "
            "completeness check requires."
        ),
    }


def missing_document_evidence(document_name: str, required_documents: list) -> dict:
    """
    Evidence record for a document that is required but absent. Cites the
    required-documents configuration and the fact the document was not
    found, instead of fabricating a citation to a document that does not
    exist.
    """
    return {
        "document": document_name,
        "status": "missing",
        "note": (
            f"{document_name} is listed in the required_documents configuration "
            f"{required_documents} but was not found in the application."
        ),
    }


def unreadable_document_evidence(document_name: str, status: str, error: str) -> dict:
    """Evidence record for a document that exists but could not be read."""
    return {
        "document": document_name,
        "status": status,
        "note": error,
    }


def verify_supporting_text(pages: list, supporting_text: str | None) -> bool:
    """
    Confirm that a piece of supporting text genuinely appears in the raw
    extracted page text it claims to come from. Used by tests and by the
    extractor's own sanity checks to guard against ever showing fabricated
    evidence to a credit officer.
    """
    if not supporting_text or not pages:
        return False
    return any(supporting_text in page.get("text", "") for page in pages)
