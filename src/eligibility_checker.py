"""
eligibility_checker.py

Evaluates the three configurable eligibility rules from
config/eligibility_rules.json:
    1. Minimum monthly income
    2. Maximum EMI-to-income ratio
    3. Minimum employment tenure

All thresholds come from the rules config — nothing is hardcoded here. A
value exactly equal to a threshold passes (equality is not a failure).

A rule is marked "Not evaluated" (never silently passed or failed) whenever
the evidence needed to evaluate it is missing or invalid — for example when
salary_slip.pdf is missing, so there is no document-verified income to check
against the minimum income rule.
"""

from src.evidence_manager import evidence_list_from_fields

RULE_MINIMUM_INCOME = "Minimum monthly income"
RULE_EMI_RATIO = "Maximum EMI-to-income ratio"
RULE_EMPLOYMENT_TENURE = "Minimum employment tenure"

STATUS_PASS = "Pass"
STATUS_FAIL = "Fail"
STATUS_NOT_EVALUATED = "Not evaluated"


def _is_valid_positive_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def _check_minimum_income(income_field: dict, rules: dict) -> dict:
    threshold = rules["minimum_monthly_income"]
    currency = rules.get("currency", "INR")

    if not income_field.get("available"):
        return {
            "rule": RULE_MINIMUM_INCOME,
            "required_value": threshold,
            "actual_value": None,
            "status": STATUS_NOT_EVALUATED,
            "reason": (
                "Verified monthly net income could not be confirmed because "
                "salary_slip.pdf is missing or unreadable."
            ),
            "evidence": [],
        }

    value = income_field["value"]
    if not _is_valid_positive_number(value):
        return {
            "rule": RULE_MINIMUM_INCOME,
            "required_value": threshold,
            "actual_value": value,
            "status": STATUS_NOT_EVALUATED,
            "reason": "The net income read from salary_slip.pdf is zero, negative or invalid.",
            "evidence": evidence_list_from_fields(income_field),
        }

    passed = value >= threshold
    return {
        "rule": RULE_MINIMUM_INCOME,
        "required_value": threshold,
        "actual_value": value,
        "status": STATUS_PASS if passed else STATUS_FAIL,
        "reason": (
            f"Verified monthly net income of {currency} {value} "
            f"{'meets' if passed else 'is below'} the required minimum of {currency} {threshold}."
        ),
        "evidence": evidence_list_from_fields(income_field),
    }


def _check_emi_ratio(income_field: dict, existing_emi_field: dict, proposed_emi_field: dict, rules: dict) -> dict:
    threshold = rules["maximum_emi_to_income_ratio"]

    if not income_field.get("available") or not _is_valid_positive_number(income_field.get("value")):
        return {
            "rule": RULE_EMI_RATIO,
            "required_value": threshold,
            "actual_value": None,
            "status": STATUS_NOT_EVALUATED,
            "reason": "The EMI-to-income ratio could not be computed because verified monthly net income is not available.",
            "evidence": evidence_list_from_fields(income_field),
        }

    existing = existing_emi_field.get("value") if existing_emi_field.get("available") else None
    proposed = proposed_emi_field.get("value") if proposed_emi_field.get("available") else None

    if existing is None or proposed is None:
        return {
            "rule": RULE_EMI_RATIO,
            "required_value": threshold,
            "actual_value": None,
            "status": STATUS_NOT_EVALUATED,
            "reason": "The EMI-to-income ratio could not be computed because the existing or proposed EMI was not declared.",
            "evidence": evidence_list_from_fields(income_field, existing_emi_field, proposed_emi_field),
        }

    if not isinstance(existing, (int, float)) or not isinstance(proposed, (int, float)) or existing < 0 or proposed < 0:
        return {
            "rule": RULE_EMI_RATIO,
            "required_value": threshold,
            "actual_value": None,
            "status": STATUS_NOT_EVALUATED,
            "reason": "The EMI-to-income ratio could not be computed because the declared EMI values are invalid (negative or non-numeric).",
            "evidence": evidence_list_from_fields(income_field, existing_emi_field, proposed_emi_field),
        }

    income = income_field["value"]
    total_emi = existing + proposed
    ratio = round((total_emi / income) * 100, 2)
    passed = ratio <= threshold

    return {
        "rule": RULE_EMI_RATIO,
        "required_value": threshold,
        "actual_value": ratio,
        "status": STATUS_PASS if passed else STATUS_FAIL,
        "reason": (
            f"Total monthly EMI of {total_emi} against verified income of {income} gives a ratio of "
            f"{ratio}%, which {'is within' if passed else 'exceeds'} the maximum allowed {threshold}%."
        ),
        "evidence": evidence_list_from_fields(income_field, existing_emi_field, proposed_emi_field),
    }


def _check_employment_tenure(tenure_field: dict, rules: dict) -> dict:
    threshold = rules["minimum_employment_tenure_months"]

    if not tenure_field.get("available"):
        return {
            "rule": RULE_EMPLOYMENT_TENURE,
            "required_value": threshold,
            "actual_value": None,
            "status": STATUS_NOT_EVALUATED,
            "reason": "Employment tenure was not declared in applicant_details.json.",
            "evidence": [],
        }

    value = tenure_field["value"]
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
        return {
            "rule": RULE_EMPLOYMENT_TENURE,
            "required_value": threshold,
            "actual_value": value,
            "status": STATUS_NOT_EVALUATED,
            "reason": "The declared employment tenure value is invalid (negative or non-numeric).",
            "evidence": evidence_list_from_fields(tenure_field),
        }

    passed = value >= threshold
    return {
        "rule": RULE_EMPLOYMENT_TENURE,
        "required_value": threshold,
        "actual_value": value,
        "status": STATUS_PASS if passed else STATUS_FAIL,
        "reason": (
            f"Declared employment tenure of {value} months "
            f"{'meets' if passed else 'is below'} the required minimum of {threshold} months."
        ),
        "evidence": evidence_list_from_fields(tenure_field),
    }


def check_eligibility(fields: dict, rules: dict) -> list:
    """
    fields: output of mock_extractor.extract_application_fields()
    rules: the parsed eligibility_rules.json config

    Returns a list of 3 rule-result dicts (see the _check_* helpers above
    for the exact shape). Every configured rule is always evaluated and
    returned, even when the overall application will be referred.
    """
    income_field = fields.get("monthly_net_salary", {})
    existing_emi_field = fields.get("existing_monthly_emi", {})
    proposed_emi_field = fields.get("proposed_monthly_emi", {})
    tenure_field = fields.get("employment_tenure_months_declared", {})

    return [
        _check_minimum_income(income_field, rules),
        _check_emi_ratio(income_field, existing_emi_field, proposed_emi_field, rules),
        _check_employment_tenure(tenure_field, rules),
    ]
