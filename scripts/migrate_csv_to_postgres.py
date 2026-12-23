"""
migrate_csv_to_postgres.py

One-time migration of the two Power BI dashboard CSV files into the
reporting tables in Supabase PostgreSQL:

    dashboard/application_status.csv  ->  reporting.application_status
    dashboard/screening_history.csv   ->  reporting.screening_history

Both CSV files carry the same 28 columns (src/dashboard_exporter.COLUMNS) and
the destination tables already exist with those exact column names. This
script never creates, alters or drops a table, and it does not touch the
screening logic, the CSV exporter, the Power BI report or the Gemini
integration.

What it does, in order
----------------------
1. Reads both CSV files (UTF-8 with a byte-order mark) and checks the header
   is exactly the 28 exporter columns, in order.
2. Checks every record is fictional and masked: application and run IDs have
   the project's fictional formats, and no cell holds an unmasked account,
   PAN or Aadhaar-like number, an e-mail address or an API credential. A
   failing cell is reported by line and column only, never by its value.
3. Checks the two files agree: no duplicate Application ID in the status
   file, no duplicate Run ID in the history file, and every status row is
   the same record as its run in the history file.
4. Reads the destination column types from the database (information_schema)
   and converts every value to that type. A blank cell becomes NULL. Whole
   numbers, decimals and timestamps are parsed strictly; a value that does
   not fit (wrong format, out of range, too many decimal places, NULL in a
   NOT NULL column) stops the migration with the line and column named.
   Policy Version and Prompt Version must be text columns, so "1.0" is never
   turned into the number 1.
5. Writes both tables in ONE transaction, with parameterised SQL and quoted
   identifiers:
     * reporting.screening_history: conflict key "Run ID"; a run already in
       the table is left as it is (ON CONFLICT DO NOTHING), so no duplicate
       runs are inserted.
     * reporting.application_status: conflict key "Application ID"; an
       existing row is updated only when the incoming "Screened At" is at
       least as recent as the stored one.
   Before committing it re-reads the tables and checks every source record
   arrived (or a newer one is already there) and that the row counts add
   up. Any failure rolls the whole transaction back.
6. Prints a report of source counts, database counts before and after, and
   rows inserted / updated / skipped, and saves it as JSON in
   outputs/migration/ (counts only, no record values).

Modes
-----
    python scripts/migrate_csv_to_postgres.py --offline
        Validate the CSV files against the expected column types, without
        connecting to any database.

    python scripts/migrate_csv_to_postgres.py --dry-run
        Connect READ-ONLY, validate against the real destination types and
        show what the migration would insert, update and skip. Writes nothing.

    python scripts/migrate_csv_to_postgres.py --confirm
        Run the migration. Without --confirm (and without --dry-run or
        --offline) the script refuses to write.

Database settings
-----------------
Read from the project's .env file through src/database.py: DB_HOST, DB_PORT,
DB_NAME, DB_USER, DB_PASSWORD, DB_SSL_MODE and DB_SSL_ROOT_CERT. Only
verified TLS is accepted: DB_SSL_MODE must be verify-full or verify-ca, and
DB_SSL_ROOT_CERT must name the server's CA certificate (a relative path is
taken from the project folder). Credentials are never printed: the settings
object hides them, and any database error message is scrubbed of the host,
user and password before it is shown. The connection is in autocommit mode,
so the migration's transaction is a real BEGIN ... COMMIT, and a dry run's
session is set read-only.

The column types, value conversion, privacy check and SQL are shared with the
application's PostgreSQL dashboard exporter (src/postgres_dashboard_exporter.py).

Timestamps
----------
The CSV timestamps are local times without a zone ("YYYY-MM-DD HH:MM:SS").
For a "timestamp with time zone" column they are read as UTC+05:30 (India
Standard Time), or the offset given with --source-utc-offset, so Supabase
(which runs in UTC) stores the true moment. A "timestamp without time zone"
column stores them exactly as written.

Exit codes: 0 success, 1 invalid source data, 2 configuration, connection
or destination-schema problem, 3 migration failed and was rolled back.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from dotenv import load_dotenv  # noqa: E402
from psycopg import sql  # noqa: E402

from src import database  # noqa: E402
from src.dashboard_exporter import COLUMNS, TIMESTAMP_FORMAT  # noqa: E402
from src.database import DbSettings, scrub  # noqa: E402,F401  (re-exported for callers)
from src.postgres_dashboard_exporter import (  # noqa: E402,F401  (shared with the app)
    APPLICATION_ID_COLUMN,
    DEST_SCHEMA,
    EXPECTED_COLUMN_TYPES,
    RUN_ID_COLUMN,
    RUN_ID_PATTERN,
    SCREENED_AT_COLUMN,
    TEXT_ONLY_COLUMNS,
    ColumnInfo,
    PostgresGateway,
    build_count,
    build_fetch_existing,
    build_history_insert,
    build_status_upsert,
    check_destination_columns,
    convert_value,
    expected_columns,
    find_privacy_problems,
)

DASHBOARD_DIR = PROJECT_ROOT / "dashboard"
REPORT_DIR = PROJECT_ROOT / "outputs" / "migration"
ENV_FILE = PROJECT_ROOT / ".env"

# The fictional application IDs this project generates: the sample files
# (APP001 ...) and the rehearsal files (RH-2026-101 ...).
APPLICATION_ID_PATTERN = re.compile(r"APP\d{3,}|RH-\d{4}-\d{3}")

DEFAULT_SOURCE_UTC_OFFSET = "+05:30"

EXIT_OK = 0
EXIT_INVALID_DATA = 1
EXIT_CONFIG = 2
EXIT_MIGRATION_FAILED = 3

MAX_ERRORS_SHOWN = 100


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------


class MigrationError(Exception):
    """A problem that stops the migration; carries every message found."""

    def __init__(self, messages, exit_code=EXIT_INVALID_DATA):
        if isinstance(messages, str):
            messages = [messages]
        self.messages = list(messages)
        self.exit_code = exit_code
        super().__init__("; ".join(self.messages))


@dataclass(frozen=True)
class TableSpec:
    """One CSV file and the table it migrates into."""

    key: str
    csv_path: Path
    table: str
    conflict_column: str
    schema: str = DEST_SCHEMA

    @property
    def qualified_name(self) -> str:
        return f"{self.schema}.{self.table}"

    def identifier(self) -> sql.Identifier:
        return sql.Identifier(self.schema, self.table)


def default_specs(status_csv: Path | None = None, history_csv: Path | None = None) -> dict:
    """The two migrations. History is written first: it is the audit trail."""
    return {
        "screening_history": TableSpec(
            key="screening_history",
            csv_path=Path(history_csv or DASHBOARD_DIR / "screening_history.csv"),
            table="screening_history",
            conflict_column=RUN_ID_COLUMN,
        ),
        "application_status": TableSpec(
            key="application_status",
            csv_path=Path(status_csv or DASHBOARD_DIR / "application_status.csv"),
            table="application_status",
            conflict_column=APPLICATION_ID_COLUMN,
        ),
    }


@dataclass
class SourceRow:
    line: int
    raw: dict


@dataclass
class TablePlan:
    """What the migration will do (or did) to one table."""

    spec: TableSpec
    source_rows: int = 0
    db_rows_before: int | None = None
    to_insert: int = 0
    to_update: int = 0
    to_skip: int = 0
    inserted: int = 0
    updated: int = 0
    skipped: int = 0
    db_rows_after: int | None = None
    skip_reason: str = ""

    def as_dict(self) -> dict:
        return {
            "table": self.spec.qualified_name,
            "source_csv": _display_path(self.spec.csv_path),
            "conflict_key": self.spec.conflict_column,
            "source_rows": self.source_rows,
            "db_rows_before": self.db_rows_before,
            "planned": {"insert": self.to_insert, "update": self.to_update, "skip": self.to_skip},
            "result": {"inserted": self.inserted, "updated": self.updated, "skipped": self.skipped},
            "db_rows_after": self.db_rows_after,
            "skip_reason": self.skip_reason,
        }


# ---------------------------------------------------------------------------
# Reading and checking the CSV files
# ---------------------------------------------------------------------------


def _display_path(path: Path) -> str:
    try:
        return str(Path(path).resolve().relative_to(PROJECT_ROOT))
    except ValueError:
        return str(path)


def read_source_csv(path: Path) -> list:
    """Read one dashboard CSV; the header must be exactly the 28 exporter columns."""
    path = Path(path)
    if not path.is_file():
        raise MigrationError(f"{_display_path(path)}: file not found.", EXIT_INVALID_DATA)

    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, None)
        if header is None:
            raise MigrationError(f"{_display_path(path)}: the file is empty.")
        if header != COLUMNS:
            missing = [c for c in COLUMNS if c not in header]
            extra = [c for c in header if c not in COLUMNS]
            details = []
            if missing:
                details.append("missing " + ", ".join(repr(c) for c in missing))
            if extra:
                details.append("unexpected " + ", ".join(repr(c) for c in extra))
            if not details:
                details.append("the columns are in a different order")
            raise MigrationError(
                f"{_display_path(path)}: header does not match the {len(COLUMNS)} dashboard "
                f"columns ({'; '.join(details)})."
            )

        rows, errors = [], []
        for cells in reader:
            line = reader.line_num
            if not cells:  # a completely empty line
                continue
            if len(cells) != len(COLUMNS):
                errors.append(
                    f"{_display_path(path)}: line {line} has {len(cells)} cells, expected {len(COLUMNS)}."
                )
                continue
            rows.append(SourceRow(line=line, raw=dict(zip(COLUMNS, cells))))

    if errors:
        raise MigrationError(errors)
    return rows


def check_fictional_and_masked(spec: TableSpec, rows: list) -> list:
    """
    Every record must be fictional and masked before it leaves this machine.
    Problems are reported by line and column only: the offending value is
    never printed, because it may be the very thing that must not leak.
    """
    errors = []
    name = _display_path(spec.csv_path)
    for row in rows:
        problems = find_privacy_problems(row.raw, application_id_pattern=APPLICATION_ID_PATTERN)
        errors.extend(f"{name}: line {row.line}, {problem}." for problem in problems)
    return errors


def check_source_consistency(status_rows: list, history_rows: list, specs: dict) -> list:
    """Duplicate keys, and every status row matching its run in the history."""
    errors = []
    status_name = _display_path(specs["application_status"].csv_path)
    history_name = _display_path(specs["screening_history"].csv_path)

    seen_apps = {}
    for row in status_rows:
        app_id = row.raw[APPLICATION_ID_COLUMN]
        if app_id in seen_apps:
            errors.append(
                f"{status_name}: duplicate Application ID {app_id} on lines {seen_apps[app_id]} and {row.line}."
            )
        else:
            seen_apps[app_id] = row.line

    history_by_run = {}
    for row in history_rows:
        run_id = row.raw[RUN_ID_COLUMN]
        if run_id in history_by_run:
            errors.append(
                f"{history_name}: duplicate Run ID {run_id} on lines "
                f"{history_by_run[run_id].line} and {row.line}."
            )
        else:
            history_by_run[run_id] = row

    for row in status_rows:
        run_id = row.raw[RUN_ID_COLUMN]
        match = history_by_run.get(run_id)
        if match is None:
            errors.append(f"{status_name}: line {row.line}, Run ID {run_id} is not in {history_name}.")
        elif match.raw != row.raw:
            differing = [c for c in COLUMNS if match.raw[c] != row.raw[c]]
            errors.append(
                f"{status_name}: line {row.line} differs from {history_name} line {match.line} "
                f"for the same run in: {', '.join(differing)}."
            )
    return errors


# ---------------------------------------------------------------------------
# Destination types and value conversion
# ---------------------------------------------------------------------------


def parse_utc_offset(text: str) -> timezone:
    match = re.fullmatch(r"([+-])(\d{2}):(\d{2})", text.strip())
    if not match:
        raise MigrationError(f"--source-utc-offset must look like +05:30, not {text!r}.", EXIT_CONFIG)
    sign = 1 if match.group(1) == "+" else -1
    delta = timedelta(hours=int(match.group(2)), minutes=int(match.group(3)))
    return timezone(sign * delta)


def convert_rows(spec: TableSpec, rows: list, columns: dict, source_tz: timezone) -> tuple:
    """Convert every row; collect every problem rather than stopping at the first."""
    converted, errors = [], []
    name = _display_path(spec.csv_path)
    for row in rows:
        values, row_failed = {}, False
        for column_name in COLUMNS:
            try:
                values[column_name] = convert_value(row.raw[column_name], columns[column_name], source_tz)
            except ValueError as exc:
                row_failed = True
                errors.append(f"{name}: line {row.line}, column '{column_name}': {exc}.")
        if not row_failed:
            converted.append(values)
    return converted, errors


# ---------------------------------------------------------------------------
# Settings and connection (src/database.py)
# ---------------------------------------------------------------------------


def load_db_settings(env: dict) -> DbSettings:
    """Database settings from .env; verified TLS is required (src/database.py)."""
    try:
        return database.load_db_settings(env, project_root=PROJECT_ROOT)
    except database.DatabaseError as exc:
        raise MigrationError(str(exc), EXIT_CONFIG) from None


def connect(settings: DbSettings, connect_fn=None, read_only: bool = False):
    """An autocommit connection: the migration's transaction is a real BEGIN ... COMMIT."""
    return database.connect(settings, connect_fn, read_only=read_only,
                            application_name="loan-prescreener-csv-migration")


# ---------------------------------------------------------------------------
# Planning, migrating and verifying
# ---------------------------------------------------------------------------


def _key_of(spec: TableSpec, values: dict):
    return values[spec.conflict_column]


def _is_at_least_as_recent(incoming, stored) -> bool:
    return stored is None or (incoming is not None and stored <= incoming)


def plan_table(spec: TableSpec, rows: list, existing: dict, db_rows_before: int | None) -> TablePlan:
    """Work out inserts, updates and skips from what the table holds now."""
    plan = TablePlan(spec=spec, source_rows=len(rows), db_rows_before=db_rows_before)
    for values in rows:
        key = _key_of(spec, values)
        if key not in existing:
            plan.to_insert += 1
        elif spec.conflict_column == RUN_ID_COLUMN:
            plan.to_skip += 1  # this run is already stored
        elif _is_at_least_as_recent(values[SCREENED_AT_COLUMN], existing[key]):
            plan.to_update += 1
        else:
            plan.to_skip += 1  # the stored screening is newer
    if spec.conflict_column == RUN_ID_COLUMN:
        plan.skip_reason = "run already in the table"
    else:
        plan.skip_reason = "the stored screening is newer"
    return plan


def verify_table(gateway, spec: TableSpec, rows: list, plan: TablePlan) -> list:
    """After writing: every source record is there, and the counts add up."""
    problems = []
    keys = [_key_of(spec, values) for values in rows]
    stored = gateway.fetch_existing(spec, keys)
    for values in rows:
        key = _key_of(spec, values)
        if key not in stored:
            problems.append(f"{spec.qualified_name}: {spec.conflict_column} {key} is missing after the write.")
        elif spec.conflict_column == APPLICATION_ID_COLUMN and not _is_at_least_as_recent(
            stored[key], values[SCREENED_AT_COLUMN]
        ):
            problems.append(
                f"{spec.qualified_name}: {key} holds an older screening than the source after the write."
            )
    plan.db_rows_after = gateway.count_rows(spec)
    expected_after = (plan.db_rows_before or 0) + plan.inserted
    if plan.db_rows_after != expected_after:
        problems.append(
            f"{spec.qualified_name}: {plan.db_rows_after} rows after the write, expected "
            f"{plan.db_rows_before} before + {plan.inserted} inserted = {expected_after} "
            "(another process may be writing to the table)."
        )
    if plan.inserted + plan.updated + plan.skipped != plan.source_rows:
        problems.append(f"{spec.qualified_name}: not every source row was accounted for.")
    return problems


def migrate(gateway, specs: dict, converted: dict, plans: dict) -> None:
    """Write both tables in one transaction; any problem rolls everything back."""
    with gateway.transaction():
        for key, spec in specs.items():
            plan = plans[key]
            plan.db_rows_before = gateway.count_rows(spec)  # re-read inside the transaction
            for values in converted[key]:
                if spec.conflict_column == RUN_ID_COLUMN:
                    if gateway.insert_history_row(spec, values):
                        plan.inserted += 1
                    else:
                        plan.skipped += 1
                else:
                    outcome = gateway.upsert_status_row(spec, values)
                    setattr(plan, outcome, getattr(plan, outcome) + 1)
        problems = []
        for key, spec in specs.items():
            problems.extend(verify_table(gateway, spec, converted[key], plans[key]))
        if problems:
            raise MigrationError(problems, EXIT_MIGRATION_FAILED)


# ---------------------------------------------------------------------------
# Orchestration and reporting
# ---------------------------------------------------------------------------


def load_and_check_sources(specs: dict) -> dict:
    """Read both files and run every check that needs no database."""
    rows = {key: read_source_csv(spec.csv_path) for key, spec in specs.items()}
    errors = []
    for key, spec in specs.items():
        errors.extend(check_fictional_and_masked(spec, rows[key]))
    errors.extend(check_source_consistency(rows["application_status"], rows["screening_history"], specs))
    if errors:
        raise MigrationError(errors, EXIT_INVALID_DATA)
    return rows


def convert_all(specs: dict, rows: dict, columns_by_table: dict, source_tz: timezone) -> dict:
    converted, errors = {}, []
    for key, spec in specs.items():
        converted[key], table_errors = convert_rows(spec, rows[key], columns_by_table[key], source_tz)
        errors.extend(table_errors)
    if errors:
        raise MigrationError(errors, EXIT_INVALID_DATA)
    return converted


def write_report(report: dict, path: Path | None) -> Path:
    if path is None:
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = REPORT_DIR / f"migration_{report['mode']}_{stamp}.json"
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    return path


def print_summary(report: dict, out) -> None:
    out("")
    out(f"Migration report ({report['mode']}): {report['outcome']}")
    for table in report.get("tables", []):
        out(f"  {table['table']}  <-  {table['source_csv']}  (key: {table['conflict_key']})")
        out(f"    source rows            {table['source_rows']}")
        if table["db_rows_before"] is not None:
            out(f"    database rows before   {table['db_rows_before']}")
        planned = table["planned"]
        out(
            f"    planned                insert {planned['insert']}, update {planned['update']}, "
            f"skip {planned['skip']} ({table['skip_reason']})"
        )
        if report["mode"] == "migrate":
            result = table["result"]
            out(
                f"    done                   inserted {result['inserted']}, updated {result['updated']}, "
                f"skipped {result['skipped']}"
            )
            out(f"    database rows after    {table['db_rows_after']}")
    for message in report.get("errors", [])[:MAX_ERRORS_SHOWN]:
        out(f"  ! {message}")
    hidden = len(report.get("errors", [])) - MAX_ERRORS_SHOWN
    if hidden > 0:
        out(f"  ! ... and {hidden} more (see the JSON report)")


def run(args, env: dict, connect_fn=None, out=print) -> int:
    specs = default_specs(args.status_csv, args.history_csv)
    mode = "offline" if args.offline else ("dry-run" if args.dry_run else "migrate")
    report = {
        "mode": mode,
        "started_at": datetime.now().strftime(TIMESTAMP_FORMAT),
        "outcome": "failed",
        "tables": [],
        "errors": [],
    }
    settings = None
    connection = None
    exit_code = EXIT_OK
    try:
        if mode == "migrate" and not args.confirm:
            raise MigrationError(
                "Refusing to write without --confirm. Run with --dry-run first to see what would change.",
                EXIT_CONFIG,
            )
        source_tz = parse_utc_offset(args.source_utc_offset)

        out(f"Reading and checking {len(specs)} CSV files ...")
        rows = load_and_check_sources(specs)
        out("  header, fictional IDs, masking and file consistency: OK")

        if mode == "offline":
            columns = {key: expected_columns() for key in specs}
            converted = convert_all(specs, rows, columns, source_tz)
            plans = {key: plan_table(spec, converted[key], {}, None) for key, spec in specs.items()}
            out("  values against the expected column types (no database consulted): OK")
        else:
            settings = load_db_settings(env)
            out("Connecting to the database configured in .env (credentials hidden) ...")
            connection = connect(settings, connect_fn, read_only=(mode == "dry-run"))
            gateway = PostgresGateway(connection)

            columns, schema_errors = {}, []
            for key, spec in specs.items():
                columns[key] = gateway.fetch_columns(spec)
                table_errors = check_destination_columns(spec, columns[key])
                if not table_errors and not gateway.has_unique_key(spec):
                    table_errors.append(
                        f"{spec.qualified_name}: needs a primary key or unique constraint on "
                        f"\"{spec.conflict_column}\" for the conflict handling."
                    )
                schema_errors.extend(table_errors)
            if schema_errors:
                raise MigrationError(schema_errors, EXIT_CONFIG)
            out("  destination tables, column types and conflict keys: OK")

            converted = convert_all(specs, rows, columns, source_tz)
            out("  every value fits its destination column type: OK")

            plans = {}
            for key, spec in specs.items():
                keys = [_key_of(spec, values) for values in converted[key]]
                existing = gateway.fetch_existing(spec, keys)
                plans[key] = plan_table(spec, converted[key], existing, gateway.count_rows(spec))
            if mode != "dry-run":  # a dry run's session is read-only: nothing can be written
                out("Writing both tables in one transaction ...")
                migrate(gateway, specs, converted, plans)
                out("  committed; every source record verified in the database")

        report["tables"] = [plans[key].as_dict() for key in specs]
        report["outcome"] = "success" if mode == "migrate" else "validated, nothing written"
    except MigrationError as exc:
        exit_code = exc.exit_code
        report["errors"] = [scrub(message, settings) for message in exc.messages]
        if exit_code == EXIT_MIGRATION_FAILED:
            report["outcome"] = "failed, rolled back, nothing written"
    except database.DatabaseError as exc:  # connection or settings: already scrubbed
        exit_code = EXIT_CONFIG
        report["errors"] = [str(exc)]
    except Exception as exc:  # a database or network error: never show credentials
        exit_code = EXIT_MIGRATION_FAILED if mode == "migrate" and connection is not None else EXIT_CONFIG
        report["errors"] = [f"{type(exc).__name__}: {scrub(exc, settings)}"]
        if mode == "migrate" and connection is not None:
            report["outcome"] = "failed, rolled back, nothing written"
    finally:
        database.close_quietly(connection)

    report["finished_at"] = datetime.now().strftime(TIMESTAMP_FORMAT)
    print_summary(report, out)
    path = write_report(report, getattr(args, "report", None))
    out(f"Report saved to {_display_path(path)}")
    return exit_code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="One-time migration of the dashboard CSV files into Supabase PostgreSQL.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--offline", action="store_true",
                      help="validate the CSV files against the expected types; no database connection")
    mode.add_argument("--dry-run", action="store_true",
                      help="connect read-only, validate against the real tables and show the plan")
    mode.add_argument("--confirm", action="store_true", help="run the migration and write to the database")
    parser.add_argument("--status-csv", type=Path, help="default: dashboard/application_status.csv")
    parser.add_argument("--history-csv", type=Path, help="default: dashboard/screening_history.csv")
    parser.add_argument("--source-utc-offset", default=DEFAULT_SOURCE_UTC_OFFSET,
                        help="zone of the CSV timestamps, for timestamptz columns (default +05:30)")
    parser.add_argument("--env-file", type=Path, default=ENV_FILE, help="default: the project's .env")
    parser.add_argument("--report", type=Path, help="where to save the JSON report (default outputs/migration/)")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.env_file and Path(args.env_file).is_file():
        load_dotenv(args.env_file, override=False)
    return run(args, dict(os.environ))


if __name__ == "__main__":
    sys.exit(main())
