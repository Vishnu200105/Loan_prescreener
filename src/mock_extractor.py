"""
mock_extractor.py

Extracts structured fields from the raw document content that
document_reader.py produced, using plain Python string handling and
regular expressions — no AI model is involved.

IMPORTANT — scope and honesty about this module:
    This is a deterministic, rule-based parser built specifically for the
    text layout of the salary slips and bank statements this project
    generates (see scripts/generate_sample_data.py). It is NOT a
    general-purpose intelligent document extraction system, and it must
    never be described as "AI verification". The application always shows
    "Local / Mock" as its execution mode while this module is in use.

    Claude Managed Agents is expected to eventually replace this module
    with a real document-understanding agent. src/claude_agent.py defines
    the same output shape so the rest of the application (completeness
    checking, eligibility rules, risk detection, reporting) will not need
    to change when that integration happens — see EXTRACTION_FIELD_SHAPE
    below and docs/CMA_INTEGRATION.md.

Every extracted field is returned in one consistent shape:

    {
        "value": <python value or None>,
        "available": True/False,
        "source_document": "salary_slip.pdf" | "applicant_details.json" | None,
        "page_number": <int> or None,      # set for PDF-derived fields
        "json_path": "$.field_name" or None,  # set for JSON-derived fields
        "supporting_text": "Net Salary: INR 45,000" or None,  # set for PDF-derived fields
    }

A field that could not be found is still returned (never omitted) with
"available": False and "value": None, so downstream modules can always
look it up and decide how to handle a missing value explicitly.
"""

import re

# Documented here so a future Claude Managed Agents extractor can target
# the exact same dictionary shape described in the module docstring above.
EXTRACTION_FIELD_SHAPE = (
    "value", "available", "source_document", "page_number", "json_path", "supporting_text",
)


def _empty_field() -> dict:
    return {
        "value": None,
        "available": False,
        "source_document": None,
        "page_number": None,
        "json_path": None,
        "supporting_text": None,
    }


def _safe_number(value):
    """Coerce a declared JSON value to a number where possible, without inventing a default."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            try:
                return float(value)
            except ValueError:
                return value
    return value


def _to_int_amount(raw_text: str):
    """Turn a matched amount string like '45,000' into the integer 45000."""
    cleaned = raw_text.replace(",", "").strip()
    try:
        return int(cleaned)
    except ValueError:
        return cleaned


def _json_field(data: dict, key: str, json_path: str, cast=None) -> dict:
    if key not in data or data.get(key) in (None, ""):
        return _empty_field()
    value = data[key]
    if cast:
        value = cast(value)
    return {
        "value": value,
        "available": True,
        "source_document": "applicant_details.json",
        "page_number": None,
        "json_path": json_path,
        "supporting_text": None,
    }


def _find_in_pages(pages: list, pattern: str):
    """Search every page's text for the first match of pattern, in page order."""
    compiled = re.compile(pattern, re.MULTILINE)
    for page in pages:
        match = compiled.search(page.get("text", ""))
        if match:
            return page, match
    return None, None


def _pdf_field(pages: list, pattern: str, cast=str) -> dict:
    page, match = _find_in_pages(pages, pattern)
    if not match:
        return _empty_field()
    raw_value = match.group(1).strip()
    try:
        value = cast(raw_value)
    except (ValueError, TypeError):
        value = raw_value
    return {
        "value": value,
        "available": True,
        "source_document": page["document"],
        "page_number": page["page_number"],
        "json_path": None,
        "supporting_text": match.group(0).strip(),
    }


# Fields declared directly by the applicant in applicant_details.json.
# These are DECLARED values, not independently verified ones — callers must
# not treat them as confirmed just because they were extracted successfully.
_JSON_FIELD_SPECS = [
    ("application_id", "application_id", "$.application_id", str),
    ("applicant_name_declared", "applicant_name", "$.applicant_name", str),
    ("loan_type", "loan_type", "$.loan_type", str),
    ("requested_loan_amount", "requested_loan_amount", "$.requested_loan_amount", _safe_number),
    ("declared_monthly_income", "declared_monthly_income", "$.declared_monthly_income", _safe_number),
    ("existing_monthly_emi", "existing_monthly_emi", "$.existing_monthly_emi", _safe_number),
    ("proposed_monthly_emi", "proposed_monthly_emi", "$.proposed_monthly_emi", _safe_number),
    ("employment_type", "employment_type", "$.employment_type", str),
    ("employment_tenure_months_declared", "employment_tenure_months", "$.employment_tenure_months", _safe_number),
    ("employer_name_declared", "employer_name", "$.employer_name", str),
    ("account_number_declared", "account_number", "$.account_number", str),
]


def extract_application_fields(documents: dict) -> dict:
    """
    Extract every field this application needs from the already-read
    documents (the output of document_reader.read_application_documents).

    Returns a flat dict of field_name -> field dict (see module docstring
    for the field dict shape). Always returns every known field name, even
    when its value could not be found.
    """
    fields = {}

    applicant_doc = documents.get("applicant_details.json", {})
    applicant_data = applicant_doc.get("data") or {}
    for field_name, key, json_path, cast in _JSON_FIELD_SPECS:
        fields[field_name] = _json_field(applicant_data, key, json_path, cast)

    salary_pages = documents.get("salary_slip.pdf", {}).get("pages", [])
    fields["applicant_name_salary_slip"] = _pdf_field(
        salary_pages, r"Employee Name:\s*(.+)"
    )
    fields["employer_name_salary_slip"] = _pdf_field(
        salary_pages, r"^(.+?) - FICTIONAL DOCUMENT"
    )
    fields["employment_tenure_months_salary_slip"] = _pdf_field(
        salary_pages, r"Employment Tenure:\s*(\d+)\s*months", cast=int
    )
    fields["salary_month"] = _pdf_field(
        salary_pages, r"Salary Month:\s*(.+)"
    )
    fields["monthly_net_salary"] = _pdf_field(
        salary_pages, r"Net Salary:\s*INR\s*([\d,]+)", cast=_to_int_amount
    )

    bank_pages = documents.get("bank_statement.pdf", {}).get("pages", [])
    fields["applicant_name_bank_statement"] = _pdf_field(
        bank_pages, r"Account Holder Name:\s*(.+)"
    )
    fields["account_number_bank_statement"] = _pdf_field(
        bank_pages, r"Account Number:\s*(\S+)"
    )
    fields["bank_salary_credit"] = _pdf_field(
        bank_pages, r"Salary Credit.*?Credit:\s*INR\s*([\d,]+)", cast=_to_int_amount
    )

    return fields
