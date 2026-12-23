"""
dashboard_storage.py

Where a finished screening run is recorded for the dashboard, chosen with
DASHBOARD_STORAGE in .env:

    csv          (default) the two local CSV files in dashboard/, exactly as
                 before -- dashboard_exporter.record_screening().
    postgresql   the Supabase reporting tables, which are then the
                 authoritative record (postgres_dashboard_exporter).

Both modes build the same 28-column, masked record
(dashboard_exporter.build_record), so the data is identical wherever it goes.

PostgreSQL mode
---------------
* The database write decides success. If it fails, DashboardSyncError is
  raised with a message that is safe to show, and the caller must tell the
  user: the screening result itself is unaffected, but the dashboard was NOT
  updated. Nothing is retried by re-running Gemini.
* The failed record (the masked dashboard row only, no documents) is kept in
  dashboard/pending_postgres_sync.jsonl, and can be sent again later, with no
  AI call, by:  python -m src.dashboard_storage --retry-pending
  It is also sent automatically, in the same transaction, with the next
  successful dashboard write (the only route on a hosted app with no shell).
  Re-sending is safe: a run already stored is skipped by its Run ID.
  On hosts whose disk is not permanent (Streamlit Community Cloud) the file
  is lost when the app restarts, so a failed sync must still be reported.
* While the Power BI report still reads the CSV files, DASHBOARD_CSV_MIRROR
  (default true) also writes the CSV files, but only AFTER the database has
  committed, so the CSV never shows a run the database does not hold. A
  mirror failure is reported as a warning; the database already has the run.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from src import dashboard_exporter, postgres_dashboard_exporter
from src.postgres_dashboard_exporter import DashboardSyncError

STORAGE_CSV = "csv"
STORAGE_POSTGRESQL = "postgresql"
_STORAGE_ALIASES = {
    "": STORAGE_CSV,
    "csv": STORAGE_CSV,
    "postgresql": STORAGE_POSTGRESQL,
    "postgres": STORAGE_POSTGRESQL,
}
PENDING_FILE_NAME = "pending_postgres_sync.jsonl"

__all__ = [
    "DashboardSyncError",
    "STORAGE_CSV",
    "STORAGE_POSTGRESQL",
    "get_storage_mode",
    "record_screening",
    "retry_pending",
]


def get_storage_mode(env: dict | None = None) -> str:
    env = os.environ if env is None else env
    value = (env.get("DASHBOARD_STORAGE") or "").strip().lower()
    if value not in _STORAGE_ALIASES:
        raise DashboardSyncError(
            "DASHBOARD_STORAGE in .env must be 'csv' or 'postgresql'; the dashboard was not updated."
        )
    return _STORAGE_ALIASES[value]


def csv_mirror_enabled(env: dict | None = None) -> bool:
    env = os.environ if env is None else env
    return (env.get("DASHBOARD_CSV_MIRROR") or "true").strip().lower() not in ("false", "0", "no", "off")


def destination_label(mode: str) -> str:
    return "PostgreSQL (Supabase)" if mode == STORAGE_POSTGRESQL else "CSV files"


# ---------------------------------------------------------------------------
# The pending-sync file
# ---------------------------------------------------------------------------


def pending_path() -> Path:
    return dashboard_exporter.get_dashboard_dir() / PENDING_FILE_NAME


def _read_pending() -> list:
    path = pending_path()
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            records.append(json.loads(line))
    return records


def _write_pending(records: list) -> None:
    path = pending_path()
    if not records:
        if path.exists():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    unique = {}
    for record in records:
        unique[record["Run ID"]] = record  # one entry per run
    temp = path.with_suffix(".tmp")
    temp.write_text("".join(json.dumps(r, ensure_ascii=True) + "\n" for r in unique.values()), encoding="utf-8")
    os.replace(temp, path)


def _keep_for_retry(record: dict) -> bool:
    """Save a masked dashboard row for a later re-send. True if saved."""
    try:
        cells = postgres_dashboard_exporter.record_to_cells(record)
        if postgres_dashboard_exporter.find_privacy_problems(cells):
            return False  # never keep a record that failed the masking check
        _write_pending(_read_pending() + [cells])
        return True
    except (OSError, ValueError):
        return False


def pending_count() -> int:
    try:
        return len(_read_pending())
    except (OSError, ValueError):
        return 0


# ---------------------------------------------------------------------------
# Recording a run
# ---------------------------------------------------------------------------


def record_screening(result: dict, record_source: str, screened_at: str | None = None,
                     processing_seconds: float | None = None, env: dict | None = None,
                     connect_fn=None) -> dict:
    """
    Record one finished screening run in the configured dashboard storage.

    Returns {"storage", "destination", "run_id", ...details}. In PostgreSQL
    mode a CSV mirror problem is returned as "csv_mirror_error", never raised.

    Raises:
      dashboard_exporter.DashboardExportError  CSV mode: the files could not be written.
      DashboardSyncError                       PostgreSQL mode: the database was NOT updated.
    """
    mode = get_storage_mode(env)
    if mode == STORAGE_CSV:
        summary = dashboard_exporter.record_screening(
            result, record_source=record_source, screened_at=screened_at,
            processing_seconds=processing_seconds,
        )
        summary.update(storage=STORAGE_CSV, destination=destination_label(STORAGE_CSV))
        return summary

    screened_at = screened_at or dashboard_exporter.format_timestamp()
    record = dashboard_exporter.build_record(result, screened_at, record_source, processing_seconds)
    # Rows that failed earlier ride along in the same transaction, so they
    # reach the database with the next successful write even where nobody can
    # run --retry-pending (e.g. a hosted app with no shell). Safe: a run that
    # is already stored is skipped by its Run ID.
    try:
        pending = _read_pending()
    except (OSError, ValueError):
        pending = []  # an unreadable pending file must never block a new run
    try:
        summary = postgres_dashboard_exporter.write_records(pending + [record], env=env, connect_fn=connect_fn)
    except DashboardSyncError as exc:
        saved = _keep_for_retry(record)
        suffix = (
            " The dashboard row was saved locally and will be sent again, without any AI call, "
            "with the next successful dashboard update, or now with: "
            "python -m src.dashboard_storage --retry-pending"
            if saved else ""
        )
        raise DashboardSyncError(f"{exc}{suffix}") from None

    if pending:
        try:
            _write_pending([])
        except OSError:
            pass  # re-sending later is harmless: stored runs are skipped
    summary.update(storage=STORAGE_POSTGRESQL, destination=destination_label(STORAGE_POSTGRESQL),
                   run_id=record["Run ID"], pending_sent=len(pending))
    if csv_mirror_enabled(env):
        try:
            dashboard_exporter.write_records(pending + [record])
            summary["csv_mirror"] = "updated"
        except (dashboard_exporter.DashboardExportError, OSError) as exc:
            summary["csv_mirror_error"] = str(exc)
    return summary


def retry_pending(env: dict | None = None, connect_fn=None) -> dict:
    """
    Send every saved, not-yet-stored dashboard row to PostgreSQL in one
    transaction. No AI call is made. On success the pending file is cleared
    (and the CSV mirror updated, if enabled).
    """
    records = _read_pending()
    if not records:
        return {"pending": 0}
    summary = postgres_dashboard_exporter.write_records(records, env=env, connect_fn=connect_fn)
    _write_pending([])
    if csv_mirror_enabled(env):
        try:
            dashboard_exporter.write_records(records)
            summary["csv_mirror"] = "updated"
        except (dashboard_exporter.DashboardExportError, OSError) as exc:
            summary["csv_mirror_error"] = str(exc)
    summary["pending"] = len(records)
    return summary


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Dashboard storage tools (no AI calls are made)."
    )
    parser.add_argument("--retry-pending", action="store_true",
                        help="send dashboard rows that failed to reach PostgreSQL again")
    parser.add_argument("--status", action="store_true", help="show the storage mode and pending rows")
    args = parser.parse_args(argv)

    from dotenv import load_dotenv

    load_dotenv(override=False)
    try:
        mode = get_storage_mode()
    except DashboardSyncError as exc:
        print(exc)
        return 2
    if args.retry_pending:
        try:
            summary = retry_pending()
        except DashboardSyncError as exc:
            print(f"Dashboard synchronisation FAILED, nothing was stored: {exc}")
            return 1
        if not summary["pending"]:
            print("No pending dashboard rows.")
        else:
            print(f"Sent {summary['pending']} pending row(s): {summary['history_inserted']} run(s) added, "
                  f"{summary['history_skipped_duplicates']} already stored.")
            if summary.get("csv_mirror_error"):
                print(f"Warning: the CSV mirror was not updated: {summary['csv_mirror_error']}")
        return 0
    print(f"Dashboard storage: {destination_label(mode)}")
    print(f"Pending PostgreSQL rows: {pending_count()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
