"""
risk_checker.py

Identifies every risk and inconsistency in a loan application: missing
documents and fields, unreadable documents, failed eligibility rules,
salary mismatches, applicant name inconsistencies, undeclared loan
repayments, overstated employment tenure, and invalid financial values.

Every risk found is reported — not just the first one — so a credit
officer sees the full picture. A policy failure (e.g. low income) is
reported as a risk to review, never as evidence of fraud: this module has
no fraud-detection capability and must never claim otherwise.
"""

from src.evidence_manager import (
    evidence_list_from_fields,
    missing_document_evidence,
    missing_field_evidence,
    unreadable_document_evidence,
)

RISK_MISSING_DOCUMENT = "Missing document"
RISK_UNREADABLE_DOCUMENT = "Unreadable document"
RISK_MISSING_FIELD = "Missing mandatory field"
RISK_SALARY_MISMATCH = "Salary mismatch"
RISK_NAME_INCONSISTENCY = "Applicant name inconsistency"
RISK_INVALID_VALUE = "Invalid financial value"
RISK_EMI_INCONSISTENCY = "Existing EMI inconsistency"
RISK_TENURE_INCONSISTENCY = "Employment tenure inconsistency"

# Honorifics ignored when comparing names: "Mr. Arjun Nair" is "Arjun Nair".
_NAME_TITLES = {"mr", "mrs", "ms", "miss", "mx", "dr", "prof", "shri", "sri", "smt", "kumari", "km"}

# field_name -> (human label, applies to income-like fields that must be > 0)
_NUMERIC_FIELDS_TO_VALIDATE = [
    ("declared_monthly_income", "Declared monthly income", True),
    ("existing_monthly_emi", "Existing monthly EMI", False),
    ("proposed_monthly_emi", "Proposed monthly EMI", False),
    ("requested_loan_amount", "Requested loan amount", True),
    ("monthly_net_salary", "Verified monthly net income (salary slip)", True),
]

_NAME_FIELDS = [
    ("applicant_name_declared", "applicant_details.json"),
    ("applicant_name_salary_slip", "salary_slip.pdf"),
    ("applicant_name_bank_statement", "bank_statement.pdf"),
]


def _normalize_name(name: str) -> str:
    """
    Compare names ignoring case, spacing, full stops and leading titles
    (Mr, Mrs, Ms, Dr, Shri, Smt, ...). Spelling still has to match exactly:
    "Rohit Mehra" is not "Rohan Mehta".
    """
    words = str(name).replace(".", " ").replace(",", " ").lower().split()
    while words and words[0] in _NAME_TITLES:
        words = words[1:]
    return " ".join(words)


def _missing_and_unreadable_document_risks(completeness: dict, rules: dict) -> list:
    risks = []
    for document_name in completeness["missing_documents"]:
        risks.append(
            {
                "risk_type": RISK_MISSING_DOCUMENT,
                "description": f"{document_name} is required but was not found in the application.",
                "actual_value": "Not available",
                "expected_value": document_name,
                "evidence": [missing_document_evidence(document_name, rules["required_documents"])],
                "recommended_action": "Request the missing document from the applicant before making a decision.",
            }
        )
    for doc in completeness["unreadable_documents"]:
        risks.append(
            {
                "risk_type": RISK_UNREADABLE_DOCUMENT,
                "description": f"{doc['document']} could not be read ({doc['status']}): {doc['error']}",
                "actual_value": doc["status"],
                "expected_value": "available",
                "evidence": [unreadable_document_evidence(doc["document"], doc["status"], doc["error"])],
                "recommended_action": "Ask the applicant to resubmit a readable copy of this document.",
            }
        )
    for field_name in completeness["missing_fields"]:
        risks.append(
            {
                "risk_type": RISK_MISSING_FIELD,
                "description": f"Mandatory field '{field_name}' is missing or invalid in applicant_details.json.",
                "actual_value": "Not available",
                "expected_value": field_name,
                "evidence": [missing_field_evidence(field_name)],
                "recommended_action": "Request the applicant to complete this field before making a decision.",
            }
        )
    return risks


def _eligibility_failure_risks(eligibility_results: list) -> list:
    risks = []
    for rule_result in eligibility_results:
        if rule_result["status"] == "Fail":
            risks.append(
                {
                    "risk_type": rule_result["rule"],
                    "description": rule_result["reason"],
                    "actual_value": rule_result["actual_value"],
                    "expected_value": rule_result["required_value"],
                    "evidence": rule_result["evidence"],
                    "recommended_action": "Review this policy rule failure with the applicant and a credit officer.",
                }
            )
    return risks


def _salary_mismatch_risk(fields: dict, rules: dict) -> list:
    slip_field = fields.get("monthly_net_salary", {})
    bank_field = fields.get("bank_salary_credit", {})

    if not slip_field.get("available") or not bank_field.get("available"):
        return []

    slip_value = slip_field["value"]
    bank_value = bank_field["value"]
    if not isinstance(slip_value, (int, float)) or not isinstance(bank_value, (int, float)) or slip_value <= 0:
        return []

    tolerance_pct = rules.get("salary_mismatch_tolerance", 0)
    diff_pct = abs(slip_value - bank_value) / slip_value * 100
    if diff_pct <= tolerance_pct:
        return []

    return [
        {
            "risk_type": RISK_SALARY_MISMATCH,
            "description": (
                f"Net salary on salary_slip.pdf ({slip_value}) does not match the salary credit on "
                f"bank_statement.pdf ({bank_value}), a difference of {round(diff_pct, 2)}%, "
                f"exceeding the configured tolerance of {tolerance_pct}%."
            ),
            "actual_value": bank_value,
            "expected_value": slip_value,
            "evidence": evidence_list_from_fields(slip_field, bank_field),
            "recommended_action": "Verify the correct salary amount directly with the applicant and the bank before proceeding.",
        }
    ]


def _name_inconsistency_risk(fields: dict) -> list:
    available_name_fields = []
    for field_name, _label in _NAME_FIELDS:
        field = fields.get(field_name, {})
        if field.get("available"):
            available_name_fields.append(field)

    if len(available_name_fields) < 2:
        return []

    distinct_names = {_normalize_name(field["value"]) for field in available_name_fields}
    if len(distinct_names) <= 1:
        return []

    values_seen = ", ".join(f"{f['source_document']}: '{f['value']}'" for f in available_name_fields)
    return [
        {
            "risk_type": RISK_NAME_INCONSISTENCY,
            "description": f"The applicant's name is not consistent across documents ({values_seen}).",
            "actual_value": values_seen,
            "expected_value": "The same applicant name on every document",
            "evidence": evidence_list_from_fields(*available_name_fields),
            "recommended_action": "Confirm the applicant's identity and correct document before making a decision.",
        }
    ]


def _number_of(field: dict):
    value = field.get("value") if field.get("available") else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _emi_inconsistency_risk(fields: dict, rules: dict) -> list:
    """
    Loan repayments on the bank statement that exceed the existing EMI the
    applicant declared. The EMI rule uses the declared figure, so an
    undeclared loan would otherwise pass unnoticed. A statement showing LESS
    than declared is not flagged: other loans may be paid from another account.
    """
    bank_field = fields.get("bank_recurring_loan_repayment_total", {})
    declared_field = fields.get("existing_monthly_emi", {})
    bank_total = _number_of(bank_field)
    declared = _number_of(declared_field)
    if bank_total is None or declared is None:
        return []

    tolerance = rules.get("emi_mismatch_tolerance_inr", 0)
    if bank_total <= declared + tolerance:
        return []

    return [
        {
            "risk_type": RISK_EMI_INCONSISTENCY,
            "description": (
                f"Loan repayments on bank_statement.pdf total {bank_total}, more than the existing "
                f"monthly EMI of {declared} declared in applicant_details.json "
                f"(tolerance INR {tolerance}). The EMI-to-income rule used the declared figure."
            ),
            "actual_value": bank_total,
            "expected_value": declared,
            "evidence": evidence_list_from_fields(declared_field, bank_field),
            "recommended_action": (
                "Confirm all existing loan obligations with the applicant and recompute the "
                "EMI-to-income ratio before proceeding."
            ),
        }
    ]


def _tenure_inconsistency_risk(fields: dict, rules: dict) -> list:
    """
    Employment tenure on the salary slip that is LOWER than the tenure the
    applicant declared. The tenure rule uses the declared figure, so an
    overstated tenure would otherwise pass. A slip showing more is not flagged.
    """
    slip_field = fields.get("employment_tenure_months_salary_slip", {})
    declared_field = fields.get("employment_tenure_months_declared", {})
    slip_tenure = _number_of(slip_field)
    declared = _number_of(declared_field)
    if slip_tenure is None or declared is None:
        return []

    tolerance = rules.get("tenure_mismatch_tolerance_months", 0)
    if slip_tenure >= declared - tolerance:
        return []

    return [
        {
            "risk_type": RISK_TENURE_INCONSISTENCY,
            "description": (
                f"salary_slip.pdf shows {slip_tenure} months of service, less than the "
                f"{declared} months declared in applicant_details.json (tolerance "
                f"{tolerance} months). The tenure rule used the declared figure."
            ),
            "actual_value": slip_tenure,
            "expected_value": declared,
            "evidence": evidence_list_from_fields(declared_field, slip_field),
            "recommended_action": "Verify the employment start date with the employer before proceeding.",
        }
    ]


def _invalid_value_risks(fields: dict) -> list:
    risks = []
    for field_name, label, must_be_positive in _NUMERIC_FIELDS_TO_VALIDATE:
        field = fields.get(field_name, {})
        if not field.get("available"):
            continue
        value = field["value"]
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            risks.append(
                {
                    "risk_type": RISK_INVALID_VALUE,
                    "description": f"{label} is not a valid number ({value!r}).",
                    "actual_value": value,
                    "expected_value": "a non-negative number",
                    "evidence": evidence_list_from_fields(field),
                    "recommended_action": "Request a corrected value from the applicant or source document.",
                }
            )
        elif value < 0:
            risks.append(
                {
                    "risk_type": RISK_INVALID_VALUE,
                    "description": f"{label} is negative ({value}), which is not a valid financial value.",
                    "actual_value": value,
                    "expected_value": "a non-negative number",
                    "evidence": evidence_list_from_fields(field),
                    "recommended_action": "Request a corrected value from the applicant or source document.",
                }
            )
        elif must_be_positive and value == 0:
            risks.append(
                {
                    "risk_type": RISK_INVALID_VALUE,
                    "description": f"{label} is zero, which cannot be used to verify this application.",
                    "actual_value": value,
                    "expected_value": "a positive number",
                    "evidence": evidence_list_from_fields(field),
                    "recommended_action": "Request a corrected value from the applicant or source document.",
                }
            )
    return risks


def check_risks(fields: dict, completeness: dict, eligibility_results: list, rules: dict) -> list:
    """
    Returns a list of risk dicts, each with: risk_type, description,
    actual_value, expected_value, evidence, recommended_action.
    """
    risks = []
    risks.extend(_missing_and_unreadable_document_risks(completeness, rules))
    risks.extend(_invalid_value_risks(fields))
    risks.extend(_salary_mismatch_risk(fields, rules))
    risks.extend(_name_inconsistency_risk(fields))
    risks.extend(_emi_inconsistency_risk(fields, rules))
    risks.extend(_tenure_inconsistency_risk(fields, rules))
    risks.extend(_eligibility_failure_risks(eligibility_results))
    return risks
