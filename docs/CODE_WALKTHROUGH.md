# Complete Code Walkthrough

This walks through every implemented file, in the order the application
actually executes them, starting from the frontend. Read `docs/LEARNING_GUIDE.md`
first if any term here is unfamiliar.

---

## 1. `app.py` — Streamlit Frontend

**Why it exists:** This is what a user (or an evaluator) actually opens. It
presents five pages (New Application, Sample Applications, Screening
Results, Eligibility Rules, About Application) and never contains business
logic itself — every page calls into `src/screening_service.py`.

**Imports and purpose:** `streamlit as st` (the UI framework), `dotenv.load_dotenv`
(reads `.env` into environment variables), `src.screening_service` and
`src.summary_generator` (the only business-logic modules this file touches).

**Key functions:**
- `inject_css()` → `None`: injects a small `<style>` block for the banking
  look (dark blue headings, white background, KPI cards, flag badges).
- `kpi_card(label, value) -> str`: returns an HTML snippet for one KPI tile.
- `flag_badge(flag) -> str`: returns a colored `<span>` for Eligible (green) /
  Not eligible (red) / Refer (amber).
- `field_value(result, field_name, default) -> Any`: safely reads one
  extracted field's value out of a result dict, or a default if unavailable.
- `set_active_result(result, source_label) -> None` / `clear_active_result() -> None`:
  the only two functions that touch `st.session_state["screening_result"]`.
- `render_new_application_page()`, `render_sample_applications_page()`,
  `render_screening_results_page()`, `render_eligibility_rules_page()`,
  `render_about_page()`: one per sidebar page; each takes no arguments and
  returns `None` (they render directly to the page).
- `main()`: sets page config, injects CSS, builds the sidebar, and calls
  whichever `render_*` function matches the selected page.

**Key statements to understand:**
```python
result = screening_service.screen_uploaded_files(uploaded_files)
set_active_result(result, source_label=f"Uploaded application ({result['application_id']})")
```
This is the entire bridge between the UI and the backend — one function
call, no re-implemented logic.

```python
page_name = st.sidebar.radio("Navigate", list(PAGES.keys()))
PAGES[page_name]()
```
`PAGES` is a dict mapping page names to their render function — this is how
`main()` picks which page to draw without a long `if/elif` chain.

**Example:** Click "Sample Applications" → click "Run Screening" next to
`application_007` → `screening_service.screen_application(data/application_007)`
runs → the result (overall flag "Refer", one "Salary mismatch" risk) is
stored in session state → switch to "Screening Results" to see it rendered
with KPI cards, tables and an expandable evidence section.

**Connects to:** `src/screening_service.py` (the only business logic it
calls) and `src/summary_generator.py` (for the two download buttons).

**Common errors & fixes:**
- *"No screening result yet"* on the Results page — you have not run a
  screening yet this session; go to New Application or Sample Applications
  first.
- A file upload rejected — `_validate_upload()` checks the extension and a
  5 MB size limit before anything is processed.

**Practical exercise:** Add a fourth KPI card showing `requested_loan_amount`
as a percentage of annual verified income (`monthly_net_salary * 12`).

**Possible evaluation questions:**
- *Q: Why doesn't app.py call pypdf or regex directly?*
  A: Because that would duplicate logic that `main.py` and the tests also
  need — `screening_service.py` is the single source of truth, per the
  project's "no duplicated screening logic" requirement.
- *Q: What survives a Streamlit rerun, and what doesn't?*
  A: Only `st.session_state` survives; every local variable in a render
  function is recomputed from scratch on every interaction.

---

## 2. `src/screening_service.py` — The Orchestrator

**Why it exists:** Every entry point (UI, CLI, tests) needs the exact same
sequence of steps run in the exact same order. This file is that sequence,
written once.

**Imports and purpose:** `dotenv.load_dotenv` (so `APP_MODE` is available
even if this module is imported before `app.py`/`main.py` call it);
`src.claude_agent`, `src.completeness_checker`, `src.document_reader`,
`src.eligibility_checker`, `src.risk_checker` (the pipeline stages);
`src.masking.mask_structure` (the final step).

**Key functions:**
- `load_rules(rules_path=RULES_PATH) -> dict`: reads and parses
  `config/eligibility_rules.json`.
- `_determine_overall_flag(completeness, eligibility_results, risks) -> tuple[str, str]`:
  implements the Refer > Not eligible > Eligible precedence from
  `skills/loan-eligibility/SKILL.md` Section 9.
- `screen_application(application_dir, rules=None) -> dict`: the main
  pipeline — read, extract, check completeness, evaluate eligibility,
  detect risks, decide the flag, mask, return.
- `screen_uploaded_files(uploaded_files, rules=None) -> dict`: writes
  in-memory uploads to a fresh temp directory under fixed file names, then
  calls `screen_application()` on it, then deletes the temp directory.
- `list_sample_applications() -> list`: the sorted folder names under
  `data/`, used by the Sample Applications page.

**Key statements to understand:**
```python
extract_application_fields = claude_agent.get_extraction_function()
```
This one line is the whole point of the pluggable-extractor design: it asks
`claude_agent.py` which extractor to use based on `APP_MODE`, instead of
importing `mock_extractor` directly. See `docs/CMA_INTEGRATION.md`.

```python
return mask_structure(result)
```
The very last thing that happens before any result leaves this module —
masking is never optional and never forgotten on one code path but not
another.

**Example input/output:**
```python
result = screen_application(Path("data/application_003"))
# result["overall_screening_flag"] == "Not eligible"
# result["eligibility_assessment"][0] == {
#   "rule": "Minimum monthly income", "required_value": 25000,
#   "actual_value": 20000, "status": "Fail", "reason": "...", "evidence": [...]
# }
```

**Connects to:** everything in `src/` except `app.py`/`main.py` (which call
*it*, not the other way around).

**Common errors & fixes:**
- `ValueError: Unknown APP_MODE` — check `.env` has `APP_MODE=mock` or
  `APP_MODE=live`, nothing else.
- `ClaudeManagedAgentsNotAvailableError` — expected if `APP_MODE=live` is
  set; switch back to `mock` until CMA integration exists.

**Practical exercise:** Add a fourth eligibility rule (e.g. maximum
requested loan amount relative to income) by extending `eligibility_rules.json`,
`eligibility_checker.py`, and watching it automatically show up in both the
CLI output and the Streamlit Eligibility Assessment table with no other code
changes.

**Possible evaluation questions:**
- *Q: Why is the overall flag decided here and not inside `eligibility_checker.py`?*
  A: Because the flag depends on *all* of completeness, eligibility and
  risk — no single stage has enough information on its own.
- *Q: What would happen if `mask_structure()` were called before
  `risk_checker.check_risks()` instead of after?* A: Risks that reference
  masked evidence would be checked against already-masked text (e.g. a
  masked account number), which could silently hide real mismatches — this
  is exactly why masking is the last step.

---

## 3. `src/document_reader.py` — Reading Documents

**Why it exists:** Every other module needs documents already read and
validated. This is the only module that touches `pypdf` or raw file I/O.

**Imports and purpose:** `json` (parsing), `pathlib.Path` (file paths),
`pypdf.PdfReader` and its `PdfReadError` / `FileNotDecryptedError` exceptions.

**Key functions:**
- `read_json_document(path) -> dict`: returns `{document, status, error, data}`.
- `read_pdf_document(path) -> dict`: returns `{document, status, error, pages}`,
  where `pages` is a list of `{document, page_number, text}`.
- `read_document(path) -> dict`: dispatches to one of the above based on file
  extension, or reports `STATUS_UNSUPPORTED_FORMAT`.
- `read_application_documents(application_dir) -> dict`: reads all three
  canonical files for one application folder.

**Key statements to understand:**
```python
if not pages:
    result["status"] = STATUS_UNREADABLE
combined_text = "".join(page["text"] for page in pages).strip()
if not combined_text:
    result["status"] = STATUS_SCANNED_UNSUPPORTED
```
This is how a scanned, image-only PDF is told apart from a normal text PDF —
pypdf opens both successfully, but only the text PDF has any extractable
text.

**Example:**
```python
read_pdf_document(Path("data/application_001/salary_slip.pdf"))
# {"document": "salary_slip.pdf", "status": "available", "error": None,
#  "pages": [{"document": "salary_slip.pdf", "page_number": 1, "text": "...Net Salary: INR 45000..."}]}
```

**Connects to:** `mock_extractor.py` (consumes its output directly) and
`completeness_checker.py` (reads the `status` field).

**Common errors & fixes:**
- A "corrupted" test PDF — any file with a `.pdf` extension that is not real
  PDF bytes raises `PdfReadError` inside `PdfReader(...)`, caught and turned
  into `STATUS_UNREADABLE`.
- A password-protected PDF — either raises `FileNotDecryptedError` on open,
  or opens but reports `reader.is_encrypted == True`; both paths are handled.

**Practical exercise:** Add a new status, `STATUS_TOO_MANY_PAGES`, that
flags any PDF with more than, say, 5 pages as needing manual review (a cheap
sanity check against unexpectedly large uploads).

**Possible evaluation questions:**
- *Q: Why return a status string for every case instead of raising
  exceptions for "missing" and "corrupted"?*
  A: Because the calling code (completeness checking, risk detection) needs
  to keep going and report every problem, not stop at the first one — an
  exception would end the whole pipeline.

---

## 4. `src/mock_extractor.py` — Local Field Extraction

**Why it exists:** To turn raw document content into named, typed, cited
fields, without any AI model — see `docs/LEARNING_GUIDE.md` Part 5 for why
that distinction matters.

**Imports and purpose:** `re` (Python's regex module) — the only import
besides the standard library, by design, to keep this module's limits
obvious.

**Key functions:**
- `_empty_field() -> dict`: the "not found" shape every field falls back to.
- `_safe_number(value)`: coerces a JSON value to `int`/`float` without
  inventing a default.
- `_to_int_amount(raw_text) -> int`: turns `"45,000"` into `45000`.
- `_json_field(data, key, json_path, cast) -> dict`: builds one field dict
  from `applicant_details.json`.
- `_find_in_pages(pages, pattern)`: the first regex match across a
  document's pages, in order.
- `_pdf_field(pages, pattern, cast) -> dict`: builds one field dict from a
  PDF, including the page number and exact matched line as evidence.
- `extract_application_fields(documents) -> dict`: runs every field spec and
  returns the complete flat dict.

**Key statements to understand:**
```python
fields["monthly_net_salary"] = _pdf_field(
    salary_pages, r"Net Salary:\s*INR\s*([\d,]+)", cast=_to_int_amount
)
```
`\s*` tolerates extra spaces, `INR` matches the currency literally, `([\d,]+)`
captures one or more digits/commas (the parenthesis is the "capture group"
`cast` is applied to).

**Example:**
```python
extract_application_fields(documents)["existing_monthly_emi"]
# {"value": 10000, "available": True, "source_document": "applicant_details.json",
#  "page_number": None, "json_path": "$.existing_monthly_emi", "supporting_text": None}
```

**Connects to:** `document_reader.py` (its input) and
`completeness_checker.py` / `eligibility_checker.py` / `risk_checker.py`
(all three consume its output).

**Common errors & fixes:**
- A regex that matches nothing returns `_empty_field()`, never a crash —
  always check `field["available"]` before trusting `field["value"]`.
- If a sample document's wording changes (e.g. "Net Salary" → "Net Pay"),
  the matching regex in this file must be updated to match — this module is
  explicitly tied to this project's document layout, not general-purpose.

**Practical exercise:** Add extraction for the bank statement's "Opening
Balance" and "Closing Balance" lines, and a new risk in `risk_checker.py`
that flags if `opening + credit - debits != closing`.

**Possible evaluation questions:**
- *Q: Why does every field, even a missing one, come back as a dict instead
  of being left out of the result?*
  A: So every downstream module can safely call
  `fields.get("field_name", {})` and look at `.get("available")`, instead of
  needing a `try/except KeyError` everywhere.

---

## 5. `src/completeness_checker.py` — Validation

**Why it exists:** Decides, before any eligibility math happens, whether
there is enough reliable information to proceed at all.

**Key function:** `check_completeness(documents, rules) -> dict` — counts
missing/unreadable required documents and missing/invalid mandatory JSON
fields, and returns `document_status: "Complete"` or `"Incomplete"`.

**Key statement:**
```python
elif not isinstance(value, expected_type) or isinstance(value, bool):
    missing_fields.append(field_name)
```
The `isinstance(value, bool)` check exists because in Python, `bool` is
secretly a subclass of `int` — without this, a mis-typed `True` would pass a
numeric-field check it shouldn't.

**Example:** `data/application_006` is missing `bank_statement.pdf` →
`missing_documents == ["bank_statement.pdf"]`, `document_status == "Incomplete"`.

**Connects to:** feeds both `risk_checker.py` (missing-document risks) and
`screening_service.py` (the first, highest-precedence check for "Refer").

**Common errors & fixes:** if you add a new mandatory field to
`applicant_details.json`, also add it to `MANDATORY_JSON_FIELDS` here, or it
will silently not be checked.

**Practical exercise:** Add a check that `requested_loan_amount` is strictly
positive as part of completeness (today this is instead caught later, as a
risk, by `risk_checker.py`) — compare the two approaches.

**Evaluation Q&A:** *Q: Why track `missing_fields` separately from
`missing_documents`?* A: A document can exist and be readable while still
missing a required field inside it — these are different failure modes that
deserve different messages.

---

## 6. `src/eligibility_checker.py` and `src/risk_checker.py` — Business Rules & Risk Detection

**Why they exist:** `eligibility_checker.py` answers "does this application
meet policy?" rule by rule. `risk_checker.py` answers "what should a human
reviewer be told about?" — a broader question that includes every
eligibility failure plus things eligibility rules don't cover (missing
documents, salary mismatches, name inconsistencies, invalid values).

**Key functions in `eligibility_checker.py`:**
- `_check_minimum_income`, `_check_emi_ratio`, `_check_employment_tenure`:
  one function per rule, each returning
  `{rule, required_value, actual_value, status, reason, evidence}`.
- `check_eligibility(fields, rules) -> list`: calls all three and returns
  them together.

**Key statement:**
```python
ratio = round((total_emi / income) * 100, 2)
passed = ratio <= threshold
```
`<=` (not `<`) is what makes a ratio exactly equal to the threshold pass —
required by the project brief ("treat equality with configured thresholds
as passing").

**Key functions in `risk_checker.py`:**
- `_missing_and_unreadable_document_risks`, `_eligibility_failure_risks`,
  `_salary_mismatch_risk`, `_name_inconsistency_risk`, `_invalid_value_risks`:
  one risk-detector per category.
- `check_risks(fields, completeness, eligibility_results, rules) -> list`:
  runs every detector and concatenates the results — note that it never
  stops at the first risk found.

**Key statement:**
```python
diff_pct = abs(slip_value - bank_value) / slip_value * 100
if diff_pct <= tolerance_pct:
    return []
```
This is the salary-mismatch check — it compares a *percentage* difference
against `salary_mismatch_tolerance` from the rules config, not a fixed
rupee amount, so it scales correctly for any income level.

**Example:** For `application_004` (high EMI ratio), `eligibility_checker`
returns `{"rule": "Maximum EMI-to-income ratio", ..., "status": "Fail"}`,
and `risk_checker._eligibility_failure_risks()` turns that exact failure
into a risk with `risk_type == "Maximum EMI-to-income ratio"`.

**Connects to:** both take `fields` from `mock_extractor.py`; `risk_checker`
additionally takes the output of both `completeness_checker` and
`eligibility_checker`, which is why it runs after both in
`screening_service.py`.

**Common errors & fixes:** a rule result of `"Not evaluated"` is not a bug —
it is the deliberately honest answer when there isn't enough valid evidence
to say Pass or Fail; see the project requirement "do not substitute missing
values with zero."

**Practical exercise:** Add a new risk type, "Employment type mismatch,"
that compares `employment_type` from the JSON against a fixed allowed list
(e.g. only "Salaried" is supported today).

**Evaluation Q&A:** *Q: Why can the same underlying problem (e.g. low
income) appear in both `eligibility_assessment` (as "Fail") and `risks` (as
a risk entry)?* A: They serve different audiences in the final report — the
Eligibility Assessment table shows policy pass/fail for every configured
rule, while the Risk list is the action-oriented view a credit officer scans
first.

---

## 7. `src/evidence_manager.py` — Evidence and Citations

**Why it exists:** Centralizes the one rule that matters most for trust in
this tool: never cite something that cannot be verified against the
original document.

**Key functions:**
- `evidence_from_field(field) -> dict | None`: builds one citation from an
  extracted field, or `None` if the field was never available.
- `evidence_list_from_fields(*fields) -> list`: convenience wrapper for
  several fields at once (used when a rule or risk depends on more than one
  value).
- `missing_document_evidence(document_name, required_documents) -> dict` /
  `unreadable_document_evidence(document_name, status, error) -> dict`:
  the two cases where there is no field to cite, only the fact of absence.
- `verify_supporting_text(pages, supporting_text) -> bool`: confirms a piece
  of cited text genuinely appears in the raw page text.

**Example:**
```python
evidence_from_field(fields["monthly_net_salary"])
# {"document": "salary_slip.pdf", "page": 1, "supporting_text": "Net Salary: INR 45000"}
```

**Connects to:** called from inside `eligibility_checker.py` and
`risk_checker.py` every time they build a result; used directly by
`tests/test_extraction.py` to prove evidence is genuine, not fabricated.

**Practical exercise:** Extend `verify_supporting_text()` to also check the
cited `page_number` matches the page the text was actually found on (today
it checks any page, not specifically the claimed one).

**Evaluation Q&A:** *Q: What stops this project from ever showing a citation
to a document that doesn't exist?* A: Structurally — `evidence_from_field()`
returns `None` for any field with `available: False`, and
`missing_document_evidence()` is a different, explicit function used only
for the missing-document case, so there is no code path that invents a page
number for a file that was never read.

---

## 8. `src/masking.py` — Sensitive Data Protection

**Why it exists:** Bank account numbers (and PAN/Aadhaar-like identifiers)
must never appear in full anywhere this application displays or saves data.

**Key functions:**
- `mask_account_number(value) -> str`: keeps the last 4 digits.
- `mask_text(text) -> str`: finds and masks account-number-like, PAN-like
  and Aadhaar-like patterns inside free text.
- `mask_structure(value)`: recursively walks a dict/list and masks every
  string it finds — this is what `screening_service.py` calls on the whole
  result as its last step.

**Key statement:**
```python
_ACCOUNT_NUMBER_PATTERN = re.compile(r"\b\d{8,}\b")
```
8+ digits is the threshold because every amount of money in this project's
sample data (salaries, EMIs, loan amounts) stays under 1,000,000 (6 digits),
so this pattern can never accidentally mask a rupee amount.

**Example:** `mask_structure({"account_number": "000000004521", "amount": 45000})`
→ `{"account_number": "XXXXXXXX4521", "amount": 45000}` — note the amount is
untouched.

**Connects to:** called once, at the very end of
`screening_service.screen_application()`.

**Common errors & fixes:** if a future field holds a sensitive number under
8 digits (unlikely in this project, but possible elsewhere), the regex
threshold would need lowering — a reminder that this masking is intentionally
simple and scoped to this project's fictional data, not a general PII
scrubber.

**Practical exercise:** Add masking for a fictional "PAN" field directly on
`applicant_details.json` (today PAN masking is only demonstrated for free
text via `mask_text`).

**Evaluation Q&A:** *Q: Why mask recursively over the whole result instead
of masking each sensitive field individually as it's produced?* A: A single
last step is much harder to accidentally skip than remembering to mask in
every place a sensitive value could end up (a risk description, an evidence
excerpt, a JSON path value) — see Section 18 of the project requirements.

---

## 9. `src/summary_generator.py` — Report Generation

**Why it exists:** Produces the two deliverables a credit officer actually
reads: a one-page PDF overview and the complete JSON report.

**Key functions:**
- `_PageWriter`: a tiny helper class that tracks a vertical cursor and stops
  writing once the page is full, so the PDF can never spill onto a second
  page.
- `_build_pdf_summary_bytes(result, currency) -> bytes`: draws every section
  of the one-pager onto an in-memory `io.BytesIO` buffer.
- `generate_pdf_summary(result, output_path, currency) -> Path` /
  `generate_pdf_summary_bytes(result, currency) -> bytes`: disk vs. in-memory
  variants of the same PDF.
- `generate_json_report(result, output_path) -> Path` /
  `generate_json_report_bytes(result) -> bytes`: same pattern for JSON.

**Key statement:**
```python
if len(risks) > MAX_RISKS_ON_PDF:
    page.line(f"... and {len(risks) - MAX_RISKS_ON_PDF} more risk(s). "
              f"Full details and evidence are in the accompanying JSON report.", size=8)
```
This is how the project requirement "never silently remove material risks"
is honored while still keeping the PDF to one page — the PDF always says
when it is not showing everything, and the JSON report always has the rest.

**Example:** `generate_pdf_summary(result, Path("outputs/APP001_summary.pdf"))`
writes a 1-page PDF; `PdfReader(...).pages` has length 1 — verified in
`tests/test_screening.py::test_pdf_report_is_generated_and_is_exactly_one_page`.

**Connects to:** called from `app.py` (bytes variant, for download buttons)
and `main.py` (path variant, writing into `outputs/`).

**Practical exercise:** Add a QR code or a short hash of the JSON report's
content to the PDF footer, so a printed copy can be matched back to its
exact digital report.

**Evaluation Q&A:** *Q: Why build the PDF with raw canvas drawing instead of
ReportLab's higher-level `Platypus` flowables?* A: Flowables (paragraphs,
tables) automatically wrap onto a new page when content overflows — exactly
the behavior this project needs to avoid, since the requirement is to stay
on one page and reference the JSON report instead.

---

## 10. `main.py` — Command-Line Interface

**Why it exists:** Lets this project run without any browser, which is
useful for scripting, CI, and quick smoke-testing.

**Key functions:** `_print_mode_banner()`, `_find_application_folder(application_id)`,
`_print_result_summary(result)`, `process_application(folder) -> dict`,
`main()` (parses `--application`, then either processes one application or
every folder under `data/`).

**Key statement:**
```python
parser.add_argument("--application", help="Application ID to process, e.g. APP001", default=None)
```
`argparse` is the standard library's command-line argument parser — this
one line is what makes `python main.py --application APP001` work.

**Example:** `python main.py --application APP003` prints the full result
for APP003 and writes `outputs/APP003_summary.pdf` + `outputs/APP003_report.json`.

**Connects to:** calls `screening_service.screen_application()` and
`summary_generator.generate_pdf_summary()` / `generate_json_report()` —
exactly the same functions `app.py` calls.

**Practical exercise:** Add a `--format json` flag that prints the raw
result as JSON to stdout instead of the human-readable summary, for piping
into another tool.

**Evaluation Q&A:** *Q: Why does this file duplicate none of
`screening_service.py`'s logic?* A: Because the brief explicitly requires
the frontend, CLI and tests to share one orchestrator — this file is a thin
presentation layer, just like `app.py`.

---

## 11. `src/claude_agent.py` — Future Integration Placeholder

Covered in full in `docs/CMA_INTEGRATION.md`. In short: it defines the
contract a real Claude Managed Agents extractor must satisfy, and raises
`ClaudeManagedAgentsNotAvailableError` with an actionable message if
`APP_MODE=live` is selected before that extractor exists.

**Evaluation Q&A:** *Q: Why not just make `APP_MODE=live` silently fall back
to the mock extractor?* A: Because that would hide the fact that no live
verification happened — the project requirement is explicit that live mode
must fail loudly, never silently substitute mock data.

---

## 12. `scripts/generate_sample_data.py` — Sample Data Generation

**Why it exists:** Produces the eight fictional applications this whole
project is demonstrated against, so every reviewer sees the same, reproducible
data.

**Key functions:** `_write_applicant_details`, `_write_salary_slip`,
`_write_bank_statement` (one per document type, using ReportLab's
`canvas.Canvas` to draw text line by line), and
`generate_all_applications()`, which loops over the `APPLICATIONS` list and
calls the three writers (skipping a document entirely for the two
intentionally-incomplete scenarios).

**Key statement:**
```python
closing_balance = OPENING_BALANCE + credit - emi_debit - MISC_DEBIT_AMOUNT
```
Every generated bank statement's numbers are computed, not typed by hand, so
they are always internally consistent (opening + credits - debits = closing).

**Connects to:** its output (`data/application_00N/*`) is exactly what
`document_reader.py` reads — there is no other producer of this data.

**Practical exercise:** Add a ninth application with a scanned/image-only
salary slip (a blank-text PDF, as in
`tests/test_document_reader.py::test_read_pdf_scanned_image_only`) to see
`STATUS_SCANNED_UNSUPPORTED` flow all the way through to a "Refer" result.

**Evaluation Q&A:** *Q: Why is APP007's bank-statement salary credit a
different number from its salary slip's net salary, deliberately?* A: To
produce a real, reproducible salary-mismatch risk that
`risk_checker._salary_mismatch_risk()` can be tested against, without
needing to fabricate or hand-edit test fixtures separately from the "real"
sample data.

---

## 13. `tests/` — Automated Testing

**Why they exist:** To prove every module behaves correctly on its own
(unit tests) and that the whole pipeline produces the right result for every
one of the eight sample applications (end-to-end tests) — see
`docs/TEST_RESULTS.md` for the actual, executed results.

**Structure:** one test file per `src/` module, plus `test_screening.py`
for end-to-end coverage of the full pipeline and the generated reports.
`pytest.ini` sets `pythonpath = .` so `from src import ...` resolves no
matter which directory `pytest` is invoked from.

**Key pattern used throughout:** tests construct field dicts by hand (e.g.
`tests/test_eligibility.py`'s `_field()` helper) to test one module in
isolation, in addition to running the real sample documents through the
full pipeline (e.g. `tests/test_screening.py`) to test integration.

**Practical exercise:** Add a test that asserts
`eligibility_checker.check_eligibility()` returns exactly 3 results, no
matter what `fields` dict is passed in — a regression guard against
accidentally dropping a rule.

**Evaluation Q&A:** *Q: Why do some tests build fake field dicts instead of
using real documents?* A: Isolation — a bug in `mock_extractor.py` should
only fail `tests/test_extraction.py`, not also fail every
`eligibility_checker` test that happens to depend on correctly-extracted
income. Testing each module against hand-built input makes failures easier
to localize.
