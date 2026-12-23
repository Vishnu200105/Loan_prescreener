# Claude Managed Agents (CMA) Integration — Pending

> **Status: not implemented.** No Anthropic API key or Claude Managed Agents
> access exists in this environment yet. Everything in this document describes
> an intended future integration, not something this application currently
> does. `src/claude_agent.py` raises a clear error if `APP_MODE=live` is ever
> selected before this work is done — it never silently pretends to run a live
> agent. Verify every detail below against the official Anthropic
> documentation once access is granted, before writing real integration code.

## 1. Concept Primer

### What is an API?
An Application Programming Interface — a defined way for one piece of
software to ask another piece of software to do something, over the network,
using requests and responses (usually JSON over HTTPS).

### What is an API key?
A secret string that identifies and authorizes who is calling an API, so the
provider (Anthropic) can bill and rate-limit the right account. It must never
be committed to source control or printed in logs — this is why
`ANTHROPIC_API_KEY` lives only in `.env`, which is git-ignored, and why
`src/masking.py` and this project's logging never print it.

### What is an SDK?
A Software Development Kit — a library (here, Anthropic's official Python
SDK) that wraps the raw HTTP API in convenient Python functions and classes,
so application code doesn't have to build HTTP requests by hand.

### What is the Claude API?
Anthropic's API for sending messages to a Claude model and getting a response
back — the "Messages API". A single call to it is not, by itself, an agent;
it is one request/response turn. This project must never describe a plain
Messages API call as "Claude Managed Agents" — they are different things.

### What is Claude Managed Agents (CMA)?
A managed way to run Claude as a longer-lived agent in a hosted sandbox
environment, with its own session lifecycle, rather than a single one-shot
Messages API call. It is the platform this project's Phase 1 plan targets for
the eventual live extraction step.

### What is an agent?
In this context, an agent is Claude operating with a goal, a set of tools or
skills it can use, and the ability to take more than one step to get there —
as opposed to a single prompt-in/response-out call.

### What is an environment?
The sandboxed, managed execution context a Claude Managed Agent runs inside —
it is what gives the agent a place to execute and (per CMA's design) access
whatever resources it has been granted, such as uploaded files.

### What is a session?
One run of an agent inside an environment, from start to finish, with its own
history and outcome.

### What are skills?
Structured, reusable instructions — documents like
`skills/loan-eligibility/SKILL.md` — that describe business knowledge an
agent should apply. Creating a `SKILL.md` file in this repository does **not**
register or run it anywhere; registering a skill with a real CMA
agent/environment is a separate step that has not been done.

## 2. How the Pieces Are Expected to Fit Together

```
                     ┌─────────────────────────────┐
  Streamlit (app.py) │   screening_service.py      │
  main.py (CLI)  ───▶ │   (unchanged orchestrator)  │
                     └──────────────┬───────────────┘
                                    │ picks extractor via
                                    │ claude_agent.get_extraction_function()
                         ┌──────────┴───────────┐
                         ▼                       ▼
              mock_extractor.py          claude_agent.py
              (APP_MODE=mock,            (APP_MODE=live, PENDING —
               implemented today)         raises a clear error today)
```

`src/claude_agent.py` exists today purely to document and enforce this
contract: whatever replaces it must accept the same `documents` structure
that `document_reader.read_application_documents()` produces, and return the
same field-dict shape that `mock_extractor.EXTRACTION_FIELD_SHAPE` defines
(`value`, `available`, `source_document`, `page_number`, `json_path`,
`supporting_text`). Nothing else in the application — completeness checking,
eligibility rules, risk detection, masking, reporting, the frontend — needs
to change when the real integration lands, as long as that shape is honored.

## 3. How the Eligibility Skill Will Reach the Agent

`skills/loan-eligibility/SKILL.md` is written in plain Markdown with
YAML frontmatter. Once CMA access exists, the intended path is to register
this file as a skill available to the agent's environment, so the agent has
the same business rules (required documents, income verification, EMI
calculation, cross-document checks, evidence requirements, screening flag
precedence) that `src/eligibility_checker.py` and `src/risk_checker.py`
implement in Python today. The numeric thresholds will keep coming from
`config/eligibility_rules.json` either way — the skill explicitly defers to
that file rather than hardcoding numbers, so Python and the agent cannot
drift out of sync.

## 4. How the Agent Will Access Uploaded Documents

Today, `document_reader.py` reads files from a local path (either a sample
folder under `data/`, or a temporary directory the Streamlit frontend writes
uploaded files into). Once CMA access exists, the expected approach is to
hand the agent's environment the same already-read document content (JSON
data and per-page PDF text, or the raw files) rather than inventing a new
upload mechanism — this needs to be confirmed against the actual CMA
documentation on file/environment access when it becomes available.

## 5. How Salary Slip Extraction Will Work

Today, `mock_extractor.py` extracts the net salary with a regular expression
tuned to this project's generated salary slip layout. Once CMA access exists,
the real agent is expected to read the salary slip's actual text (and
potentially handle layouts this regex-based parser cannot) and return the
same `monthly_net_salary` field shape, with its own evidence pointing at the
specific page and line it read the value from.

## 6. How Structured Extraction Results Will Be Returned

Exactly the dict shape in `mock_extractor.EXTRACTION_FIELD_SHAPE` — this is
the integration contract described in Section 2. `claude_agent.py`'s
docstring for `extract_application_fields()` repeats this contract next to
the code that will eventually implement it.

## 7. How Citations Will Be Validated

`src/evidence_manager.verify_supporting_text()` already exists to confirm
that a piece of "supporting text" genuinely appears in the raw page text it
claims to come from. The same check is expected to apply to whatever
evidence a future CMA-based extractor reports — a citation to text that
cannot be found in the source document should be rejected rather than shown
to a credit officer, exactly as it is for the local extractor today.

## 8. How the Existing Frontend Will Work With CMA

It should not need to change. `app.py` and `main.py` call
`screening_service.screen_application()` / `screen_uploaded_files()`, which
internally asks `claude_agent.get_extraction_function()` for the active
extractor based on `APP_MODE`. Switching `APP_MODE` from `mock` to `live` in
`.env` is designed to be the only change needed, once `claude_agent.py`'s
placeholder is replaced with a real implementation — the UI, the completeness
checks, the eligibility rules, the risk detection and the reports all stay
the same.

## 9. What Explicitly Has NOT Happened

- No Anthropic API key has been used.
- No Claude Managed Agent has been created.
- No managed environment has been created.
- No session has been executed.
- No skill has been registered with any live CMA agent.
- No network call to any Anthropic endpoint has been made by this project.

These remain open items tracked in `docs/PHASE_1_CHECKLIST.md` under
"Blocked by external access."
