"""
completeness_checker.py

Checks whether a loan application has every required document, whether
those documents could actually be read, and whether the mandatory fields
inside applicant_details.json are present with sensible data types.

A missing or unreadable required document must never silently block the
rest of the screening pipeline — it is reported here, and the overall
screening flag (decided in screening_service.py) turns that into "Refer".
"""

from src.document_reader import STATUS_AVAILABLE, STATUS_MISSING

# Fields applicant_details.json must contain for an application to be
# considered complete, and the type each one is expected to have.
MANDATORY_JSON_FIELDS = {
    "application_id": str,
    "applicant_name": str,
    "loan_type": str,
    "requested_loan_amount": (int, float),
    "declared_monthly_income": (int, float),
    "existing_monthly_emi": (int, float),
    "proposed_monthly_emi": (int, float),
    "employment_type": str,
    "employment_tenure_months": (int, float),
    "employer_name": str,
    "account_number": str,
}


def check_completeness(documents: dict, rules: dict) -> dict:
    """
    documents: output of document_reader.read_application_documents()
    rules: the parsed eligibility_rules.json config

    Returns:
        {
          "required_documents": 3,
          "available_documents": 2,
          "missing_documents": ["bank_statement.pdf"],
          "unreadable_documents": [{"document":.., "status":.., "error":..}],
          "missing_fields": ["employer_name"],
          "document_status": "Complete" | "Incomplete",
        }
    """
    required_documents = rules["required_documents"]

    missing_documents = []
    unreadable_documents = []
    available_documents = []

    for document_name in required_documents:
        doc = documents.get(document_name, {"status": STATUS_MISSING, "error": "Not provided."})
        status = doc.get("status")
        if status == STATUS_MISSING:
            missing_documents.append(document_name)
        elif status == STATUS_AVAILABLE:
            available_documents.append(document_name)
        else:
            unreadable_documents.append(
                {"document": document_name, "status": status, "error": doc.get("error")}
            )

    missing_fields = []
    applicant_doc = documents.get("applicant_details.json")
    if applicant_doc and applicant_doc.get("status") == STATUS_AVAILABLE:
        data = applicant_doc.get("data") or {}
        for field_name, expected_type in MANDATORY_JSON_FIELDS.items():
            value = data.get(field_name)
            if value is None or value == "":
                missing_fields.append(field_name)
            elif not isinstance(value, expected_type) or isinstance(value, bool):
                missing_fields.append(field_name)

    is_complete = not missing_documents and not unreadable_documents and not missing_fields

    return {
        "required_documents": len(required_documents),
        "available_documents": len(available_documents),
        "missing_documents": missing_documents,
        "unreadable_documents": unreadable_documents,
        "missing_fields": missing_fields,
        "document_status": "Complete" if is_complete else "Incomplete",
    }
