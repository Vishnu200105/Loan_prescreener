"""
Tests for src/ai_summary_generator.py — the guards on AI-written prose.

The summary is the place where an invented number would be most convincing
and most damaging, so these tests focus on the two mechanical guards:
no new figures, and no changed screening outcome.
"""

from pathlib import Path

import pytest

from src import ai_summary_generator, screening_service
from src.ai_summary_generator import (
    build_template_summary,
    build_validated_facts,
    validate_generated_summary,
)

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


@pytest.fixture
def eligible_result():
    return screening_service.screen_application(DATA_DIR / "application_001")


@pytest.fixture
def refer_result():
    return screening_service.screen_application(DATA_DIR / "application_007")


def _sections(**overrides):
    base = {
        "screening_flag_restated": "Eligible",
        "financial_overview": "Verified monthly net income is INR 45000.",
        "eligibility_assessment": "All three configured rules passed.",
        "key_risks": "No risks were identified.",
        "document_completeness": "All required documents were available.",
        "evidence_references": "Income was read from salary_slip.pdf.",
        "recommended_human_review_action": "A credit officer should review the source documents. "
                                           "Screening flag: Eligible.",
    }
    base.update(overrides)
    return base


# --- what the writer is allowed to see ----------------------------------

def test_validated_facts_contain_only_verified_values(eligible_result):
    facts = build_validated_facts(eligible_result)
    assert facts["verified_monthly_net_income"] == 45000
    assert facts["overall_screening_flag"] == "Eligible"
    assert "fields" not in facts          # no raw extraction output
    assert "ai_metadata" not in facts     # no provider internals


def test_an_unavailable_value_is_passed_as_not_available_not_as_zero():
    result = screening_service.screen_application(DATA_DIR / "application_008")
    facts = build_validated_facts(result)
    assert facts["verified_monthly_net_income"] == "Not available"


def test_validated_facts_state_that_python_decided_the_flag(eligible_result):
    facts = build_validated_facts(eligible_result)
    assert "Python rule engine" in facts["decision_authority"]
    assert "not a credit decision" in facts["decision_authority"]


# --- guard 1: no invented figures ---------------------------------------

def test_a_summary_that_restates_supplied_figures_passes(eligible_result):
    facts = build_validated_facts(eligible_result)
    assert validate_generated_summary(_sections(), facts, "Eligible") == []


def test_a_summary_containing_an_invented_figure_is_rejected(eligible_result):
    facts = build_validated_facts(eligible_result)
    problems = validate_generated_summary(
        _sections(financial_overview="Verified monthly net income is INR 72500."),
        facts, "Eligible",
    )
    assert any("not in the validated screening result" in p for p in problems)
    assert any("72500" in p for p in problems)


def test_a_reformatted_figure_is_accepted(eligible_result):
    """'45,000' and '45000' are the same number — formatting may change, value may not."""
    facts = build_validated_facts(eligible_result)
    problems = validate_generated_summary(
        _sections(financial_overview="Verified monthly net income is INR 45,000."),
        facts, "Eligible",
    )
    assert problems == []


# --- guard 2: the outcome cannot be changed ------------------------------

def test_a_summary_that_restates_the_wrong_flag_is_rejected(refer_result):
    facts = build_validated_facts(refer_result)
    problems = validate_generated_summary(
        _sections(
            screening_flag_restated="Eligible",
            key_risks="The salary figures differ.",
            recommended_human_review_action="A credit officer should verify the salary figures.",
        ),
        facts, "Refer",
    )
    assert any("may not change the screening status" in p for p in problems)
    assert any("restated the screening flag as 'Eligible'" in p for p in problems)


def test_a_summary_whose_prose_names_a_different_flag_is_rejected(refer_result):
    facts = build_validated_facts(refer_result)
    problems = validate_generated_summary(
        _sections(
            screening_flag_restated="Refer",
            key_risks="The salary figures differ.",
            recommended_human_review_action="On balance this application looks Eligible.",
        ),
        facts, "Refer",
    )
    assert any("may not change the screening status" in p for p in problems)


def test_a_summary_that_omits_the_flag_is_rejected(eligible_result):
    facts = build_validated_facts(eligible_result)
    problems = validate_generated_summary(
        _sections(screening_flag_restated="   "), facts, "Eligible"
    )
    assert any("did not restate the determined screening flag" in p for p in problems)


def test_prose_need_not_repeat_the_flag_when_the_field_is_correct(eligible_result):
    """
    A good summary that simply does not repeat the word "Eligible" in its prose
    must be accepted — the flag is carried structurally, in its own field.
    This is the exact case that wrongly failed against the live API.
    """
    facts = build_validated_facts(eligible_result)
    problems = validate_generated_summary(
        _sections(recommended_human_review_action="A credit officer should review the "
                                                  "source documents before any decision."),
        facts, "Eligible",
    )
    assert problems == []


def test_not_eligible_is_not_mistaken_for_eligible():
    """'Eligible' is a substring of 'Not eligible' — the check must not trip on that."""
    result = screening_service.screen_application(DATA_DIR / "application_003")
    facts = build_validated_facts(result)
    problems = validate_generated_summary(
        _sections(
            screening_flag_restated="Not eligible",
            financial_overview="Verified monthly net income is INR 20000.",
            eligibility_assessment="The minimum income rule was not satisfied.",
            key_risks="Income is below the configured minimum.",
            recommended_human_review_action="Screening flag: Not eligible. A credit officer "
                                            "should review the income evidence.",
        ),
        facts, "Not eligible",
    )
    assert [p for p in problems if "screening status" in p] == []


# --- guard 3: no decision or fraud language ------------------------------

def test_approval_language_is_rejected(eligible_result):
    facts = build_validated_facts(eligible_result)
    problems = validate_generated_summary(
        _sections(recommended_human_review_action="Approve the loan."),
        facts, "Eligible",
    )
    assert any("decision or fraud language" in p for p in problems)


def test_fraud_language_is_rejected(refer_result):
    facts = build_validated_facts(refer_result)
    problems = validate_generated_summary(
        _sections(
            screening_flag_restated="Refer",
            key_risks="The mismatch suggests fraud.",
            recommended_human_review_action="A credit officer should verify the figures.",
        ),
        facts, "Refer",
    )
    assert any("decision or fraud language" in p for p in problems)


# --- guard 4: no empty sections ------------------------------------------

def test_an_empty_section_is_rejected(eligible_result):
    facts = build_validated_facts(eligible_result)
    problems = validate_generated_summary(_sections(key_risks="   "), facts, "Eligible")
    assert any("is empty" in p for p in problems)


# --- the deterministic fallback -------------------------------------------

def test_the_template_summary_works_with_no_model(eligible_result):
    summary = build_template_summary(eligible_result)
    assert summary["available"] is True
    assert "no AI model was used" in summary["source"]
    assert "45000" in summary["text"]
    assert all(summary["sections"][key] for key, _label in ai_summary_generator.SECTION_ORDER)


def test_the_template_summary_is_labelled_as_a_template(refer_result):
    summary = build_template_summary(refer_result)
    assert "Deterministic template" in summary["source"]
    assert "Refer" in summary["text"]


def test_the_template_summary_passes_its_own_validation(eligible_result):
    """The fallback must satisfy the same guards the AI output is held to."""
    summary = build_template_summary(eligible_result)
    facts = build_validated_facts(eligible_result)
    problems = validate_generated_summary(summary["sections"], facts, "Eligible")
    assert problems == []


def test_ai_summary_is_not_attempted_without_authorization(eligible_result, monkeypatch):
    monkeypatch.setenv("ALLOW_EXTERNAL_AI", "false")
    summary = ai_summary_generator.generate_ai_credit_summary(eligible_result)
    assert summary["available"] is False
    assert summary["source"] == "Deterministic template"
    assert any("not available" in p for p in summary["problems"])


# --- guard 2b: flag words that are also ordinary English -------------------

def test_refer_as_an_ordinary_verb_is_not_treated_as_a_flag(eligible_result):
    """
    "The officer should refer to the source documents" is a correct
    recommended action, not a claim that the outcome is Refer. A plain
    substring match on "refer" rejected an otherwise-perfect live summary —
    this is the regression test for that.
    """
    facts = build_validated_facts(eligible_result)
    problems = validate_generated_summary(
        _sections(recommended_human_review_action="The credit officer should refer to "
                                                  "the source documents before deciding."),
        facts, "Eligible",
    )
    assert problems == []


def test_an_explicit_refer_outcome_in_prose_is_still_caught(eligible_result):
    facts = build_validated_facts(eligible_result)
    problems = validate_generated_summary(
        _sections(eligibility_assessment="The screening flag is Refer."),
        facts, "Eligible",
    )
    assert any("screening outcome of 'Refer'" in p for p in problems)


def test_prose_assertion_detection_by_case():
    from src.ai_summary_generator import _prose_asserts_flag

    # "refer" the verb — not an outcome claim.
    assert _prose_asserts_flag("the officer should refer to the documents", "Refer") is False
    assert _prose_asserts_flag("refer this application for manual review", "Refer") is False
    # "Refer" the outcome — an outcome claim.
    assert _prose_asserts_flag("screening flag: refer", "Refer") is True
    assert _prose_asserts_flag("the outcome is refer", "Refer") is True
    # The Eligible / Not eligible substring trap, both directions.
    assert _prose_asserts_flag("the application is eligible", "Eligible") is True
    assert _prose_asserts_flag("the application is not eligible", "Eligible") is False
    assert _prose_asserts_flag("the application is not eligible", "Not eligible") is True
