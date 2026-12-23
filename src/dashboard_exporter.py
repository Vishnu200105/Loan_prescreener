"""
dashboard_exporter.py

Turns screening results into two flat CSV tables for a Power BI (or Grafana)
application status dashboard:

  dashboard/screening_history.csv   one row per unique screening run, never
                                    overwritten -- the full audit trail.
  dashboard/application_status.csv  one row per application: its most recent
                                    run. Rebuilt from the history every time,
                                    so the two files can never disagree.

Where the rows come from
------------------------
  * the Streamlit frontend (app.py) and the CLI (main.py) call
    record_screening() once, after a screening run has finished;
  * backfill_from_reports() loads the JSON reports already saved in outputs/,
    so the dashboard has data without spending any Gemini API quota.

This module only READS a finished screening result. It never changes the
result, the eligibility rules or the screening flag.

Duplicates
----------
Every run gets a run ID: a hash of the (masked) result together with the time
it was screened. The same run therefore always gets the same ID, and a
repeated export of it -- a Streamlit rerun, or running the backfill twice --
is recognised and skipped. Two genuinely separate runs of the same
application have different screening times, so both are kept.

Sensitive data
--------------
No applicant name, identity number, account number or credential is exported.
The rows hold only figures, flags and short reasons, and every text cell is
passed through masking.mask_text() plus a credential filter as a last line
of defence.

Power BI compatibility
----------------------
UTF-8 with a byte-order mark (so the Text/CSV connector and Excel detect the
encoding), a fixed header row, ISO "YYYY-MM-DD HH:MM:SS" timestamps, plain
numbers with a "." decimal point and no thousands separators, and an empty
cell (Power BI "null") where a value does not exist.
"""

import argparse
import csv
import hashlib
import json
import os
import re
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from src.masking import mask_text

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DASHBOARD_DIR = PROJECT_ROOT / "dashboard"
OUTPUTS_DIR = PROJECT_ROOT / "outputs"
DATA_DIR = PROJECT_ROOT / "data"
PRICING_PATH = PROJECT_ROOT / "config" / "ai_pricing.json"

# Runs recorded before prompt version 2 carry no prompt_version in their
# ai_metadata; they used the original (baseline) prompts.
BASELINE_PROMPT_VERSION = "1.0 (baseline)"

STATUS_FILE_NAME = "application_status.csv"
HISTORY_FILE_NAME = "screening_history.csv"
LOCK_FILE_NAME = ".dashboard.lock"
LOCK_TIMEOUT_SECONDS = 10
LOCK_STALE_SECONDS = 60
REPLACE_ATTEMPTS = 5

# Where each row came from, so the dashboard can filter or label it.
SOURCE_FRONTEND = "Streamlit frontend"
SOURCE_CLI = "Command line"
SOURCE_BACKFILL = "Saved report (backfill)"

TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S"

# The column order of both CSV files. Changing it changes the Power BI schema.
COLUMNS = [
    "Run ID",
    "Application ID",
    "Screened At",
    "Loan Type",
    "Requested Loan Amount",
    "Currency",
    "Net Monthly Income",
    "Existing EMI",
    "Proposed EMI",
    "EMI To Income Ratio Pct",
    "Employment Tenure Months",
    "Eligibility Status",
    "Screening Reason",
    "Missing Documents",
    "Missing Document Count",
    "Unreadable Documents",
    "Risk Categories",
    "Risk Count",
    "Execution Mode",
    "AI Model",
    "Input Tokens",
    "Output Tokens",
    "Total Tokens",
    "Processing Time Seconds",
    "Record Source",
    "Policy Version",
    "Prompt Version",
    "Estimated Cost INR",
]

# Separator for multi-value cells such as "Missing Documents".
LIST_SEPARATOR = "; "

# API keys that must never reach a CSV, whatever text they are hidden in:
# Google ("AIza..."), Anthropic/OpenAI style ("sk-..."), and long bearer-like
# tokens introduced by "key" or "token".
_CREDENTIAL_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z_\-]{20,}"),
    re.compile(r"\bsk-[0-9A-Za-z_\-]{16,}"),
    re.compile(r"(?i)\b(api[_ -]?key|token|secret)\s*[:=]\s*\S+"),
]
REDACTED = "[REDACTED]"

# Rule names as written by eligibility_checker; their verified actual_value is
# the figure the rule engine used, so the dashboard shows the same number.
RULE_INCOME = "Minimum monthly income"
RULE_EMI_RATIO = "Maximum EMI-to-income ratio"
RULE_TENURE = "Minimum employment tenure"

# One Streamlit server runs every browser session in one process, so a lock
# stops two sessions rewriting the files at the same moment.
_WRITE_LOCK = threading.Lock()


class DashboardExportError(Exception):
    """The dashboard CSV files could not be written (e.g. a file is open in Excel)."""


# ----------------------------------------------------------------------
# Locations
# ----------------------------------------------------------------------

def get_dashboard_dir() -> Path:
    """
    The folder holding the two CSV files: DASHBOARD_DIR from the environment
    if set (the test suite points it at a temporary folder), else dashboard/.
    """
    configured = (os.getenv("DASHBOARD_DIR") or "").strip()
    return Path(configured) if configured else DEFAULT_DASHBOARD_DIR


# ----------------------------------------------------------------------
# Building one row
# ----------------------------------------------------------------------

def sanitize_text(value) -> str:
    """Mask identity/account numbers and redact credentials in one text cell."""
    if value is None:
        return ""
    text = mask_text(str(value))
    for pattern in _CREDENTIAL_PATTERNS:
        text = pattern.sub(REDACTED, text)
    # One line per cell keeps the CSV simple for every reader.
    return " ".join(text.split())


def _field_value(result: dict, field_name: str):
    """The value of an extracted field, or None when it was not available."""
    field = (result.get("fields") or {}).get(field_name) or {}
    return field.get("value") if field.get("available") else None


def _rule_value(result: dict, rule_name: str):
    """The actual value an eligibility rule was evaluated on, or None."""
    for rule in result.get("eligibility_assessment") or []:
        if rule.get("rule") == rule_name:
            return rule.get("actual_value")
    return None


def _number(value):
    """A number for a numeric column, or None. Text such as 'Not available' becomes None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    return None


def _unique_in_order(values) -> list:
    seen = []
    for value in values:
        if value and value not in seen:
            seen.append(value)
    return seen


def _to_float(value):
    """A number from an int, float or numeric text (as read back from the CSV); else None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).replace(",", "").strip())
    except ValueError:
        return None


def load_pricing(path: Path | None = None) -> dict:
    """Read config/ai_pricing.json ({} if it is absent or unreadable)."""
    path = Path(path or PRICING_PATH)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def estimate_cost_inr(input_tokens, output_tokens, thinking_tokens=None,
                      model: str | None = None, pricing: dict | None = None):
    """
    Estimated cost of one run in INR, at the list prices in ai_pricing.json.

    Thinking tokens are billed as output. Returns None when there are no
    token counts (mock mode) or no price for the model.
    """
    input_tokens = _to_float(input_tokens)
    output_tokens = _to_float(output_tokens)
    if input_tokens is None and output_tokens is None:
        return None
    pricing = load_pricing() if pricing is None else pricing
    models = pricing.get("models") or {}
    price = models.get(model or "") or models.get(pricing.get("default_model") or "")
    rate = _to_float(pricing.get("usd_to_inr_rate"))
    if not price or rate is None:
        return None
    billed_output = (output_tokens or 0) + (_to_float(thinking_tokens) or 0)
    usd = ((input_tokens or 0) * price["input_usd_per_million_tokens"]
           + billed_output * price["output_usd_per_million_tokens"]) / 1_000_000
    return round(usd * rate, 4)


def _prompt_version(result: dict):
    """The prompt version of an AI run; None for mock (non-AI) runs."""
    ai_metadata = result.get("ai_metadata") or {}
    if not ai_metadata.get("usage"):
        return None
    return ai_metadata.get("prompt_version") or BASELINE_PROMPT_VERSION


def _fill_derived_columns(row: dict, pricing: dict) -> dict:
    """
    Give a history row read from an older CSV (written before the cost
    columns existed) its Prompt Version and Estimated Cost INR. Rows that
    already have them are left alone.
    """
    has_tokens = bool(row.get("Input Tokens") or row.get("Output Tokens"))
    if has_tokens and not row.get("Prompt Version"):
        row["Prompt Version"] = BASELINE_PROMPT_VERSION
    if has_tokens and not row.get("Estimated Cost INR"):
        row["Estimated Cost INR"] = _cell(estimate_cost_inr(
            row.get("Input Tokens"), row.get("Output Tokens"),
            model=row.get("AI Model"), pricing=pricing,
        ))
    return row


def compute_run_id(result: dict, screened_at: str) -> str:
    """
    A stable ID for one screening run: the same result screened at the same
    time always gets the same ID, which is what makes repeated exports of one
    run detectable as duplicates.
    """
    canonical = json.dumps(result, sort_keys=True, default=str, ensure_ascii=True)
    digest = hashlib.sha256(f"{canonical}|{screened_at}".encode("utf-8")).hexdigest()
    # The "RUN-" prefix keeps Power BI and Excel from reading a hex ID such as
    # "12345E67..." as a number in scientific notation.
    return f"RUN-{digest[:16].upper()}"


def format_timestamp(moment: datetime | None = None) -> str:
    """Format a time as the ISO-style text Power BI reads as a date/time."""
    return (moment or datetime.now()).strftime(TIMESTAMP_FORMAT)


def build_record(result: dict, screened_at: str, record_source: str,
                 processing_seconds: float | None = None) -> dict:
    """
    Flatten one screening result into one CSV row (a dict keyed by COLUMNS).

    result:             a finished, masked screening result (or a saved JSON report).
    screened_at:        when the run happened, as format_timestamp() text.
    record_source:      SOURCE_FRONTEND, SOURCE_CLI or SOURCE_BACKFILL.
    processing_seconds: wall-clock time of the run, when the caller measured
                        it; otherwise the AI usage duration is used, if any.
    """
    completeness = result.get("document_completeness") or {}
    missing_documents = list(completeness.get("missing_documents") or [])
    unreadable_documents = list(completeness.get("unreadable_documents") or [])
    risk_types = _unique_in_order(risk.get("risk_type") for risk in result.get("risks") or [])

    ai_metadata = result.get("ai_metadata") or {}
    usage = ai_metadata.get("usage") or {}
    if processing_seconds is None:
        processing_seconds = usage.get("total_duration_seconds", ai_metadata.get("total_duration_seconds"))

    record = {
        "Run ID": compute_run_id(result, screened_at),
        "Application ID": sanitize_text(result.get("application_id")),
        "Screened At": screened_at,
        "Loan Type": sanitize_text(result.get("loan_type")),
        "Requested Loan Amount": _number(result.get("requested_loan_amount")),
        "Currency": sanitize_text(result.get("currency")),
        "Net Monthly Income": _number(_rule_value(result, RULE_INCOME)),
        "Existing EMI": _number(_field_value(result, "existing_monthly_emi")),
        "Proposed EMI": _number(_field_value(result, "proposed_monthly_emi")),
        "EMI To Income Ratio Pct": _number(_rule_value(result, RULE_EMI_RATIO)),
        "Employment Tenure Months": _number(_rule_value(result, RULE_TENURE)),
        "Eligibility Status": sanitize_text(result.get("overall_screening_flag")),
        "Screening Reason": sanitize_text(result.get("overall_screening_reason")),
        "Missing Documents": sanitize_text(LIST_SEPARATOR.join(missing_documents)),
        "Missing Document Count": len(missing_documents),
        "Unreadable Documents": sanitize_text(LIST_SEPARATOR.join(unreadable_documents)),
        "Risk Categories": sanitize_text(LIST_SEPARATOR.join(risk_types)),
        "Risk Count": len(result.get("risks") or []),
        "Execution Mode": sanitize_text(result.get("execution_mode")),
        "AI Model": sanitize_text(ai_metadata.get("model_responded") or ai_metadata.get("model_configured")),
        "Input Tokens": _number(usage.get("input_tokens")),
        "Output Tokens": _number(usage.get("output_tokens")),
        "Total Tokens": _number(usage.get("total_tokens")),
        "Processing Time Seconds": (
            round(processing_seconds, 3) if _number(processing_seconds) is not None else None
        ),
        "Record Source": sanitize_text(record_source),
        "Policy Version": sanitize_text(result.get("policy_version")),
        "Prompt Version": sanitize_text(_prompt_version(result)),
        "Estimated Cost INR": estimate_cost_inr(
            usage.get("input_tokens"), usage.get("output_tokens"), usage.get("thinking_tokens"),
            model=ai_metadata.get("model_responded") or ai_metadata.get("model_configured"),
        ),
    }
    return record


# ----------------------------------------------------------------------
# Reading and writing the CSV files
# ----------------------------------------------------------------------

def _cell(value) -> str:
    """Render one value for the CSV: empty for None, plain digits for numbers."""
    if value is None:
        return ""
    if isinstance(value, float):
        return repr(value) if value != int(value) else f"{value:.1f}"
    return str(value)


def read_history(dashboard_dir: Path | None = None) -> list:
    """All rows of screening_history.csv as dicts of text, oldest first ([] if none yet)."""
    path = Path(dashboard_dir or get_dashboard_dir()) / HISTORY_FILE_NAME
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def _write_csv(path: Path, rows: list) -> None:
    """
    Write rows atomically: to a temporary file in the same folder, then swap
    it in, so Power BI never reads a half-written file.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(prefix=f".{path.stem}_", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=COLUMNS, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({column: _cell(row.get(column)) for column in COLUMNS})
        # Windows refuses the swap while another program is reading the file,
        # e.g. during a Power BI refresh, so retry briefly before giving up.
        for attempt in range(REPLACE_ATTEMPTS):
            try:
                os.replace(temp_name, path)
                break
            except PermissionError:
                if attempt == REPLACE_ATTEMPTS - 1:
                    raise
                time.sleep(0.2)
    except PermissionError as exc:
        raise DashboardExportError(
            f"Could not write {path.name}: the file is probably open in another program "
            "(close it in Excel and screen again)."
        ) from exc
    finally:
        if os.path.exists(temp_name):
            os.remove(temp_name)


@contextmanager
def _folder_lock(dashboard_dir: Path):
    """
    A lock file shared by every process (the frontend AND the CLI), so two
    writers never read-modify-write the history at the same moment and drop
    each other's run. A lock left behind by a crashed process is cleared
    after LOCK_STALE_SECONDS.
    """
    dashboard_dir.mkdir(parents=True, exist_ok=True)
    lock_path = dashboard_dir / LOCK_FILE_NAME
    deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
    while True:
        try:
            handle = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            try:
                if time.time() - lock_path.stat().st_mtime > LOCK_STALE_SECONDS:
                    lock_path.unlink()
                    continue
            except FileNotFoundError:
                continue
            if time.monotonic() > deadline:
                raise DashboardExportError(
                    f"Another screening is still writing the dashboard files ({lock_path.name} "
                    f"has been held for over {LOCK_TIMEOUT_SECONDS} seconds)."
                )
            time.sleep(0.05)
    try:
        os.close(handle)
        yield
    finally:
        try:
            lock_path.unlink()
        except FileNotFoundError:
            pass


def latest_per_application(history: list) -> list:
    """
    One row per Application ID: the run with the latest Screened At. On a tie
    the row recorded later wins. Sorted by Application ID.
    """
    latest = {}
    for row in history:
        application_id = row.get("Application ID") or ""
        current = latest.get(application_id)
        if current is None or (row.get("Screened At") or "") >= (current.get("Screened At") or ""):
            latest[application_id] = row
    return [latest[key] for key in sorted(latest)]


def write_records(records: list, dashboard_dir: Path | None = None) -> dict:
    """
    Add new runs to the history (skipping any Run ID already there), then
    rebuild application_status.csv from the full history.

    Returns {"added": n, "skipped_duplicates": n, "history_rows": n,
             "applications": n, "dashboard_dir": path}.
    """
    dashboard_dir = Path(dashboard_dir or get_dashboard_dir())
    with _WRITE_LOCK, _folder_lock(dashboard_dir):
        pricing = load_pricing()
        history = [_fill_derived_columns(row, pricing) for row in read_history(dashboard_dir)]
        known_ids = {row.get("Run ID") for row in history}

        added = 0
        skipped = 0
        for record in records:
            if record["Run ID"] in known_ids:
                skipped += 1
                continue
            history.append({column: _cell(record.get(column)) for column in COLUMNS})
            known_ids.add(record["Run ID"])
            added += 1

        history.sort(key=lambda row: (row.get("Screened At") or "", row.get("Application ID") or ""))
        status_rows = latest_per_application(history)

        # Always (re)write both, so a deleted or hand-edited status file heals itself.
        _write_csv(dashboard_dir / HISTORY_FILE_NAME, history)
        _write_csv(dashboard_dir / STATUS_FILE_NAME, status_rows)

    return {
        "added": added,
        "skipped_duplicates": skipped,
        "history_rows": len(history),
        "applications": len(status_rows),
        "dashboard_dir": dashboard_dir,
    }


# ----------------------------------------------------------------------
# Entry points
# ----------------------------------------------------------------------

def record_screening(result: dict, record_source: str, screened_at: str | None = None,
                     processing_seconds: float | None = None,
                     dashboard_dir: Path | None = None) -> dict:
    """
    Record one finished screening run in both CSV files. Called by app.py and
    main.py after a run. Returns write_records()'s summary plus "run_id".

    Raises DashboardExportError if the files cannot be written; callers report
    that as a warning and keep the screening result.
    """
    screened_at = screened_at or format_timestamp()
    record = build_record(result, screened_at, record_source, processing_seconds)
    summary = write_records([record], dashboard_dir)
    summary["run_id"] = record["Run ID"]
    return summary


def sample_application_ids(data_dir: Path = DATA_DIR) -> set:
    """The application IDs of the fictional sample applications in data/."""
    ids = set()
    if not Path(data_dir).exists():
        return ids
    for details in Path(data_dir).glob("*/applicant_details.json"):
        try:
            application_id = json.loads(details.read_text(encoding="utf-8")).get("application_id")
        except (OSError, ValueError):
            continue
        if application_id:
            ids.add(application_id)
    return ids


def default_backfill_reports(outputs_dir: Path = OUTPUTS_DIR, data_dir: Path = DATA_DIR) -> list:
    """
    The saved Gemini reports of the sample applications in data/ -- the runs
    the frontend would have produced. Local (regex) reports and the extra
    ai_test_data application are left out unless asked for explicitly.
    """
    wanted = sample_application_ids(data_dir)
    reports = []
    for path in sorted(Path(outputs_dir).glob("*_gemini_report.json")):
        application_id = path.name.split("_")[0]
        if application_id in wanted:
            reports.append(path)
    return reports


def backfill_from_reports(report_paths: list | None = None,
                          dashboard_dir: Path | None = None) -> dict:
    """
    Load saved JSON reports into the dashboard without any API call.

    The reports do not store when they were made, so each report file's last
    modified time is used as its screening time. Running this again adds
    nothing new: the same file gives the same Run ID.
    """
    paths = [Path(p) for p in (report_paths if report_paths is not None else default_backfill_reports())]
    records = []
    for path in paths:
        report = json.loads(path.read_text(encoding="utf-8"))
        screened_at = format_timestamp(datetime.fromtimestamp(path.stat().st_mtime))
        records.append(build_record(report, screened_at, SOURCE_BACKFILL))
    summary = write_records(records, dashboard_dir)
    summary["reports"] = [path.name for path in paths]
    return summary


def main(argv: list | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Build the Power BI dashboard CSV files from saved screening reports "
                    "(no API calls are made)."
    )
    parser.add_argument(
        "reports", nargs="*",
        help="Report JSON files to load. Default: the saved Gemini reports of the "
             "sample applications in data/.",
    )
    args = parser.parse_args(argv)

    summary = backfill_from_reports(args.reports or None)
    print(f"Reports read: {len(summary['reports'])}")
    for name in summary["reports"]:
        print(f"  {name}")
    print(f"New runs added: {summary['added']}  (already present, skipped: {summary['skipped_duplicates']})")
    print(f"Screening history rows: {summary['history_rows']}")
    print(f"Applications in status file: {summary['applications']}")
    print(f"Folder: {summary['dashboard_dir']}")


if __name__ == "__main__":
    main()
