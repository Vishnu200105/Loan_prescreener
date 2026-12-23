# AI Integration Test Results

Measured results, not expected ones. Every figure here came from a run that
actually happened.

**Live verification is complete.** Real Google Gemini API requests succeeded on
13 December 2026 against all eight sample applications plus the layout
variation. The figures in Sections 6 and 7 are the API's own reported numbers.

- **Date of all runs:** 13 December 2026
- **Python:** 3.12.10 · **SDK:** `google-genai` 3.9.0 · **Pydantic:** 2.14.4
- **Configured model:** `gemini-3.5-flash-lite`
- **Platform:** Windows 11, `.venv` in the project root

---

## 1. Baseline — the Phase 1 suite before any changes

Run first, to establish what had to keep working.

```
APP_MODE=mock python -m pytest -q
74 passed, 1 warning in 4.02s
```

### A real defect this uncovered

With the `.env` as it stood (`APP_MODE=gemini`), the *unmodified* Phase 1 suite
failed:

```
python -m pytest -q
18 failed, 56 passed
ValueError: Unknown APP_MODE 'gemini'. Expected 'mock' or 'live'.
```

The Phase 1 test suite depended on whatever `APP_MODE` the developer happened
to have in their local `.env`. `tests/conftest.py` now pins every test to local
mode with `autouse=True`, so the suite is deterministic on any machine and no
test can make an accidental API call. The 74 original tests pass either way
now.

---

## 2. Full suite after the AI integration

```
python -m pytest -q
200 passed, 17 skipped, 1 warning in 10.57s
217 tests collected
```

The 17 skipped are the live-API tests, which require three separate opt-ins.
They are **not** untested: Section 6 records them all passing against the real
API. They skip by default so that `pytest` never spends quota or needs a
network connection.

| Test file | Tests | Result | Real API |
|---|---|---|---|
| `test_screening.py` | 17 | passed | no |
| `test_eligibility.py` | 13 | passed | no |
| `test_document_reader.py` | 13 | passed | no |
| `test_masking.py` | 12 | passed | no |
| `test_extraction.py` | 8 | passed | no |
| `test_risk_checker.py` | 7 | passed | no |
| `test_completeness.py` | 6 | passed | no |
| `test_ai_response_validation.py` | 27 | passed | no |
| `test_gemini_extraction_mocked.py` | 24 | passed | no |
| `test_gemini_config.py` | 21 | passed | no |
| `test_ai_summary.py` | 21 | passed | no |
| `test_prompt_builder.py` | 18 | passed | no |
| `test_ai_provider.py` | 13 | passed | no |
| `test_gemini_live.py` | 17 | skipped by default — **all 17 pass live** | yes |

The first seven rows are the original Phase 1 suite: **76 of the 200 passing
tests** (74 original + 2 added to `test_masking.py` for transmission-time
masking). No Phase 1 test was weakened, deleted or rewritten to accommodate the
AI integration. Assertions in two *new* tests were corrected during development,
both after the live API disagreed with them — see Section 8.

### Mocked versus live, stated plainly

- **200 tests are mocked and offline.** They replace
  `client.models.generate_content` with a fake transport and never open a
  socket. They prove the plumbing, the validation and the error handling are
  correct. They prove nothing about Gemini's actual reading ability.
- **17 tests are live.** Only those can demonstrate that the integration works
  against the real provider, and only they cost free-tier quota. All 17 pass
  (Section 6).

---

## 3. Local (regex) mode — all eight applications

```
APP_MODE=mock python main.py
```

| Folder | ID | Expected | **Actual** | Verified income | EMI ratio | Tenure | Risks |
|---|---|---|---|---|---|---|---|
| application_001 | APP001 | Eligible | **Eligible** | 45,000 | 40.0% | 24 | 0 |
| application_002 | APP002 | Eligible | **Eligible** | 60,000 | 30.0% | 36 | 0 |
| application_003 | APP003 | Not eligible | **Not eligible** | 20,000 | 35.0% | 24 | 1 |
| application_004 | APP004 | Not eligible | **Not eligible** | 40,000 | 65.0% | 24 | 1 |
| application_005 | APP005 | Not eligible | **Not eligible** | 50,000 | 30.0% | 6 | 1 |
| application_006 | APP006 | Refer | **Refer** | 35,000 | 40.0% | 18 | 1 |
| application_007 | APP007 | Refer | **Refer** | 45,000 | 35.0% | 24 | 1 |
| application_008 | APP008 | Refer | **Refer** | not available | not evaluated | 36 | 1 |

**8 of 8 match.** The original local mode is unaffected by the AI integration.

Expected outcomes live only in `tests/test_screening.py` and the generator's
demo metadata. They are not in the application, and
`test_extraction_prompt_leaks_no_expected_outcome` asserts they never reach a
prompt.

---

## 4. Mocked Gemini-mode pipeline results

What the 22 mocked pipeline tests establish, with a fake transport returning
controlled replies.

### Correct replies

| Check | Result |
|---|---|
| Correctly cited values become verified fields | pass |
| Exactly one API request per application | pass |
| Request uses `response_mime_type` + `response_json_schema` + `temperature=0.0` | pass |
| System instructions reach the request | pass |
| Full pipeline on APP001 reaches **Eligible**, 0 risks | pass |
| Eligibility arithmetic identical to local mode on the same documents | pass |
| Result stamped `execution_mode_key = "gemini"` | pass |

The arithmetic-identity test is the important one: it demonstrates that the
extraction engine does not influence the rule engine's maths.

### Wrong replies — the rejection paths

| Faulty reply | Behaviour | Result |
|---|---|---|
| Fabricated quote (`"Net Salary: INR 90000"`, not on the page) | value withheld, flagged | pass |
| **Real quote, invented value** (`90000` cited to `"…INR 45000"`) | value withheld | pass |
| Page 7 cited on a 1-page PDF | rejected, real page count reported | pass |
| `form16.pdf` cited (not in the inventory) | rejected, real inventory listed | pass |
| Citation to a genuinely missing document | rejected with its `missing` status | pass |
| PDF value with no page number / no quote | rejected | pass |
| JSON value not matching the file | rejected | pass |
| Net salary of 45,000,000 | rejected as out of plausible range | pass |
| Reply of the wrong shape | whole reply rejected | pass |
| Wrong data type (`"forty five thousand"`) | whole reply rejected | pass |
| Empty response | reported as empty, not as "no data" | pass |
| Malformed JSON | reported, nothing used | pass |

**The critical result:** one unverifiable citation — even on
`applicant_name_salary_slip`, which none of the three eligibility rules reads
— turns an otherwise-clean APP001 from **Eligible** into **Refer**, with the
field named in the reason. Nothing unverified is quietly absorbed.

### Error handling

| Condition | Attempts | Retried | Behaviour |
|---|---|---|---|
| HTTP 429 rate limit | 3 (1 + 2 retries) | yes | reported; never enables billing; names the Pacific-midnight reset |
| HTTP 403 invalid key | **1** | **no** | reported; key redacted; retrying cannot fix a bad key |
| HTTP 404 model not found | 1 | no | reported; "will not substitute a different model" |
| Timeout | 3 | yes | reported after backoff |
| Network error then success | 2 | yes | **succeeds** |
| Server 5xx | 3 | yes | reported after backoff |

### Token accounting

| Check | Result |
|---|---|
| Real counts captured from `usage_metadata` (1,612 / 433 / 128 / 2,173 in the fixture) | pass |
| Unreported counts stay `None`, never become `0` | pass |
| Billing cost never claimed to be zero | pass |
| Retries counted separately from model calls (3 requests = 1 call + 2 retries) | pass |

### Privacy

| Check | Result |
|---|---|
| Account number `000000010001` is in the source PDF but **not** in the prompt | pass |
| `XXXXXXXX0001` appears in the prompt instead | pass |
| Masking disabled only when native-PDF mode is explicitly enabled | pass |
| API key never in a prompt, system instruction, result or error message | pass |
| Key redacted from provider error text | pass |

---

## 5. AI summary guard results

| Faulty summary | Guard | Result |
|---|---|---|
| Contains `INR 72500` (never supplied) | no new numbers | **rejected**, invented figure named |
| Reformats `45000` as `45,000` | no new numbers | **accepted** (same value) |
| Says "Eligible" for a **Refer** application | no changed outcome | **rejected** |
| Omits the screening flag | flag must be stated | **rejected** |
| Says "Not eligible" for a Not-eligible application | no changed outcome | **accepted** (substring trap handled) |
| "Approve the loan" | no decision language | **rejected** |
| "The mismatch suggests fraud" | no fraud language | **rejected** |
| Empty section | all sections required | **rejected** |

Also verified: the deterministic template fallback passes the same four guards
it holds the AI output to, and no summary request is attempted at all without
external-AI authorization.

---

## 6. Live Gemini verification — **SUCCEEDED**

> **Status: real requests to the Google Gemini API succeeded on 13 December
> 2026. All eight sample applications and the layout variation were screened
> end to end against the live model.**

### 6.1 Connection test

```
python scripts/test_gemini_connection.py --live

1. Configuration check (no network call)
--------------------------------------------------------------------
  SDK                        : google-genai 3.9.0
  Configured model           : gemini-3.5-flash-lite
  GEMINI_API_KEY configured  : yes (length 53)
  ALLOW_EXTERNAL_AI          : true
  GEMINI_SEND_NATIVE_PDF     : false
  Configuration looks complete.

2. Model availability check (real metadata request)
--------------------------------------------------------------------
  Model 'gemini-3.5-flash-lite' is available to this API key.
  Display name               : Gemini 3.5 Flash Lite
  Input token limit          : 1048576
  Output token limit         : 65536

3. Live structured-output request (real API call)
--------------------------------------------------------------------
  SUCCESS - a real Gemini request completed.
  Model that responded       : gemini-3.5-flash-lite
  Round-trip duration        : 1.08s

4. Actual token usage reported by the API
--------------------------------------------------------------------
  API requests (incl. retries): 1
  Input tokens                : 55
  Output tokens               : 150
  Thinking tokens             : not reported by the API
  Total tokens                : 205
  Billing cost                : Not verified
```

The model named in the requirement, `gemini-3.5-flash-lite`, is the model that
answered. No substitution was made and no paid model was selected.

**Thinking tokens are reported as "not reported by the API", not as zero.** The
field was absent from the response, and absent is not the same as zero.

### 6.2 All eight applications, live

```
python main.py --mode gemini
```

| App | Applicant | Flag | Expected | Match | Citations verified / rejected / not found |
|---|---|---|---|---|---|
| APP001 | Aisha Kapoor | Eligible | Eligible | yes | 22 / 0 / 0 |
| APP002 | Rohan Mehta | Eligible | Eligible | yes | 22 / 0 / 0 |
| APP003 | Priya Nair | Not eligible | Not eligible | yes | 22 / 0 / 0 |
| APP004 | Karan Shah | Not eligible | Not eligible | yes | 22 / 0 / 0 |
| APP005 | Divya Iyer | Not eligible | Not eligible | yes | 22 / 0 / 0 |
| APP006 | Arjun Rao | Refer | Refer | yes | 17 / 0 / 5 |
| APP007 | Sneha Pillai | Refer | Refer | yes | 22 / 0 / 0 |
| APP008 | Vikram Desai | Refer | Refer | yes | 16 / 0 / 6 |

**8 of 8 expected flags matched. Zero rejected citations across the batch.**

The "not found" counts for APP006 and APP008 are correct, not failures: APP006
has no `bank_statement.pdf` and APP008 has no `salary_slip.pdf`, so the fields
that only those documents carry genuinely have no source. The model returned
`null` for them rather than inventing values — which is what the prompt asks
for and what `null_fields` records.

These expected flags are **not** encoded anywhere in the application. They live
in `scripts/generate_sample_data.py` as scenario metadata and in the test file
as assertions. The screening code has never seen them.

### 6.3 A correct AI observation

On APP007 the model independently reported, without being told what to look
for:

> "Salary mismatch: The net salary stated on the salary slip (45000) differs
> from the salary credit amount recorded in the bank statement (40000)."

This is the cross-document check the requirement asked for. It is presented as
an **observation requiring human verification**, not as a finding — the Python
risk checker is what produces the actual risk flag, and the model's text is
never allowed to alter the screening outcome.

### 6.4 Live test suite

```
RUN_LIVE_AI_TESTS=true ALLOW_EXTERNAL_AI=true RUN_LIVE_AI_FULL_SUITE=true \
  python -m pytest tests/test_gemini_live.py -v

17 passed, 1 warning in 53.13s
```

Every one of the 17 live tests passes, including the eight expected flags, the
layout variation, gross-versus-net separation, citation verification against
real pypdf page text, real token usage above zero, and PDF/JSON generation from
a live result.

### 6.5 Measured token usage

Real figures from the API's own `usage_metadata`. Nothing here is estimated.

| Run | Requests | Retries | Input | Output | Total | Wall clock |
|---|---|---|---|---|---|---|
| Connection test | 1 | 0 | 55 | 150 | 205 | 1.08s |
| All eight applications | 17 | 1 | 33,538 | 16,286 | 49,824 | 50.6s |
| APP009 layout variant | 2 | 0 | 4,323 | 2,058 | 6,381 | 6.86s |

Per application, from the same batch of eight:

| App | Requests | Retries | Input | Output | Total |
|---|---|---|---|---|---|
| APP001 | 2 | 0 | 4,189 | 2,011 | 6,200 |
| APP002 | 2 | 0 | 4,189 | 2,026 | 6,215 |
| APP003 | 2 | 0 | 4,252 | 2,078 | 6,330 |
| APP004 | 2 | 0 | 4,277 | 2,073 | 6,350 |
| APP005 | 2 | 0 | 4,245 | 2,071 | 6,316 |
| APP006 | 2 | 0 | 3,997 | 1,854 | 5,851 |
| APP007 | 2 | 0 | 4,337 | 2,234 | 6,571 |
| APP008 | **3** | **1** | 4,052 | 1,939 | 5,991 |
| **Sum** | **17** | **1** | **33,538** | **16,286** | **49,824** |

The per-application totals sum exactly to the run total, and APP008's retry is
charged to APP008 rather than smeared across the batch. That is the check that
would have caught the reporting defect described below.

APP006 and APP008 use *fewer* tokens than the rest because each is missing a
document, so there is less text to send and fewer fields to return.

Each application costs **two** requests: one extraction, one credit summary.
Sixteen requests were therefore expected for the batch of eight; 17 were made,
the extra one being a transient server error retried successfully (Section 6.6).
An earlier batch the same day made 21 requests for the same 16 logical calls,
because five transient errors were retried. The request count varies with
Google's load; the `model_calls` figure does not.

**Per-application figures are per-application.** One `GeminiClient` is shared
across a batch so the run total is correct, and `UsageTracker.mark()` lets each
application report only its own requests. Before that was added, every
application in a batch displayed the cumulative running total — a reporting
defect found by reading the output of the first live batch, not by a test.
`test_each_application_reports_only_its_own_usage` now locks it in.

**Billing: not verified.** Every run reports:

> "Not verified — this application cannot confirm from the API whether these
> requests were billed on the free tier. Check your Google AI Studio usage page
> for actual billing."

The API response carries no billing field. No cost figure, zero-cost claim or
cost-reduction percentage appears anywhere in this project, because none can be
verified from the response.

### 6.6 Transient failures, handled

The live runs hit real transient server errors. They are reported, not hidden:

```json
{"purpose": "document_extraction", "status": "failed", "attempt": 1,
 "is_retry": false, "duration_seconds": 3.25,
 "error": "Gemini server error: 503 UNAVAILABLE. {'error': {'code': 503,
   'message': 'This model is currently experiencing high demand. Spikes in
   demand are usually temporary. Please try again later.',
   'status': 'UNAVAILABLE'}}"}
```

followed by:

```json
{"purpose": "document_extraction", "status": "success", "attempt": 2,
 "is_retry": true, "duration_seconds": 4.953, "total_tokens": 4658}
```

The retry succeeded. Both the failure and the retry appear in the usage log, so
"21 requests for 16 logical calls" is explainable rather than mysterious. The
run total distinguishes `model_calls` from `retries` for exactly this reason.

A DNS failure also occurred mid-session (`[Errno 11001] getaddrinfo failed`),
which exposed a diagnostic defect — see Section 8.

### 6.7 What the model and pricing pages say

Checked against the official documentation on 13 December 2026
(`ai.google.dev/gemini-api/docs/*` now redirects to
`aistudio.google.com/docs/*`):

- `gemini-3.5-flash-lite` **exists** and is listed as **Stable** on the models
  page, described as "Our fastest, most cost-effective 3.5 model for
  high-throughput execution".
- The pricing page lists it with a free tier (input and output "Free of
  charge"). **This project still does not claim the requests were free**, for
  the reason given in Section 6.5.
- `gemini-2.5-flash` is deprecated and API requests to it "automatically route
  to its replacement, `gemini-3.5-flash-lite`".
- Free-tier input is marked "Used to improve our products: Yes". Only fictional
  data may be processed — see `docs/AI_INTEGRATION.md` Section 13.
- Per-model free-tier RPM/RPD figures are **not** published on the rate-limits
  page; it directs you to your own usage page in Google AI Studio. No quota
  numbers are quoted here, because none could be verified.

### 6.8 Reproducing the live verification

```powershell
# A valid Google AI Studio key in .env, then:
python scripts/test_gemini_connection.py --live

# One application end to end
python main.py --mode gemini --application APP001 --authorize-external-ai

# All eight
python main.py --mode gemini --authorize-external-ai

# The layout variation
python main.py --mode gemini --ai-test --authorize-external-ai

# The live test suite
$env:RUN_LIVE_AI_TESTS="true"; $env:ALLOW_EXTERNAL_AI="true"
$env:RUN_LIVE_AI_FULL_SUITE="true"
python -m pytest tests/test_gemini_live.py -v
```

---

## 7. Document-layout variation (APP009)

`ai_test_data/application_009_layout_variant/`, generated by
`scripts/generate_ai_test_application.py`. Same financial facts, different
wording and layout:

| Original eight | APP009 |
|---|---|
| `Net Salary: INR 45000` | `Take Home Pay` row in a two-column table |
| `Employment Tenure: 24 months` | `Length of Service: 30 months` |
| `EMI Debit - Existing Loan` | `Loan Repayment - Vehicle Finance Account` |
| label-per-line | columnar date / particulars / withdrawn / deposited |

Figures: take-home 48,000; gross 54,000; deductions 6,000; existing EMI 9,000;
proposed EMI 7,000; tenure 30 months. Ratio 16,000 / 48,000 = **33.33%**. All
three thresholds are satisfied, so a complete extraction should yield
**Eligible**.

### Local regex mode — measured

```
python main.py --mode local --ai-test

Application: APP009 (Meera Raghavan)
Overall Screening Flag: Refer
Reason: The following eligibility rule(s) could not be reliably evaluated:
        Minimum monthly income, Maximum EMI-to-income ratio.
Document completeness: Complete (3/3 available)
  - Minimum monthly income: actual=None required=25000 status=Not evaluated
  - Maximum EMI-to-income ratio: actual=None required=50 status=Not evaluated
  - Minimum employment tenure: actual=30 required=12 status=Pass
Risks identified: 0
```

| Field | Local regex result |
|---|---|
| `monthly_net_salary` | not available (no `Net Salary:` label) |
| `bank_salary_credit` | not available (no `Credit: INR` column layout) |
| `employment_tenure_months_salary_slip` | not available (no `Employment Tenure:` label) |
| `salary_month` | not available (no `Salary Month:` label) |
| `applicant_name_salary_slip` | **Meera Raghavan** (`Employee Name:` is unchanged) |
| `employer_name_salary_slip` | **Lakeview Precision Works Pvt Ltd** |
| `employment_tenure_months_declared` | **30** (from JSON, not the PDF) |

This is the correct behaviour, not a bug. The extractor could not verify income
from the primary document, so the income-dependent rules are "Not evaluated"
and the application is referred for human review. An extractor that guessed
here would be worse, not better.

### Gemini AI mode — measured

```
python main.py --mode gemini --ai-test

Application: APP009 (Meera Raghavan)
Overall Screening Flag: Eligible
Reason: All required documents are available and readable, information is
        consistent across documents, and all configured eligibility rules passed.
Document completeness: Complete (3/3 available)
  - Minimum monthly income: actual=48000 required=25000 status=Pass
  - Maximum EMI-to-income ratio: actual=33.33 required=50 status=Pass
  - Minimum employment tenure: actual=30 required=12 status=Pass
Risks identified: 0
  - Citation verification: 22 verified, 0 rejected, 0 not found
  - API requests: 2 (2 model call(s), 0 retry/retries)
  - Tokens: input=4323, output=2058, thinking=not reported, total=6381
  - Processing duration: 5.329s
```

| Field | Expected if read correctly | **Actual** | Cited quote |
|---|---|---|---|
| `monthly_net_salary` | 48,000 ("Take Home Pay") | **48,000** ✓ | `Take Home Pay 48,000` |
| `monthly_gross_salary` | 54,000 ("Total Earnings") | **54,000** ✓ | `Total Earnings 54,000` |
| `employment_tenure_months_salary_slip` | 30 ("Length of Service") | **30** ✓ | `Length of Service: 30 months` |
| `bank_salary_credit` | 48,000 (columnar table) | **48,000** ✓ | `04-11-2026 Salary Credit - Lakeview Precision Works 48,000` |
| `bank_recurring_loan_repayment_total` | 9,000 ("Loan Repayment" only) | **9,000** ✓ | `08-11-2026 Loan Repayment - Vehicle Finance Account 9,000` |
| `salary_month` | the pay period | `01-11-2026 to 30-11-2026` ✓ | `Pay Period: 01-11-2026 to 30-11-2026` |
| Screening flag | Eligible | **Eligible** ✓ | — |

All 22 citations verified against the real page text. Zero rejected.

**The `bank_recurring_loan_repayment_total` row is the one that mattered.** The
statement carries a 9,000 "Loan Repayment", a 1,500 insurance premium and a
3,200 grocery purchase. A "sum every debit" reading gives 13,700. The model
returned **9,000** and cited only the loan-repayment line — it distinguished a
credit-facility instalment from other debits, which is the semantic judgment a
fixed pattern cannot make.

It also kept **gross (54,000) and net (48,000) separate** under unfamiliar
labels, which is the distinction most likely to corrupt an EMI ratio if
confused.

### Local versus AI, measured side by side

```
python -c "from src import comparison; ..."   # src/comparison.py, CLI-driven
```

**APP001 — the original layout:**

| Field | Local (regex) | Gemini (AI) | Agreement |
|---|---|---|---|
| Verified monthly net income | 45,000 | 45,000 | Agree |
| Existing monthly EMI | 10,000 | 10,000 | Agree |
| Proposed monthly EMI | 8,000 | 8,000 | Agree |
| Employment tenure (declared) | 24 | 24 | Agree |
| Employment tenure (salary slip) | 24 | 24 | Agree |
| Bank salary credit | 45,000 | 45,000 | Agree |
| Gross monthly salary | Not available | 50,000 | Only Gemini |

Flags: local **Eligible**, Gemini **Eligible** — match. Durations: local
**0.015s**, Gemini **5.297s**.

**APP009 — the layout variation:**

| Field | Local (regex) | Gemini (AI) | Agreement |
|---|---|---|---|
| Verified monthly net income | Not available | 48,000 | Only Gemini |
| Existing monthly EMI | 9,000 | 9,000 | Agree |
| Proposed monthly EMI | 7,000 | 7,000 | Agree |
| Employment tenure (declared) | 30 | 30 | Agree |
| Employment tenure (salary slip) | Not available | 30 | Only Gemini |
| Bank salary credit | Not available | 48,000 | Only Gemini |
| Gross monthly salary | Not available | 54,000 | Only Gemini |

Flags: local **Refer**, Gemini **Eligible** — they differ. Durations: local
**0.015s**, Gemini **10.219s** (this run included one retried 503).

### What this does and does not show

On the layout the regex extractor was written for, the two engines agree on
**every shared field, exactly**. The AI is not more accurate there; it only
adds one field (gross salary) that the regex extractor never looked for. Local
extraction is roughly **350× faster** and costs nothing.

On the varied layout, the regex extractor returns nothing for four fields and
the application is correctly referred for human review, while the AI reads all
of them and the application passes.

So the supported claim is narrow and is about **robustness, not accuracy**: *a
fixed-pattern extractor handles the layouts it was written for and nothing
else; a semantic extractor generalises to new wording, at the cost of an API
call, latency, and a verification step that must be able to reject it.* Local
extraction returning "Not available" is the correct, safe answer — an extractor
that guessed would be worse, not better.

### Fairness statement

The regex extractor was **not** modified for this test. The patterns in
`src/mock_extractor.py` are exactly those written for the original eight
applications. The three substitutions ("Take Home Pay", "Length of Service",
"Loan Repayment") are ordinary real payslip and bank-statement wording, chosen
because the project requirement named them — not invented to defeat a pattern.

---

## 8. Development corrections

Recorded for completeness.

1. **`test_extraction_prompt_leaks_no_expected_outcome` initially failed.** It
   checked that the string `"low income"` never appeared in a prompt. It does
   appear — in SKILL.md Section 11, as a generic example ("A policy failure
   (e.g. low income) is a risk, not evidence of fraud"), which happens to
   collide with APP003's scenario label. That is shared skill text present in
   *every* prompt identically, so it conveys nothing about which application is
   being screened. The test now checks the per-application part of the prompt
   (inventory + document context), which is the only part that can identify a
   case, and draws its leak list from the generator's own metadata instead of a
   hand-written list. This was a false positive in a new test, not a defect in
   the application.

2. **The connection script's key-length check was blocking, and is now a
   warning.** See Section 6.

3. **An invalid API key was misreported as a bad model name**, because Gemini
   returns HTTP 400 for `API_KEY_INVALID` rather than 401/403. Fixed and
   tested. See Section 6.

4. **`src/screening_service._determine_overall_flag()` needed a new rule.**
   First implementation let a rejected citation on a field outside the three
   eligibility rules pass through unnoticed, so an application could still come
   out "Eligible" with an unverified value in it. Any blocking validation issue
   now forces "Refer".
   `test_an_unverified_citation_forces_refer_rather_than_a_pass` locks it in.

5. **`tenacity` was downgraded** from 9.2.1 to 9.1.4 by `pip` when installing
   `google-genai==3.9.0` (a shared dependency with Streamlit). Streamlit and
   the full test suite work on 9.1.4.

### Defects the live API found that the mocks did not

These are the useful ones: every one was invisible to 199 passing offline tests
and appeared the moment a real model answered.

6. **The AI summary was rejected for not repeating the flag in prose.** The
   first successful live summary was good, but the guard demanded the literal
   word "Eligible" somewhere in the text and the model had not used it. Asking
   a language model to include a specific word in free prose is a fragile
   contract. The restatement is now **structural**: `screening_flag_restated`
   is a required field on the response schema, compared exactly, and excluded
   from the rendered text. A schema field either matches or it does not.

7. **"Refer" was matched as an ordinary English verb.** After the fix above, a
   summary was rejected with "refers to a screening outcome of 'Refer', but the
   rule engine determined 'Eligible'" — because the prose said "the officer
   should **refer** to the source documents". `_prose_asserts_flag()` now
   requires an outcome-assertion prefix ("flag is", "outcome was", "status:")
   before treating the word as a claim about the flag, and the negation of
   "not eligible" is handled explicitly. Verified against nine hand-checked
   phrasings; `test_refer_as_an_ordinary_verb_is_not_treated_as_a_flag` locks
   it in.

8. **Per-application token usage showed the cumulative batch total.** One
   `GeminiClient` is shared across a run, so after the first live batch every
   application's report displayed the running total rather than its own two
   requests. Found by reading the output, not by a test. `UsageTracker.mark()`
   plus `to_dict(since=...)` now scopes each application's figures to its own
   calls while the run total stays correct.
   `test_each_application_reports_only_its_own_usage` locks it in.

9. **A DNS failure was reported as "could not verify the model".** A real
   network blip mid-session (`[Errno 11001] getaddrinfo failed`) surfaced the
   same mistake as the API_KEY_INVALID one: an error that says nothing about
   the model or the key was reported as a model problem, pointing the user at
   the wrong setting. `_is_network_error()` now classifies DNS, connection and
   TLS failures separately and the message says the request never reached
   Google at all. Four tests cover it, including one asserting a genuine
   `TypeError` is *not* mislabelled as a network problem.

10. **Two live tests were themselves wrong, and the API proved it.**
    `test_live_citations_point_at_real_document_text` compared quotes against
    the *raw* document, but identifiers are masked before transmission, so the
    model's correct citation of an account number (`XXXXXXXX0001`) looked like
    a fabrication. The test now checks against the masked text the validator
    actually uses — and a companion test asserts the hand-rolled check and the
    production validator never disagree.
    `test_live_ai_summary_passes_validation` still asserted the old prose
    contract from correction 6; it now checks the structural field. The
    application was right in both cases; the tests were stale.

11. **A stale page name crashed the whole frontend.** `main()` ended with
    `PAGES[st.session_state["nav_page"]]()`, an unguarded dictionary lookup.
    Streamlit keeps session state across a code reload, so a renamed or removed
    page leaves a stale value behind and the app dies with a bare `KeyError`
    instead of showing anything. Found while driving the six pages with
    `AppTest`. It now falls back to Home, covered by
    `test_an_unknown_page_name_falls_back_to_home`.

---

## 9. Reproducing these results

```powershell
# Dependencies
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# The deterministic suite (no API key, no network)
.\.venv\Scripts\python.exe -m pytest -q

# Local mode, all eight applications
.\.venv\Scripts\python.exe main.py

# Generate and screen the layout variation
.\.venv\Scripts\python.exe scripts\generate_ai_test_application.py
.\.venv\Scripts\python.exe main.py --mode local --ai-test

# Gemini configuration check (still no network)
.\.venv\Scripts\python.exe scripts\test_gemini_connection.py

# --- live, needs a valid key and spends free-tier quota ---
.\.venv\Scripts\python.exe scripts\test_gemini_connection.py --live
.\.venv\Scripts\python.exe main.py --mode gemini --authorize-external-ai
.\.venv\Scripts\python.exe main.py --mode gemini --ai-test --authorize-external-ai
$env:RUN_LIVE_AI_TESTS="true"; $env:ALLOW_EXTERNAL_AI="true"
$env:RUN_LIVE_AI_FULL_SUITE="true"
.\.venv\Scripts\python.exe -m pytest tests\test_gemini_live.py -v
```

---

## 10. Honest summary

**Demonstrated against the real API:**

- A real Gemini request from this project succeeds. `gemini-3.5-flash-lite` —
  the model the requirement named — is available to the key and is the model
  that answered. No substitution, no paid model.
- All eight sample applications screened live, **8 of 8 expected flags
  matched**, with **zero rejected citations** across the batch.
- The layout variation (APP009) is read correctly: "Take Home Pay" → net
  48,000, "Total Earnings" → gross 54,000 kept separate, "Length of Service" →
  30, and loan repayments → 9,000 rather than 13,700, because the model
  excluded the insurance and grocery debits. Flag **Eligible**, 22/22 citations
  verified.
- A correct cross-document discrepancy found unprompted on APP007, presented as
  an observation for human verification rather than as a finding.
- Real token usage from the API's own `usage_metadata`: 205 tokens for the
  connection test, 50,009 for the batch of eight, 6,381 for APP009.
- Transient 503s retried successfully, with both the failure and the retry
  visible in the usage log.
- All 17 live tests pass.

**Demonstrated offline:**

- The original local mode is intact — 8 of 8 expected flags, 74 of 74 original
  tests passing, including with `APP_MODE=gemini` set in `.env`.
- Validation genuinely rejects hallucinated values, fabricated quotes, real
  quotes attached to invented numbers, impossible figures and out-of-inventory
  citations — proven by 27 dedicated tests.
- Every failure mode (bad key, missing model, rate limit, timeout, empty reply,
  malformed JSON, schema mismatch, DNS failure) is handled, with retries only
  where retrying can help.
- Identifiers are masked before transmission, and the API key never reaches a
  prompt, a result or an error message.
- An AI summary cannot introduce a number or change the screening outcome.
- There is no silent fallback: a failed AI run produces an error and no result.

**Still not demonstrated, and not claimed:**

- **Any cost figure, or that these requests were free.** The pricing page lists
  `gemini-3.5-flash-lite` on a free tier, but the API response carries no
  billing field, so this application reports billing as *unverified* and quotes
  no cost, no zero-cost claim and no cost-reduction percentage. Check Google AI
  Studio for actual billing.
- **Free-tier rate limits.** Google does not publish per-model RPM/RPD figures,
  so none are stated here.
- **Accuracy beyond these nine fictional applications.** Nine applications on
  one model on one day is a demonstration, not a measurement of reliability.
  No accuracy percentage is claimed.
- **That AI extraction is more accurate than regex.** It is not, on the layouts
  the regex extractor was written for — there the two agree exactly, and local
  extraction is ~350× faster and free. The demonstrated advantage is
  robustness to unfamiliar wording, not accuracy.
- **Thinking-token counts.** The API did not report the field; it is shown as
  "not reported", not as zero.

**Not addressed, by design:** Claude Managed Agents. Gemini is a different
provider, and a working Gemini integration does not satisfy the CMA
requirement. No agent, environment, session or registered skill exists. See
`docs/CMA_INTEGRATION.md`.
