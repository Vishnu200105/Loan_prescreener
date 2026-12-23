"""
database.py

The one place this project opens a PostgreSQL (Supabase) connection, used by
the PostgreSQL dashboard exporter and by the one-time CSV migration script.

Settings
--------
Read from the environment (the project's .env, via python-dotenv):

    DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD    the connection
    DB_SSL_MODE                                        verify-full (or verify-ca)
    DB_SSL_ROOT_CERT                                   the server's CA certificate
    DB_WRITER_ROLE                                     expected role, default screening_writer

Security rules enforced here
----------------------------
* Verified TLS only. DB_SSL_MODE must be verify-full or verify-ca, and
  DB_SSL_ROOT_CERT must name an existing CA certificate file, so the server's
  identity is checked, not just the link encrypted.
* Credentials never appear in output. DbSettings hides them from repr()/str(),
  and scrub() removes the host, user, database name and password from any
  error message before it is shown or saved.
* No administrator account in the application. assert_not_admin_user() refuses
  well-known Supabase/PostgreSQL administrator names before connecting, and
  check_writer_role() refuses, after connecting, any role that is a superuser
  or can create roles or databases or bypass row-level security, or that is
  not the expected restricted writer role.
* Autocommit connections. Every `with connection.transaction():` block is
  then a real BEGIN ... COMMIT (or ROLLBACK on error), never a savepoint inside
  an outer transaction that is silently rolled back when the connection closes.
* Prepared statements are disabled (prepare_threshold=None), which Supabase's
  connection pooler (PgBouncer, transaction mode) requires.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

REQUIRED_ENV_VARS = ("DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD", "DB_SSL_MODE", "DB_SSL_ROOT_CERT")
VERIFIED_SSL_MODES = ("verify-full", "verify-ca")
DEFAULT_WRITER_ROLE = "screening_writer"
CONNECT_TIMEOUT_SECONDS = 10

# Administrator and platform roles that must never run the application. A
# Supabase pooler user is written "<role>.<project ref>"; the part before the
# first dot is the role.
ADMIN_ROLE_NAMES = frozenset({
    "postgres",
    "supabase_admin",
    "supabase_auth_admin",
    "supabase_storage_admin",
    "supabase_replication_admin",
    "supabase_read_only_user",
    "service_role",
    "authenticator",
    "dashboard_user",
    "pgbouncer",
})

ROLE_QUERY = (
    "SELECT current_user, r.rolsuper, r.rolcreaterole, r.rolcreatedb, r.rolbypassrls "
    "FROM pg_roles r WHERE r.rolname = current_user"
)


class DatabaseError(Exception):
    """Base class: every message is already free of credentials."""


class DatabaseConfigError(DatabaseError):
    """A missing or unsafe database setting."""


class DatabaseConnectionError(DatabaseError):
    """The database could not be reached or refused the connection."""


class DatabaseRoleError(DatabaseError):
    """The connection uses an administrator or unexpected role."""


@dataclass(frozen=True)
class DbSettings:
    host: str
    port: int
    dbname: str
    user: str
    password: str = field(repr=False)
    sslmode: str = "verify-full"
    sslrootcert: str = ""
    writer_role: str = DEFAULT_WRITER_ROLE

    def __repr__(self) -> str:  # never show credentials, even in a traceback
        return f"DbSettings(sslmode={self.sslmode!r}, credentials hidden)"

    __str__ = __repr__

    @property
    def role_name(self) -> str:
        """The role in DB_USER, without a Supabase pooler suffix (".<project ref>")."""
        return self.user.split(".", 1)[0]

    def secrets(self) -> list:
        return [value for value in (self.password, self.user, self.host, self.dbname) if value]


def load_db_settings(env: dict | None = None, project_root: Path = PROJECT_ROOT) -> DbSettings:
    """
    Database settings from the environment. Problems are reported by setting
    name, never by value.
    """
    env = dict(os.environ) if env is None else env
    missing = [name for name in REQUIRED_ENV_VARS if not (env.get(name) or "").strip()]
    if missing:
        raise DatabaseConfigError(f"Missing in .env: {', '.join(missing)}.")

    port_text = env["DB_PORT"].strip()
    if not port_text.isdigit() or not 0 < int(port_text) < 65536:
        raise DatabaseConfigError("DB_PORT in .env is not a valid port number.")

    sslmode = env["DB_SSL_MODE"].strip().lower()
    if sslmode not in VERIFIED_SSL_MODES:
        raise DatabaseConfigError(
            f"DB_SSL_MODE in .env must be {' or '.join(VERIFIED_SSL_MODES)}, so the database "
            "server's certificate is verified."
        )

    cert_path = Path(env["DB_SSL_ROOT_CERT"].strip())
    if not cert_path.is_absolute():
        cert_path = Path(project_root) / cert_path
    if not cert_path.is_file():
        raise DatabaseConfigError(
            "DB_SSL_ROOT_CERT in .env does not point to an existing file (a relative path is "
            "read from the project folder)."
        )

    return DbSettings(
        host=env["DB_HOST"].strip(),
        port=int(port_text),
        dbname=env["DB_NAME"].strip(),
        user=env["DB_USER"].strip(),
        password=env["DB_PASSWORD"],
        sslmode=sslmode,
        sslrootcert=str(cert_path),
        writer_role=(env.get("DB_WRITER_ROLE") or DEFAULT_WRITER_ROLE).strip(),
    )


def scrub(message, settings: DbSettings | None) -> str:
    """Remove the host, user, database name and password from a message."""
    text = str(message)
    if settings is not None:
        for secret in sorted(settings.secrets(), key=len, reverse=True):
            text = text.replace(secret, "***")
    return text


def assert_not_admin_user(settings: DbSettings) -> None:
    """Refuse an administrator account before any password is sent."""
    if settings.role_name.lower() in ADMIN_ROLE_NAMES:
        raise DatabaseRoleError(
            f"DB_USER in .env is an administrator account. The application must use the "
            f"restricted '{settings.writer_role}' role; keep administrator credentials out of it."
        )


def connect(settings: DbSettings, connect_fn=None, read_only: bool = False,
            application_name: str = "loan-prescreener"):
    """
    Open an autocommit connection with verified TLS. With read_only=True every
    transaction of the session is read-only, so nothing can be written.

    Raises DatabaseConnectionError with a scrubbed message on failure.
    """
    if connect_fn is None:
        import psycopg

        connect_fn = psycopg.connect
    try:
        connection = connect_fn(
            host=settings.host,
            port=settings.port,
            dbname=settings.dbname,
            user=settings.user,
            password=settings.password,
            sslmode=settings.sslmode,
            sslrootcert=settings.sslrootcert,
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
            application_name=application_name,
            prepare_threshold=None,
            autocommit=True,
        )
    except Exception as exc:  # psycopg.OperationalError, DNS, TLS, timeout ...
        raise DatabaseConnectionError(
            f"Could not connect to the reporting database: {scrub(exc, settings)}"
        ) from None

    if read_only:
        try:
            connection.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
        except Exception as exc:
            close_quietly(connection)
            raise DatabaseConnectionError(
                f"Could not make the session read-only: {scrub(exc, settings)}"
            ) from None
    return connection


def check_writer_role(connection, settings: DbSettings) -> str:
    """
    After connecting: the session must run as the restricted writer role,
    with no administrator privileges. Returns the role name.
    """
    with connection.cursor() as cur:
        cur.execute(ROLE_QUERY)
        row = cur.fetchone()
    if row is None:
        raise DatabaseRoleError("Could not read the database role of this connection.")
    role, is_super, can_create_role, can_create_db, bypasses_rls = row
    privileges = [
        name for name, held in (
            ("superuser", is_super), ("CREATEROLE", can_create_role),
            ("CREATEDB", can_create_db), ("BYPASSRLS", bypasses_rls),
        ) if held
    ]
    if privileges:
        raise DatabaseRoleError(
            f"The database role has administrator privileges ({', '.join(privileges)}). "
            f"Use the restricted '{settings.writer_role}' role."
        )
    if role != settings.writer_role:
        raise DatabaseRoleError(
            f"The database role is not the expected '{settings.writer_role}' (set DB_WRITER_ROLE "
            "if the restricted role has another name)."
        )
    return role


def close_quietly(connection) -> None:
    if connection is None:
        return
    try:
        connection.close()
    except Exception:  # closing a broken connection
        pass
