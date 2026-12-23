"""Tests for src/mock_extractor.py: real values extracted from real documents, with evidence."""

from pathlib import Path

from src import document_reader as dr
from src import mock_extractor as extractor
from src.evidence_manager import verify_supporting_text

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def _fields_for(application_folder: str) -> dict:
    documents = dr.read_application_documents(DATA_DIR / application_folder)
    return extractor.extract_application_fields(documents)


def test_income_extraction_from_salary_slip():
    fields = _fields_for("application_001")
    income = fields["monthly_net_salary"]
    assert income["available"] is True
    assert income["value"] == 45000
    assert income["source_document"] == "salary_slip.pdf"
    assert income["page_number"] == 1
    assert "Net Salary" in income["supporting_text"]
    assert "45000" in income["supporting_text"]


def test_emi_extraction_from_applicant_details():
    fields = _fields_for("application_001")
    assert fields["existing_monthly_emi"]["value"] == 10000
    assert fields["proposed_monthly_emi"]["value"] == 8000
    assert fields["existing_monthly_emi"]["json_path"] == "$.existing_monthly_emi"


def test_employment_tenure_extraction():
    fields = _fields_for("application_005")
    assert fields["employment_tenure_months_declared"]["value"] == 6
    assert fields["employment_tenure_months_salary_slip"]["value"] == 6


def test_bank_salary_credit_extraction():
    fields = _fields_for("application_001")
    credit = fields["bank_salary_credit"]
    assert credit["available"] is True
    assert credit["value"] == 45000
    assert credit["source_document"] == "bank_statement.pdf"


def test_salary_mismatch_values_differ_as_designed():
    fields = _fields_for("application_007")
    assert fields["monthly_net_salary"]["value"] == 45000
    assert fields["bank_salary_credit"]["value"] == 40000


def test_evidence_supporting_text_is_genuine():
    documents = dr.read_application_documents(DATA_DIR / "application_001")
    fields = extractor.extract_application_fields(documents)
    salary_pages = documents["salary_slip.pdf"]["pages"]
    income = fields["monthly_net_salary"]
    assert verify_supporting_text(salary_pages, income["supporting_text"]) is True
    assert verify_supporting_text(salary_pages, "text that was never on this page") is False


def test_missing_mandatory_value_when_salary_slip_absent():
    fields = _fields_for("application_008")
    assert fields["monthly_net_salary"]["available"] is False
    assert fields["monthly_net_salary"]["value"] is None


def test_missing_mandatory_value_when_bank_statement_absent():
    fields = _fields_for("application_006")
    assert fields["bank_salary_credit"]["available"] is False
    assert fields["account_number_bank_statement"]["available"] is False
