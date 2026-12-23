"""
LIVE Gemini integration tests — these make REAL API requests.

They are skipped unless all three of the following are true:

  1. GEMINI_API_KEY is set to something that looks like a real key,
  2. ALLOW_EXTERNAL_AI=true (explicit authorization to send documents to an
     external provider), and
  3. RUN_LIVE_AI_TESTS=true (a separate, deliberate opt-in so a normal
     `pytest` run never spends free-tier quota).

Run them with, for example:

    RUN_LIVE_AI_TESTS=true ALLOW_EXTERNAL_AI=true python -m pytest tests/test_gemini_live.py -v

Everything else in the test suite is mocked and offline. These tests are the
only ones that can prove the integration actually works end to end against
the real provider — and they are the only ones that cost quota.
"""

import os
from pathlib import Path

import pytest

from src import ai_provider, screening_service
from src.ai_summary_generator import generate_ai_credit_summary
from src.evidence_manager import verify_supporting_text
from src import document_reader, masking, summary_generator

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def _live_tests_enabled() -> tuple:
    """Return (enabled, reason-if-not)."""
    if (os.getenv("RUN_LIVE_AI_TESTS", "") or "").strip().lower() != "true":
        return False, "RUN_LIVE_AI_TESTS is not 'true' (live tests consume free-tier quota)"
    if (os.getenv("ALLOW_EXTERNAL_AI", "") or "").strip().lower() != "true":
        return False, "ALLOW_EXTERNAL_AI is not 'true' (external AI processing not authorized)"
    key = (os.getenv("GEMINI_API_KEY", "") or "").strip()
    if not key:
        return False, "GEMINI_API_KEY is not set"
    if len(key) < 30:
        return False, f"GEMINI_API_KEY is only {len(key)} characters and looks like a placeholder"
    return True, ""


_ENABLED, _SKIP_REASON = _live_tests_enabled()

pytestmark = pytest.mark.skipif(not _ENABLED, reason=_SKIP_REASON)


@pytest.fixture(autouse=True)
def _allow_live_mode(monkeypatch):
    """Undo conftest's local-mode pin for this file only."""
    monkeypatch.setenv("APP_MODE", "gemini")
    monkeypatch.setenv("ALLOW_EXTERNAL_AI", "true")


@pytest.fixture(scope="module")
def live_client():
    from src.gemini_client import GeminiClient

    os.environ["ALLOW_EXTERNAL_AI"] = "true"
    return GeminiClient()


# --- connection -----------------------------------------------------------

def test_the_configured_model_is_really_available(live_client):
    info = live_client.verify_model()
    assert info["available"] is True, info["error"]
    assert info["model"] == live_client.model


# --- extraction accuracy on a known application ---------------------------

@pytest.fixture(scope="module")
def app001_live(live_client):
    return screening_service.screen_application(
        DATA_DIR / "application_001", mode=ai_provider.MODE_GEMINI, client=live_client
    )


def test_live_extraction_reads_the_real_financial_values(app001_live):
    """The values are checked against the source documents, not against a hard-coded answer."""
    fields = app001_live["fields"]
    assert fields["monthly_net_salary"]["value"] == 45000
    assert fields["existing_monthly_emi"]["value"] == 10000
    assert fields["proposed_monthly_emi"]["value"] == 8000
    assert fields["employment_tenure_months_declared"]["value"] == 24


def test_live_extraction_distinguishes_gross_from_net(app001_live):
    fields = app001_live["fields"]
    assert fields["monthly_net_salary"]["value"] == 45000
    if fields["monthly_gross_salary"]["available"]:
        assert fields["monthly_gross_salary"]["value"] == 50000


def test_live_citations_point_at_real_document_text(app001_live):
    """
    Every citation must be findable in the text the model was actually given.

    That text is MASKED: `prompt_builder` masks identifiers such as account
    numbers before transmission, so a correct citation of an account number
    quotes the masked form ("XXXXXXXX0001"), not the raw digits. Checking the
    quote against the raw document would therefore reject a citation that is
    in fact correct, which is why this compares against the masked page text --
    the same text `ai_validator` verifies against in production.
    """
    documents = document_reader.read_application_documents(DATA_DIR / "application_001")
    checked = 0
    for field_name, field in app001_live["fields"].items():
        if not field.get("available") or not field.get("supporting_text"):
            continue
        document = documents[field["source_document"]]
        pages = [p for p in document["pages"] if p["page_number"] == field["page_number"]]
        assert pages, f"{field_name}: cited page does not exist"
        # Whitespace-normalised comparison, the same leniency the validator allows.
        page_text = " ".join(masking.mask_text(pages[0]["text"]).split())
        quote = " ".join(field["supporting_text"].split())
        assert quote.lower() in page_text.lower(), (
            f"{field_name}: quote not on the cited page.\n"
            f"  quote: {quote!r}\n  page:  {page_text!r}"
        )
        checked += 1
    assert checked > 0, "no citations were checked -- the extraction returned nothing"


def test_live_citation_check_agrees_with_the_production_validator(app001_live):
    """
    The hand-rolled check above and the production validator must not disagree.

    If they ever do, one of them is wrong, and this says so while the live
    response is still in hand.
    """
    summary = app001_live["ai_insights"]["validation_summary"]
    assert summary["rejected_fields"] == 0, (
        f"the production validator rejected {summary['rejected_fields']} citation(s) "
        f"that the check above considered acceptable"
    )
    assert summary["verified_fields"] > 0
    assert not app001_live["ai_insights"]["blocking_validation_issues"]


def test_live_screening_flag_matches_the_expected_outcome(app001_live):
    assert app001_live["overall_screening_flag"] == "Eligible"


def test_live_run_reports_real_token_usage(app001_live):
    usage = app001_live["ai_metadata"]["usage"]
    assert usage["api_requests_total"] >= 1
    assert usage["total_tokens"] is not None and usage["total_tokens"] > 0
    assert usage["input_tokens"] is not None and usage["input_tokens"] > 0


def test_live_reports_can_be_generated(app001_live, tmp_path):
    from pypdf import PdfReader

    pdf_path = summary_generator.generate_pdf_summary(app001_live, tmp_path / "live.pdf")
    json_path = summary_generator.generate_json_report(app001_live, tmp_path / "live.json")
    assert len(PdfReader(str(pdf_path)).pages) == 1
    assert json_path.read_text(encoding="utf-8").strip().startswith("{")


# --- AI summary -----------------------------------------------------------

def test_live_ai_summary_passes_validation(app001_live, live_client):
    summary = generate_ai_credit_summary(app001_live, client=live_client)
    if not summary["available"]:
        pytest.fail(f"The AI summary was rejected by validation: {summary['problems']}")
    assert "Gemini" in summary["source"]
    # The flag is restated STRUCTURALLY, in its own required schema field, not
    # by hoping the prose happens to use the word. The prose is deliberately
    # not searched for it: "refer" is also an ordinary English verb, and
    # requiring the word in free text rejected good summaries.
    assert summary["sections"]["screening_flag_restated"] == app001_live["overall_screening_flag"]
    # ...and the rendered text leaves that bookkeeping field out.
    assert summary["text"].strip()
    assert "screening_flag_restated" not in summary["text"]


# --- the remaining applications -------------------------------------------

EXPECTED_FLAGS = {
    "application_002": "Eligible",
    "application_003": "Not eligible",
    "application_004": "Not eligible",
    "application_005": "Not eligible",
    "application_006": "Refer",
    "application_007": "Refer",
    "application_008": "Refer",
}


@pytest.mark.skipif(
    (os.getenv("RUN_LIVE_AI_FULL_SUITE", "") or "").strip().lower() != "true",
    reason="RUN_LIVE_AI_FULL_SUITE is not 'true' (this makes 7 more real API requests)",
)
@pytest.mark.parametrize("folder,expected_flag", EXPECTED_FLAGS.items())
def test_live_remaining_applications(folder, expected_flag, live_client):
    result = screening_service.screen_application(
        DATA_DIR / folder, mode=ai_provider.MODE_GEMINI, client=live_client
    )
    assert result["overall_screening_flag"] == expected_flag, result["overall_screening_reason"]


# --- the document-layout variation ----------------------------------------

@pytest.mark.skipif(
    not (screening_service.AI_TEST_DATA_DIR / "application_009_layout_variant").exists(),
    reason="the layout-variant application has not been generated",
)
def test_live_layout_variant_is_understood(live_client):
    """
    APP009 states the same facts in different wording ("Take Home Pay",
    "Length of Service", "Loan Repayment"). The regex extractor cannot verify
    income on it. This records what Gemini actually does — the assertion is
    on correctness of the value, not on beating the regex extractor.
    """
    folder = screening_service.AI_TEST_DATA_DIR / "application_009_layout_variant"
    result = screening_service.screen_application(
        folder, mode=ai_provider.MODE_GEMINI, client=live_client
    )
    income = result["fields"]["monthly_net_salary"]
    assert income["available"] is True, (
        "Gemini did not verify a take-home pay figure on the variant layout: "
        f"{income.get('verification_note')}"
    )
    assert income["value"] == 48000
    assert result["overall_screening_flag"] == "Eligible", result["overall_screening_reason"]
