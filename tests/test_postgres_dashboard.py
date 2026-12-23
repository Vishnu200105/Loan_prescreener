"""
Tests for the PostgreSQL dashboard integration:

    src/database.py                     settings, verified TLS, roles, scrubbing
    src/postgres_dashboard_exporter.py  conversion, privacy check, transactional write
    src/dashboard_storage.py            DASHBOARD_STORAGE switch, CSV mirror, pending re-send
    main.py                             CLI reporting of a failed synchronisation

All offline. No database is contacted: the connection is a stub and the two
reporting tables live in memory, with real rollback. Only fictional sample
applications are screened, in local (regex) mode, so no Gemini call is made.
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from src import dashboard_exporter as de
from src import dashboard_storage, database, screening_service
from src import postgres_dashboard_exporter as pde

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
IST = timezone(timedelta(hours=5, minutes=30))
FAKE_PASSWORD = "Fake-Writer-Pass-not-real-7kq"
WRITER_ROLE_ROW = ("screening_writer", False, False, False, False)


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class Store:
    """The two reporting tables in memory."""

    def __init__(self):
        self.tables = {"screening_history": {}, "application_status": {}}
        self.columns = {"screening_history": pde.expected_columns(), "application_status": pde.expected_columns()}
        self.unique = True
        self.fail_on_status_write = False
        self.commits = 0
        self.rollbacks = 0


class FakeGateway:
    """Stands in for PostgresGateway: same methods, in-memory tables."""

    def __init__(self, connection):
        self.store = connection.store

    @contextmanager
    def transaction(self):
        snapshot = {name: dict(rows) for name, rows in self.store.tables.items()}
        try:
            yield
        except BaseException:
            self.store.tables = snapshot
            self.store.rollbacks += 1
            raise
        self.store.commits += 1

    def fetch_columns(self, table):
        return dict(self.store.columns[table.key])

    def has_unique_key(self, table):
        return self.store.unique

    def insert_history_row(self, table, values):
        rows = self.store.tables[table.table]
        if values["Run ID"] in rows:
            return False
        rows[values["Run ID"]] = dict(values)
        return True

    def upsert_status_row(self, table, values):
        if self.store.fail_on_status_write:
            raise RuntimeError(f"server closed the connection (password={FAKE_PASSWORD})")
        rows = self.store.tables[table.table]
        key = values["Application ID"]
        if key not in rows:
            rows[key] = dict(values)
            return "inserted"
        stored = rows[key]["Screened At"]
        if stored is None or stored <= values["Screened At"]:
            rows[key] = dict(values)
            return "updated"
        return "skipped"


class FakeCursor:
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, query, params=None):
        self.connection.queries.append(query)

    def fetchone(self):
        return self.connection.role_row


class FakeConnection:
    def __init__(self, store, role_row=WRITER_ROLE_ROW):
        self.store = store
        self.role_row = role_row
        self.queries = []
        self.closed = False

    def cursor(self):
        return FakeCursor(self)

    def execute(self, statement):
        self.queries.append(statement)

    def close(self):
        self.closed = True


@pytest.fixture
def cert(tmp_path):
    path = tmp_path / "fake-root.crt"
    path.write_text("not a real certificate", encoding="utf-8")
    return path


@pytest.fixture
def env(cert):
    return {
        "DB_HOST": "db.fake-project.example",
        "DB_PORT": "5432",
        "DB_NAME": "postgres",
        "DB_USER": "screening_writer",
        "DB_PASSWORD": FAKE_PASSWORD,
        "DB_SSL_MODE": "verify-full",
        "DB_SSL_ROOT_CERT": str(cert),
        "DASHBOARD_STORAGE": "postgresql",
        "DASHBOARD_CSV_MIRROR": "false",
    }


@pytest.fixture
def store(monkeypatch):
    pde.clear_schema_cache()
    monkeypatch.setattr(pde, "PostgresGateway", FakeGateway)
    yield Store()
    pde.clear_schema_cache()


@pytest.fixture
def connector(store):
    """A connect function that records its arguments and returns a fake connection."""
    calls = []

    def connect(**kwargs):
        calls.append(kwargs)
        connection = FakeConnection(store)
        calls[-1]["_connection"] = connection
        return connection

    connect.calls = calls
    return connect


def no_connect(**kwargs):
    raise AssertionError("this test must not open a database connection")


@pytest.fixture(scope="module")
def local_results():
    """Local-mode results of fictional sample applications (no AI call)."""
    return {
        "APP001": screening_service.screen_application(DATA_DIR / "application_001", mode="local"),
        "APP006": screening_service.screen_application(DATA_DIR / "application_006", mode="local"),
    }


def gemini_like(result):
    """A local result dressed with AI usage metadata, as a Gemini run would carry."""
    dressed = dict(result)
    dressed["ai_metadata"] = {
        "model_responded": "gemini-3.5-flash-lite",
        "prompt_version": "2.0 (optimised)",
        "usage": {"input_tokens": 2321, "output_tokens": 1177, "total_tokens": 3498,
                  "total_duration_seconds": 4.266},
    }
    return dressed


def record(result, at="2026-12-21 15:22:36", source=de.SOURCE_CLI):
    return de.build_record(result, at, source)


# ---------------------------------------------------------------------------
# src/database.py
# ---------------------------------------------------------------------------


def test_settings_require_every_variable_by_name(env):
    with pytest.raises(database.DatabaseConfigError) as info:
        database.load_db_settings(dict(env, DB_HOST="", DB_PASSWORD="", DB_SSL_ROOT_CERT=""))
    message = str(info.value)
    assert "DB_HOST" in message and "DB_PASSWORD" in message and "DB_SSL_ROOT_CERT" in message
    assert FAKE_PASSWORD not in message


@pytest.mark.parametrize("mode", ["disable", "allow", "prefer", "require"])
def test_only_verified_tls_is_accepted(env, mode):
    with pytest.raises(database.DatabaseConfigError, match="verify-full or verify-ca"):
        database.load_db_settings(dict(env, DB_SSL_MODE=mode))


def test_root_cert_must_exist(env, tmp_path):
    with pytest.raises(database.DatabaseConfigError, match="existing file"):
        database.load_db_settings(dict(env, DB_SSL_ROOT_CERT=str(tmp_path / "missing.crt")))


def test_relative_root_cert_is_read_from_the_project_folder(env, tmp_path, cert):
    settings = database.load_db_settings(dict(env, DB_SSL_ROOT_CERT=cert.name), project_root=tmp_path)
    assert settings.sslrootcert == str(tmp_path / cert.name)


def test_settings_never_show_credentials(env):
    settings = database.load_db_settings(env)
    for text in (repr(settings), str(settings)):
        assert FAKE_PASSWORD not in text and "screening_writer" not in text and "fake-project" not in text


@pytest.mark.parametrize("user", ["postgres", "postgres.abcdefghijkl", "supabase_admin", "service_role"])
def test_administrator_accounts_are_refused_before_connecting(env, user):
    settings = database.load_db_settings(dict(env, DB_USER=user))
    with pytest.raises(database.DatabaseRoleError, match="administrator"):
        database.assert_not_admin_user(settings)


def test_pooler_style_writer_user_is_accepted(env):
    settings = database.load_db_settings(dict(env, DB_USER="screening_writer.abcdefghijkl"))
    database.assert_not_admin_user(settings)
    assert settings.role_name == "screening_writer"


@pytest.mark.parametrize("row, message", [
    (("screening_writer", True, False, False, False), "superuser"),
    (("screening_writer", False, True, False, False), "CREATEROLE"),
    (("screening_writer", False, False, True, False), "CREATEDB"),
    (("screening_writer", False, False, False, True), "BYPASSRLS"),
    (("some_other_role", False, False, False, False), "not the expected"),
])
def test_connected_role_must_be_the_restricted_writer(env, row, message):
    settings = database.load_db_settings(env)
    with pytest.raises(database.DatabaseRoleError, match=message):
        database.check_writer_role(FakeConnection(Store(), role_row=row), settings)


def test_restricted_writer_role_passes(env):
    settings = database.load_db_settings(env)
    assert database.check_writer_role(FakeConnection(Store()), settings) == "screening_writer"


def test_connect_uses_verified_tls_and_autocommit(env, connector):
    settings = database.load_db_settings(env)
    database.connect(settings, connector)
    kwargs = connector.calls[0]
    assert kwargs["sslmode"] == "verify-full" and Path(kwargs["sslrootcert"]).is_file()
    assert kwargs["autocommit"] is True and kwargs["prepare_threshold"] is None
    assert kwargs["connect_timeout"] == database.CONNECT_TIMEOUT_SECONDS


def test_connection_failure_message_is_scrubbed(env):
    settings = database.load_db_settings(env)

    def failing(**kwargs):
        raise OSError(f'connection to "{kwargs["host"]}" failed: user {kwargs["user"]} '
                      f'password {kwargs["password"]}')

    with pytest.raises(database.DatabaseConnectionError) as info:
        database.connect(settings, failing)
    text = str(info.value)
    assert FAKE_PASSWORD not in text and "screening_writer" not in text and "fake-project" not in text
    assert info.value.__cause__ is None  # the raw psycopg error is not chained into a traceback


# ---------------------------------------------------------------------------
# Writing records: insertion, upsert, duplicates, rollback
# ---------------------------------------------------------------------------


def test_new_run_is_inserted_into_both_tables_with_types_preserved(env, store, connector, local_results):
    rec = record(gemini_like(local_results["APP001"]))
    summary = pde.write_records([rec], env=env, connect_fn=connector, source_tz=IST)

    assert summary["history_inserted"] == 1 and summary["status_inserted"] == 1
    assert store.commits == 1
    stored = store.tables["screening_history"][rec["Run ID"]]
    assert list(stored) == de.COLUMNS  # all 28 columns, in order
    assert stored["Screened At"] == datetime(2026, 12, 21, 15, 22, 36)
    assert stored["Policy Version"] == "1.0" and isinstance(stored["Policy Version"], str)
    assert stored["Prompt Version"] == "2.0 (optimised)"
    assert stored["Input Tokens"] == 2321 and stored["Total Tokens"] == 3498
    assert isinstance(stored["Estimated Cost INR"], Decimal)
    assert str(stored["Estimated Cost INR"]) == de._cell(rec["Estimated Cost INR"])  # same as the CSV
    assert store.tables["application_status"]["APP001"]["Run ID"] == rec["Run ID"]
    assert connector.calls[0]["_connection"].closed


def test_same_run_twice_is_not_duplicated(env, store, connector, local_results):
    rec = record(local_results["APP001"])
    pde.write_records([rec], env=env, connect_fn=connector)
    summary = pde.write_records([rec], env=env, connect_fn=connector)
    assert summary["history_inserted"] == 0 and summary["history_skipped_duplicates"] == 1
    assert len(store.tables["screening_history"]) == 1


def test_newer_result_updates_status_and_older_one_does_not(env, store, connector, local_results):
    first = record(local_results["APP001"], at="2026-12-21 10:00:00")
    newer = record(local_results["APP001"], at="2026-12-22 10:00:00")
    older = record(local_results["APP001"], at="2026-12-20 10:00:00")

    pde.write_records([first], env=env, connect_fn=connector)
    assert pde.write_records([newer], env=env, connect_fn=connector)["status_updated"] == 1
    summary = pde.write_records([older], env=env, connect_fn=connector)
    assert summary["status_skipped_older"] == 1
    assert summary["history_inserted"] == 1  # the older run still joins the audit trail
    assert store.tables["application_status"]["APP001"]["Run ID"] == newer["Run ID"]
    assert len(store.tables["screening_history"]) == 3


def test_equal_timestamp_counts_as_recent_enough(env, store, connector, local_results):
    a = record(local_results["APP001"], at="2026-12-21 10:00:00", source=de.SOURCE_CLI)
    b = record(local_results["APP001"], at="2026-12-21 10:00:00", source=de.SOURCE_FRONTEND)
    pde.write_records([a], env=env, connect_fn=connector)
    assert pde.write_records([b], env=env, connect_fn=connector)["status_updated"] == 1


def test_failure_in_one_table_rolls_back_both(env, store, connector, local_results):
    store.fail_on_status_write = True
    with pytest.raises(pde.DashboardSyncError) as info:
        pde.write_records([record(local_results["APP001"])], env=env, connect_fn=connector)
    assert store.tables == {"screening_history": {}, "application_status": {}}
    assert store.rollbacks == 1 and store.commits == 0
    assert "nothing was stored" in str(info.value)
    assert FAKE_PASSWORD not in str(info.value)
    assert connector.calls[0]["_connection"].closed


def test_several_records_are_one_transaction(env, store, connector, local_results):
    records = [record(local_results["APP001"]), record(local_results["APP006"])]
    summary = pde.write_records(records, env=env, connect_fn=connector)
    assert store.commits == 1
    assert summary["history_inserted"] == 2 and summary["status_inserted"] == 2


# ---------------------------------------------------------------------------
# Missing data, schema mismatches and masking
# ---------------------------------------------------------------------------


def test_missing_values_are_stored_as_null(env, store, connector, local_results):
    rec = record(local_results["APP006"])  # local mode: no tokens; a document is missing
    pde.write_records([rec], env=env, connect_fn=connector)
    stored = store.tables["screening_history"][rec["Run ID"]]
    assert stored["Input Tokens"] is None and stored["Estimated Cost INR"] is None
    assert stored["Prompt Version"] is None
    assert stored["Missing Document Count"] >= 1


def test_missing_required_value_fails_clearly(env, store, connector, local_results):
    rec = record(local_results["APP001"])
    rec["Eligibility Status"] = ""
    with pytest.raises(pde.DashboardSyncError, match="'Eligibility Status': is blank, but the destination column is NOT NULL"):
        pde.write_records([rec], env=env, connect_fn=connector)
    assert store.tables["screening_history"] == {}


def test_missing_database_settings_fail_before_connecting(env, local_results):
    with pytest.raises(pde.DashboardSyncError, match="DB_PASSWORD"):
        pde.write_records([record(local_results["APP001"])], env=dict(env, DB_PASSWORD=""), connect_fn=no_connect)


def test_admin_user_is_refused_before_connecting(env, local_results):
    with pytest.raises(pde.DashboardSyncError, match="administrator"):
        pde.write_records([record(local_results["APP001"])], env=dict(env, DB_USER="postgres"),
                          connect_fn=no_connect)


def test_admin_privileges_found_after_connecting_are_refused(env, store, local_results):
    def admin_connect(**kwargs):
        return FakeConnection(store, role_row=("screening_writer", False, True, True, True))

    with pytest.raises(pde.DashboardSyncError, match="administrator privileges"):
        pde.write_records([record(local_results["APP001"])], env=env, connect_fn=admin_connect)
    assert store.tables["screening_history"] == {}


def test_numeric_version_column_in_the_database_is_refused(env, store, connector, local_results):
    store.columns["screening_history"]["Policy Version"] = pde.ColumnInfo("Policy Version", "numeric")
    with pytest.raises(pde.DashboardSyncError, match="must be a text column"):
        pde.write_records([record(local_results["APP001"])], env=env, connect_fn=connector)


def test_missing_unique_conflict_key_is_refused(env, store, connector, local_results):
    store.unique = False
    with pytest.raises(pde.DashboardSyncError, match="unique constraint"):
        pde.write_records([record(local_results["APP001"])], env=env, connect_fn=connector)


@pytest.mark.parametrize("column, value", [
    ("Screening Reason", "Salary credited to account 123456789012"),
    ("Screening Reason", "PAN ABCDE1234F"),
    ("Missing Documents", "Aadhaar 1234 5678 9012"),
    ("AI Model", "AIzaSyFAKEFAKEFAKEFAKEFAKE1234"),
    ("Screening Reason", "write to applicant@example.com"),
])
def test_unmasked_record_is_never_sent(env, local_results, column, value):
    rec = record(local_results["APP001"])
    rec[column] = value  # bypass build_record's own masking on purpose
    with pytest.raises(pde.DashboardSyncError) as info:
        pde.write_records([rec], env=env, connect_fn=no_connect)
    assert f"column '{column}'" in str(info.value)
    assert value not in str(info.value)


def test_build_record_output_passes_the_masking_check(local_results):
    for result in local_results.values():
        assert pde.find_privacy_problems(pde.record_to_cells(record(result))) == []


def test_rehearsal_style_application_ids_are_accepted():
    cells = pde.record_to_cells({"Run ID": "RUN-00000000000000A1", "Application ID": "RH-2026-101"})
    assert pde.find_privacy_problems(cells) == []


def test_timestamptz_columns_get_the_local_offset(env, store, connector, local_results):
    store.columns["screening_history"]["Screened At"] = pde.ColumnInfo(
        "Screened At", "timestamp with time zone", is_nullable=False)
    rec = record(local_results["APP001"])
    pde.write_records([rec], env=env, connect_fn=connector, source_tz=IST)
    stored = store.tables["screening_history"][rec["Run ID"]]["Screened At"]
    assert stored.utcoffset() == timedelta(hours=5, minutes=30)


# ---------------------------------------------------------------------------
# DASHBOARD_STORAGE switch, CSV mirror and pending re-send
# ---------------------------------------------------------------------------


def test_storage_mode_defaults_to_csv():
    assert dashboard_storage.get_storage_mode({}) == dashboard_storage.STORAGE_CSV
    assert dashboard_storage.get_storage_mode({"DASHBOARD_STORAGE": "PostgreSQL"}) == "postgresql"
    assert dashboard_storage.get_storage_mode({"DASHBOARD_STORAGE": "postgres"}) == "postgresql"
    with pytest.raises(dashboard_storage.DashboardSyncError, match="'csv' or 'postgresql'"):
        dashboard_storage.get_storage_mode({"DASHBOARD_STORAGE": "excel"})


def test_csv_mode_is_unchanged(local_results):
    summary = dashboard_storage.record_screening(local_results["APP001"], de.SOURCE_CLI,
                                                 screened_at="2026-12-21 10:00:00",
                                                 env={"DASHBOARD_STORAGE": "csv"}, connect_fn=no_connect)
    assert summary["storage"] == "csv" and summary["added"] == 1
    assert len(de.read_history()) == 1


def test_postgresql_mode_writes_the_database_not_the_csv_when_mirror_is_off(env, store, connector, local_results):
    summary = dashboard_storage.record_screening(local_results["APP001"], de.SOURCE_FRONTEND,
                                                 screened_at="2026-12-21 10:00:00",
                                                 env=env, connect_fn=connector)
    assert summary["storage"] == "postgresql" and summary["history_inserted"] == 1
    assert summary["destination"] == "PostgreSQL (Supabase)"
    assert de.read_history() == []


def test_csv_mirror_is_written_only_after_the_database_commit(env, store, connector, local_results):
    summary = dashboard_storage.record_screening(local_results["APP001"], de.SOURCE_CLI,
                                                 screened_at="2026-12-21 10:00:00",
                                                 env=dict(env, DASHBOARD_CSV_MIRROR="true"), connect_fn=connector)
    assert summary["csv_mirror"] == "updated"
    assert [row["Run ID"] for row in de.read_history()] == list(store.tables["screening_history"])


def test_failed_sync_raises_keeps_the_row_and_writes_no_csv(env, store, local_results):
    def unreachable(**kwargs):
        raise OSError(f"could not translate host name {kwargs['host']!r}")

    with pytest.raises(dashboard_storage.DashboardSyncError) as info:
        dashboard_storage.record_screening(local_results["APP001"], de.SOURCE_CLI,
                                           screened_at="2026-12-21 10:00:00",
                                           env=dict(env, DASHBOARD_CSV_MIRROR="true"), connect_fn=unreachable)
    message = str(info.value)
    assert "Could not connect" in message and "--retry-pending" in message
    assert "fake-project" not in message and FAKE_PASSWORD not in message
    assert de.read_history() == []  # the CSV never shows a run the database lacks
    assert dashboard_storage.pending_count() == 1
    pending_text = dashboard_storage.pending_path().read_text(encoding="utf-8")
    assert FAKE_PASSWORD not in pending_text and "123456789012" not in pending_text


def test_pending_rows_are_resent_without_any_ai_call(env, store, connector, local_results):
    def unreachable(**kwargs):
        raise OSError("timeout")

    for at in ("2026-12-21 10:00:00", "2026-12-21 10:00:00", "2026-12-21 11:00:00"):
        with pytest.raises(dashboard_storage.DashboardSyncError):
            dashboard_storage.record_screening(local_results["APP001"], de.SOURCE_CLI, screened_at=at,
                                               env=env, connect_fn=unreachable)
    assert dashboard_storage.pending_count() == 2  # the same run is kept once

    summary = dashboard_storage.retry_pending(env=dict(env, DASHBOARD_CSV_MIRROR="true"), connect_fn=connector)
    assert summary["pending"] == 2 and summary["history_inserted"] == 2
    assert dashboard_storage.pending_count() == 0
    assert len(de.read_history()) == 2
    assert dashboard_storage.retry_pending(env=env, connect_fn=connector) == {"pending": 0}


def test_pending_rows_ride_along_with_the_next_successful_write(env, store, connector, local_results):
    # A hosted app (Streamlit Community Cloud) has no shell for --retry-pending.
    with pytest.raises(dashboard_storage.DashboardSyncError):
        dashboard_storage.record_screening(local_results["APP001"], de.SOURCE_FRONTEND,
                                           screened_at="2026-12-21 10:00:00", env=env,
                                           connect_fn=lambda **k: (_ for _ in ()).throw(OSError("down")))
    assert dashboard_storage.pending_count() == 1

    summary = dashboard_storage.record_screening(local_results["APP006"], de.SOURCE_FRONTEND,
                                                 screened_at="2026-12-21 11:00:00",
                                                 env=dict(env, DASHBOARD_CSV_MIRROR="true"), connect_fn=connector)
    assert summary["pending_sent"] == 1 and summary["history_inserted"] == 2
    assert len(connector.calls) == 1  # one connection, one transaction
    assert dashboard_storage.pending_count() == 0
    assert sorted(row["Application ID"] for row in de.read_history()) == ["APP001", "APP006"]
    assert set(store.tables["application_status"]) == {"APP001", "APP006"}


def test_pending_row_already_stored_is_not_duplicated(env, store, connector, local_results):
    first = dashboard_storage.record_screening(local_results["APP001"], de.SOURCE_FRONTEND,
                                               screened_at="2026-12-21 10:00:00", env=env, connect_fn=connector)
    dashboard_storage._keep_for_retry(record(local_results["APP001"], at="2026-12-21 10:00:00",
                                             source=de.SOURCE_FRONTEND))  # e.g. stored, then the reply was lost
    summary = dashboard_storage.record_screening(local_results["APP006"], de.SOURCE_FRONTEND,
                                                 screened_at="2026-12-21 11:00:00", env=env, connect_fn=connector)
    assert summary["history_inserted"] == 1 and summary["history_skipped_duplicates"] == 1
    assert len(store.tables["screening_history"]) == 2 and first["run_id"] in store.tables["screening_history"]
    assert dashboard_storage.pending_count() == 0


def test_failed_write_keeps_earlier_pending_rows_too(env, store, local_results):
    down = lambda **k: (_ for _ in ()).throw(OSError("down"))  # noqa: E731
    for app, at in (("APP001", "2026-12-21 10:00:00"), ("APP006", "2026-12-21 11:00:00")):
        with pytest.raises(dashboard_storage.DashboardSyncError) as info:
            dashboard_storage.record_screening(local_results[app], de.SOURCE_FRONTEND, screened_at=at,
                                               env=env, connect_fn=down)
    assert "next successful dashboard update" in str(info.value)
    assert dashboard_storage.pending_count() == 2


def test_unreadable_pending_file_does_not_block_a_new_run(env, store, connector, local_results):
    path = dashboard_storage.pending_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json\n", encoding="utf-8")
    summary = dashboard_storage.record_screening(local_results["APP001"], de.SOURCE_FRONTEND,
                                                 env=env, connect_fn=connector)
    assert summary["history_inserted"] == 1 and summary["pending_sent"] == 0
    assert path.exists()  # left for a person to look at, never silently deleted


def test_failed_retry_keeps_the_pending_rows(env, store, connector, local_results):
    with pytest.raises(dashboard_storage.DashboardSyncError):
        dashboard_storage.record_screening(local_results["APP001"], de.SOURCE_CLI,
                                           env=env, connect_fn=lambda **k: (_ for _ in ()).throw(OSError("down")))
    store.fail_on_status_write = True
    with pytest.raises(dashboard_storage.DashboardSyncError):
        dashboard_storage.retry_pending(env=env, connect_fn=connector)
    assert dashboard_storage.pending_count() == 1


def test_mirror_failure_is_a_warning_not_a_failure(env, store, connector, local_results, monkeypatch):
    def locked(records, dashboard_dir=None):
        raise de.DashboardExportError("Could not write screening_history.csv: the file is open")

    monkeypatch.setattr(de, "write_records", locked)
    summary = dashboard_storage.record_screening(local_results["APP001"], de.SOURCE_CLI,
                                                 env=dict(env, DASHBOARD_CSV_MIRROR="true"), connect_fn=connector)
    assert summary["history_inserted"] == 1 and "file is open" in summary["csv_mirror_error"]


# ---------------------------------------------------------------------------
# CLI reporting
# ---------------------------------------------------------------------------


def test_cli_reports_a_failed_sync_clearly(monkeypatch, capsys, local_results):
    import main

    def failing(*args, **kwargs):
        raise dashboard_storage.DashboardSyncError("Could not connect to the reporting database: timeout")

    monkeypatch.setattr(dashboard_storage, "record_screening", failing)
    assert main.export_to_dashboard(local_results["APP001"], "2026-12-21 10:00:00", 1.0) is False
    captured = capsys.readouterr()
    assert "DASHBOARD SYNCHRONISATION FAILED" in captured.err
    assert "Dashboard data updated" not in captured.out


def test_cli_reports_success_with_destination(monkeypatch, capsys, local_results):
    import main

    assert main.export_to_dashboard(local_results["APP001"], "2026-12-21 10:00:00", 1.0) is True
    assert "Dashboard data updated: run RUN-" in capsys.readouterr().out
