# Test Results

**Last executed:** 2026-12-11
**Command:** `python -m pytest -v`
**Result:** `74 passed, 1 warning in 1.62s`

> This records only tests that were actually executed in this environment.
> No result below has been assumed, estimated, or carried over without
> re-running it.

## 1. Summary by File

| File | Tests | Result |
|---|---:|---|
| `tests/test_document_reader.py` | 13 | All passed |
| `tests/test_extraction.py` | 8 | All passed |
| `tests/test_completeness.py` | 6 | All passed |
| `tests/test_eligibility.py` | 13 | All passed |
| `tests/test_risk_checker.py` | 7 | All passed |
| `tests/test_masking.py` | 10 | All passed |
| `tests/test_screening.py` | 17 (10 functions, 8 of them parametrized across the eight sample applications) | All passed |
| **Total** | **74** | **74 passed, 0 failed** |

## 2. The One Warning

```
.venv\Lib\site-packages\reportlab\lib\rl_safe_eval.py:12: DeprecationWarning:
ast.NameConstant is deprecated and will be removed in Python 3.14; use ast.Constant instead
```

This warning originates inside the third-party `reportlab` library itself
(not this project's code) and does not affect current behavior. It is noted
here rather than hidden.

## 3. End-to-End Result: All Eight Sample Applications

Executed via `tests/test_screening.py::test_all_eight_sample_applications_produce_expected_flag`
and independently confirmed by running `python main.py`:

| Application | Scenario | Expected Flag | Actual Flag | Result |
|---|---|---|---|---|
| APP001 | All checks passed | Eligible | Eligible | PASS |
| APP002 | All checks passed | Eligible | Eligible | PASS |
| APP003 | Low income | Not eligible | Not eligible | PASS |
| APP004 | High EMI-to-income ratio | Not eligible | Not eligible | PASS |
| APP005 | Low employment tenure | Not eligible | Not eligible | PASS |
| APP006 | Missing bank statement | Refer | Refer | PASS |
| APP007 | Salary slip / bank salary mismatch | Refer | Refer | PASS |
| APP008 | Missing salary slip | Refer | Refer | PASS |

## 4. Document Processing Coverage (`test_document_reader.py`)

Verified against real generated files and deliberately-constructed bad
inputs: missing file, valid JSON, empty JSON file, malformed JSON, JSON
that is a list instead of an object, missing PDF, valid PDF with correct
page numbers, empty PDF file, corrupted (non-PDF-bytes) PDF, a
scanned/image-only PDF (no extractable text), a password-protected PDF
(encrypted with `pypdf.PdfWriter`), an unsupported file extension, and a
whole application folder with one file genuinely absent.

## 5. Data Extraction Coverage (`test_extraction.py`)

Verified: income extraction from a real salary slip PDF with correct value,
source document and page number; EMI extraction from JSON with the correct
`json_path`; employment tenure extraction from both JSON and the PDF; bank
salary credit extraction; the deliberate salary-slip/bank-statement mismatch
in APP007; that extracted supporting text is verifiably present in the
source document (`evidence_manager.verify_supporting_text`); and that a
genuinely missing document (APP006's bank statement, APP008's salary slip)
produces `available: False` fields rather than fabricated values.

## 6. Eligibility Coverage (`test_eligibility.py`)

Verified every boundary explicitly required by the project brief: income
exactly at the threshold (passes), income one rupee below (fails), EMI
ratio exactly at 50% (passes), EMI ratio above 50% (fails), tenure exactly
at 12 months (passes), tenure 11 months (fails), zero income (Not
evaluated, never silently passed), negative income (Not evaluated), missing
income/EMI/tenure fields (Not evaluated), and negative EMI/tenure values
(Not evaluated).

## 7. Risk Identification Coverage (`test_risk_checker.py`)

Verified: salary mismatch detection with correct actual/expected values,
missing-bank-statement risk, missing-salary-slip risk, zero risks for a
genuinely clean application, applicant name inconsistency (constructed),
a negative EMI value flagged as invalid, and that every risk produced
carries both a description and a recommended action.

## 8. Evidence Coverage

Verified inline within `test_extraction.py`: every evidence record points
at real, re-verifiable source text, and `verify_supporting_text()` correctly
rejects text that was never actually in the source document. Missing-document
evidence is covered within `test_risk_checker.py`'s missing-document tests.

## 9. Security Coverage (`test_masking.py`)

Verified: account number masking to last-4-digits, PAN-like identifier
masking, Aadhaar-like identifier masking, recursive masking through nested
dicts/lists while leaving integers untouched, that a real, unmasked account
number never appears anywhere in a full screening result, and that an
`ANTHROPIC_API_KEY` value set in the environment never appears anywhere in a
screening result.

## 10. Report Generation Coverage (`test_screening.py`)

Verified: the PDF summary is generated, is exactly one page (even when
artificially given 17 risks to force truncation), and explicitly references
the JSON report when risks are truncated; the JSON report is valid JSON and
retains every material risk (e.g. APP007's salary mismatch); and uploaded
in-memory files produce an identical result to the same documents read from
a folder.

## 11. Frontend Verification

Automated (via a background `streamlit run app.py --server.headless true`
process during development):
- the app starts and serves HTTP 200,
- `/_stcore/health` responds `ok`.

**Requires manual verification (could not be automated in this environment
— no browser-automation tool was used against the running app):**
- interactively uploading a file via drag-and-drop or the file picker,
- clicking through all five sidebar pages,
- clicking "Run Loan Pre-screening" / "Run Screening" and visually confirming
  the Screening Results page renders correctly,
- clicking the "Download Credit Summary PDF" and "Download Structured JSON
  Report" buttons and opening the downloaded files,
- visually confirming the status colors (green/red/amber) render as
  intended in a real browser.

These are listed in `docs/DEMO_GUIDE.md` as part of the live demonstration,
which doubles as this manual verification.

## 12. Command-Line Verification

`python main.py` (no arguments) was executed in this environment and
produced a result block plus a written PDF and JSON report for all eight
applications in `outputs/`, matching the table in Section 3.
`python main.py --application APP003` was also executed and produced the
correct single-application result.
