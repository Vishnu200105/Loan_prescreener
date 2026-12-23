"""
Tests for scripts/migrate_csv_to_postgres.py -- the one-time CSV to
PostgreSQL migration.

All offline: no database is contacted. The migration logic runs against an
in-memory fake of the two reporting tables, the SQL is checked as rendered
text, and the connection is a stub that records its arguments.
"""

import csv
import importlib.util
import json
import sys
import tempfile
from argparse import Namespace
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from src.dashboard_exporter import COLUMNS

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "migrate_csv_to_postgres.py"
_spec = importlib.util.spec_from_file_location("migrate_csv_to_postgres", SCRIPT)
mig = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = mig  # dataclasses look the module up while loading
_spec.loader.exec_module(mig)

IST = timezone(timedelta(hours=5, minutes=30))
FAKE_PASSWORD = "Fake-Pass-not-real-9xq"
# A placeholder CA file: verified TLS needs one to exist (it is never used to connect).
FAKE_CERT = Path(tempfile.mkdtemp(prefix="fake_ca_")) / "fake-root.crt"
FAKE_CERT.write_text("not a real certificate", encoding="utf-8")
FAKE_ENV = {
    "DB_HOST": "db.fake-project.example",
    "DB_PORT": "5432",
    "DB_NAME": "postgres",
    "DB_USER": "fake_user",
    "DB_PASSWORD": FAKE_PASSWORD,
    "DB_SSL_MODE": "verify-full",
    "DB_SSL_ROOT_CERT": str(FAKE_CERT),
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def make_row(run="RUN-0000000000000001", app="APP001", at="2026-12-21 15:22:36", **overrides):
    row = {column: "" for column in COLUMNS}
    row.update({
        "Run ID": run,
        "Application ID": app,
        "Screened At": at,
        "Loan Type": "Personal Loan",
        "Requested Loan Amount": "300000",
        "Currency": "INR",
        "Net Monthly Income": "45000",
        "Existing EMI": "10000",
        "Proposed EMI": "8000",
        "EMI To Income Ratio Pct": "40.0",
        "Employment Tenure Months": "24",
        "Eligibility Status": "Eligible",
        "Screening Reason": "All configured eligibility rules passed.",
        "Missing Document Count": "0",
        "Risk Count": "0",
        "Execution Mode": "Gemini AI (Google Gemini API)",
        "AI Model": "gemini-3.5-flash-lite",
        "Input Tokens": "2321",
        "Output Tokens": "1177",
        "Total Tokens": "3498",
        "Processing Time Seconds": "4.266",
        "Record Source": "Command line",
        "Policy Version": "1.0",
        "Prompt Version": "2.0 (optimised)",
        "Estimated Cost INR": "0.3202",
    })
    row.update(overrides)
    return row


def write_csv(path: Path, rows, header=COLUMNS):
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        for row in rows:
            writer.writerow([row.get(column, "") for column in header])
    return path


@pytest.fixture
def files(tmp_path):
    """A consistent pair of CSVs: two applications, three runs."""
    old = make_row(run="RUN-00000000000000A1", app="APP001", at="2026-12-13 21:04:36",
                   **{"Prompt Version": "1.0 (baseline)", "Estimated Cost INR": "0.553"})
    new = make_row(run="RUN-00000000000000A2", app="APP001", at="2026-12-21 15:22:36")
    other = make_row(run="RUN-00000000000000B1", app="APP006", at="2026-12-21 15:23:00",
                     **{"Eligibility Status": "Refer", "Missing Documents": "bank_statement.pdf",
                        "Missing Document Count": "1", "Input Tokens": "", "Output Tokens": "",
                        "Total Tokens": "", "Estimated Cost INR": ""})
    history = write_csv(tmp_path / "screening_history.csv", [old, new, other])
    status = write_csv(tmp_path / "application_status.csv", [new, other])
    return {"status": status, "history": history, "dir": tmp_path}


def specs_for(files):
    return mig.default_specs(files["status"], files["history"])


def args_for(files, **overrides):
    values = dict(offline=False, dry_run=False, confirm=False, status_csv=files["status"],
                  history_csv=files["history"], source_utc_offset="+05:30",
                  report=files["dir"] / "report.json")
    values.update(overrides)
    return Namespace(**values)


def db_columns(**type_overrides):
    """Destination columns as information_schema would describe them."""
    columns = mig.expected_columns()
    for name, column in type_overrides.items():
        columns[name] = column
    return columns


class FakeGateway:
    """The two reporting tables in memory, with real transaction rollback."""

    def __init__(self, columns=None, unique=True, status=None, history=None):
        self.columns = columns or db_columns()
        self.unique = unique
        self.tables = {"application_status": dict(status or {}), "screening_history": dict(history or {})}
        self.fail_after_writes = None
        self.writes = 0
        self.committed = False

    @contextmanager
    def transaction(self):
        snapshot = {name: dict(rows) for name, rows in self.tables.items()}
        try:
            yield
        except BaseException:
            self.tables = snapshot
            raise
        self.committed = True

    def fetch_columns(self, spec):
        return dict(self.columns)

    def has_unique_key(self, spec):
        return self.unique

    def count_rows(self, spec):
        return len(self.tables[spec.table])

    def fetch_existing(self, spec, keys):
        table = self.tables[spec.table]
        return {key: table[key]["Screened At"] for key in keys if key in table}

    def _tick(self):
        self.writes += 1
        if self.fail_after_writes is not None and self.writes > self.fail_after_writes:
            raise RuntimeError("simulated connection drop")

    def insert_history_row(self, spec, values):
        self._tick()
        table = self.tables[spec.table]
        if values["Run ID"] in table:
            return False
        table[values["Run ID"]] = dict(values)
        return True

    def upsert_status_row(self, spec, values):
        self._tick()
        table = self.tables[spec.table]
        key = values["Application ID"]
        if key not in table:
            table[key] = dict(values)
            return "inserted"
        stored = table[key]["Screened At"]
        if stored is None or stored <= values["Screened At"]:
            table[key] = dict(values)
            return "updated"
        return "skipped"


def prepared(files):
    specs = specs_for(files)
    rows = mig.load_and_check_sources(specs)
    columns = {key: db_columns() for key in specs}
    converted = mig.convert_all(specs, rows, columns, IST)
    return specs, converted


def plans_for(gateway, specs, converted):
    plans = {}
    for key, spec in specs.items():
        keys = [values[spec.conflict_column] for values in converted[key]]
        plans[key] = mig.plan_table(spec, converted[key], gateway.fetch_existing(spec, keys),
                                    gateway.count_rows(spec))
    return plans


# ---------------------------------------------------------------------------
# Reading the CSV files
# ---------------------------------------------------------------------------


def test_reads_bom_csv_with_exact_columns(files):
    rows = mig.read_source_csv(files["history"])
    assert len(rows) == 3
    assert list(rows[0].raw) == COLUMNS
    assert rows[0].raw["Run ID"] == "RUN-00000000000000A1"  # no byte-order mark left on it


def test_header_with_missing_column_fails(tmp_path):
    path = write_csv(tmp_path / "bad.csv", [make_row()], header=COLUMNS[:-1])
    with pytest.raises(mig.MigrationError, match="missing 'Estimated Cost INR'"):
        mig.read_source_csv(path)


def test_header_in_wrong_order_fails(tmp_path):
    header = [COLUMNS[1], COLUMNS[0]] + COLUMNS[2:]
    path = write_csv(tmp_path / "bad.csv", [make_row()], header=header)
    with pytest.raises(mig.MigrationError, match="different order"):
        mig.read_source_csv(path)


def test_short_row_fails_rather_than_being_dropped(tmp_path):
    path = write_csv(tmp_path / "bad.csv", [make_row()])
    with path.open("a", encoding="utf-8", newline="") as handle:
        handle.write("RUN-0000000000000002,APP002\r\n")
    with pytest.raises(mig.MigrationError, match="line 3 has 2 cells"):
        mig.read_source_csv(path)


def test_missing_file_fails(tmp_path):
    with pytest.raises(mig.MigrationError, match="file not found"):
        mig.read_source_csv(tmp_path / "nope.csv")


# ---------------------------------------------------------------------------
# Fictional and masked records
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("column, value, message", [
    ("Screening Reason", "Salary credited to account 123456789012", "unmasked ID or account number"),
    ("Screening Reason", "PAN ABCDE1234F on file", "unmasked ID or account number"),
    ("Missing Documents", "Aadhaar 1234 5678 9012", "unmasked ID or account number"),
    ("AI Model", "key=AIzaSyFAKEFAKEFAKEFAKEFAKE1234", "credential"),
    ("Screening Reason", "contact applicant@example.com", "e-mail address"),
])
def test_unmasked_or_sensitive_values_are_refused(tmp_path, column, value, message):
    spec = mig.TableSpec("screening_history", tmp_path / "h.csv", "screening_history", "Run ID")
    rows = [mig.SourceRow(line=2, raw=make_row(**{column: value}))]
    errors = mig.check_fictional_and_masked(spec, rows)
    assert any(message in error and f"column '{column}'" in error for error in errors)
    assert all(value not in error for error in errors)  # the value itself is never echoed


def test_masked_values_are_accepted(tmp_path):
    spec = mig.TableSpec("screening_history", tmp_path / "h.csv", "screening_history", "Run ID")
    rows = [mig.SourceRow(line=2, raw=make_row(**{"Screening Reason": "Account XXXXXXXX0001 checked"}))]
    assert mig.check_fictional_and_masked(spec, rows) == []


@pytest.mark.parametrize("column, value", [
    ("Application ID", "CUST-42"),
    ("Run ID", "RUN-123"),
    ("Run ID", "run-00000000000000a1"),
])
def test_non_fictional_identifiers_are_refused(tmp_path, column, value):
    spec = mig.TableSpec("screening_history", tmp_path / "h.csv", "screening_history", "Run ID")
    errors = mig.check_fictional_and_masked(spec, [mig.SourceRow(2, make_row(**{column: value}))])
    assert any(f"'{column}'" in error for error in errors)


# ---------------------------------------------------------------------------
# Consistency between the two files
# ---------------------------------------------------------------------------


def test_consistent_files_pass(files):
    rows = mig.load_and_check_sources(specs_for(files))
    assert len(rows["application_status"]) == 2
    assert len(rows["screening_history"]) == 3


def test_duplicate_application_id_in_status_fails(tmp_path):
    a = make_row(run="RUN-00000000000000A1", app="APP001")
    b = make_row(run="RUN-00000000000000A2", app="APP001")
    files = {"status": write_csv(tmp_path / "s.csv", [a, b]), "history": write_csv(tmp_path / "h.csv", [a, b])}
    with pytest.raises(mig.MigrationError) as info:
        mig.load_and_check_sources(specs_for(files))
    assert any("duplicate Application ID APP001" in m for m in info.value.messages)


def test_duplicate_run_id_in_history_fails(tmp_path):
    a = make_row()
    files = {"status": write_csv(tmp_path / "s.csv", [a]), "history": write_csv(tmp_path / "h.csv", [a, a])}
    with pytest.raises(mig.MigrationError) as info:
        mig.load_and_check_sources(specs_for(files))
    assert any("duplicate Run ID" in m for m in info.value.messages)


def test_status_row_missing_from_history_fails(tmp_path):
    files = {"status": write_csv(tmp_path / "s.csv", [make_row(run="RUN-00000000000000FF")]),
             "history": write_csv(tmp_path / "h.csv", [make_row()])}
    with pytest.raises(mig.MigrationError, match="is not in"):
        mig.load_and_check_sources(specs_for(files))


def test_status_row_differing_from_its_run_fails(tmp_path):
    files = {"status": write_csv(tmp_path / "s.csv", [make_row(**{"Risk Count": "2"})]),
             "history": write_csv(tmp_path / "h.csv", [make_row()])}
    with pytest.raises(mig.MigrationError, match="Risk Count"):
        mig.load_and_check_sources(specs_for(files))


# ---------------------------------------------------------------------------
# Value conversion against destination types
# ---------------------------------------------------------------------------


def col(data_type, nullable=True, **extra):
    return mig.ColumnInfo(name="c", data_type=data_type, is_nullable=nullable, **extra)


@pytest.mark.parametrize("data_type", ["integer", "numeric", "double precision", "text",
                                       "timestamp without time zone"])
def test_blank_becomes_null(data_type):
    assert mig.convert_value("", col(data_type), IST) is None
    assert mig.convert_value("   ", col(data_type), IST) is None


def test_blank_in_not_null_column_fails():
    with pytest.raises(ValueError, match="NOT NULL"):
        mig.convert_value("", col("integer", nullable=False), IST)


def test_integers_are_strict():
    assert mig.convert_value("24", col("integer"), IST) == 24
    assert mig.convert_value("-3", col("bigint"), IST) == -3
    for bad in ("24.0", "24.5", "1,000", "twelve", "1e3"):
        with pytest.raises(ValueError, match="whole number"):
            mig.convert_value(bad, col("integer"), IST)
    with pytest.raises(ValueError, match="outside the smallint range"):
        mig.convert_value("40000", col("smallint"), IST)


def test_decimals_are_exact():
    value = mig.convert_value("0.3202", col("numeric"), IST)
    assert value == Decimal("0.3202") and isinstance(value, Decimal)
    assert mig.convert_value("40.0", col("numeric", numeric_precision=5, numeric_scale=2), IST) == Decimal("40.0")
    assert mig.convert_value("4.266", col("double precision"), IST) == pytest.approx(4.266)
    for bad in ("NaN", "inf", "1,000.5", "₹300", "1e5"):
        with pytest.raises(ValueError, match="decimal number"):
            mig.convert_value(bad, col("numeric"), IST)


def test_numeric_that_would_be_rounded_fails():
    with pytest.raises(ValueError, match="decimal places"):
        mig.convert_value("0.3202", col("numeric", numeric_precision=10, numeric_scale=2), IST)
    with pytest.raises(ValueError, match="too large"):
        mig.convert_value("123456", col("numeric", numeric_precision=6, numeric_scale=2), IST)


def test_timestamps_are_strict():
    naive = mig.convert_value("2026-12-21 15:22:36", col("timestamp without time zone"), IST)
    assert naive == datetime(2026, 12, 21, 15, 22, 36) and naive.tzinfo is None
    for bad in ("2026-12-21", "21/12/2026 15:22:36", "2026-12-21T15:22:36", "2026-13-01 00:00:00",
                "2026-02-30 10:00:00"):
        with pytest.raises(ValueError):
            mig.convert_value(bad, col("timestamp without time zone"), IST)


def test_timestamptz_uses_source_offset():
    value = mig.convert_value("2026-12-21 15:22:36", col("timestamp with time zone"), IST)
    assert value.utcoffset() == timedelta(hours=5, minutes=30)
    assert value.astimezone(timezone.utc).hour == 9  # 15:22 IST is 09:52 UTC


def test_text_is_kept_exactly_and_length_checked():
    assert mig.convert_value("1.0", col("text"), IST) == "1.0"
    assert mig.convert_value("2.0 (optimised)", col("character varying"), IST) == "2.0 (optimised)"
    with pytest.raises(ValueError, match="allows 3"):
        mig.convert_value("Personal Loan", col("character varying", char_max_length=3), IST)


def test_policy_and_prompt_versions_stay_text(files):
    specs, converted = prepared(files)
    first = converted["screening_history"][0]
    assert first["Policy Version"] == "1.0"
    assert first["Prompt Version"] == "1.0 (baseline)"


def test_every_bad_value_is_reported_not_dropped(tmp_path):
    rows = [make_row(run="RUN-0000000000000001", **{"Risk Count": "two"}),
            make_row(run="RUN-0000000000000002", app="APP002", **{"Screened At": "yesterday"})]
    spec = mig.TableSpec("screening_history", tmp_path / "h.csv", "screening_history", "Run ID")
    source = [mig.SourceRow(line=i + 2, raw=r) for i, r in enumerate(rows)]
    converted, errors = mig.convert_rows(spec, source, db_columns(), IST)
    assert converted == []
    assert any("line 2, column 'Risk Count'" in e for e in errors)
    assert any("line 3, column 'Screened At'" in e for e in errors)


def test_real_dashboard_csvs_pass_offline_validation():
    specs = mig.default_specs()
    if not all(spec.csv_path.is_file() for spec in specs.values()):
        pytest.skip("dashboard CSV files not present")
    rows = mig.load_and_check_sources(specs)
    converted = mig.convert_all(specs, rows, {key: db_columns() for key in specs}, IST)
    assert len(converted["application_status"]) == len(rows["application_status"])
    assert len(converted["screening_history"]) == len(rows["screening_history"])


# ---------------------------------------------------------------------------
# Destination schema checks
# ---------------------------------------------------------------------------


def status_spec(tmp_path=Path(".")):
    return mig.TableSpec("application_status", tmp_path / "s.csv", "application_status", "Application ID")


def test_matching_destination_passes():
    assert mig.check_destination_columns(status_spec(), db_columns()) == []


def test_missing_table_fails():
    assert "table not found" in mig.check_destination_columns(status_spec(), {})[0]


def test_missing_destination_column_fails():
    columns = db_columns()
    del columns["Risk Count"]
    assert any("no column named 'Risk Count'" in e for e in mig.check_destination_columns(status_spec(), columns))


@pytest.mark.parametrize("name", ["Policy Version", "Prompt Version", "Application ID"])
def test_numeric_version_or_id_column_is_refused(name):
    columns = db_columns(**{name: mig.ColumnInfo(name, "numeric")})
    errors = mig.check_destination_columns(status_spec(), columns)
    assert any(f'"{name}": must be a text column' in e for e in errors)


def test_unsupported_type_and_extra_required_column_fail():
    columns = db_columns(**{"Risk Categories": mig.ColumnInfo("Risk Categories", "jsonb")})
    columns["Owner"] = mig.ColumnInfo("Owner", "text", is_nullable=False, has_default=False)
    errors = mig.check_destination_columns(status_spec(), columns)
    assert any("'jsonb' is not supported" in e for e in errors)
    assert any('"Owner": is NOT NULL with no default' in e for e in errors)


def test_extra_column_with_default_is_fine():
    columns = db_columns()
    columns["loaded_at"] = mig.ColumnInfo("loaded_at", "timestamp with time zone", False, has_default=True)
    assert mig.check_destination_columns(status_spec(), columns) == []


# ---------------------------------------------------------------------------
# SQL text
# ---------------------------------------------------------------------------


def test_status_upsert_sql():
    text = mig.build_status_upsert(status_spec()).as_string(None)
    assert text.startswith('INSERT INTO "reporting"."application_status" ("Run ID", "Application ID",')
    assert 'ON CONFLICT ("Application ID") DO UPDATE SET' in text
    assert '"Run ID" = EXCLUDED."Run ID"' in text
    assert '"Application ID" = EXCLUDED."Application ID"' not in text
    assert ('WHERE "reporting"."application_status"."Screened At" IS NULL OR '
            '"reporting"."application_status"."Screened At" <= EXCLUDED."Screened At"') in text
    assert text.count("%s") == len(COLUMNS)  # every value is a parameter
    assert "APP001" not in text


def test_history_insert_sql():
    spec = mig.TableSpec("screening_history", Path("h.csv"), "screening_history", "Run ID")
    text = mig.build_history_insert(spec).as_string(None)
    assert text.startswith('INSERT INTO "reporting"."screening_history" (')
    assert text.endswith('ON CONFLICT ("Run ID") DO NOTHING RETURNING 1')
    assert text.count("%s") == len(COLUMNS)
    for name in COLUMNS:
        assert f'"{name}"' in text


def test_identifiers_with_quotes_are_escaped():
    spec = mig.TableSpec("x", Path("x.csv"), 'bad"table', "Run ID", schema="reporting")
    assert '"bad""table"' in mig.build_count(spec).as_string(None)


# ---------------------------------------------------------------------------
# Planning, migrating and verifying (in-memory tables)
# ---------------------------------------------------------------------------


def test_first_migration_inserts_everything(files):
    specs, converted = prepared(files)
    gateway = FakeGateway()
    plans = plans_for(gateway, specs, converted)
    mig.migrate(gateway, specs, converted, plans)
    assert gateway.committed
    assert plans["screening_history"].inserted == 3 and plans["screening_history"].db_rows_after == 3
    assert plans["application_status"].inserted == 2 and plans["application_status"].db_rows_after == 2


def test_rerun_inserts_no_duplicate_runs(files):
    specs, converted = prepared(files)
    gateway = FakeGateway()
    mig.migrate(gateway, specs, converted, plans_for(gateway, specs, converted))
    plans = plans_for(gateway, specs, converted)
    assert plans["screening_history"].to_insert == 0 and plans["screening_history"].to_skip == 3
    assert plans["application_status"].to_update == 2  # same timestamp counts as "at least as recent"
    mig.migrate(gateway, specs, converted, plans)
    assert plans["screening_history"].skipped == 3
    assert len(gateway.tables["screening_history"]) == 3


def test_newer_stored_status_is_not_overwritten(files):
    specs, converted = prepared(files)
    newer = dict(converted["application_status"][0])
    newer["Screened At"] = datetime(2026, 12, 25, 9, 0, 0)
    newer["Eligibility Status"] = "Refer"
    gateway = FakeGateway(status={"APP001": newer})
    plans = plans_for(gateway, specs, converted)
    assert plans["application_status"].to_skip == 1 and plans["application_status"].to_insert == 1
    mig.migrate(gateway, specs, converted, plans)
    assert gateway.tables["application_status"]["APP001"]["Eligibility Status"] == "Refer"
    assert plans["application_status"].skipped == 1


def test_older_stored_status_is_updated(files):
    specs, converted = prepared(files)
    older = dict(converted["application_status"][0])
    older["Screened At"] = datetime(2026, 12, 1, 9, 0, 0)
    older["Eligibility Status"] = "Not eligible"
    gateway = FakeGateway(status={"APP001": older})
    plans = plans_for(gateway, specs, converted)
    mig.migrate(gateway, specs, converted, plans)
    assert plans["application_status"].updated == 1
    assert gateway.tables["application_status"]["APP001"]["Eligibility Status"] == "Eligible"


def test_failure_mid_write_rolls_back_both_tables(files):
    specs, converted = prepared(files)
    gateway = FakeGateway()
    gateway.fail_after_writes = 4  # all 3 history rows, then 1 status row, then fail
    with pytest.raises(RuntimeError):
        mig.migrate(gateway, specs, converted, plans_for(gateway, specs, converted))
    assert gateway.tables == {"application_status": {}, "screening_history": {}}
    assert not gateway.committed


def test_count_mismatch_rolls_back(files, monkeypatch):
    specs, converted = prepared(files)
    gateway = FakeGateway()
    real_count = gateway.count_rows
    calls = {"n": 0}

    def drifting_count(spec):  # another writer adds a row just before verification
        calls["n"] += 1
        return real_count(spec) + (1 if calls["n"] > 4 else 0)

    monkeypatch.setattr(gateway, "count_rows", drifting_count)
    with pytest.raises(mig.MigrationError) as info:
        mig.migrate(gateway, specs, converted, plans_for(gateway, specs, converted))
    assert info.value.exit_code == mig.EXIT_MIGRATION_FAILED
    assert "another process" in " ".join(info.value.messages)
    assert gateway.tables == {"application_status": {}, "screening_history": {}}


# ---------------------------------------------------------------------------
# Settings, credentials and the command line
# ---------------------------------------------------------------------------


def test_settings_load_and_hide_credentials():
    settings = mig.load_db_settings(FAKE_ENV)
    assert settings.port == 5432 and settings.sslmode == "verify-full"
    for shown in (repr(settings), str(settings)):
        assert FAKE_PASSWORD not in shown and "fake_user" not in shown and "fake-project" not in shown


def test_missing_settings_are_named_not_shown():
    env = dict(FAKE_ENV, DB_HOST="", DB_PASSWORD="")
    with pytest.raises(mig.MigrationError) as info:
        mig.load_db_settings(env)
    assert "DB_HOST" in info.value.messages[0] and "DB_PASSWORD" in info.value.messages[0]
    assert info.value.exit_code == mig.EXIT_CONFIG


@pytest.mark.parametrize("mode", ["disable", "allow", "prefer", "require", "nonsense"])
def test_insecure_ssl_modes_are_refused(mode):
    with pytest.raises(mig.MigrationError, match="DB_SSL_MODE"):
        mig.load_db_settings(dict(FAKE_ENV, DB_SSL_MODE=mode))


def test_verified_tls_needs_an_existing_root_cert(tmp_path):
    with pytest.raises(mig.MigrationError, match="DB_SSL_ROOT_CERT"):
        mig.load_db_settings(dict(FAKE_ENV, DB_SSL_ROOT_CERT=""))
    with pytest.raises(mig.MigrationError, match="existing file"):
        mig.load_db_settings(dict(FAKE_ENV, DB_SSL_ROOT_CERT=str(tmp_path / "x.crt")))
    settings = mig.load_db_settings(dict(FAKE_ENV, DB_SSL_MODE="verify-ca"))
    assert settings.sslrootcert == str(FAKE_CERT)


def test_bad_port_is_refused():
    with pytest.raises(mig.MigrationError, match="DB_PORT"):
        mig.load_db_settings(dict(FAKE_ENV, DB_PORT="54x"))


def test_connect_uses_verified_tls_autocommit_and_read_only_session():
    captured, executed = {}, []

    class Conn:
        def execute(self, statement):
            executed.append(statement)

    def fake_connect(**kwargs):
        captured.update(kwargs)
        return Conn()

    settings = mig.load_db_settings(FAKE_ENV)
    mig.connect(settings, fake_connect, read_only=True)
    assert captured["sslmode"] == "verify-full" and captured["sslrootcert"] == str(FAKE_CERT)
    assert captured["prepare_threshold"] is None
    assert captured["autocommit"] is True  # so transaction() is a real BEGIN ... COMMIT
    assert executed == ["SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY"]


def test_scrub_removes_every_secret():
    settings = mig.load_db_settings(FAKE_ENV)
    message = f'connection to "db.fake-project.example" failed for user "fake_user" password {FAKE_PASSWORD}'
    scrubbed = mig.scrub(message, settings)
    assert FAKE_PASSWORD not in scrubbed and "fake_user" not in scrubbed and "fake-project" not in scrubbed


def test_offline_run_never_connects(files):
    lines = []

    def no_connect(**kwargs):
        raise AssertionError("offline mode must not connect")

    code = mig.run(args_for(files, offline=True), FAKE_ENV, connect_fn=no_connect, out=lines.append)
    assert code == mig.EXIT_OK
    report = json.loads((files["dir"] / "report.json").read_text(encoding="utf-8"))
    assert report["mode"] == "offline" and report["outcome"] == "validated, nothing written"
    assert [t["source_rows"] for t in report["tables"]] == [3, 2]


def test_live_run_without_confirm_refuses(files):
    def no_connect(**kwargs):
        raise AssertionError("must not connect without --confirm")

    lines = []
    code = mig.run(args_for(files), FAKE_ENV, connect_fn=no_connect, out=lines.append)
    assert code == mig.EXIT_CONFIG
    assert any("--confirm" in line for line in lines)


def test_invalid_data_fails_before_connecting(files):
    write_csv(files["history"], [make_row(**{"Risk Count": "two"})])
    write_csv(files["status"], [make_row(**{"Risk Count": "two"})])

    def no_connect(**kwargs):
        raise AssertionError("invalid data must stop the run before any connection")

    lines = []
    code = mig.run(args_for(files, offline=True), FAKE_ENV, connect_fn=no_connect, out=lines.append)
    assert code == mig.EXIT_INVALID_DATA
    assert any("Risk Count" in line and "whole number" in line for line in lines)


def test_connection_error_never_shows_credentials(files):
    def failing_connect(**kwargs):
        raise OSError(f'could not connect to "{kwargs["host"]}" as {kwargs["user"]} '
                      f'with {kwargs["password"]}')

    lines = []
    code = mig.run(args_for(files, dry_run=True), FAKE_ENV, connect_fn=failing_connect, out=lines.append)
    output = "\n".join(lines) + (files["dir"] / "report.json").read_text(encoding="utf-8")
    assert code == mig.EXIT_CONFIG
    for secret in (FAKE_PASSWORD, "fake_user", "db.fake-project.example"):
        assert secret not in output


def test_requirements_pin_psycopg_binary():
    text = (Path(__file__).resolve().parent.parent / "requirements.txt").read_text(encoding="utf-8")
    assert "psycopg[binary]==" in text


def test_all_digit_run_id_hash_is_not_mistaken_for_an_account_number(tmp_path):
    spec = mig.TableSpec("screening_history", tmp_path / "h.csv", "screening_history", "Run ID")
    rows = [mig.SourceRow(line=2, raw=make_row(run="RUN-1234567890123456"))]
    assert mig.check_fictional_and_masked(spec, rows) == []
