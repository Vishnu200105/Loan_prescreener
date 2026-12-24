# Deploying to Streamlit Community Cloud

This guide shows how to run the Loan Pre-screener on Streamlit Community
Cloud. The app uses Gemini for extraction and the Supabase PostgreSQL
reporting tables for the dashboard. Power BI keeps reading those same tables
from your machine. Nothing in the screening, the prompts, the Gemini model or
the page design changes when the app is deployed.

| Setting | Value |
|---|---|
| Repository | `Vishnu200105/Loan_prescreener` (public) |
| Branch | `main` |
| Main file path | `app.py` |
| Python version | **3.12** (chosen under *Advanced settings*; the app is tested on 3.12.10) |
| Dependencies | `requirements.txt` (pinned; all have Linux wheels) |

---

## 1. Before you deploy

- **Reporting tables:** `reporting.screening_history` and
  `reporting.application_status` must already exist in Supabase, and the
  `screening_writer` role must be able to write to them. Both were set up on
  23 Dec (see `docs/POSTGRES_REPORTING.md`).
- **Database host:** use the **pooler** host from Supabase → *Connect* →
  *Session pooler*, for example `aws-1-<region>.pooler.supabase.com`, port
  `5432`. Don't use the direct `db.<ref>.supabase.co` host: it is IPv6-only,
  and Streamlit Cloud can't reach it.
- **Gemini key:** have a Gemini API key ready. Use a separate key for the
  hosted app if you can, so you can revoke it after the pitch without breaking
  your local copy.

## 2. Deploy

1. Go to <https://share.streamlit.io> and sign in with the GitHub account that
   owns the repository.
2. Click **Create app**, then **Deploy a public app from GitHub**.
3. Set the repository, branch `main` and main file `app.py`. Optionally, pick
   an app URL.
4. Open **Advanced settings**:
   - Set **Python version** to `3.12`.
   - Paste the secrets from section 3 into **Secrets**.
   - Save.
5. Click **Deploy**. The first build installs `requirements.txt` and takes a
   few minutes.
6. Under the app's **Settings → Sharing**, restrict who can view it to the
   people you invite, such as the evaluator (section 5).

To change a secret later: **Settings → Secrets**, edit, then **Save**. The app
restarts with the new values.

## 3. Secrets template

Paste this into **Advanced settings → Secrets** and fill in the blanks.
Streamlit copies every top-level secret into the app's environment, so the
code reads these values the same way it reads `.env` on your machine.

> **Quote every value, including `"true"`, `"false"` and the port.**
> Streamlit only copies text and numbers into the environment. A bare TOML
> boolean (`ALLOW_EXTERNAL_AI = true`) is silently left out, and Gemini then
> refuses to run. This was checked against Streamlit 1.40.2.

```toml
# --- Google Gemini -------------------------------------------------------
GEMINI_API_KEY = ""                        # your key; never commit it
GEMINI_MODEL = "gemini-3.5-flash-lite"
ALLOW_EXTERNAL_AI = "true"                 # the app screens through Gemini only
GEMINI_SEND_NATIVE_PDF = "false"           # keep: masks IDs before sending

# --- Dashboard storage ---------------------------------------------------
SCREENING_ENGINE = "workflow"              # or "agent": see docs/AGENT_ARCHITECTURE.md
DASHBOARD_STORAGE = "postgresql"           # PostgreSQL is the authoritative record
DASHBOARD_CSV_MIRROR = "false"             # the cloud disk is not permanent

# --- Supabase PostgreSQL (restricted writer role only) --------------------
DB_HOST = ""                               # the Session pooler host
DB_PORT = "5432"
DB_NAME = "postgres"
DB_USER = "screening_writer."              # screening_writer.<project ref>
DB_PASSWORD = ""                           # the screening_writer password
DB_SSL_MODE = "verify-full"
DB_SSL_ROOT_CERT = "certs/prod-ca-2021.crt"
```

Notes:

- **The writer role.** Don't use `postgres` or any other administrator
  account. The app refuses them before connecting, and again if the role it
  connects as has administrator rights.
- **The certificate.** `certs/prod-ca-2021.crt` is Supabase's **public** root
  CA (valid until April 2031). It is committed on purpose and contains no key.
  A relative path is read from the project folder, so the same value works on
  Windows and on Linux. TLS stays at `verify-full`: the certificate chain and
  the host name are both checked.
- **`APP_MODE` and `ANTHROPIC_API_KEY`.** The web app doesn't use them, so
  leave them out.

## 4. How the dashboard works on the cloud

- **Where runs are stored.** Each finished screening is written to the two
  Supabase tables in one transaction, and that write decides success. Power BI
  on your machine reads those tables, so a run screened on the cloud appears
  in the report after **Refresh**.
- **No CSV files.** `DASHBOARD_CSV_MIRROR = "false"`, because the cloud's local
  files are temporary. The CSV files in the repository are only the
  23 Dec snapshot.
- **If the database can't be reached:**
  - The page shows a red *"Dashboard synchronisation failed: the dashboard was
    NOT updated"* message.
  - The screening result is still shown, and Gemini is not called again.
  - The masked dashboard row is kept and sent automatically with the next
    successful screening.
  - The cloud has no shell, so `--retry-pending` can't be used there. A kept
    row is lost if the app restarts before then. If that run must appear in
    the dashboard, screen it again.
- **Sleeping app.** Streamlit Cloud puts an app to sleep when nobody has used
  it for a while. Open it about 10 minutes before the pitch, and wake it if
  needed.

## 5. Fictional data only

The app sends document text to Google's Gemini API. Only the fictional
applications in this repository, or others made the same way, may be screened.

- **Who can view the app.** In **Settings → Sharing**, limit it to invited
  viewers. Community Cloud's rules for private apps can change, so check the
  current options on that screen. If the app has to stay public, take the
  Gemini key out of the secrets after the pitch.
- **What protects the data:**
  - Text mode (`GEMINI_SEND_NATIVE_PDF = "false"`) masks ID and account
    numbers before anything is sent.
  - The app rejects any upload over 5 MB.
  - Uploaded files are written to a temporary folder that is deleted
    straight after the run.
- **Demo files.** The sample folders `data/`, `rehearsal_data/` and
  `ai_test_data/` hold only fictional documents. For the live demo, upload
  from those.

## 6. Checks done before deployment (23 Dec 2026)

| Check | Result |
|---|---|
| Entry point | `app.py` (the `streamlit run` target; `main.py` is the CLI) |
| Linux paths | Every path is built with `pathlib` from the file's own folder; no drive letters or backslashes; file-name case matches on disk |
| Windows-only code | None in the app (`.mcp.json` and the Power BI files are only used on your machine) |
| Secrets → environment | Checked with Streamlit's own loader: every quoted value arrives; a bare `true` doesn't |
| Clean start | A copy of the repo with **no `.env`** and dummy secrets: all 4 pages render with 0 exceptions, with network access blocked |
| Database unreachable | Clear, scrubbed error; no CSV written; the row is kept for re-send |
| Offline test suite | 402 passed, 17 skipped (the live Gemini tests, which need explicit opt-in), no API calls |
| Secrets in git | `.env`, `.env.*`, `.streamlit/secrets*.toml`, keys, `outputs/` and the pending file are ignored |

## 7. Local development is unchanged

On your machine the app still reads `.env` (through `python-dotenv`).
`.streamlit/secrets.toml` is git-ignored if you ever want to test the cloud
setup locally. If `.env` and `secrets.toml` both set the same key, Streamlit's
value wins.

## 8. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Blank page; the browser tab is titled **"main"** | The app's main file is `main.py`, the command-line version. Set it to `app.py` (**⋮ → Settings**, or delete the app and deploy it again). From 23 Dec, `main.py` shows a red "does not run in Streamlit" message instead and screens nothing. |
| Red "Dashboard synchronisation failed" on the first screening | The app can't reach Supabase. Check `DB_HOST` is the **Session pooler** host and that every value in the secrets is quoted. Then read the log under **Manage app**; secrets are never printed in it. |
| Gemini refuses to run ("external AI not allowed") | `ALLOW_EXTERNAL_AI` is missing, or was written as a bare `true` without quotes. |
