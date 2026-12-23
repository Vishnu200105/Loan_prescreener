# PostgreSQL Reporting (Supabase)

The dashboard records that the application has always written to two CSV
files can now be stored in two Supabase PostgreSQL tables instead:

| CSV file (still supported) | PostgreSQL table | Conflict key |
|---|---|---|
| `dashboard/screening_history.csv` | `reporting.screening_history` | `"Run ID"` |
| `dashboard/application_status.csv` | `reporting.application_status` | `"Application ID"` |

Both tables have the same 28 columns as the CSV files, with the same names
(`src/dashboard_exporter.COLUMNS`). The records are the ones the CSV exporter
already builds, `dashboard_exporter.build_record()`, so they are masked and
credential-filtered before they reach either destination.

Nothing in the screening itself changed: the eligibility rules, the AI
prompts, the Gemini model, the credit summary and the frontend layout are as
they were. The Power BI report reads the PostgreSQL tables (section 6).

---

## 1. Choosing the storage

Set `DASHBOARD_STORAGE` in `.env`:

| Value | Behaviour |
|---|---|
| `csv` (default, or unset) | Exactly as before: both CSV files in `dashboard/`. |
| `postgresql` | The Supabase tables are the **authoritative** dashboard record. |

In PostgreSQL mode, `DASHBOARD_CSV_MIRROR` (default `true`) also keeps the
CSV files up to date for the existing Power BI report. The CSV is written
only **after** the database has committed, so it never shows a run the
database does not hold. Set it to `false` once Power BI reads from
PostgreSQL.

---

## 2. Database settings

All in `.env` (never committed; see `.env.example`):

| Setting | Meaning |
|---|---|
| `DB_HOST`, `DB_PORT`, `DB_NAME` | The Supabase database. |
| `DB_USER`, `DB_PASSWORD` | The **restricted `screening_writer` role**, never an administrator. |
| `DB_SSL_MODE` | `verify-full` (recommended) or `verify-ca`. Nothing weaker is accepted. |
| `DB_SSL_ROOT_CERT` | The Supabase CA certificate file (Project Settings → Database → SSL). A relative path is read from the project folder. |
| `DB_WRITER_ROLE` | Optional; the expected role name, default `screening_writer`. |

### Why the application refuses an administrator account

The hosted application must never hold administrator credentials. Two checks
enforce that:

1. **Before connecting**, a `DB_USER` of `postgres`, `supabase_admin`,
   `service_role` or another Supabase platform role (also in pooler form,
   `postgres.<project ref>`) is refused, so the password is never even sent.
2. **After connecting**, the session's role must be `screening_writer`
   (or `DB_WRITER_ROLE`) and must not be a superuser, or able to create roles
   or databases, or bypass row-level security.

### Privileges the `screening_writer` role needs

For reference, to be run once by a database administrator in the Supabase SQL
editor (the application itself never runs this):

```sql
GRANT USAGE ON SCHEMA reporting TO screening_writer;
GRANT SELECT, INSERT          ON reporting.screening_history  TO screening_writer;
GRANT SELECT, INSERT, UPDATE  ON reporting.application_status TO screening_writer;
```

Both conflict keys need a primary key or unique constraint
(`"Run ID"` and `"Application ID"`); the application checks this and refuses
to write otherwise. If row-level security is enabled on the tables, the role
also needs policies allowing these statements.

---

## 3. How one screening run is stored

`src/dashboard_storage.record_screening()` is called once per finished run by
both `app.py` (Streamlit) and `main.py` (CLI). In PostgreSQL mode:

1. **Build the record**: `dashboard_exporter.build_record()`, the same 28
   masked columns as the CSV.
2. **Check it again**: a well-formed Run ID and application ID, and no
   unmasked account, PAN or Aadhaar-like number, e-mail address or API
   credential in any cell. A failing record is never sent.
3. **Connect** (`src/database.py`) with verified TLS, then check the role.
4. **Check the tables** (once per process): every column exists, its type
   can hold the value, the version columns are text, and the conflict keys
   are unique.
5. **Convert strictly** to each column's type: a blank is NULL; whole numbers,
   decimals and timestamps must parse exactly; a decimal PostgreSQL would
   round, or a NULL in a NOT NULL column, is an error rather than a silent
   change. `Policy Version` and `Prompt Version` stay text (`"1.0"`,
   `"2.0 (optimised)"`); token counts and `Estimated Cost INR` keep their
   exact values.
6. **Write both tables in one transaction**:

   ```sql
   INSERT INTO "reporting"."screening_history" (...28 columns...) VALUES (%s, ...)
   ON CONFLICT ("Run ID") DO NOTHING RETURNING 1;

   INSERT INTO "reporting"."application_status" (...28 columns...) VALUES (%s, ...)
   ON CONFLICT ("Application ID") DO UPDATE SET ... = EXCLUDED....
   WHERE "reporting"."application_status"."Screened At" IS NULL
      OR "reporting"."application_status"."Screened At" <= EXCLUDED."Screened At"
   RETURNING (xmax = 0) AS inserted;
   ```

   A run already stored is skipped, never duplicated. An application's status
   is replaced only by a screening at least as recent; an older one still joins
   the history. If either statement fails, **both** roll back.

All SQL is parameterised and every table and column name is quoted with
`psycopg.sql.Identifier`. The connection is in autocommit mode, so the
transaction block is a real `BEGIN … COMMIT`, and prepared statements are
off, as the Supabase connection pooler requires.

### Timestamps

`Screened At` is the screening machine's local time. A
`timestamp without time zone` column stores it exactly as written; for a
`timestamp with time zone` column it is labelled with the machine's own UTC
offset, so Supabase (which runs in UTC) stores the true moment.

---

## 4. When the database cannot be reached

The screening result is never lost and Gemini is never called again:

- **Streamlit**: a red error, "Dashboard synchronisation failed: the dashboard
  was NOT updated", with the reason; the status line reads "Screening complete
  … (dashboard not updated)". The result, PDF and JSON downloads stay available.
- **CLI**: `DASHBOARD SYNCHRONISATION FAILED - the dashboard was NOT updated`
  on standard error; the batch carries on.
- The masked dashboard row (never the documents) is kept in
  `dashboard/pending_postgres_sync.jsonl`. Send it again later, with **no AI
  call**:

  ```powershell
  python -m src.dashboard_storage --status          # mode and pending rows
  python -m src.dashboard_storage --retry-pending   # re-send them
  ```

  Re-sending is safe: a run already stored is skipped by its Run ID.
- Pending rows are also sent **automatically**, in the same transaction, with
  the next successful dashboard write. That is the only route on Streamlit
  Community Cloud, which has no shell. Its disk is not permanent: a pending row
  is lost if the app restarts first, so treat the red error as the record of
  the failure and screen that application again if it must reach the dashboard.

Error messages never include the database host, user name or password; they
are removed before anything is shown or saved.

---

## 5. Moving the existing CSV data

`scripts/migrate_csv_to_postgres.py` copies the existing CSV files into the
tables once, with the same conversion, checks and SQL (it shares
`src/database.py` and `src/postgres_dashboard_exporter.py`):

```powershell
python scripts\migrate_csv_to_postgres.py --offline   # validate only, no connection
python scripts\migrate_csv_to_postgres.py --dry-run   # read-only plan against the real tables
python scripts\migrate_csv_to_postgres.py --confirm   # migrate, one transaction
```

Each run saves a counts-only report in `outputs/migration/`.

---

## 6. Power BI reads the PostgreSQL tables

The Power BI semantic model (`LoanScreeningDashboard.SemanticModel`) loads its
three tables from Supabase instead of the CSV files:

| Model table | Source |
|---|---|
| `application_status` | `reporting.application_status` |
| `screening_history` | `reporting.screening_history` |
| `risk_breakdown` | built from `reporting.application_status` (one row per risk) |

Only the data source changed. Every column keeps its name and type, so the
51 measures, the relationships and all report pages work as before.
`Screened At` (timestamp with time zone) is converted to India time inside
the query (`"Screened At" AT TIME ZONE 'Asia/Kolkata'`), so Power BI receives
the same wall-clock times the CSV had, whatever its driver does or wherever
the report is refreshed. Because the two main tables use a SQL query, Power BI
asks once to approve each "native database query"; the query only reads, and
the `powerbi_reader` role can only read. The server and database are the Power BI parameters
`PgServer` and `PgDatabase` (Transform data → Manage parameters). The user
name and password are never stored in the project files: Power BI Desktop
keeps them in its own credential store.

### One-time setup

1. **A read-only role for Power BI** (the report needs no write access), run
   once by an administrator in the Supabase SQL editor:

   ```sql
   CREATE ROLE powerbi_reader LOGIN PASSWORD '<choose a strong password>';
   GRANT USAGE ON SCHEMA reporting TO powerbi_reader;
   GRANT SELECT ON reporting.screening_history, reporting.application_status TO powerbi_reader;
   CREATE POLICY reader_select ON reporting.screening_history  FOR SELECT TO powerbi_reader USING (true);
   CREATE POLICY reader_select ON reporting.application_status FOR SELECT TO powerbi_reader USING (true);
   ```

2. **Trust the Supabase CA in Windows**, so Power BI can verify the server
   certificate (it uses the Windows certificate store, not `DB_SSL_ROOT_CERT`):

   ```powershell
   Import-Certificate -FilePath .\certs\prod-ca-2021.crt -CertStoreLocation Cert:\CurrentUser\Root
   ```

   Windows asks for confirmation; this adds the Supabase root CA for the
   current user only.

3. **Open `LoanScreeningDashboard.pbip`**, choose **Refresh**, approve the two
   native queries (**Run**), and when asked
   for credentials pick **Database**, user `powerbi_reader.<project ref>`, its
   password, and keep **Encrypt connection** ticked. Save (Ctrl+S).

While `DASHBOARD_CSV_MIRROR=true` the CSV files are still written; once the
report has been checked against PostgreSQL the mirror can be turned off.

## 7. Modules

| File | Role |
|---|---|
| `src/database.py` | Settings, verified TLS, administrator refusal, role check, credential scrubbing, autocommit connection. |
| `src/postgres_dashboard_exporter.py` | Destination types, strict conversion, privacy check, SQL, `write_records()` in one transaction. |
| `src/dashboard_storage.py` | `DASHBOARD_STORAGE` switch, CSV mirror, pending rows and `--retry-pending`. |
| `scripts/migrate_csv_to_postgres.py` | One-time CSV migration. |
| `tests/test_postgres_dashboard.py` | 52 offline tests: insertion, upsert, duplicates, rollback, missing data, masking, connection failures, roles, TLS. |
| `tests/test_migrate_csv_to_postgres.py` | 68 offline tests for the migration. |

No test contacts a database: `tests/conftest.py` pins `DASHBOARD_STORAGE=csv`
for every test, and the PostgreSQL tests use an in-memory stand-in for the
tables with real rollback.

---

## 8. Limitations

- One connection is opened per screening run. That is ample for an officer's
  pace; a connection pool would be the change for high volume.
- The pending-row file is local to the machine that ran the screening.
