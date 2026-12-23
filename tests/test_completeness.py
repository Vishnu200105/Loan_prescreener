"""Tests for src/completeness_checker.py."""

from pathlib import Path

from src import completeness_checker as cc
from src import document_reader as dr
from src import screening_service

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
RULES = screening_service.load_rules()


def test_complete_application():
    documents = dr.read_application_documents(DATA_DIR / "application_001")
    result = cc.check_completeness(documents, RULES)
    assert result["document_status"] == "Complete"
    assert result["missing_documents"] == []
    assert result["available_documents"] == 3


def test_missing_bank_statement():
    documents = dr.read_application_documents(DATA_DIR / "application_006")
    result = cc.check_completeness(documents, RULES)
    assert result["document_status"] == "Incomplete"
    assert result["missing_documents"] == ["bank_statement.pdf"]


def test_missing_salary_slip():
    documents = dr.read_application_documents(DATA_DIR / "application_008")
    result = cc.check_completeness(documents, RULES)
    assert result["document_status"] == "Incomplete"
    assert result["missing_documents"] == ["salary_slip.pdf"]


def test_missing_mandatory_field_detected():
    documents = dr.read_application_documents(DATA_DIR / "application_001")
    # Simulate a document that is present and readable but missing a mandatory field.
    documents["applicant_details.json"]["data"] = dict(documents["applicant_details.json"]["data"])
    del documents["applicant_details.json"]["data"]["employer_name"]

    result = cc.check_completeness(documents, RULES)
    assert "employer_name" in result["missing_fields"]
    assert result["document_status"] == "Incomplete"


def test_invalid_field_type_detected():
    documents = dr.read_application_documents(DATA_DIR / "application_001")
    documents["applicant_details.json"]["data"] = dict(documents["applicant_details.json"]["data"])
    documents["applicant_details.json"]["data"]["declared_monthly_income"] = "forty five thousand"

    result = cc.check_completeness(documents, RULES)
    assert "declared_monthly_income" in result["missing_fields"]


def test_unreadable_document_counted_separately(tmp_path):
    documents = dr.read_application_documents(DATA_DIR / "application_001")
    documents["bank_statement.pdf"] = {
        "document": "bank_statement.pdf",
        "status": dr.STATUS_UNREADABLE,
        "error": "simulated corruption",
        "pages": [],
    }
    result = cc.check_completeness(documents, RULES)
    assert result["document_status"] == "Incomplete"
    assert result["unreadable_documents"][0]["document"] == "bank_statement.pdf"
    assert result["missing_documents"] == []  # unreadable, not missing
