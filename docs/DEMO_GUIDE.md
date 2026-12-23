# 15-Minute Technical Demonstration Guide

> **Superseded.** This is the Phase 1 (local-only) demonstration guide. For the
> 26 Dec pitch use `docs/DEMO_SCRIPT.md`; for the 24 Dec call use
> `docs/MOCK_CLIENT_CALL.md`.


## Before You Start

```powershell
cd d:\loan-pre-screener
.venv\Scripts\Activate.ps1
python -m streamlit run app.py
```
Confirm the sidebar shows "Local Mode — Claude Managed Agents integration
pending." before you begin — that line should stay visible the whole demo,
since no API key or CMA access is configured.

## Structure

| Duration | Topic | What to do and say |
|---|---|---|
| 2 min | Business problem and objective | Explain: credit officers spend time manually cross-checking salary slips, bank statements and application forms before they can even start a credit decision. This tool pre-screens an application — completeness, consistency, configurable eligibility rules, risk flags, all with evidence — so the officer starts with a structured summary instead of raw paperwork. State clearly: **it never approves or rejects a loan**; the flag is always Eligible / Not eligible / Refer, and the decision stays with a human. |
| 2 min | Architecture and technology stack | Open `docs/ARCHITECTURE.md`'s first diagram. Point out: one Streamlit process, no separate backend server, `screening_service.py` as the single orchestrator shared by the UI, the CLI and the tests. Name the stack: Python, Streamlit, pypdf, ReportLab, JSON config, pytest — and that Claude Managed Agents integration is designed-for but not yet built. |
| 2 min | Fictional documents and eligibility skill | Open the **Sample Applications** page. Point out all 8 applications and their scenario text. Open `skills/loan-eligibility/SKILL.md` briefly — explain this documents the same business rules the Python code implements, ready for a future CMA agent, but **has not been registered or run anywhere yet**. |
| 3 min | Live complete application screening | On **Sample Applications**, click "Run Screening" on `application_001`. Switch to **Screening Results**. Walk through: header badge (green "Eligible"), KPI cards, Document Completeness table (3/3), Eligibility Assessment table (all three rules Pass, note the exact ratio calculation), and the empty Risk list. |
| 2 min | Missing document and risky application | Run `application_006` (missing bank statement) — point out the amber "Refer" badge, the Document Completeness table showing it missing, and the "Missing document" risk with its recommended action. Then run `application_007` (salary mismatch) — open the risk's expandable evidence section and show the two conflicting numbers side by side. |
| 2 min | Evidence, citations and PDF summary | On any result, expand a rule or risk's evidence — point out it names the exact document, page number (or JSON field path) and the literal text/value, never a vague claim. Click "Download Credit Summary PDF" and open it — show it fits one page and ends with the human-decision disclaimer. Mention: if there are more risks than fit, the PDF says so explicitly and points at the JSON report instead of hiding them. |
| 2 min | Code walkthrough and current limitations | Open `docs/CODE_WALKTHROUGH.md` and `main.py` side by side — show the CLI calling the exact same `screening_service.screen_application()` function the UI just used. State the limitations plainly: fixed document layout (not general-purpose OCR/AI extraction), no fraud detection, provisional thresholds pending evaluator approval, and CMA integration pending an API key. |

## Which Sample Applications to Demonstrate

- `application_001` — the clean, Eligible case (always start here).
- `application_006` — missing document → Refer.
- `application_007` — cross-document mismatch → Refer, with the clearest
  evidence story.
- Optionally, if time allows: `application_004` (high EMI ratio → Not
  eligible) to show a genuine policy failure that is *not* a Refer, since
  the documents are complete and consistent.

## How to Explain the Eligibility Calculation Live

Point at the Eligibility Assessment table and read the EMI ratio row aloud
using `application_001`'s real numbers: "Total EMI of INR 18,000 — that's
the INR 10,000 existing EMI plus the INR 8,000 proposed EMI — divided by the
verified monthly net income of INR 45,000, times 100, gives a ratio of
40%, against a configured maximum of 50%. 40 is less than 50, so this rule
passes." Then open `config/eligibility_rules.json` to show where `50` comes
from, and note it is provisional, pending evaluator approval.

## How to Explain Citations

Open any risk's evidence `st.json(...)` block and read it literally: "This
evidence record says the number came from `bank_statement.pdf`, page 1, and
this is the exact line of text it was read from — I can open that PDF right
now and confirm it says exactly that." Then do it — download the sample
document and open it next to the evidence.

## How to Explain Python Modules

Use the one-sentence description from `docs/CODE_WALKTHROUGH.md` for
whichever module comes up: "`document_reader.py` only reads files and
reports a status — it never decides anything. `mock_extractor.py` turns that
raw text into named fields using regular expressions, not AI. `eligibility_checker.py`
is the only place the three policy thresholds get checked. `risk_checker.py`
collects every problem a human should see. `screening_service.py` is the one
function that calls all of those in order."

## How to Explain Testing Results

Open `docs/TEST_RESULTS.md` and state the headline number out loud: "74
automated tests, all passing, covering document reading, extraction,
completeness, eligibility boundaries, risk detection, security masking, and
all eight end-to-end scenarios." Point out Section 11, which is explicit
about what still needs a human clicking through a real browser versus what
pytest already proved.

## How to Explain Pending CMA Integration

Open `docs/CMA_INTEGRATION.md`'s architecture diagram and `src/claude_agent.py`.
Say plainly: "No API key, no agent, no environment, no session has been
created. This file defines the exact contract a real Claude Managed Agents
extractor will need to satisfy, and today it just raises a clear error if
you try to switch `APP_MODE` to `live`, instead of pretending to work."

## Anticipated Evaluator Questions and Answers

**Q: What happens if I upload a document in the wrong format?**
A: The frontend checks the file extension and size before processing;
`document_reader.py` additionally validates the actual content underneath
and reports a specific status (missing / unreadable / unsupported / scanned)
rather than crashing.

**Q: Can this decide to approve a loan on its own?**
A: No — by design. The output is always one of three screening flags with a
disclaimer; the credit decision is explicitly out of scope for this tool.

**Q: How do you know the evidence shown is real and not made up?**
A: `evidence_manager.verify_supporting_text()` checks every cited excerpt
against the actual extracted document text; this is covered by an automated
test (`test_extraction.py::test_evidence_supporting_text_is_genuine`).

**Q: What's stopping someone from seeing a full bank account number?**
A: `masking.py`'s `mask_structure()` runs recursively over the entire result
as the very last step before anything is returned, displayed, or saved —
also covered by automated tests.

**Q: Why isn't this using Claude / an LLM yet?**
A: No Anthropic API key or Claude Managed Agents access has been granted
yet. The extraction module is built so that swapping in a real CMA-backed
extractor later should not require changing the rest of the application —
see `docs/CMA_INTEGRATION.md`.

**Q: What would break if a different bank's salary slip format was
uploaded?**
A: The regex-based extractor is tuned to this project's generated layout; a
different layout would likely fail to extract some fields, which would
correctly show up as "Not available" / "Not evaluated" rather than a wrong
number — but it would also correctly flag the application for manual
review rather than silently mis-scoring it.
