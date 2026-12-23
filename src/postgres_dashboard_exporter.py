"""
postgres_dashboard_exporter.py

Stores dashboard records in the Supabase PostgreSQL reporting tables:

    reporting.screening_history    one row per screening run   (key "Run ID")
    reporting.application_status   latest run per application  (key "Application ID")

The records are exactly the ones the CSV exporter builds
(dashboard_exporter.build_record): the same 28 columns, already masked and
credential-filtered. This module only converts them to the destination
column types and writes them; it never changes a screening result.

How a write works
-----------------
1. Every record is checked again before it leaves the machine: a well-formed
   run ID and application ID, and no unmasked account, PAN or Aadhaar-like
   number, e-mail address or API credential in any cell.
2. Settings are loaded (src/database.py): verified TLS, no administrator
   account. After connecting, the session's role is checked to be the
   restricted writer role.
3. The destination column types are read from information_schema (once per
   process) and every value is converted strictly to its column's type; the
   conflict keys must be backed by a unique constraint.
4. One transaction writes both tables:
     * screening_history: INSERT ... ON CONFLICT ("Run ID") DO NOTHING, so a
       run already stored is skipped, never duplicated;
     * application_status: INSERT ... ON CONFLICT ("Application ID") DO UPDATE
       ... WHERE stored "Screened At" <= incoming "Screened At", so only a
       result at least as recent replaces the stored one.
   If any statement fails, both tables roll back.

Every failure is raised as DashboardSyncError with a message that is safe to
show: no credentials, no applicant documents.
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from psycopg import sql

from src import database
from src.dashboard_exporter import _CREDENTIAL_PATTERNS, COLUMNS, TIMESTAMP_FORMAT, _cell
from src.masking import mask_text

DEST_SCHEMA = "reporting"
RUN_ID_COLUMN = "Run ID"
APPLICATION_ID_COLUMN = "Application ID"
SCREENED_AT_COLUMN = "Screened At"

# Columns whose values must stay text in the database: IDs, and version
# labels such as "1.0" or "2.0 (optimised)" that a numeric column would mangle.
TEXT_ONLY_COLUMNS = (RUN_ID_COLUMN, APPLICATION_ID_COLUMN, "Policy Version", "Prompt Version")

RUN_ID_PATTERN = re.compile(r"RUN-[0-9A-F]{16}")
# Application IDs come from the uploaded form, so any short, plain ID is
# accepted (APP001, RH-2026-101, ...); masking is checked separately.
APPLICATION_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-]{0,39}")
EMAIL_PATTERN = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")

TEXT_TYPES = {"text", "character varying", "character"}
INTEGER_RANGES = {
    "smallint": (-(2**15), 2**15 - 1),
    "integer": (-(2**31), 2**31 - 1),
    "bigint": (-(2**63), 2**63 - 1),
}
DECIMAL_TYPES = {"numeric"}
FLOAT_TYPES = {"real", "double precision"}
TIMESTAMP_TYPES = {"timestamp without time zone", "timestamp with time zone"}
DATE_TYPES = {"date"}
SUPPORTED_TYPES = (
    TEXT_TYPES | set(INTEGER_RANGES) | DECIMAL_TYPES | FLOAT_TYPES | TIMESTAMP_TYPES | DATE_TYPES
)

_INTEGER_TEXT = re.compile(r"[+-]?\d+")
_DECIMAL_TEXT = re.compile(r"[+-]?(\d+(\.\d*)?|\.\d+)")
_TIMESTAMP_TEXT = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")
_DATE_TEXT = re.compile(r"\d{4}-\d{2}-\d{2}")


class DashboardSyncError(Exception):
    """The dashboard records were not stored in PostgreSQL; the message is safe to show."""


# ---------------------------------------------------------------------------
# Tables and columns
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReportingTable:
    key: str
    table: str
    conflict_column: str
    schema: str = DEST_SCHEMA

    @property
    def qualified_name(self) -> str:
        return f"{self.schema}.{self.table}"

    def identifier(self) -> sql.Identifier:
        return sql.Identifier(self.schema, self.table)


HISTORY_TABLE = ReportingTable("screening_history", "screening_history", RUN_ID_COLUMN)
STATUS_TABLE = ReportingTable("application_status", "application_status", APPLICATION_ID_COLUMN)
# History first: it is the audit trail.
TABLES = (HISTORY_TABLE, STATUS_TABLE)


@dataclass(frozen=True)
class ColumnInfo:
    """A destination column as information_schema describes it."""

    name: str
    data_type: str
    is_nullable: bool = True
    char_max_length: int | None = None
    numeric_precision: int | None = None
    numeric_scale: int | None = None
    has_default: bool = False


# The types the dashboard columns are expected to have; used to validate
# without a database (the migration's --offline mode and the tests). A live
# write always uses the real destination types instead.
EXPECTED_COLUMN_TYPES = {
    "Run ID": ("text", False),
    "Application ID": ("text", False),
    "Screened At": ("timestamp without time zone", False),
    "Loan Type": ("text", True),
    "Requested Loan Amount": ("numeric", True),
    "Currency": ("text", True),
    "Net Monthly Income": ("numeric", True),
    "Existing EMI": ("numeric", True),
    "Proposed EMI": ("numeric", True),
    "EMI To Income Ratio Pct": ("numeric", True),
    "Employment Tenure Months": ("integer", True),
    "Eligibility Status": ("text", False),
    "Screening Reason": ("text", True),
    "Missing Documents": ("text", True),
    "Missing Document Count": ("integer", True),
    "Unreadable Documents": ("text", True),
    "Risk Categories": ("text", True),
    "Risk Count": ("integer", True),
    "Execution Mode": ("text", True),
    "AI Model": ("text", True),
    "Input Tokens": ("integer", True),
    "Output Tokens": ("integer", True),
    "Total Tokens": ("integer", True),
    "Processing Time Seconds": ("numeric", True),
    "Record Source": ("text", True),
    "Policy Version": ("text", True),
    "Prompt Version": ("text", True),
    "Estimated Cost INR": ("numeric", True),
}


def expected_columns() -> dict:
    return {
        name: ColumnInfo(name=name, data_type=data_type, is_nullable=nullable)
        for name, (data_type, nullable) in EXPECTED_COLUMN_TYPES.items()
    }


def check_destination_columns(table, columns: dict) -> list:
    """The table must hold every dashboard column, with a type that can be filled."""
    if not columns:
        return [f"{table.qualified_name}: table not found, or this database role cannot see it."]
    errors = []
    for name in COLUMNS:
        column = columns.get(name)
        if column is None:
            errors.append(f"{table.qualified_name}: has no column named '{name}'.")
            continue
        if column.data_type not in SUPPORTED_TYPES:
            errors.append(
                f"{table.qualified_name}.\"{name}\": type '{column.data_type}' is not supported."
            )
        if name in TEXT_ONLY_COLUMNS and column.data_type not in TEXT_TYPES:
            errors.append(
                f"{table.qualified_name}.\"{name}\": must be a text column to keep values such as "
                f"'1.0' and 'APP001' exactly, but it is '{column.data_type}'."
            )
    if SCREENED_AT_COLUMN in columns and columns[SCREENED_AT_COLUMN].data_type not in TIMESTAMP_TYPES:
        errors.append(
            f"{table.qualified_name}.\"{SCREENED_AT_COLUMN}\": must be a timestamp column so screenings "
            f"can be compared by time, but it is '{columns[SCREENED_AT_COLUMN].data_type}'."
        )
    for name, column in columns.items():
        if name not in COLUMNS and not column.is_nullable and not column.has_default:
            errors.append(
                f"{table.qualified_name}.\"{name}\": is NOT NULL with no default, and the dashboard has "
                "no such column, so no row could be inserted."
            )
    return errors


# ---------------------------------------------------------------------------
# Privacy check and value conversion
# ---------------------------------------------------------------------------


def find_privacy_problems(cells: dict, run_id_pattern=RUN_ID_PATTERN,
                          application_id_pattern=APPLICATION_ID_PATTERN) -> list:
    """
    Problems with one record's text cells, named by column only: the
    offending value is never repeated, as it may be what must not leak.
    """
    problems = []
    if not run_id_pattern.fullmatch((cells.get(RUN_ID_COLUMN) or "").strip()):
        problems.append(f"'{RUN_ID_COLUMN}' is not in the RUN-<16 hex> format")
    if not application_id_pattern.fullmatch((cells.get(APPLICATION_ID_COLUMN) or "").strip()):
        problems.append(f"'{APPLICATION_ID_COLUMN}' is not a plain application identifier")
    for column, value in cells.items():
        if not value:
            continue
        # A Run ID is a hash held to its strict format above; an all-digit
        # hash must not be mistaken for an account number.
        if column != RUN_ID_COLUMN and mask_text(value) != value:
            problems.append(f"column '{column}' holds an unmasked ID or account number")
        if any(pattern.search(value) for pattern in _CREDENTIAL_PATTERNS):
            problems.append(f"column '{column}' holds what looks like a credential")
        if EMAIL_PATTERN.search(value):
            problems.append(f"column '{column}' holds an e-mail address")
    return problems


def record_to_cells(record: dict) -> dict:
    """A dashboard record rendered exactly as the CSV exporter writes it."""
    return {column: _cell(record.get(column)) for column in COLUMNS}


def _safe_preview(raw: str) -> str:
    """A short, masked view of a bad value for an error message."""
    preview = mask_text(raw.strip())
    if any(pattern.search(preview) for pattern in _CREDENTIAL_PATTERNS) or EMAIL_PATTERN.search(preview):
        return "<hidden>"
    return repr(preview[:40] + ("..." if len(preview) > 40 else ""))


def convert_value(raw: str, column: ColumnInfo, source_tz: timezone):
    """
    Turn one cell's text into the Python value psycopg sends for this column.
    A blank cell is NULL. Anything that does not fit raises ValueError.
    """
    text = (raw or "").strip()
    if text == "":
        if not column.is_nullable:
            raise ValueError("is blank, but the destination column is NOT NULL")
        return None

    data_type = column.data_type
    if data_type in TEXT_TYPES:
        if column.char_max_length is not None and len(raw) > column.char_max_length:
            raise ValueError(f"is {len(raw)} characters long; the column allows {column.char_max_length}")
        return raw  # kept exactly as written

    if data_type in INTEGER_RANGES:
        if not _INTEGER_TEXT.fullmatch(text):
            raise ValueError(f"{_safe_preview(raw)} is not a whole number")
        value = int(text)
        low, high = INTEGER_RANGES[data_type]
        if not low <= value <= high:
            raise ValueError(f"{value} is outside the {data_type} range")
        return value

    if data_type in DECIMAL_TYPES or data_type in FLOAT_TYPES:
        if not _DECIMAL_TEXT.fullmatch(text):
            raise ValueError(f"{_safe_preview(raw)} is not a plain decimal number")
        try:
            value = Decimal(text)
        except InvalidOperation as exc:  # pragma: no cover - the regex already guards this
            raise ValueError(f"{_safe_preview(raw)} is not a number") from exc
        if data_type in FLOAT_TYPES:
            return float(value)
        _check_numeric_fits(value, column)
        return value

    if data_type in TIMESTAMP_TYPES:
        if not _TIMESTAMP_TEXT.fullmatch(text):
            raise ValueError(f"{_safe_preview(raw)} is not a 'YYYY-MM-DD HH:MM:SS' timestamp")
        try:
            value = datetime.strptime(text, TIMESTAMP_FORMAT)
        except ValueError as exc:
            raise ValueError(f"{_safe_preview(raw)} is not a valid date and time") from exc
        if data_type == "timestamp with time zone":
            value = value.replace(tzinfo=source_tz)
        return value

    if data_type in DATE_TYPES:
        if not _DATE_TEXT.fullmatch(text):
            raise ValueError(f"{_safe_preview(raw)} is not a 'YYYY-MM-DD' date")
        try:
            return date.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(f"{_safe_preview(raw)} is not a valid date") from exc

    raise ValueError(f"the destination type '{data_type}' is not supported")


def _check_numeric_fits(value: Decimal, column: ColumnInfo) -> None:
    """PostgreSQL would silently round extra decimals: refuse them instead."""
    if column.numeric_precision is None:
        return  # unconstrained numeric
    scale = column.numeric_scale or 0
    # Trailing zeros after the point ("40.0") lose nothing, so count only
    # the significant decimal places.
    significant_decimals = max(0, -value.normalize().as_tuple().exponent)
    if significant_decimals > scale:
        raise ValueError(
            f"{value} has {significant_decimals} decimal places; numeric({column.numeric_precision},{scale}) "
            f"allows {scale}"
        )
    integer_digits = len(str(abs(int(value)))) if int(value) else 0
    if integer_digits > column.numeric_precision - scale:
        raise ValueError(f"{value} is too large for numeric({column.numeric_precision},{scale})")


def convert_cells(cells: dict, columns: dict, source_tz: timezone) -> tuple:
    """Convert one record's cells; returns (values, problems)."""
    values, problems = {}, []
    for name in COLUMNS:
        try:
            values[name] = convert_value(cells.get(name, ""), columns[name], source_tz)
        except ValueError as exc:
            problems.append(f"column '{name}': {exc}")
    return values, problems


def local_timezone() -> timezone:
    """The zone of this machine's clock, which format_timestamp() uses."""
    offset = datetime.now().astimezone().utcoffset() or timedelta(0)
    return timezone(offset)


# ---------------------------------------------------------------------------
# SQL
# ---------------------------------------------------------------------------

COLUMNS_QUERY = sql.SQL(
    "SELECT column_name, data_type, is_nullable, character_maximum_length, "
    "numeric_precision, numeric_scale, "
    "(column_default IS NOT NULL OR is_identity = 'YES' OR is_generated <> 'NEVER') AS has_default "
    "FROM information_schema.columns WHERE table_schema = %s AND table_name = %s "
    "ORDER BY ordinal_position"
)

# A single-column, non-partial unique index (primary key or unique
# constraint) is what ON CONFLICT (column) needs.
UNIQUE_KEY_QUERY = sql.SQL(
    "SELECT EXISTS ("
    " SELECT 1 FROM pg_index i"
    " JOIN pg_class c ON c.oid = i.indrelid"
    " JOIN pg_namespace n ON n.oid = c.relnamespace"
    " JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = i.indkey[0]"
    " WHERE n.nspname = %s AND c.relname = %s AND a.attname = %s"
    " AND i.indisunique AND i.indnkeyatts = 1 AND i.indpred IS NULL)"
)


def _column_list() -> sql.Composed:
    return sql.SQL(", ").join(sql.Identifier(name) for name in COLUMNS)


def _placeholders() -> sql.Composed:
    return sql.SQL(", ").join([sql.Placeholder()] * len(COLUMNS))


def build_history_insert(table) -> sql.Composed:
    """Insert a run; a run already in the table is left untouched."""
    return sql.SQL(
        "INSERT INTO {table} ({columns}) VALUES ({values}) "
        "ON CONFLICT ({key}) DO NOTHING RETURNING 1"
    ).format(
        table=table.identifier(),
        columns=_column_list(),
        values=_placeholders(),
        key=sql.Identifier(table.conflict_column),
    )


def build_status_upsert(table) -> sql.Composed:
    """
    Insert an application's latest status, or update the stored one only when
    the incoming screening is at least as recent. RETURNING gives TRUE for an
    insert and FALSE for an update; no row comes back when the stored record
    is newer and nothing changes.
    """
    updates = sql.SQL(", ").join(
        sql.SQL("{column} = EXCLUDED.{column}").format(column=sql.Identifier(name))
        for name in COLUMNS
        if name != table.conflict_column
    )
    screened_at = sql.Identifier(SCREENED_AT_COLUMN)
    return sql.SQL(
        "INSERT INTO {table} ({columns}) VALUES ({values}) "
        "ON CONFLICT ({key}) DO UPDATE SET {updates} "
        "WHERE {table}.{screened_at} IS NULL OR {table}.{screened_at} <= EXCLUDED.{screened_at} "
        "RETURNING (xmax = 0) AS inserted"
    ).format(
        table=table.identifier(),
        columns=_column_list(),
        values=_placeholders(),
        key=sql.Identifier(table.conflict_column),
        updates=updates,
        screened_at=screened_at,
    )


def build_count(table) -> sql.Composed:
    return sql.SQL("SELECT count(*) FROM {table}").format(table=table.identifier())


def build_fetch_existing(table) -> sql.Composed:
    return sql.SQL("SELECT {key}, {screened_at} FROM {table} WHERE {key} = ANY(%s)").format(
        key=sql.Identifier(table.conflict_column),
        screened_at=sql.Identifier(SCREENED_AT_COLUMN),
        table=table.identifier(),
    )


# ---------------------------------------------------------------------------
# Database access
# ---------------------------------------------------------------------------


class PostgresGateway:
    """Every statement the dashboard writes send, through one autocommit connection."""

    def __init__(self, connection):
        self.connection = connection

    @contextmanager
    def transaction(self):
        """BEGIN ... COMMIT; ROLLBACK if the block raises (autocommit connection)."""
        with self.connection.transaction():
            yield

    def fetch_columns(self, table) -> dict:
        with self.connection.cursor() as cur:
            cur.execute(COLUMNS_QUERY, (table.schema, table.table))
            return {
                row[0]: ColumnInfo(
                    name=row[0],
                    data_type=row[1],
                    is_nullable=(row[2] == "YES"),
                    char_max_length=row[3],
                    numeric_precision=row[4],
                    numeric_scale=row[5],
                    has_default=bool(row[6]),
                )
                for row in cur.fetchall()
            }

    def has_unique_key(self, table) -> bool:
        with self.connection.cursor() as cur:
            cur.execute(UNIQUE_KEY_QUERY, (table.schema, table.table, table.conflict_column))
            return bool(cur.fetchone()[0])

    def count_rows(self, table) -> int:
        with self.connection.cursor() as cur:
            cur.execute(build_count(table))
            return int(cur.fetchone()[0])

    def fetch_existing(self, table, keys: list) -> dict:
        """Stored "Screened At" for each key already in the table."""
        with self.connection.cursor() as cur:
            cur.execute(build_fetch_existing(table), (list(keys),))
            return {row[0]: row[1] for row in cur.fetchall()}

    def insert_history_row(self, table, values: dict) -> bool:
        with self.connection.cursor() as cur:
            cur.execute(build_history_insert(table), [values[name] for name in COLUMNS])
            return cur.fetchone() is not None

    def upsert_status_row(self, table, values: dict) -> str:
        """Returns 'inserted', 'updated' or 'skipped'."""
        with self.connection.cursor() as cur:
            cur.execute(build_status_upsert(table), [values[name] for name in COLUMNS])
            row = cur.fetchone()
        if row is None:
            return "skipped"
        return "inserted" if row[0] else "updated"


# Destination columns, read once per process per database and table.
_SCHEMA_CACHE: dict = {}


def clear_schema_cache() -> None:
    _SCHEMA_CACHE.clear()


def destination_columns(gateway, settings, table) -> dict:
    """The table's columns, checked once: types, and a unique conflict key."""
    cache_key = (settings.host, settings.port, settings.dbname, table.schema, table.table)
    if cache_key not in _SCHEMA_CACHE:
        columns = gateway.fetch_columns(table)
        problems = check_destination_columns(table, columns)
        if not problems and not gateway.has_unique_key(table):
            problems.append(
                f"{table.qualified_name}: needs a primary key or unique constraint on "
                f"\"{table.conflict_column}\"."
            )
        if problems:
            raise DashboardSyncError("The reporting table does not match the dashboard: " + " ".join(problems))
        _SCHEMA_CACHE[cache_key] = columns
    return _SCHEMA_CACHE[cache_key]


# ---------------------------------------------------------------------------
# Writing records
# ---------------------------------------------------------------------------


def write_records(records: list, env: dict | None = None, connect_fn=None,
                  source_tz: timezone | None = None) -> dict:
    """
    Store dashboard records (dicts from dashboard_exporter.build_record, or
    their CSV-cell text) in both reporting tables, in ONE transaction.

    Returns {"history_inserted": n, "history_skipped_duplicates": n,
             "status_inserted": n, "status_updated": n,
             "status_skipped_older": n, "run_ids": [...]}.
    Raises DashboardSyncError (safe to show) if nothing could be stored.
    """
    cells_list = [record_to_cells(record) for record in records]
    problems = []
    for cells in cells_list:
        for problem in find_privacy_problems(cells):
            problems.append(f"run {cells.get(RUN_ID_COLUMN) or '?'}: {problem}")
    if problems:
        raise DashboardSyncError("A dashboard record failed the masking check and was not sent: "
                                 + "; ".join(problems) + ".")

    settings = None
    connection = None
    try:
        settings = database.load_db_settings(env)
        database.assert_not_admin_user(settings)
        connection = database.connect(settings, connect_fn, application_name="loan-prescreener-dashboard")
        database.check_writer_role(connection, settings)
        gateway = PostgresGateway(connection)

        tz = source_tz or local_timezone()
        prepared = []
        for cells in cells_list:
            values_by_table, conversion_problems = {}, []
            for table in TABLES:
                values, table_problems = convert_cells(cells, destination_columns(gateway, settings, table), tz)
                values_by_table[table.key] = values
                conversion_problems.extend(f"{table.qualified_name} {p}" for p in table_problems)
            if conversion_problems:
                raise DashboardSyncError(
                    f"Run {cells[RUN_ID_COLUMN]} does not fit the reporting tables: "
                    + "; ".join(conversion_problems) + "."
                )
            prepared.append(values_by_table)

        summary = {
            "history_inserted": 0, "history_skipped_duplicates": 0,
            "status_inserted": 0, "status_updated": 0, "status_skipped_older": 0,
            "run_ids": [cells[RUN_ID_COLUMN] for cells in cells_list],
        }
        with gateway.transaction():
            for values_by_table in prepared:
                if gateway.insert_history_row(HISTORY_TABLE, values_by_table[HISTORY_TABLE.key]):
                    summary["history_inserted"] += 1
                else:
                    summary["history_skipped_duplicates"] += 1
                outcome = gateway.upsert_status_row(STATUS_TABLE, values_by_table[STATUS_TABLE.key])
                key = {"inserted": "status_inserted", "updated": "status_updated"}.get(outcome, "status_skipped_older")
                summary[key] += 1
        return summary

    except DashboardSyncError:
        raise
    except database.DatabaseError as exc:
        raise DashboardSyncError(str(exc)) from None
    except Exception as exc:  # psycopg errors during the write: rolled back
        raise DashboardSyncError(
            f"The reporting database rejected the write and nothing was stored "
            f"({type(exc).__name__}: {database.scrub(exc, settings)})."
        ) from None
    finally:
        database.close_quietly(connection)
