# Dashboard Data (Power BI)

Phase 2, part 1: the data behind the application status dashboard.

Every screening run is written into two CSV files in `dashboard/`. Power BI
Desktop (or Grafana) reads those files. This part does **not** change the
eligibility rules, the screening flags or any existing screening behaviour.
It only reads a finished result and copies selected values out of it.

> **PostgreSQL option.** With `DASHBOARD_STORAGE=postgresql` the same
> 28-column records are stored in `reporting.application_status` and
> `reporting.screening_history` in Supabase (the CSV files can still be kept
> as a mirror). The Power BI model now loads from those PostgreSQL tables; see
> [POSTGRES_REPORTING.md](POSTGRES_REPORTING.md), section 6.

## The two files

| File | One row per | Kept | Use it for |
|---|---|---|---|
| `dashboard/application_status.csv` | application | its **latest** run only | the current status of each application: tiles, flag split, the application table |
| `dashboard/screening_history.csv` | screening run | **every unique run**, never overwritten | trends over time, repeated runs, tokens and processing time per run, the audit trail |

`application_status.csv` is rebuilt from `screening_history.csv` on every
write, so the two files can never disagree. If the status file is deleted,
the next write rebuilds it.

## How the data flows

```text
 Streamlit frontend (app.py)              Command line (main.py)
 run_screening()                          process_application()
   │ screening_service.screen_application()  │ screening_service.screen_application()
   │ AI summary, token usage                 │ PDF + JSON report written to outputs/
   ▼                                         ▼
 export_to_dashboard()  ─────────┐   ┌──── export_to_dashboard()
   (once per run, guarded        │   │       (prints a message on failure)
    in session state)            ▼   ▼
                     dashboard_exporter.record_screening()
                                  │
                                  ▼
                     build_record()   flatten + mask one result into one row
                                  │
                                  ▼
                     write_records()  add new Run IDs to the history,
                                  │   skip ones already there,
                                  │   rebuild the status file from the history
                                  ▼
             dashboard/screening_history.csv   dashboard/application_status.csv
                                  │
                                  ▼
                          Power BI Desktop (Text/CSV)

 Saved reports in outputs/ ──► backfill_from_reports() ──► write_records()
 (no API call)                  python -m src.dashboard_exporter
```

A failure to write the CSV files (most often because a file is open in
Excel) never loses a screening. The frontend shows a warning and still shows
the result. The CLI prints a message and carries on with the next
application.

## Columns

The two files have the same columns, in this order.

| Column | Type in Power BI | Meaning |
|---|---|---|
| Run ID | Text | Unique ID of the run, e.g. `RUN-6B6B6B6024E4D83F` (see *Duplicates*) |
| Application ID | Text | e.g. `APP001` |
| Screened At | Date/Time | When the run started, `YYYY-MM-DD HH:MM:SS`, local time |
| Loan Type | Text | e.g. Personal Loan |
| Requested Loan Amount | Whole number | In the currency below |
| Currency | Text | `INR` |
| Net Monthly Income | Whole number | The verified net income the income rule used. Empty if it could not be verified |
| Existing EMI | Whole number | Existing monthly EMI |
| Proposed EMI | Whole number | EMI of the requested loan |
| EMI To Income Ratio Pct | Decimal number | The ratio the EMI rule used, e.g. `40.0` means 40% |
| Employment Tenure Months | Whole number | The tenure the tenure rule used |
| Eligibility Status | Text | `Eligible`, `Not eligible` or `Refer`: the screening flag, copied unchanged |
| Screening Reason | Text | The reason given for the flag |
| Missing Documents | Text | Missing required documents, separated by `; ` |
| Missing Document Count | Whole number | |
| Unreadable Documents | Text | Documents present but unreadable, separated by `; ` |
| Risk Categories | Text | Distinct risk types found, separated by `; `. A failed rule appears under its rule name, e.g. `Maximum EMI-to-income ratio` |
| Risk Count | Whole number | Number of risks found |
| Execution Mode | Text | e.g. `Gemini AI (Google Gemini API)` or `Local / Rule-Based (Regex)` |
| AI Model | Text | Model that answered. Empty in local mode |
| Input Tokens, Output Tokens, Total Tokens | Whole number | Tokens for the run: extraction **and** AI summary. Empty in local mode |
| Processing Time Seconds | Decimal number | See *Processing time* below |
| Record Source | Text | `Streamlit frontend`, `Command line` or `Saved report (backfill)` |
| Policy Version | Text | Version of the eligibility rules used, e.g. `1.0` |
| Prompt Version | Text | AI prompt version: `1.0 (baseline)` or `2.0 (optimised)`; empty for local (non-AI) runs. See `docs/COST_OPTIMISATION.md` |
| Estimated Cost INR | Decimal number | Estimated AI cost of the run at the list prices in `config/ai_pricing.json` (thinking tokens billed as output); empty for local runs |

An empty cell means the value does not exist for that run. Power BI reads it
as blank (null), not zero, so averages are not dragged down.

### Processing time

- **Frontend and CLI runs:** wall-clock time measured around the whole run,
  from reading the documents through to the AI summary.
- **Backfilled runs:** the saved reports do not contain a wall-clock time,
  so the AI request time recorded in the report is used instead. This leaves
  out PDF reading and is therefore slightly shorter.

## Duplicates

Each run gets a **Run ID**: `RUN-` plus the first 16 hex characters of a
SHA-256 hash of the masked result and the time it was screened.

- The same run always gets the same Run ID, so recording it again (a
  Streamlit rerun, or running the backfill twice) is recognised and skipped.
- Two separate runs of the same application start at different times, so
  both are kept in the history.
- The frontend has two further guards. A screening only executes once per
  button press, and the session remembers which Run IDs it has already
  exported.
- The `RUN-` prefix stops Power BI and Excel from reading an ID such as
  `12345E67…` as a number in scientific notation.

## Sensitive data

- No column holds the applicant's name, an identity number (PAN, Aadhaar),
  an account number or any credential.
- Every text cell goes through `masking.mask_text()`, the same masking the
  reports use, and then through a credential filter that replaces API-key
  shapes (`AIza…`, `sk-…`, `api_key=…`) with `[REDACTED]`. This is a last line
  of defence, in case such text ever appears inside a reason or an error.
- The screening results passed in are already masked by
  `screening_service`.

## Initial dataset

The dashboard was first filled from the eight Gemini reports already saved
in `outputs/` (`APP001`–`APP008`), **without any API call**:

```bash
python -m src.dashboard_exporter
```

- Each report's file time is used as its screening time, because the
  reports do not record one. For these eight that is 13 Dec 2026, 21:04–21:05.
- These rows are marked `Saved report (backfill)`.
- Running the command again adds nothing.
- Other reports can be loaded by naming them, for example the layout-variant
  application:
  `python -m src.dashboard_exporter outputs/APP009_gemini_report.json`.
  The local (regex) reports are left out by default, because the frontend
  always runs Gemini.

## Functions in `src/dashboard_exporter.py`

| Function | What it does |
|---|---|
| `get_dashboard_dir()` | The output folder: `DASHBOARD_DIR` from the environment if set (the tests use this), otherwise `dashboard/`. |
| `sanitize_text(value)` | Masks identity and account numbers, redacts credentials, and collapses a value to one line of text. Used for every text cell. |
| `compute_run_id(result, screened_at)` | The stable Run ID described under *Duplicates*. |
| `format_timestamp(moment)` | Formats a time as `YYYY-MM-DD HH:MM:SS`. |
| `build_record(result, screened_at, record_source, processing_seconds)` | Flattens one screening result (or saved JSON report) into one row. Financial figures are the values the eligibility rules actually used. |
| `read_history(dashboard_dir)` | Reads `screening_history.csv` (an empty list if it does not exist yet). |
| `latest_per_application(history)` | Picks the latest run of each application. On a tie, the row recorded later wins. |
| `write_records(records, dashboard_dir)` | Adds new runs to the history, skips known Run IDs, rebuilds the status file and writes both atomically. Returns counts of added and skipped rows. |
| `record_screening(result, record_source, …)` | The entry point the frontend and CLI call after a run. |
| `sample_application_ids(data_dir)` | The application IDs of the sample applications in `data/`. |
| `default_backfill_reports(outputs_dir, data_dir)` | The saved Gemini reports of those sample applications. |
| `backfill_from_reports(report_paths, dashboard_dir)` | Loads saved reports into the dashboard with no API call. |
| `main(argv)` | Command line for the backfill. |
| `load_pricing(path)` | Reads `config/ai_pricing.json` (an empty dict if absent). |
| `estimate_cost_inr(input, output, thinking, model, pricing)` | Estimated cost of one run in INR; `None` without token counts or a price. |

Private helpers:

- `_field_value` and `_rule_value` read a value from the result.
- `_number` keeps numeric values only.
- `_unique_in_order` removes repeated risk types.
- `_cell` formats a value for the CSV.
- `_to_float` reads a number from a value or from CSV text.
- `_prompt_version` gives an AI run's prompt version (`1.0 (baseline)` when none is recorded).
- `_fill_derived_columns` adds Prompt Version and Estimated Cost INR to
  history rows written before those columns existed.
- `_write_csv` writes to a temporary file and swaps it in, so Power BI never
  reads a half-written file. If another program is reading the file (e.g. a
  Power BI refresh), it retries for about a second.
- `_folder_lock` holds `dashboard/.dashboard.lock` while the files are
  updated, so the frontend and the CLI never write at the same moment. A
  lock left by a crashed process is cleared after 60 seconds.

### Changes to existing files

| File | Change |
|---|---|
| `app.py` | New `export_to_dashboard()`. `run_screening()` records the start time and calls it once, after the result is stored. A failure shows a warning only. |
| `main.py` | New `export_to_dashboard()`. `process_application()` times the run and calls it after the reports are written. A failure prints a message only. |
| `tests/conftest.py` | New autouse fixture that points `DASHBOARD_DIR` at a temporary folder, so tests never touch the real `dashboard/`. |

Nothing in `src/screening_service.py`, the eligibility checker, the risk
checker, the Gemini client or `config/eligibility_rules.json` was changed.

## Connecting Power BI Desktop

1. **Home → Get data → Text/CSV**, then choose
   `D:\loan-pre-screener\dashboard\application_status.csv`.
2. In the preview, check that **File origin** shows *65001: Unicode (UTF-8)*
   and **Delimiter** is *Comma*. Then choose **Transform Data**, not Load.
3. In Power Query, check the column types against the table above. In
   particular, set **Screened At** to *Date/Time* and **Run ID** and
   **Application ID** to *Text*. Also set **Policy Version** and
   **Unreadable Documents** to *Text*. Power BI's automatic detection
   guesses these two wrong: `1.0` looks like a number, and the second column
   is empty in today's data.
   - If your Windows region uses a comma as the decimal separator, set the
     decimal columns with **Change Type → Using Locale → English (United
     States)**.
4. **Close & Apply.**
5. Repeat steps 1–4 for `screening_history.csv`.
6. **Model view:** link `application_status[Application ID]` (one) to
   `screening_history[Application ID]` (many).
7. **To see new screenings:** click **Home → Refresh**. The files are updated
   in place, so the same connection keeps working.

### Risk categories as one row each

`Risk Categories` can hold several values, e.g. `Missing document; Salary
mismatch`. To chart how often each risk occurs:

1. In Power Query, right-click `application_status` and choose
   **Reference**. Name the new query `risk_breakdown`.
2. Select `Risk Categories`, then **Split Column → By Delimiter**, using
   `; ` and **Split into Rows**.
3. Filter out blank rows.

### Starter measures (DAX)

```DAX
Applications Screened = DISTINCTCOUNT ( application_status[Application ID] )

Eligible Count = CALCULATE ( COUNTROWS ( application_status ), application_status[Eligibility Status] = "Eligible" )
Not Eligible Count = CALCULATE ( COUNTROWS ( application_status ), application_status[Eligibility Status] = "Not eligible" )
Refer Count = CALCULATE ( COUNTROWS ( application_status ), application_status[Eligibility Status] = "Refer" )

Eligible % = DIVIDE ( [Eligible Count], [Applications Screened] )

Avg Tokens per Run = AVERAGE ( screening_history[Total Tokens] )
Avg Processing Seconds = AVERAGE ( screening_history[Processing Time Seconds] )
Screening Runs = COUNTROWS ( screening_history )
```

## Limitations

- The files are local. Power BI Desktop reads them from this machine. A
  Power BI Service dashboard would need a gateway or a shared folder.
- If a CSV file is kept open in **Excel**, Excel locks it and the write
  fails after its short retry. The screening still completes and a warning
  says the dashboard was not updated. Close the file and screen again. Power
  BI does not hold the files open, so it does not cause this.
- Cost in money is not calculated yet. Token counts are recorded, so cost per
  application can be added in the next step (token optimisation).
