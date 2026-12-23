"""
End-to-end tests: run the full screening_service pipeline on all eight
fictional sample applications and verify both the overall screening flag
and the generated reports.
"""

import json
from pathlib import Path

import pytest
from pypdf import PdfReader

from src import screening_service, summary_generator

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

EXPECTED_FLAGS = {
    "application_001": "Eligible",
    "application_002": "Eligible",
    "application_003": "Not eligible",
    "application_004": "Not eligible",
    "application_005": "Not eligible",
    "application_006": "Refer",
    "application_007": "Refer",
    "application_008": "Refer",
}


@pytest.mark.parametrize("application_folder,expected_flag", EXPECTED_FLAGS.items())
def test_all_eight_sample_applications_produce_expected_flag(application_folder, expected_flag):
    result = screening_service.screen_application(DATA_DIR / application_folder)
    assert result["overall_screening_flag"] == expected_flag, (
        f"{application_folder}: expected {expected_flag}, got {result['overall_screening_flag']} "
        f"({result['overall_screening_reason']})"
    )


def test_eligible_applications_have_no_risks():
    for folder in ["application_001", "application_002"]:
        result = screening_service.screen_application(DATA_DIR / folder)
        assert result["risks"] == []


def test_refer_applications_always_have_at_least_one_risk():
    for folder in ["application_006", "application_007", "application_008"]:
        result = screening_service.screen_application(DATA_DIR / folder)
        assert len(result["risks"]) >= 1


def test_every_eligibility_rule_is_still_evaluated_when_result_is_refer():
    # Per SKILL.md Section 9: even a "Refer" outcome must report all 3 rules.
    result = screening_service.screen_application(DATA_DIR / "application_006")
    assert len(result["eligibility_assessment"]) == 3


def test_list_sample_applications_returns_all_eight():
    folders = screening_service.list_sample_applications()
    assert len(folders) == 8
    assert folders[0] == "application_001"


def test_pdf_report_is_generated_and_is_exactly_one_page(tmp_path):
    result = screening_service.screen_application(DATA_DIR / "application_001")
    pdf_path = summary_generator.generate_pdf_summary(result, tmp_path / "summary.pdf")
    assert pdf_path.exists()
    reader = PdfReader(str(pdf_path))
    assert len(reader.pages) == 1
    text = reader.pages[0].extract_text()
    assert "APP001" in text
    assert "Eligible" in text


def test_json_report_is_valid_and_retains_material_risks(tmp_path):
    result = screening_service.screen_application(DATA_DIR / "application_007")
    json_path = summary_generator.generate_json_report(result, tmp_path / "report.json")
    with open(json_path, "r", encoding="utf-8") as handle:
        loaded = json.load(handle)

    assert loaded["overall_screening_flag"] == "Refer"
    assert len(loaded["risks"]) >= 1
    risk_types = {r["risk_type"] for r in loaded["risks"]}
    assert "Salary mismatch" in risk_types


def test_pdf_summary_references_json_report_when_risks_are_truncated(tmp_path):
    # Build a result with many risks (more than fit on the PDF) and confirm the
    # PDF tells the reader to check the JSON report rather than silently dropping risks.
    result = screening_service.screen_application(DATA_DIR / "application_007")
    extra_risks = list(result["risks"])
    for i in range(10):
        extra_risks.append(
            {
                "risk_type": "Simulated risk",
                "description": f"Simulated risk number {i} for pagination testing.",
                "actual_value": i,
                "expected_value": 0,
                "evidence": [],
                "recommended_action": "None — test only.",
            }
        )
    result = dict(result)
    result["risks"] = extra_risks

    pdf_path = summary_generator.generate_pdf_summary(result, tmp_path / "summary.pdf")
    reader = PdfReader(str(pdf_path))
    assert len(reader.pages) == 1
    text = reader.pages[0].extract_text()
    assert "JSON report" in text


def test_screen_uploaded_files_matches_folder_based_screening(tmp_path):
    class FakeUpload:
        def __init__(self, data: bytes):
            self._data = data

        def getvalue(self):
            return self._data

    folder = DATA_DIR / "application_001"
    uploads = {
        "applicant_details": FakeUpload((folder / "applicant_details.json").read_bytes()),
        "salary_slip": FakeUpload((folder / "salary_slip.pdf").read_bytes()),
        "bank_statement": FakeUpload((folder / "bank_statement.pdf").read_bytes()),
    }
    uploaded_result = screening_service.screen_uploaded_files(uploads)
    folder_result = screening_service.screen_application(folder)
    assert uploaded_result["overall_screening_flag"] == folder_result["overall_screening_flag"]
    assert uploaded_result["application_id"] == folder_result["application_id"]


def test_screen_uploaded_files_allows_incomplete_submission():
    class FakeUpload:
        def __init__(self, data: bytes):
            self._data = data

        def getvalue(self):
            return self._data

    folder = DATA_DIR / "application_001"
    uploads = {
        "applicant_details": FakeUpload((folder / "applicant_details.json").read_bytes()),
        "salary_slip": None,
        "bank_statement": None,
    }
    result = screening_service.screen_uploaded_files(uploads)
    assert result["overall_screening_flag"] == "Refer"
    assert "salary_slip.pdf" in result["document_completeness"]["missing_documents"]
