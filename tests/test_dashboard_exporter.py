"""
Tests for src/dashboard_exporter.py -- the Power BI CSV export.

All offline: they screen the sample applications in local mode, or load the
saved reports in outputs/, and write only to a temporary folder (conftest
points DASHBOARD_DIR there).
"""

import csv
import json
import os
from pathlib import Path

import pytest

from src import dashboard_exporter as de
from src import screening_service

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
OUTPUTS_DIR = Path(__file__).resolve().parent.parent / "outputs"

# outputs/ is git-ignored, so a fresh checkout has no saved reports to load.
needs_saved_reports = pytest.mark.skipif(
    len(list(OUTPUTS_DIR.glob("APP00[1-8]_gemini_report.json"))) < 8,
    reason="the eight saved Gemini reports are not in outputs/",
)


def _read(path: Path) -> list:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


@pytest.fixture(scope="module")
def results():
    """Local-mode results for all eight sample applications, keyed by ID."""
    screened = {}
    for folder in sorted(DATA_DIR.iterdir()):
        if folder.is_dir():
            result = screening_service.screen_application(folder, mode="local")
            screened[result["application_id"]] = result
    return screened


@pytest.fixture
def dashboard_dir() -> Path:
    return de.get_dashboard_dir()


# --- one row --------------------------------------------------------------

def test_the_dashboard_folder_is_redirected_away_from_the_project(dashboard_dir):
    assert dashboard_dir != de.DEFAULT_DASHBOARD_DIR


def test_record_holds_every_required_column(results):
    record = de.build_record(results["APP001"], "2026-12-21 10:00:00", de.SOURCE_CLI)
    assert list(record) == de.COLUMNS


def test_record_values_match_the_screening_result(results):
    record = de.build_record(results["APP001"], "2026-12-21 10:00:00", de.SOURCE_CLI, 1.23456)
    assert record["Application ID"] == "APP001"
    assert record["Loan Type"] == "Personal Loan"
    assert record["Requested Loan Amount"] == 300000
    assert record["Net Monthly Income"] == 45000
    assert record["Existing EMI"] == 10000
    assert record["Proposed EMI"] == 8000
    assert record["EMI To Income Ratio Pct"] == 40.0
    assert record["Employment Tenure Months"] == 24
    assert record["Eligibility Status"] == "Eligible"
    assert record["Missing Document Count"] == 0
    assert record["Risk Count"] == 0
    assert record["Processing Time Seconds"] == 1.235
    assert record["Record Source"] == de.SOURCE_CLI


@pytest.mark.parametrize("application_id", ["APP001", "APP002", "APP003", "APP004",
                                            "APP005", "APP006", "APP007", "APP008"])
def test_the_status_column_is_exactly_the_screening_flag(results, application_id):
    """The export copies the flag; it never re-derives or changes it."""
    result = results[application_id]
    record = de.build_record(result, "2026-12-21 10:00:00", de.SOURCE_CLI)
    assert record["Eligibility Status"] == result["overall_screening_flag"]


def test_missing_documents_and_risk_categories_are_listed(results):
    record = de.build_record(results["APP006"], "2026-12-21 10:00:00", de.SOURCE_CLI)
    assert record["Eligibility Status"] == "Refer"
    assert record["Missing Documents"] == "bank_statement.pdf"
    assert record["Missing Document Count"] == 1
    assert "Missing document" in record["Risk Categories"]


def test_values_that_could_not_be_verified_stay_empty(results):
    """APP008 has no salary slip, so income and the EMI ratio were never evaluated."""
    record = de.build_record(results["APP008"], "2026-12-21 10:00:00", de.SOURCE_CLI)
    assert record["Net Monthly Income"] is None
    assert record["EMI To Income Ratio Pct"] is None


def test_local_mode_has_no_token_figures(results):
    record = de.build_record(results["APP001"], "2026-12-21 10:00:00", de.SOURCE_CLI)
    assert record["Input Tokens"] is None
    assert record["Total Tokens"] is None
    assert record["AI Model"] == ""


@needs_saved_reports
def test_ai_token_usage_is_taken_from_the_report():
    report = json.loads((OUTPUTS_DIR / "APP001_gemini_report.json").read_text(encoding="utf-8"))
    record = de.build_record(report, "2026-12-21 10:00:00", de.SOURCE_BACKFILL)
    usage = report["ai_metadata"]["usage"]
    assert record["Input Tokens"] == usage["input_tokens"]
    assert record["Output Tokens"] == usage["output_tokens"]
    assert record["Total Tokens"] == usage["total_tokens"]
    assert record["AI Model"] == report["ai_metadata"]["model_responded"]
    # No measured time was passed, so the recorded AI duration is used.
    assert record["Processing Time Seconds"] == round(usage["total_duration_seconds"], 3)


# --- cost estimate ------------------------------------------------------------

PRICING = {"usd_to_inr_rate": 100.0, "default_model": "m",
           "models": {"m": {"input_usd_per_million_tokens": 1.0,
                            "output_usd_per_million_tokens": 10.0}}}


def test_cost_uses_input_and_output_prices():
    # 1M input at $1 + 1M output at $10 = $11, at 100 INR per USD.
    assert de.estimate_cost_inr(1_000_000, 1_000_000, pricing=PRICING) == 1100.0


def test_thinking_tokens_are_billed_as_output():
    assert de.estimate_cost_inr(0, 0, 1_000_000, pricing=PRICING) == 1000.0


def test_cost_reads_token_counts_written_as_text():
    assert de.estimate_cost_inr("1000000", "0", pricing=PRICING) == 100.0


def test_no_tokens_means_no_cost():
    assert de.estimate_cost_inr(None, None, pricing=PRICING) is None


def test_unknown_model_falls_back_to_the_default_price():
    assert de.estimate_cost_inr(1_000_000, 0, model="other", pricing=PRICING) == 100.0


def test_the_project_pricing_file_prices_the_configured_model():
    pricing = de.load_pricing()
    assert "gemini-3.5-flash-lite" in pricing["models"]
    assert de.estimate_cost_inr(1000, 1000, pricing=pricing) > 0


def test_local_mode_has_no_cost_or_prompt_version(results):
    record = de.build_record(results["APP001"], "2026-12-21 10:00:00", de.SOURCE_CLI)
    assert record["Estimated Cost INR"] is None
    assert record["Prompt Version"] == ""


def test_ai_runs_without_a_prompt_version_are_the_baseline():
    result = {"application_id": "APP001", "ai_metadata": {
        "model_responded": "gemini-3.5-flash-lite",
        "usage": {"input_tokens": 4000, "output_tokens": 2000, "total_tokens": 6000}}}
    record = de.build_record(result, "2026-12-21 10:00:00", de.SOURCE_BACKFILL)
    assert record["Prompt Version"] == de.BASELINE_PROMPT_VERSION
    assert record["Estimated Cost INR"] > 0
    result["ai_metadata"]["prompt_version"] = "2.0 (optimised)"
    later = de.build_record(result, "2026-12-21 10:00:00", de.SOURCE_CLI)
    assert later["Prompt Version"] == "2.0 (optimised)"


def test_older_history_rows_get_the_new_columns(dashboard_dir):
    # A history file written before the cost columns existed.
    old_columns = [c for c in de.COLUMNS if c not in ("Prompt Version", "Estimated Cost INR")]
    dashboard_dir.mkdir(parents=True, exist_ok=True)
    with (dashboard_dir / de.HISTORY_FILE_NAME).open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=old_columns)
        writer.writeheader()
        writer.writerow({c: "" for c in old_columns} | {
            "Run ID": "RUN-OLD", "Application ID": "APP001", "Screened At": "2026-12-20 10:00:00",
            "AI Model": "gemini-3.5-flash-lite", "Input Tokens": "4000", "Output Tokens": "2000"})
    de.write_records([], dashboard_dir)
    rows = _read(dashboard_dir / de.HISTORY_FILE_NAME)
    assert rows[0]["Prompt Version"] == de.BASELINE_PROMPT_VERSION
    assert float(rows[0]["Estimated Cost INR"]) > 0


# --- sensitive data ---------------------------------------------------------

def test_no_name_or_account_number_column_is_exported():
    lowered = [column.lower() for column in de.COLUMNS]
    assert not any("name" in column or "account" in column or "pan" == column for column in lowered)


def test_identity_and_account_numbers_in_text_are_masked():
    text = de.sanitize_text("Account 123456789012, PAN ABCDE1234F, Aadhaar 1234 5678 9012")
    assert "123456789012" not in text
    assert "ABCDE1234F" not in text
    assert "1234 5678 9012" not in text


@pytest.mark.parametrize("secret", [
    "AIzaSyD-FAKE0000000000000000000000000",
    "sk-ant-api03-FAKEFAKEFAKEFAKEFAKE",
    "api_key=FAKE-TEST-KEY-not-real",
])
def test_credentials_are_redacted(secret):
    text = de.sanitize_text(f"Request failed: {secret} rejected")
    assert secret not in text
    assert de.REDACTED in text


def test_sensitive_values_never_reach_the_csv(results, dashboard_dir):
    result = json.loads(json.dumps(results["APP001"]))
    result["overall_screening_reason"] = "Check account 987654321098 with key AIzaSyFAKE00000000000000000000000"
    de.record_screening(result, de.SOURCE_CLI, screened_at="2026-12-21 10:00:00")
    raw = (dashboard_dir / de.HISTORY_FILE_NAME).read_text(encoding="utf-8-sig")
    assert "987654321098" not in raw
    assert "AIzaSyFAKE" not in raw
    assert results["APP001"]["applicant_name"] not in raw


@needs_saved_reports
def test_the_saved_reports_produce_no_unmasked_identifiers(dashboard_dir):
    import re
    de.backfill_from_reports()
    raw = (dashboard_dir / de.HISTORY_FILE_NAME).read_text(encoding="utf-8-sig")
    for report in de.default_backfill_reports():
        data = json.loads(report.read_text(encoding="utf-8"))
        assert data["applicant_name"] not in raw
    # No run of 8+ digits (an account-number shape) survives in any data cell.
    # The Run ID is a generated hash, not data, so it is left out of this check.
    for row in _read(dashboard_dir / de.HISTORY_FILE_NAME):
        for column, value in row.items():
            if column != "Run ID":
                assert not re.search(r"\d{8,}", value), f"{column}: {value}"


def test_run_ids_are_text_not_numbers(results):
    run_id = de.compute_run_id(results["APP001"], "2026-12-21 10:00:00")
    assert run_id.startswith("RUN-")


# --- writing, latest-per-application and duplicates -------------------------

def test_both_files_are_created_with_the_header(results, dashboard_dir):
    de.record_screening(results["APP001"], de.SOURCE_CLI, screened_at="2026-12-21 10:00:00")
    for name in (de.STATUS_FILE_NAME, de.HISTORY_FILE_NAME):
        with (dashboard_dir / name).open("r", encoding="utf-8-sig", newline="") as handle:
            assert next(csv.reader(handle)) == de.COLUMNS


def test_files_are_utf8_with_bom_for_power_bi(results, dashboard_dir):
    de.record_screening(results["APP001"], de.SOURCE_CLI, screened_at="2026-12-21 10:00:00")
    assert (dashboard_dir / de.STATUS_FILE_NAME).read_bytes().startswith(b"\xef\xbb\xbf")


def test_numbers_and_dates_are_written_plainly(results, dashboard_dir):
    de.record_screening(results["APP001"], de.SOURCE_CLI, screened_at="2026-12-21 10:00:00")
    row = _read(dashboard_dir / de.STATUS_FILE_NAME)[0]
    assert row["Requested Loan Amount"] == "300000"   # no thousands separator
    assert row["EMI To Income Ratio Pct"] == "40.0"
    assert row["Screened At"] == "2026-12-21 10:00:00"


def test_the_same_run_recorded_twice_is_stored_once(results, dashboard_dir):
    """What a Streamlit rerun would do: export the same run again."""
    first = de.record_screening(results["APP001"], de.SOURCE_FRONTEND, screened_at="2026-12-21 10:00:00")
    second = de.record_screening(results["APP001"], de.SOURCE_FRONTEND, screened_at="2026-12-21 10:00:00")
    assert first["run_id"] == second["run_id"]
    assert second["added"] == 0 and second["skipped_duplicates"] == 1
    assert len(_read(dashboard_dir / de.HISTORY_FILE_NAME)) == 1


def test_separate_runs_are_all_kept_and_status_shows_the_latest(results, dashboard_dir):
    de.record_screening(results["APP001"], de.SOURCE_CLI, screened_at="2026-12-21 10:00:00")
    de.record_screening(results["APP001"], de.SOURCE_FRONTEND, screened_at="2026-12-21 11:00:00")
    de.record_screening(results["APP003"], de.SOURCE_CLI, screened_at="2026-12-21 10:30:00")

    history = _read(dashboard_dir / de.HISTORY_FILE_NAME)
    status = _read(dashboard_dir / de.STATUS_FILE_NAME)
    assert len(history) == 3
    assert [row["Application ID"] for row in status] == ["APP001", "APP003"]
    assert status[0]["Screened At"] == "2026-12-21 11:00:00"
    assert status[0]["Record Source"] == de.SOURCE_FRONTEND


def test_an_older_run_recorded_later_does_not_replace_the_latest(results, dashboard_dir):
    de.record_screening(results["APP001"], de.SOURCE_CLI, screened_at="2026-12-21 11:00:00")
    de.record_screening(results["APP001"], de.SOURCE_BACKFILL, screened_at="2026-12-13 21:04:36")
    status = _read(dashboard_dir / de.STATUS_FILE_NAME)
    assert status[0]["Screened At"] == "2026-12-21 11:00:00"


def test_a_deleted_status_file_is_rebuilt_from_history(results, dashboard_dir):
    de.record_screening(results["APP001"], de.SOURCE_CLI, screened_at="2026-12-21 10:00:00")
    (dashboard_dir / de.STATUS_FILE_NAME).unlink()
    de.record_screening(results["APP002"], de.SOURCE_CLI, screened_at="2026-12-21 10:05:00")
    assert len(_read(dashboard_dir / de.STATUS_FILE_NAME)) == 2


def test_a_locked_file_raises_a_clear_error(results, dashboard_dir, monkeypatch):
    def locked(*_args, **_kwargs):
        raise PermissionError("locked")
    monkeypatch.setattr(de.os, "replace", locked)
    monkeypatch.setattr(de.time, "sleep", lambda _seconds: None)
    with pytest.raises(de.DashboardExportError, match="open in another program"):
        de.record_screening(results["APP001"], de.SOURCE_CLI, screened_at="2026-12-21 10:00:00")
    # The temporary file was cleaned up.
    assert not list(dashboard_dir.glob("*.tmp"))


# --- backfill from saved reports -------------------------------------------

@needs_saved_reports
def test_backfill_uses_the_eight_saved_gemini_reports():
    names = [path.name for path in de.default_backfill_reports()]
    assert names == [f"APP00{i}_gemini_report.json" for i in range(1, 9)]


@needs_saved_reports
def test_backfill_loads_eight_applications_with_their_saved_flags(dashboard_dir):
    summary = de.backfill_from_reports()
    assert summary["added"] == 8
    status = {row["Application ID"]: row for row in _read(dashboard_dir / de.STATUS_FILE_NAME)}
    for path in de.default_backfill_reports():
        report = json.loads(path.read_text(encoding="utf-8"))
        assert status[report["application_id"]]["Eligibility Status"] == report["overall_screening_flag"]
        assert status[report["application_id"]]["Record Source"] == de.SOURCE_BACKFILL


@needs_saved_reports
def test_running_the_backfill_twice_adds_nothing(dashboard_dir):
    de.backfill_from_reports()
    second = de.backfill_from_reports()
    assert second["added"] == 0 and second["skipped_duplicates"] == 8
    assert len(_read(dashboard_dir / de.HISTORY_FILE_NAME)) == 8


@needs_saved_reports
def test_backfill_makes_no_api_call(monkeypatch):
    """The backfill must not even import the Gemini client."""
    import sys
    monkeypatch.delitem(sys.modules, "src.gemini_client", raising=False)
    de.backfill_from_reports()
    assert "src.gemini_client" not in sys.modules


# --- callers ----------------------------------------------------------------

def test_the_cli_records_each_processed_application(dashboard_dir, monkeypatch, tmp_path):
    import main
    monkeypatch.setattr(main, "OUTPUTS_DIR", tmp_path / "outputs")
    main.process_application(DATA_DIR / "application_004", mode="local")
    status = _read(dashboard_dir / de.STATUS_FILE_NAME)
    assert len(status) == 1
    assert status[0]["Application ID"] == "APP004"
    assert status[0]["Eligibility Status"] == "Not eligible"
    assert status[0]["Record Source"] == de.SOURCE_CLI
    assert float(status[0]["Processing Time Seconds"]) > 0


def test_a_dashboard_failure_does_not_stop_the_cli(monkeypatch, tmp_path, capsys):
    import main

    def fail(*_args, **_kwargs):
        raise de.DashboardExportError("file is open")
    monkeypatch.setattr(main, "OUTPUTS_DIR", tmp_path / "outputs")
    monkeypatch.setattr(de, "record_screening", fail)
    result = main.process_application(DATA_DIR / "application_001", mode="local")
    assert result["overall_screening_flag"] == "Eligible"
    assert "Dashboard data was not updated" in capsys.readouterr().out


class _FakeStreamlit:
    """Just enough of `st` for app.export_to_dashboard: session state and warnings."""

    def __init__(self):
        self.session_state = {}
        self.warnings = []

    def warning(self, message):
        self.warnings.append(message)


def test_the_frontend_records_a_run_once_across_reruns(results, dashboard_dir, monkeypatch):
    import app
    fake_st = _FakeStreamlit()
    monkeypatch.setattr(app, "st", fake_st)

    for _rerun in range(3):
        app.export_to_dashboard(results["APP002"], "2026-12-21 12:00:00", 4.2)

    history = _read(dashboard_dir / de.HISTORY_FILE_NAME)
    assert len(history) == 1
    assert history[0]["Record Source"] == de.SOURCE_FRONTEND
    assert history[0]["Processing Time Seconds"] == "4.2"
    assert len(fake_st.session_state["dashboard_exported_run_ids"]) == 1
    assert fake_st.warnings == []


def test_a_dashboard_failure_in_the_frontend_is_only_a_warning(results, monkeypatch):
    import app

    def fail(*_args, **_kwargs):
        raise de.DashboardExportError("file is open")
    fake_st = _FakeStreamlit()
    monkeypatch.setattr(app, "st", fake_st)
    monkeypatch.setattr(de, "record_screening", fail)
    app.export_to_dashboard(results["APP002"], "2026-12-21 12:00:00", 4.2)
    assert "dashboard data was not updated" in fake_st.warnings[0]
    # Not marked as exported, so a later attempt can still write it.
    assert not fake_st.session_state["dashboard_exported_run_ids"]


# --- writers in separate processes -----------------------------------------

_WRITER_SCRIPT = """
import sys
from src import dashboard_exporter as de
result = {"application_id": sys.argv[1], "overall_screening_flag": "Eligible",
          "execution_mode": "Local / Rule-Based (Regex)"}
for i in range(5):
    de.record_screening(result, de.SOURCE_CLI, screened_at=f"2026-12-21 10:00:0{i}")
"""


def test_writers_in_separate_processes_never_drop_each_others_runs(dashboard_dir):
    """The CLI and the frontend writing at the same moment: every run must survive."""
    import subprocess
    import sys
    project_root = Path(__file__).resolve().parent.parent
    env = dict(os.environ, DASHBOARD_DIR=str(dashboard_dir))
    writers = [
        subprocess.Popen([sys.executable, "-c", _WRITER_SCRIPT, f"APP90{n}"],
                         cwd=project_root, env=env)
        for n in range(4)
    ]
    assert all(writer.wait(timeout=60) == 0 for writer in writers)
    assert len(_read(dashboard_dir / de.HISTORY_FILE_NAME)) == 20
    assert len(_read(dashboard_dir / de.STATUS_FILE_NAME)) == 4
    assert not (dashboard_dir / de.LOCK_FILE_NAME).exists()


def test_a_stale_lock_from_a_crashed_writer_is_cleared(results, dashboard_dir):
    dashboard_dir.mkdir(parents=True, exist_ok=True)
    lock = dashboard_dir / de.LOCK_FILE_NAME
    lock.write_text("")
    old = lock.stat().st_mtime - de.LOCK_STALE_SECONDS - 5
    os.utime(lock, (old, old))
    de.record_screening(results["APP001"], de.SOURCE_CLI, screened_at="2026-12-21 10:00:00")
    assert len(_read(dashboard_dir / de.HISTORY_FILE_NAME)) == 1


def test_a_lock_held_too_long_gives_a_clear_error(results, dashboard_dir, monkeypatch):
    dashboard_dir.mkdir(parents=True, exist_ok=True)
    (dashboard_dir / de.LOCK_FILE_NAME).write_text("")
    monkeypatch.setattr(de, "LOCK_TIMEOUT_SECONDS", 0.2)
    with pytest.raises(de.DashboardExportError, match="still writing"):
        de.record_screening(results["APP001"], de.SOURCE_CLI, screened_at="2026-12-21 10:00:00")


def test_a_briefly_locked_file_is_retried(results, dashboard_dir, monkeypatch):
    """A Power BI refresh holds the file for a moment; the write waits it out."""
    real_replace = de.os.replace
    calls = {"n": 0}

    def busy_twice(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise PermissionError("busy")
        return real_replace(*args, **kwargs)
    monkeypatch.setattr(de.os, "replace", busy_twice)
    monkeypatch.setattr(de.time, "sleep", lambda _seconds: None)
    de.record_screening(results["APP001"], de.SOURCE_CLI, screened_at="2026-12-21 10:00:00")
    assert len(_read(dashboard_dir / de.HISTORY_FILE_NAME)) == 1
