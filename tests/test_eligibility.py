"""Tests for src/eligibility_checker.py, including threshold boundary and invalid-value handling."""

from src import eligibility_checker as ec

RULES = {
    "minimum_monthly_income": 25000,
    "maximum_emi_to_income_ratio": 50,
    "minimum_employment_tenure_months": 12,
}


def _field(value, available=True, source="salary_slip.pdf", page=1, text=None, json_path=None):
    return {
        "value": value,
        "available": available,
        "source_document": source,
        "page_number": page if json_path is None else None,
        "json_path": json_path,
        "supporting_text": text or f"value: {value}",
    }


def _fields(income=None, existing_emi=None, proposed_emi=None, tenure=None):
    return {
        "monthly_net_salary": _field(income) if income is not None else _field(None, available=False),
        "existing_monthly_emi": _field(existing_emi, json_path="$.existing_monthly_emi") if existing_emi is not None else _field(None, available=False),
        "proposed_monthly_emi": _field(proposed_emi, json_path="$.proposed_monthly_emi") if proposed_emi is not None else _field(None, available=False),
        "employment_tenure_months_declared": _field(tenure, json_path="$.employment_tenure_months") if tenure is not None else _field(None, available=False),
    }


def _rule(results, name):
    return next(r for r in results if r["rule"] == name)


def test_income_exactly_at_threshold_passes():
    fields = _fields(income=25000, existing_emi=0, proposed_emi=0, tenure=12)
    results = ec.check_eligibility(fields, RULES)
    assert _rule(results, ec.RULE_MINIMUM_INCOME)["status"] == "Pass"


def test_income_below_threshold_fails():
    fields = _fields(income=24999, existing_emi=0, proposed_emi=0, tenure=12)
    results = ec.check_eligibility(fields, RULES)
    assert _rule(results, ec.RULE_MINIMUM_INCOME)["status"] == "Fail"


def test_emi_ratio_exactly_at_threshold_passes():
    # total EMI 25000 / income 50000 = 50%
    fields = _fields(income=50000, existing_emi=15000, proposed_emi=10000, tenure=12)
    results = ec.check_eligibility(fields, RULES)
    rule = _rule(results, ec.RULE_EMI_RATIO)
    assert rule["actual_value"] == 50.0
    assert rule["status"] == "Pass"


def test_emi_ratio_above_threshold_fails():
    fields = _fields(income=50000, existing_emi=20000, proposed_emi=10000, tenure=12)
    results = ec.check_eligibility(fields, RULES)
    assert _rule(results, ec.RULE_EMI_RATIO)["status"] == "Fail"


def test_tenure_exactly_at_threshold_passes():
    fields = _fields(income=50000, existing_emi=0, proposed_emi=0, tenure=12)
    results = ec.check_eligibility(fields, RULES)
    assert _rule(results, ec.RULE_EMPLOYMENT_TENURE)["status"] == "Pass"


def test_tenure_below_threshold_fails():
    fields = _fields(income=50000, existing_emi=0, proposed_emi=0, tenure=11)
    results = ec.check_eligibility(fields, RULES)
    assert _rule(results, ec.RULE_EMPLOYMENT_TENURE)["status"] == "Fail"


def test_zero_income_is_not_evaluated_not_passed():
    fields = _fields(income=0, existing_emi=0, proposed_emi=0, tenure=12)
    results = ec.check_eligibility(fields, RULES)
    assert _rule(results, ec.RULE_MINIMUM_INCOME)["status"] == "Not evaluated"


def test_negative_income_is_not_evaluated():
    fields = _fields(income=-5000, existing_emi=0, proposed_emi=0, tenure=12)
    results = ec.check_eligibility(fields, RULES)
    assert _rule(results, ec.RULE_MINIMUM_INCOME)["status"] == "Not evaluated"


def test_missing_income_field_is_not_evaluated_for_income_and_ratio():
    fields = _fields(income=None, existing_emi=5000, proposed_emi=5000, tenure=12)
    results = ec.check_eligibility(fields, RULES)
    assert _rule(results, ec.RULE_MINIMUM_INCOME)["status"] == "Not evaluated"
    assert _rule(results, ec.RULE_EMI_RATIO)["status"] == "Not evaluated"


def test_missing_emi_fields_are_not_evaluated():
    fields = _fields(income=50000, existing_emi=None, proposed_emi=None, tenure=12)
    results = ec.check_eligibility(fields, RULES)
    assert _rule(results, ec.RULE_EMI_RATIO)["status"] == "Not evaluated"


def test_negative_emi_is_not_evaluated():
    fields = _fields(income=50000, existing_emi=-1000, proposed_emi=5000, tenure=12)
    results = ec.check_eligibility(fields, RULES)
    assert _rule(results, ec.RULE_EMI_RATIO)["status"] == "Not evaluated"


def test_missing_tenure_is_not_evaluated():
    fields = _fields(income=50000, existing_emi=0, proposed_emi=0, tenure=None)
    results = ec.check_eligibility(fields, RULES)
    assert _rule(results, ec.RULE_EMPLOYMENT_TENURE)["status"] == "Not evaluated"


def test_negative_tenure_is_not_evaluated():
    fields = _fields(income=50000, existing_emi=0, proposed_emi=0, tenure=-3)
    results = ec.check_eligibility(fields, RULES)
    assert _rule(results, ec.RULE_EMPLOYMENT_TENURE)["status"] == "Not evaluated"
