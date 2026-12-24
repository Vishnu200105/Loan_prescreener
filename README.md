# Loan Application Pre-screener

A loan application pre-screening assistant for a Banking / NBFC context.
It reads fictional applicant documents (applicant details, salary slip,
bank statement), extracts financial information, checks completeness,
cross-verifies information across documents, evaluates configurable
eligibility rules, flags risks, and produces a one-page credit officer
summary with full supporting evidence.

**This tool never approves or rejects a loan.** It only produces a
preliminary screening flag — **Eligible**, **Not eligible**, or **Refer** —
always with a disclaimer that the final credit decision remains with an
authorized human credit officer.

Only fictional applications and fictional personal information are used.

## Execution Modes

The application supports four execution modes, selected with `APP_MODE` in
`.env` or `--mode` on the command line. **The Streamlit frontend always uses
Gemini**, through the fixed workflow by default or the Gemini agent when
`SCREENING_ENGINE=agent`. It shows no mode selector: it is a single-purpose
screening UI. The local and CMA modes remain available from `main.py` and the
test suite.

| Mode | What it does | Status |
|---|---|---|
| **Local Rule-Based** | Regex extraction. No API key, no network. | Working — the original Phase 1 behaviour, unchanged |
| **Gemini AI** | Real Google Gemini API requests: the model reads the documents, returns structured JSON, and every value is verified against its cited source. | **Implemented and verified live** — 8/8 expected flags, 0 rejected citations ([results](docs/AI_TEST_RESULTS.md)) |
| **Gemini Agent** (`--mode agent`) | Gemini function calling: the model chooses which of 7 screening tools to call and reads every result; Python enforces each mandatory check and decides the flag. Falls back to the workflow, labelled as such, if the agent stops. | **Implemented and benchmarked** (24 Dec): 24/24 cases pass; ₹0.49 per application vs ₹0.33 for the workflow. See [docs/AGENT_ARCHITECTURE.md](docs/AGENT_ARCHITECTURE.md) |
| **Claude Managed Agents** | The originally planned integration. | **Not available** — no Anthropic API key or CMA access has been provided |

**Gemini is an alternative LLM implementation. It does not satisfy the
Claude Managed Agents requirement** — different provider, different API.
No Claude agent, environment, session or registered skill exists. See
`docs/CMA_INTEGRATION.md`. The Gemini agent is a Gemini API agent, not CMA.

In every mode, **the model never decides the outcome.** It reads documents
(and, as the agent, chooses the screening steps); the Python rule engine
evaluates the policy and sets the flag. A value whose citation cannot
be verified against the source document is never used — the application
reports "Refer" and sends it to a human instead. There is no silent
fallback: if an AI run fails, you get an error and no result, never regex
output labelled as AI output. The agent's one fallback (to the Gemini
workflow) is shown in the result, the trace and the dashboard record.

## Business Objective

Credit officers spend significant time manually reading salary slips, bank
statements and application forms before a credit decision can even start.
This tool pre-screens an application end to end — document completeness,
cross-document consistency, configurable eligibility rules, and risk
flags, all with document-level citations — so a credit officer starts their
review with a structured summary instead of raw paperwork.

## Features

- Upload or select a sample application and run it through the full
  screening pipeline, or run it from the command line.
- Deterministic, regex-based local extraction of income, EMIs, employment
  tenure, and cross-document values (no AI model is used in Local/Mock
  mode — see `docs/LEARNING_GUIDE.md`).
- Document completeness checking (missing, unreadable, scanned, corrupted,
  password-protected, malformed JSON — every failure mode is handled
  explicitly, never silently).
- Three configurable eligibility rules (minimum income, maximum
  EMI-to-income ratio, minimum employment tenure), each
  Pass/Fail/Not evaluated with a stated reason.
- Full risk detection: missing documents/fields, salary mismatches, name
  inconsistencies, invalid financial values, and every eligibility rule
  failure — reported, never swept under the rug.
- Every rule and risk carries traceable evidence (document name + PDF page
  number + exact text, or JSON field path + value).
- Basic sensitive-data masking (account numbers, PAN/Aadhaar-like
  identifiers) applied everywhere a result is shown or saved.
- One-page PDF credit summary (ReportLab) plus a complete JSON report,
  downloadable from the UI or written by the CLI.
- Power BI dashboard data: every screening run, from the UI or the CLI, is
  written to `dashboard/application_status.csv` (latest run per
  application) and `dashboard/screening_history.csv` (every run). See
  `docs/DASHBOARD_DATA.md`.
- Optional PostgreSQL (Supabase) reporting: with `DASHBOARD_STORAGE=postgresql`
  the same records go to `reporting.application_status` and
  `reporting.screening_history` in one transaction, over verified TLS, with the
  restricted `screening_writer` role. See `docs/POSTGRES_REPORTING.md`.
- 398 offline automated tests (pytest) covering every module and all eight sample
  scenarios end to end.

## Technology Stack

| Component | Technology |
|---|---|
| Language | Python 3.12 |
| Frontend | Streamlit |
| Backend logic | Modular Python (`src/`) |
| PDF reading | pypdf |
| PDF generation | ReportLab |
| Configuration | JSON |
| Environment management | python-dotenv |
| Local extraction | Python regular expressions |
| AI extraction | Google Gemini (`gemini-3.5-flash-lite`) via the `google-genai` SDK |
| Structured AI output | Pydantic → JSON Schema → `response_json_schema` |
| Business knowledge | `skills/loan-eligibility/SKILL.md` |
| Testing | pytest |
| Pending AI integration | Claude Managed Agents (not yet connected) |

## Project Structure

```text
loan-pre-screener/
├── config/eligibility_rules.json      # Authoritative numeric thresholds
├── data/application_001.. 008/        # Eight fictional sample applications
├── ai_test_data/                       # APP009: same facts, different layout
├── skills/loan-eligibility/SKILL.md   # Business-knowledge skill definition
├── prompts/                            # Model instructions, as editable Markdown
│   ├── document_extraction.md         # How the model must read documents
│   └── credit_summary.md              # How the model must write the summary
├── scripts/
│   ├── generate_sample_data.py        # Generates the eight applications
│   ├── generate_ai_test_application.py# Generates the layout variation
│   ├── test_gemini_connection.py      # Config check + optional live test
│   └── migrate_csv_to_postgres.py     # One-time CSV -> PostgreSQL migration
├── src/                                # All backend logic
│   ├── document_reader.py             # Reads JSON/PDF, reports status
│   ├── mock_extractor.py              # Regex-based field extraction
│   ├── ai_provider.py                 # Mode selection + authorization guards
│   ├── gemini_client.py               # The only module that calls the network
│   ├── response_schema.py             # Pydantic contract for the AI request/reply
│   ├── prompt_builder.py              # Assembles prompts, skill text, thresholds
│   ├── ai_validator.py                # Schema, range and CITATION verification
│   ├── gemini_extractor.py            # One AI extraction: prompt → call → validate
│   ├── ai_summary_generator.py        # AI credit summary, with guards
│   ├── comparison.py                   # Runs both engines and measures them
│   ├── claude_agent.py                # CMA placeholder — still pending access
│   ├── completeness_checker.py        # Required document/field checks
│   ├── eligibility_checker.py         # The 3 configurable policy rules
│   ├── risk_checker.py                # Every risk and inconsistency
│   ├── evidence_manager.py            # Builds and verifies citations
│   ├── masking.py                      # Sensitive-data masking
│   ├── summary_generator.py           # PDF + JSON report generation
│   ├── dashboard_exporter.py          # Power BI CSV export (dashboard/)
│   ├── dashboard_storage.py           # DASHBOARD_STORAGE switch: CSV or PostgreSQL
│   ├── postgres_dashboard_exporter.py # Supabase reporting tables, one transaction
│   ├── database.py                    # PostgreSQL connection: verified TLS, writer role
│   └── screening_service.py           # The single orchestrator
├── tests/                              # pytest suite (398 offline + 17 live tests)
├── outputs/                             # Generated reports (git-ignored)
├── docs/                                # Architecture, learning guide, etc.
├── app.py                               # Streamlit frontend
├── main.py                              # Command-line entry point
└── requirements.txt
```

See `docs/ARCHITECTURE.md` for the full end-to-end architecture, and
`docs/CODE_WALKTHROUGH.md` for a module-by-module explanation.

## Installation (Windows PowerShell)

```powershell
cd d:\loan-pre-screener

# Create and activate the virtual environment (skip if .venv already exists)
python -m venv .venv
.venv\Scripts\Activate.ps1

# Install dependencies
pip install -r requirements.txt
```

Copy `.env.example` to `.env` if you don't already have one:

```powershell
Copy-Item .env.example .env -ErrorAction SilentlyContinue
```

Local mode needs nothing else — no API key, no network.

### Enabling Gemini AI mode

1. Get a free API key at <https://aistudio.google.com/apikey>.
2. Put it in `.env`:

   ```env
   APP_MODE=gemini
   GEMINI_API_KEY=your-real-key-here
   GEMINI_MODEL=gemini-3.5-flash-lite
   ALLOW_EXTERNAL_AI=true
   ```

   `ALLOW_EXTERNAL_AI` must be exactly `true`. Until it is, Gemini mode
   refuses to start — this is the deliberate authorization gate that stops
   documents reaching an external provider by accident. The gate is enforced
   inside `GeminiClient`, so it applies to the frontend, the CLI and the tests
   alike. Because the frontend is Gemini-only, it cannot be run at all until
   this is set.

3. Check the configuration without spending any quota:

   ```powershell
   python scripts\test_gemini_connection.py
   ```

4. Confirm the connection with one real request:

   ```powershell
   python scripts\test_gemini_connection.py --live
   ```

**Only fictional data may be sent.** Free-tier Gemini input is marked by
Google as used to improve their products. See `docs/AI_INTEGRATION.md`
Section 13 for the full privacy limitations.

## Running the Streamlit Frontend

```powershell
python -m streamlit run app.py
```

Open the URL Streamlit prints (typically `http://localhost:8501`). Use the
sidebar to navigate between Home, Screen Application, Results, AI Insights and
Eligibility Rules. Every screening run makes real Gemini API requests (two per
application), so each one spends free-tier quota.

## Running from the Command Line

```powershell
# Process all eight sample applications
python main.py

# Process a single application by ID
python main.py --application APP001
```

Reports are written to `outputs/` as `<APPLICATION_ID>_summary.pdf` and
`<APPLICATION_ID>_report.json`.

## Generating the Sample Applications

The eight fictional applications are already committed under `data/`. To
regenerate them (e.g. after changing `scripts/generate_sample_data.py`):

```powershell
python scripts\generate_sample_data.py
```

## Running the Automated Tests

```powershell
python -m pytest -v
```

Current result: **74 passed**. See `docs/TEST_RESULTS.md` for the full,
actually-executed breakdown.

## Sample Application Scenarios

| Application | Scenario | Expected Flag |
|---|---|---|
| APP001 | All checks passed | Eligible |
| APP002 | All checks passed (higher income) | Eligible |
| APP003 | Low income | Not eligible |
| APP004 | High EMI-to-income ratio | Not eligible |
| APP005 | Low employment tenure | Not eligible |
| APP006 | Missing bank statement | Refer |
| APP007 | Salary slip / bank salary mismatch | Refer |
| APP008 | Missing salary slip | Refer |

## Generated Output Examples

- `outputs/APP001_summary.pdf` — one-page credit officer summary.
- `outputs/APP001_report.json` — complete structured report with every
  extracted field, rule result, risk and piece of evidence.

(Run `python main.py` to regenerate these for all eight applications.)

## Dashboard Data for Power BI

Every screening run is recorded automatically in two CSV files:

- `dashboard/application_status.csv`: one row per application (its latest run)
- `dashboard/screening_history.csv`: one row per unique screening run

They hold the figures, flag, reason, missing documents, risk categories,
model, tokens and processing time. They never hold names, identity numbers,
account numbers or credentials. To rebuild them from the saved reports in
`outputs/` without any API call:

```powershell
python -m src.dashboard_exporter
```

The columns, the data flow and the Power BI connection steps are in
`docs/DASHBOARD_DATA.md`.

To store the records in Supabase PostgreSQL instead, set
`DASHBOARD_STORAGE=postgresql` and the `DB_*` settings in `.env` (see
`.env.example`). A failed database write is reported clearly, never retried
through Gemini, and can be re-sent with `python -m src.dashboard_storage
--retry-pending`, or is sent automatically with the next successful write.
Details in `docs/POSTGRES_REPORTING.md`.

## Running in Gemini AI Mode

```powershell
# One application through the real Gemini API
python main.py --mode gemini --application APP001 --authorize-external-ai

# The document-layout variation (APP009)
python main.py --mode gemini --ai-test --authorize-external-ai

# All eight (uses eight applications' worth of free-tier quota)
python main.py --mode gemini --authorize-external-ai
```

Gemini-mode reports are written to `outputs/` with a `_gemini` suffix, so
they never overwrite local-mode reports. Each run prints the real token
usage, the number of API requests (with retries counted separately), and
how many extracted values passed citation verification.

## Running the Live AI Tests

The normal `pytest` run never touches the network. The live tests need
three separate opt-ins, so quota is only ever spent deliberately:

```powershell
$env:RUN_LIVE_AI_TESTS="true"; $env:ALLOW_EXTERNAL_AI="true"
python -m pytest tests\test_gemini_live.py -v

# The remaining seven applications (7 more real requests)
$env:RUN_LIVE_AI_FULL_SUITE="true"
python -m pytest tests\test_gemini_live.py -v
```

## Known Limitations

- `src/mock_extractor.py` is tuned to this project's specific generated
  document layout — it is not a general-purpose document-understanding
  system, and a differently formatted salary slip would likely fail to
  extract some fields (which correctly shows up as "Not available," not a
  wrong number).
- No OCR: scanned, image-only PDFs are reported as needing manual review,
  never guessed at.
- No fraud-detection capability of any kind — a policy failure (e.g. low
  income) is reported as a risk to review, never as evidence of fraud.
- Eligibility thresholds in `config/eligibility_rules.json` are provisional
  demonstration values, explicitly marked `"Pending evaluator approval"`.
- Masking in `src/masking.py` is intentionally simple (regex-based,
  last-4-digits) and scoped to this project's fictional data — not a
  general PII-scrubbing solution. In Gemini mode it is applied *before*
  transmission, but it removes identifiers, not information: employer
  names, salary figures and transaction descriptions are still sent.
- **Live verification covers nine fictional applications on one model on one
  day.** That is a demonstration, not a measurement of reliability. No accuracy
  percentage is claimed, and nothing here establishes how the integration
  behaves on real-world document variety or at volume.
- **AI extraction is not more accurate than the regex extractor** on the layouts
  the regex patterns were written for — there the two agree on every shared
  field exactly, and local extraction is roughly 350x faster and free. The
  measured advantage is robustness to unfamiliar wording and layout, not
  accuracy. See `docs/AI_TEST_RESULTS.md` Section 7.
- **Free-tier rate limits are unknown.** Google does not publish per-model
  RPM/RPD figures, so none are stated. Live runs did hit transient `503
  UNAVAILABLE` responses, which the client retries.
- Free-tier Gemini input is used by Google to improve their products, so
  only fictional data may ever be processed. Real customer documents,
  confidential information and real identifiers must never be sent.
- Token counts are read from the API and shown as reported; counts the API
  does not report are shown as "not reported", never as zero. **Billing
  cost is reported as unverified** — the API does not say whether a request
  was billed on the free tier. No cost figure and no cost-reduction
  percentage is claimed anywhere.
- An LLM can misread a document. The mitigation is structural, not
  hopeful: an unverifiable extraction produces "Refer", so the failure mode
  is extra human review rather than a wrong number.

## Pending Claude Managed Agents Integration

Still not implemented — blocked on Anthropic API key / CMA access, which has
been requested but not yet granted. The Gemini integration does **not**
change this: it is a different provider with a different API, and nothing
in this project registers a skill with Anthropic, creates an agent or an
environment, or runs a session.

`src/claude_agent.py` defines the exact extraction contract a real
integration must satisfy, and raises a clear, actionable error if CMA mode
is selected before it exists; it never silently falls back to mock or
Gemini data.

The groundwork the Gemini work *did* lay: every extractor now targets the
same per-field dictionary shape, and `src/ai_validator.py` is
provider-independent. Adding CMA when access arrives means implementing one
function and one dispatch branch — no rule, report or frontend change. See
`docs/AI_INTEGRATION.md` Section 15 and `docs/CMA_INTEGRATION.md`.

## Further Reading

- `docs/ARCHITECTURE.md` — end-to-end, frontend, backend and future
  architecture, with diagrams.
- `docs/LEARNING_GUIDE.md` — every concept this project uses, from first
  principles, with code references. **Start here if you're new to any part
  of this.**
- `docs/CODE_WALKTHROUGH.md` — every Phase 1 file, in execution order.
- `docs/AI_INTEGRATION.md` — **the Gemini integration explained from first
  principles**: what an LLM, API, API key and SDK are; how the PDF reaches
  the model; how prompts are built; how SKILL.md is supplied; how
  structured output works and why it is not enough; how citations are
  verified; how tokens are measured; and how to migrate to CMA later.
- `docs/AI_CODE_WALKTHROUGH.md` — every new and modified AI module,
  function by function, with examples, errors and evaluation questions.
- `docs/AI_TEST_RESULTS.md` — measured AI test results, including the live
  Gemini verification (8/8 expected flags, real token figures) and the defects
  the live API found that the offline tests did not.
- `docs/REHEARSAL_RESULTS.md` — rehearsal for the unseen evaluator applications:
  16 fictional applications in new layouts (`scripts/generate_rehearsal_applications.py`),
  screened and scored by `scripts/rehearse_unseen_applications.py`.
- `docs/DEMO_SCRIPT.md` — the 26 Dec pitch: timings, live-demo clicks, fallbacks.
- `docs/MOCK_CLIENT_CALL.md` — the 24 Dec client call: agenda, discovery questions, Q&A bank.
- `docs/POSTGRES_REPORTING.md` — PostgreSQL (Supabase) dashboard storage:
  settings, security, transactions, failure handling and the CSV migration.
- `docs/AGENT_ARCHITECTURE.md` — the Gemini function-calling agent: goal, tools,
  guardrails, limits, fallback, measured cost, and a workflow-vs-agent walkthrough.
- `docs/STREAMLIT_CLOUD_DEPLOYMENT.md` — hosting on Streamlit Community Cloud:
  Python version, the secrets template, deploy steps and what changes on the cloud.
- `docs/COST_OPTIMISATION.md` — the 42% cut in AI cost per application:
  measured before and after, what changed and how cost is estimated.
- `docs/CMA_INTEGRATION.md` — the still-pending Claude Managed Agents integration.
- `docs/TEST_RESULTS.md` — Phase 1 test results.
- `docs/DEMO_GUIDE.md` — a 15-minute technical demonstration script.
- `docs/PHASE_1_CHECKLIST.md` — status of every Phase 1 milestone item.
