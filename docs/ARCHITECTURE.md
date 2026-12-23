# Architecture

## 1. End-to-End Architecture

The frontend never talks to a separate backend server. Streamlit runs a
single Python process; `app.py` calls directly into the same Python
functions that the CLI (`main.py`) and the automated tests call. There is no
FastAPI service, no REST API, and no database — just one Python process per
run, importing modules from `src/`.

```mermaid
flowchart TD
    A[Streamlit UI - app.py] --> C[screening_service.py]
    B[CLI - main.py] --> C
    T[pytest - tests/] --> C
    C --> D[document_reader.py]
    C --> P[ai_provider.py - mode selection]
    P --> E[mock_extractor.py - regex]
    P --> X[gemini_extractor.py - Google Gemini]
    P --> CA[claude_agent.py - CMA, pending]
    X --> PB[prompt_builder.py]
    X --> GC[gemini_client.py]
    X --> V[ai_validator.py - citation checks]
    PB --> SK[(skills/loan-eligibility/SKILL.md)]
    PB --> L
    GC --> API{{Google Gemini API}}
    C --> F[completeness_checker.py]
    C --> G[eligibility_checker.py]
    C --> H[risk_checker.py]
    C --> I[masking.py]
    C --> J[summary_generator.py]
    C --> AS[ai_summary_generator.py]
    AS --> GC
    D --> K[(data/*.json, *.pdf)]
    G --> L[(config/eligibility_rules.json)]
    F --> L
```

Only the extraction step differs between modes. Everything after it —
completeness, eligibility arithmetic, risk detection, screening precedence,
masking and reporting — is the same Python in every mode. `gemini_client.py`
is the only module that makes a network call.

## 2. Frontend Architecture

`app.py` is organized as one render function per sidebar page (Home, Screen
Application, Results, AI Insights, Eligibility Rules). The frontend runs
Gemini AI mode only and exposes no mode selector. The only state kept between
reruns is
`st.session_state["screening_result"]` — the result of the most recent
screening run, set once by either the New Application page or the Sample
Applications page, and read by the Screening Results page. This is what lets
the download buttons work without re-running the screening pipeline.

## 3. Backend Architecture

```mermaid
flowchart LR
    subgraph Reading
        DR[document_reader.py]
    end
    subgraph Extraction
        ME[mock_extractor.py]
        CA[claude_agent.py - pending]
    end
    subgraph Business_Rules
        CC[completeness_checker.py]
        EC[eligibility_checker.py]
        RC[risk_checker.py]
        EM[evidence_manager.py]
    end
    subgraph Output
        MK[masking.py]
        SG[summary_generator.py]
    end
    DR --> ME
    DR --> CA
    ME --> CC
    ME --> EC
    ME --> RC
    EC --> RC
    CC --> RC
    EM --> EC
    EM --> RC
    RC --> MK
    CC --> MK
    EC --> MK
    MK --> SG
```

## 4. Module Responsibilities

| Module | Responsibility |
|---|---|
| `document_reader.py` | Read raw JSON/PDF content; report a status for every possible failure (missing, empty, malformed, corrupted, encrypted, scanned, unsupported). Never interprets meaning. |
| `mock_extractor.py` | Deterministic, regex-based field extraction tuned to this project's sample documents. Always returns every known field, with evidence or `available: False`. |
| `ai_provider.py` | Resolves the execution mode (local / gemini / cma) and refuses to start a mode that is not configured or not authorized. Never falls back between modes. |
| `gemini_client.py` | The only module that makes a network call. Credentials, model verification, structured-output requests, retry policy and real token accounting. |
| `response_schema.py` | The Pydantic contract: one definition produces both the JSON Schema sent to the API and the validator applied to the reply. |
| `prompt_builder.py` | Assembles system instructions, the relevant SKILL.md sections, the live thresholds and page-aware masked document text. No network access. |
| `ai_validator.py` | Three-layer verification of the AI reply: schema, value plausibility, and every citation against the real source text. The gate nothing bypasses. |
| `gemini_extractor.py` | Orchestrates one AI extraction: build prompt → one API request → validate. Raises on failure; never returns regex output. |
| `ai_summary_generator.py` | AI-written credit summary from already-validated facts, with mechanical guards against new numbers and changed outcomes. Falls back to a labelled template. |
| `comparison.py` | Runs both extraction engines over the same documents and reports what each actually produced. |
| `claude_agent.py` | Documents and enforces the pending CMA extraction contract. Raises a clear error in CMA mode; never calls an API. |
| `completeness_checker.py` | Required-document and mandatory-field presence/type checks. |
| `eligibility_checker.py` | The three configurable numeric rules, each `Pass` / `Fail` / `Not evaluated`. |
| `risk_checker.py` | Every risk and inconsistency, independent of (but informed by) the eligibility results. |
| `evidence_manager.py` | Turns extracted fields into citeable evidence records; verifies supporting text is genuine. |
| `masking.py` | Regex-based masking of account numbers / PAN-like / Aadhaar-like identifiers, applied recursively to the whole result. |
| `summary_generator.py` | One-page PDF (ReportLab) + full JSON report, both in-memory and to-disk. |
| `screening_service.py` | The single orchestrator every entry point calls. Decides the overall flag's precedence. |

## 5. Document Processing Flow

```mermaid
sequenceDiagram
    participant Caller as screening_service
    participant Reader as document_reader
    participant FS as Filesystem

    Caller->>Reader: read_application_documents(folder)
    Reader->>FS: applicant_details.json
    FS-->>Reader: bytes or "missing"
    Reader->>FS: salary_slip.pdf
    FS-->>Reader: bytes or "missing"
    Reader->>FS: bank_statement.pdf
    FS-->>Reader: bytes or "missing"
    Reader-->>Caller: {document: {status, data/pages, error}}
```

## 6. Extraction Flow

`mock_extractor.extract_application_fields(documents)` walks a fixed list of
JSON field specs (straight from `applicant_details.json`) and a fixed list of
regex patterns (searched page by page across the salary slip and bank
statement text). Every field — found or not — comes back in the same shape,
so nothing downstream has to special-case a missing value.

## 7. Eligibility Evaluation Flow

Each of the three rules in `eligibility_checker.py` follows the same shape:
check the evidence is available and valid → compute → compare against the
threshold from `config/eligibility_rules.json` → return `Pass` / `Fail` /
`Not evaluated` with a reason and evidence. Thresholds are never hardcoded in
Python.

## 8. Evidence Management Flow

`evidence_manager.py` converts a field dict into a citation (document + page
+ supporting text, or document + JSON path + value). For a missing document
it builds a different kind of evidence record that cites the configuration
instead of fabricating a citation to a document that does not exist.

## 9. Report Generation Flow

`summary_generator.py` builds the one-page PDF with a simple top-to-bottom
canvas writer that stops once the page is full, rather than letting content
spill onto a second page — if there are more risks than fit, it names the
count and points at the JSON report, which always contains every risk and
every piece of evidence.

## 10. Hybrid AI Architecture — who does what

The division of labour is the central design decision.

```mermaid
flowchart LR
    DOC[Documents] --> AI[Gemini: semantic reading<br/>extract · cite · observe]
    AI --> VAL[ai_validator: verification<br/>schema · ranges · citations]
    VAL --> RULES[Python rule engine: judgement<br/>EMI maths · thresholds · precedence]
    RULES --> FLAG[Screening flag]
    VAL -.unverifiable value.-> REFER[Refer for human review]
```

| Gemini does | Python does |
|---|---|
| Understand document wording | Document inventory checking |
| Extract values | Mandatory field validation |
| Identify supporting evidence | Exact EMI arithmetic |
| Notice possible discrepancies | Minimum income / tenure / EMI-ratio checks |
| Write the narrative summary | Screening precedence |
| | Citation validation |
| | Sensitive data masking |
| | Report generation |

An LLM is good at reading an unfamiliar document and poor at being exactly
reproducible. A policy comparison must give the same answer every time and be
explainable. So the model reads, and Python judges. The model cannot override
business policy and cannot make a lending decision.

## 11. Execution Modes

| Mode | `APP_MODE` | Extractor | Network | Status |
|---|---|---|---|---|
| Local Rule-Based | `mock` / `local` | `mock_extractor.py` | none | working |
| Gemini AI | `gemini` | `gemini_extractor.py` | Google Gemini API | implemented and **verified live** (8/8 expected flags, 0 rejected citations) |
| Claude Managed Agents | `cma` / `live` | `claude_agent.py` | none | **not implemented** — access pending |

Gemini mode additionally requires `ALLOW_EXTERNAL_AI=true`, enforced inside
`GeminiClient` so that the frontend, the CLI and the tests share one gate.
Without it the mode refuses to start rather than quietly reverting to local —
a result is always stamped with the mode that genuinely produced it. The
Streamlit frontend runs this mode exclusively, so it will not screen anything
until the variable is set.

## 12. Current Architecture vs. Future CMA Architecture

**Today:** `ai_provider.get_configured_mode()` resolves `APP_MODE` and
`screening_service._run_extraction()` dispatches to `mock_extractor` (offline
regex) or `gemini_extractor` (a real LLM integration). CMA mode raises.

**Future:** implementing `claude_agent.extract_application_fields()` to return
the same per-field dictionary shape, plus one dispatch branch, is the whole
change. `ai_validator.py` is provider-independent and would verify CMA
citations the same way. Nothing in `completeness_checker`,
`eligibility_checker`, `risk_checker`, `evidence_manager`, `masking`,
`summary_generator`, `app.py` or `main.py` needs to change.

Gemini mode is the proof that this contract holds for a real LLM provider —
but it is a different provider, and it does not satisfy the CMA requirement.
See `docs/CMA_INTEGRATION.md` and `docs/AI_INTEGRATION.md` Section 15.
