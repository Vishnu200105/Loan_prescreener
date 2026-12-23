"""
Tests for src/ai_validator.py — the layer that decides whether anything the
model said may be used.

These are the tests that matter most: they prove the application rejects a
reply that is schema-perfect but factually wrong. A hallucinated amount with
a hallucinated citation must never reach the rule engine.
"""

from pathlib import Path

import pytest

from src import ai_validator, document_reader
from src.ai_validator import AIResponseValidationError, validate_extraction_response

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


@pytest.fixture
def documents():
    return document_reader.read_application_documents(DATA_DIR / "application_001")


def _null_field():
    return {"value": None, "source_document": None, "page_number": None,
            "json_path": None, "supporting_text": None}


def _pdf_field(value, document, page, text):
    return {"value": value, "source_document": document, "page_number": page,
            "json_path": None, "supporting_text": text}


def _json_field(value, path, document="applicant_details.json"):
    return {"value": value, "source_document": document, "page_number": None,
            "json_path": path, "supporting_text": None}


def _minimal_response(**overrides):
    """A schema-complete response with every field null, then the overrides applied."""
    from src.response_schema import RESPONSE_FIELD_TO_PIPELINE_FIELD

    response = {name: _null_field() for name in RESPONSE_FIELD_TO_PIPELINE_FIELD}
    response.update({
        "missing_mandatory_fields": [],
        "observed_discrepancies": [],
        "unreadable_or_ambiguous_sections": [],
    })
    response.update(overrides)
    return response


# --- whitespace normalisation ------------------------------------------

def test_whitespace_is_normalised_but_characters_are_not_changed():
    assert ai_validator.normalize_whitespace("Net   Salary:\n  INR 45000 ") == "Net Salary: INR 45000"
    assert ai_validator.normalize_whitespace("") == ""
    assert ai_validator.normalize_whitespace(None) == ""


# --- JSON path resolution -------------------------------------------------

def test_json_path_resolves_a_real_field():
    found, value = ai_validator.resolve_json_path({"declared_monthly_income": 45000},
                                                  "$.declared_monthly_income")
    assert found is True
    assert value == 45000


def test_json_path_rejects_an_unknown_field():
    found, _ = ai_validator.resolve_json_path({"a": 1}, "$.not_a_field")
    assert found is False


def test_json_path_rejects_a_malformed_path():
    for path in ("declared_monthly_income", "$.a.b", "$.a[0]", "", None):
        found, _ = ai_validator.resolve_json_path({"a": 1}, path)
        assert found is False


# --- citation validation: the accept path ---------------------------------

def test_a_genuine_pdf_citation_is_accepted(documents):
    verified, note = ai_validator.validate_citation(
        "monthly_net_salary",
        _pdf_field(45000, "salary_slip.pdf", 1, "Net Salary: INR 45000"),
        documents,
    )
    assert verified is True
    assert "page 1 of salary_slip.pdf" in note


def test_a_pdf_citation_with_different_spacing_is_still_accepted(documents):
    verified, _ = ai_validator.validate_citation(
        "monthly_net_salary",
        _pdf_field(45000, "salary_slip.pdf", 1, "Net   Salary:\n INR 45000"),
        documents,
    )
    assert verified is True


def test_a_genuine_json_citation_is_accepted(documents):
    verified, note = ai_validator.validate_citation(
        "existing_monthly_emi",
        _json_field(10000, "$.existing_monthly_emi"),
        documents,
    )
    assert verified is True
    assert "$.existing_monthly_emi" in note


# --- citation validation: the reject paths --------------------------------

def test_a_fabricated_quote_is_rejected(documents):
    verified, note = ai_validator.validate_citation(
        "monthly_net_salary",
        _pdf_field(90000, "salary_slip.pdf", 1, "Net Salary: INR 90000"),
        documents,
    )
    assert verified is False
    assert "does not appear on page 1" in note


def test_a_real_quote_supporting_a_different_number_is_rejected(documents):
    """
    The nastiest failure mode: a genuine quote attached to an invented value.
    The quote check alone would pass, so the value must be checked against the
    quote as well.
    """
    verified, note = ai_validator.validate_citation(
        "monthly_net_salary",
        _pdf_field(90000, "salary_slip.pdf", 1, "Net Salary: INR 45000"),
        documents,
    )
    assert verified is False
    assert "does not appear in the quoted supporting text" in note


def test_a_nonexistent_page_is_rejected(documents):
    verified, note = ai_validator.validate_citation(
        "monthly_net_salary",
        _pdf_field(45000, "salary_slip.pdf", 7, "Net Salary: INR 45000"),
        documents,
    )
    assert verified is False
    assert "has 1 page(s)" in note


def test_a_document_outside_the_inventory_is_rejected(documents):
    verified, note = ai_validator.validate_citation(
        "monthly_net_salary",
        {"value": 45000, "source_document": "form16.pdf", "page_number": 1,
         "json_path": None, "supporting_text": "Net Salary: INR 45000"},
        documents,
    )
    assert verified is False
    assert "not one of this application's documents" in note


def test_a_missing_document_cannot_be_cited():
    documents = document_reader.read_application_documents(DATA_DIR / "application_006")
    verified, note = ai_validator.validate_citation(
        "bank_salary_credit",
        _pdf_field(35000, "bank_statement.pdf", 1, "Credit: INR 35000"),
        documents,
    )
    assert verified is False
    assert "'missing'" in note


def test_a_pdf_value_without_a_page_number_is_rejected(documents):
    verified, note = ai_validator.validate_citation(
        "monthly_net_salary",
        {"value": 45000, "source_document": "salary_slip.pdf", "page_number": None,
         "json_path": None, "supporting_text": "Net Salary: INR 45000"},
        documents,
    )
    assert verified is False
    assert "must include the page number" in note


def test_a_pdf_value_without_a_quote_is_rejected(documents):
    verified, note = ai_validator.validate_citation(
        "monthly_net_salary",
        _pdf_field(45000, "salary_slip.pdf", 1, None),
        documents,
    )
    assert verified is False
    assert "must quote the supporting line" in note


def test_a_json_value_with_a_mismatched_source_is_rejected(documents):
    verified, note = ai_validator.validate_citation(
        "existing_monthly_emi",
        _json_field(99999, "$.existing_monthly_emi"),
        documents,
    )
    assert verified is False
    assert "does not match" in note


def test_a_value_with_no_source_document_is_rejected(documents):
    verified, note = ai_validator.validate_citation(
        "monthly_net_salary",
        {"value": 45000, "source_document": None, "page_number": None,
         "json_path": None, "supporting_text": None},
        documents,
    )
    assert verified is False
    assert "without naming a source document" in note


# --- whole-response validation --------------------------------------------

def test_a_reply_that_is_not_the_right_shape_is_rejected_entirely(documents):
    with pytest.raises(AIResponseValidationError):
        validate_extraction_response({"something": "else"}, documents)


def test_a_reply_with_a_wrong_data_type_is_rejected(documents):
    response = _minimal_response(
        monthly_net_salary=_pdf_field("forty five thousand", "salary_slip.pdf", 1,
                                      "Net Salary: INR 45000")
    )
    with pytest.raises(AIResponseValidationError):
        validate_extraction_response(response, documents)


def test_verified_values_reach_the_pipeline_in_the_standard_field_shape(documents):
    response = _minimal_response(
        monthly_net_salary=_pdf_field(45000, "salary_slip.pdf", 1, "Net Salary: INR 45000"),
        existing_monthly_emi=_json_field(10000, "$.existing_monthly_emi"),
    )
    validated = validate_extraction_response(response, documents)
    income = validated["fields"]["monthly_net_salary"]

    assert income["available"] is True
    assert income["verified"] is True
    assert income["value"] == 45000                 # int, not 45000.0
    assert income["source_document"] == "salary_slip.pdf"
    assert income["page_number"] == 1
    assert income["supporting_text"] == "Net Salary: INR 45000"
    assert set(income) >= {"value", "available", "source_document", "page_number",
                           "json_path", "supporting_text"}


def test_a_hallucinated_value_is_withheld_not_used(documents):
    response = _minimal_response(
        monthly_net_salary=_pdf_field(90000, "salary_slip.pdf", 1, "Net Salary: INR 90000")
    )
    validated = validate_extraction_response(response, documents)
    income = validated["fields"]["monthly_net_salary"]

    assert income["available"] is False
    assert income["value"] is None
    assert income["verified"] is False
    assert "Citation could not be verified" in income["verification_note"]
    assert validated["validation_summary"]["rejected_fields"] == 1
    assert any(i["severity"] == "blocking" for i in validated["validation_issues"])


def test_an_implausible_number_is_rejected_before_the_citation_is_even_checked(documents):
    response = _minimal_response(
        monthly_net_salary=_pdf_field(45_000_000, "salary_slip.pdf", 1,
                                      "Net Salary: INR 45000")
    )
    validated = validate_extraction_response(response, documents)
    income = validated["fields"]["monthly_net_salary"]
    assert income["available"] is False
    assert "outside the plausible range" in income["verification_note"]


def test_a_null_value_is_reported_as_not_found_not_as_an_error(documents):
    validated = validate_extraction_response(_minimal_response(), documents)
    income = validated["fields"]["monthly_net_salary"]
    assert income["available"] is False
    assert income["verified"] is False
    assert "did not find this value" in income["verification_note"]
    assert validated["validation_summary"]["rejected_fields"] == 0
    assert validated["validation_summary"]["null_fields"] > 0


def test_every_pipeline_field_is_always_returned(documents):
    # The AI's 11 PDF fields plus the 11 applicant-form fields Python reads.
    from src.response_schema import ALL_PIPELINE_FIELDS

    validated = validate_extraction_response(_minimal_response(), documents)
    assert set(validated["fields"]) == set(ALL_PIPELINE_FIELDS)
    assert len(ALL_PIPELINE_FIELDS) == 22


def test_model_reported_missing_fields_are_passed_through(documents):
    response = _minimal_response(missing_mandatory_fields=["employer_name"])
    validated = validate_extraction_response(response, documents)
    assert validated["model_reported_missing_fields"] == ["employer_name"]


def test_an_observation_with_a_real_quote_is_marked_quote_verified(documents):
    response = _minimal_response(observed_discrepancies=[{
        "discrepancy_type": "Salary inconsistency",
        "description": "The figures appear to differ.",
        "source_documents": ["salary_slip.pdf"],
        "supporting_text": "Net Salary: INR 45000",
    }])
    validated = validate_extraction_response(response, documents)
    observation = validated["observed_discrepancies"][0]
    assert observation["quote_verified"] is True
    assert observation["requires_human_verification"] is True


def test_an_observation_with_a_fabricated_quote_is_marked_unverified(documents):
    response = _minimal_response(observed_discrepancies=[{
        "discrepancy_type": "Salary inconsistency",
        "description": "Something that was never written down.",
        "source_documents": ["salary_slip.pdf"],
        "supporting_text": "Secret Bonus: INR 999999",
    }])
    validated = validate_extraction_response(response, documents)
    observation = validated["observed_discrepancies"][0]
    assert observation["quote_verified"] is False
    assert any(i["severity"] == "advisory" for i in validated["validation_issues"])


def test_every_observation_always_requires_human_verification(documents):
    response = _minimal_response(observed_discrepancies=[{
        "discrepancy_type": "Anything",
        "description": "Anything at all.",
        "source_documents": [],
        "supporting_text": None,
    }])
    validated = validate_extraction_response(response, documents)
    assert validated["observed_discrepancies"][0]["requires_human_verification"] is True


# --- totals built from several lines -------------------------------------

def _statement(text):
    return {"bank_statement.pdf": {"status": "available", "pages": [
        {"page_number": 1, "text": text}]}}


TWO_LOANS = ("05-12-2026 LOAN EMI SUNRISE FINANCE LTD 2,000 66,400\n"
             "06-12-2026 LOAN EMI PINNACLE CREDIT CO 16,000 50,400\n"
             "12-12-2026 UPI/Grocery Mart 3,200 47,200")


def _repayment(value, quote):
    return {"value": value, "source_document": "bank_statement.pdf", "page_number": 1,
            "supporting_text": quote}


def test_a_total_of_two_repayments_is_verified_line_by_line():
    quote = ("05-12-2026 LOAN EMI SUNRISE FINANCE LTD 2,000 66,400 || "
             "06-12-2026 LOAN EMI PINNACLE CREDIT CO 16,000 50,400")
    verified, note = ai_validator.validate_citation(
        "bank_recurring_loan_repayment_total", _repayment(18000, quote), _statement(TWO_LOANS))
    assert verified, note
    assert "sum of 2 quoted lines" in note


def test_a_total_that_is_not_the_sum_of_the_quoted_lines_is_rejected():
    quote = ("05-12-2026 LOAN EMI SUNRISE FINANCE LTD 2,000 66,400 || "
             "06-12-2026 LOAN EMI PINNACLE CREDIT CO 16,000 50,400")
    verified, note = ai_validator.validate_citation(
        "bank_recurring_loan_repayment_total", _repayment(25000, quote), _statement(TWO_LOANS))
    assert not verified
    assert "not the sum" in note


def test_an_invented_line_in_a_total_is_rejected():
    quote = ("05-12-2026 LOAN EMI SUNRISE FINANCE LTD 2,000 66,400 || "
             "07-12-2026 LOAN EMI MADE UP LENDER 16,000 50,400")
    verified, note = ai_validator.validate_citation(
        "bank_recurring_loan_repayment_total", _repayment(18000, quote), _statement(TWO_LOANS))
    assert not verified
    assert "does not appear" in note


def test_only_summable_fields_may_quote_several_lines():
    quote = "05-12-2026 LOAN EMI SUNRISE FINANCE LTD 2,000 66,400 || 06-12-2026 LOAN EMI PINNACLE CREDIT CO 16,000 50,400"
    verified, _note = ai_validator.validate_citation(
        "bank_salary_credit", _repayment(18000, quote), _statement(TWO_LOANS))
    assert not verified
