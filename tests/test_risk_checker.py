"""Tests for src/risk_checker.py."""

from pathlib import Path

import pytest

from src import document_reader as dr
from src import mock_extractor as extractor
from src import completeness_checker as cc
from src import eligibility_checker as ec
from src import risk_checker as rc
from src import screening_service

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
RULES = screening_service.load_rules()


def _pipeline(application_folder: str):
    documents = dr.read_application_documents(DATA_DIR / application_folder)
    fields = extractor.extract_application_fields(documents)
    completeness = cc.check_completeness(documents, RULES)
    eligibility = ec.check_eligibility(fields, RULES)
    return fields, completeness, eligibility


def test_salary_mismatch_detected():
    fields, completeness, eligibility = _pipeline("application_007")
    risks = rc.check_risks(fields, completeness, eligibility, RULES)
    mismatch_risks = [r for r in risks if r["risk_type"] == rc.RISK_SALARY_MISMATCH]
    assert len(mismatch_risks) == 1
    assert mismatch_risks[0]["actual_value"] == 40000
    assert mismatch_risks[0]["expected_value"] == 45000


def test_missing_bank_statement_is_a_risk():
    fields, completeness, eligibility = _pipeline("application_006")
    risks = rc.check_risks(fields, completeness, eligibility, RULES)
    missing_risks = [r for r in risks if r["risk_type"] == rc.RISK_MISSING_DOCUMENT]
    assert any(r["expected_value"] == "bank_statement.pdf" for r in missing_risks)


def test_missing_salary_slip_is_a_risk():
    fields, completeness, eligibility = _pipeline("application_008")
    risks = rc.check_risks(fields, completeness, eligibility, RULES)
    missing_risks = [r for r in risks if r["risk_type"] == rc.RISK_MISSING_DOCUMENT]
    assert any(r["expected_value"] == "salary_slip.pdf" for r in missing_risks)


def test_no_risks_for_clean_application():
    fields, completeness, eligibility = _pipeline("application_001")
    risks = rc.check_risks(fields, completeness, eligibility, RULES)
    assert risks == []


def test_name_inconsistency_detected():
    fields, completeness, eligibility = _pipeline("application_001")
    fields = dict(fields)
    fields["applicant_name_bank_statement"] = {
        "value": "Someone Else",
        "available": True,
        "source_document": "bank_statement.pdf",
        "page_number": 1,
        "json_path": None,
        "supporting_text": "Account Holder Name: Someone Else",
    }
    risks = rc.check_risks(fields, completeness, eligibility, RULES)
    name_risks = [r for r in risks if r["risk_type"] == rc.RISK_NAME_INCONSISTENCY]
    assert len(name_risks) == 1


def test_invalid_negative_emi_is_a_risk():
    fields, completeness, eligibility = _pipeline("application_001")
    fields = dict(fields)
    fields["existing_monthly_emi"] = {
        "value": -5000,
        "available": True,
        "source_document": "applicant_details.json",
        "page_number": None,
        "json_path": "$.existing_monthly_emi",
        "supporting_text": None,
    }
    risks = rc.check_risks(fields, completeness, eligibility, RULES)
    invalid_risks = [r for r in risks if r["risk_type"] == rc.RISK_INVALID_VALUE]
    assert any(r["actual_value"] == -5000 for r in invalid_risks)


def test_every_risk_has_recommended_action_and_description():
    fields, completeness, eligibility = _pipeline("application_007")
    risks = rc.check_risks(fields, completeness, eligibility, RULES)
    assert risks, "application_007 should surface at least one risk"
    for risk in risks:
        assert risk["description"]
        assert risk["recommended_action"]


def test_every_risk_cites_a_document():
    # "Every flag cites its document": even a missing-field risk must point at
    # the form and the key that was looked for.
    completeness = {"missing_documents": [], "unreadable_documents": [],
                    "missing_fields": ["employer_name"]}
    fields, _completeness, eligibility = _pipeline("application_001")
    risks = rc.check_risks(fields, completeness, eligibility, RULES)
    missing = [r for r in risks if r["risk_type"] == rc.RISK_MISSING_FIELD]
    assert len(missing) == 1
    assert missing[0]["evidence"] == [{
        "document": "applicant_details.json", "status": "field_missing",
        "json_path": "$.employer_name",
        "note": "applicant_details.json has no valid value at $.employer_name, "
                "which the completeness check requires.",
    }]
    for risk in risks:
        assert any(item.get("document") for item in risk["evidence"]), risk["risk_type"]


# --- cross-document consistency checks (SKILL.md Section 8) -----------------

def _field(value, document, page=1, path=None, quote=None):
    return {"value": value, "available": value is not None, "source_document": document,
            "page_number": None if path else page, "json_path": path, "supporting_text": quote}


def _risk_types(fields):
    no_gaps = {"missing_documents": [], "unreadable_documents": [], "missing_fields": []}
    return [r["risk_type"] for r in rc.check_risks(fields, no_gaps, [], RULES)]


def _emi_fields(declared, on_statement):
    return {
        "existing_monthly_emi": _field(declared, "applicant_details.json", path="$.existing_monthly_emi"),
        "bank_recurring_loan_repayment_total": _field(
            on_statement, "bank_statement.pdf", quote="LOAN EMI SUNRISE FINANCE 2,000 || LOAN EMI PINNACLE 16,000"),
    }


def test_undeclared_loan_repayments_are_an_inconsistency():
    risks = rc.check_risks(_emi_fields(2000, 18000),
                           {"missing_documents": [], "unreadable_documents": [], "missing_fields": []}, [], RULES)
    emi = [r for r in risks if r["risk_type"] == rc.RISK_EMI_INCONSISTENCY]
    assert len(emi) == 1
    assert emi[0]["actual_value"] == 18000 and emi[0]["expected_value"] == 2000
    assert {e["document"] for e in emi[0]["evidence"]} == {"applicant_details.json", "bank_statement.pdf"}


def test_statement_repayments_equal_to_or_below_the_declared_emi_are_fine():
    assert rc.RISK_EMI_INCONSISTENCY not in _risk_types(_emi_fields(10000, 10000))
    # Less on the statement: another loan may be paid from another account.
    assert rc.RISK_EMI_INCONSISTENCY not in _risk_types(_emi_fields(10000, 4000))


def test_no_repayments_found_on_the_statement_is_not_an_emi_inconsistency():
    assert rc.RISK_EMI_INCONSISTENCY not in _risk_types(_emi_fields(10000, None))


def test_the_emi_tolerance_comes_from_the_rules():
    rules = dict(RULES, emi_mismatch_tolerance_inr=500)
    no_gaps = {"missing_documents": [], "unreadable_documents": [], "missing_fields": []}
    risk_types = [r["risk_type"] for r in rc.check_risks(_emi_fields(10000, 10400), no_gaps, [], rules)]
    assert rc.RISK_EMI_INCONSISTENCY not in risk_types


def _tenure_fields(declared, on_slip):
    return {
        "employment_tenure_months_declared": _field(declared, "applicant_details.json",
                                                    path="$.employment_tenure_months"),
        "employment_tenure_months_salary_slip": _field(on_slip, "salary_slip.pdf",
                                                       quote=f"Length of service: {on_slip} months"),
    }


def test_overstated_tenure_is_an_inconsistency():
    assert rc.RISK_TENURE_INCONSISTENCY in _risk_types(_tenure_fields(36, 7))


def test_a_slip_showing_equal_or_longer_tenure_is_fine():
    assert rc.RISK_TENURE_INCONSISTENCY not in _risk_types(_tenure_fields(24, 24))
    assert rc.RISK_TENURE_INCONSISTENCY not in _risk_types(_tenure_fields(24, 30))
    assert rc.RISK_TENURE_INCONSISTENCY not in _risk_types(_tenure_fields(24, None))


def test_inconsistencies_force_refer():
    from src import screening_service as ss

    complete = {"document_status": "Complete", "missing_documents": [],
                "unreadable_documents": [], "missing_fields": []}
    passing = [{"rule": "Minimum monthly income", "status": "Pass"}]
    for fields in (_emi_fields(2000, 18000), _tenure_fields(36, 7)):
        risks = rc.check_risks(fields, complete, passing, RULES)
        flag, _reason = ss._determine_overall_flag(complete, passing, risks, [])
        assert flag == "Refer"


@pytest.mark.parametrize("a, b", [
    ("Mr. Arjun Nair", "Arjun Nair"),
    ("MR ARJUN NAIR", "arjun nair"),
    ("Smt. Lakshmi  Pillai", "Lakshmi Pillai"),
    ("Dr Kavya Iyer", "Ms. Kavya Iyer"),
])
def test_titles_case_and_full_stops_are_ignored_in_names(a, b):
    assert rc._normalize_name(a) == rc._normalize_name(b)


@pytest.mark.parametrize("a, b", [
    ("Rohan Mehta", "Rohit Mehra"),
    ("Arjun Nair", "Arjun Nairr"),
    ("Mr. Arjun Nair", "Arjun Kumar Nair"),
])
def test_real_name_differences_still_count(a, b):
    assert rc._normalize_name(a) != rc._normalize_name(b)
