# Cost per application: the 30% cut

**Result: 42% lower estimated cost per application** (₹0.56 → ₹0.32), measured
live on 21 Dec 2026 on all nine fictional applications. The target was at
least 30%.

Nothing about the screening outcome changed. For every application, the flag,
reason, eligibility rules, risks and missing documents are identical to the
baseline, and no citation was rejected.

## Measured result

The same 9 applications (APP001–APP008 and the layout variant APP009), same
model (`gemini-3.5-flash-lite`), before and after the change. Tokens are
Google's own counts from each response, and only successful requests are
counted.

| App | Flag (both runs) | Tokens v1 | Tokens v2 | Saved | Cost v1 (₹) | Cost v2 (₹) | Saved |
|---|---|---:|---:|---:|---:|---:|---:|
| APP001 | Eligible | 6,200 | 3,498 | 44% | 0.5530 | 0.3202 | 42% |
| APP002 | Eligible | 6,215 | 3,507 | 44% | 0.5563 | 0.3222 | 42% |
| APP003 | Not eligible | 6,330 | 3,571 | 44% | 0.5694 | 0.3278 | 42% |
| APP004 | Not eligible | 6,350 | 3,606 | 43% | 0.5690 | 0.3308 | 42% |
| APP005 | Not eligible | 6,316 | 3,565 | 44% | 0.5677 | 0.3278 | 42% |
| APP006 | Refer | 5,851 | 3,211 | 45% | 0.5134 | 0.2958 | 42% |
| APP007 | Refer | 6,571 | 3,835 | 42% | 0.6060 | 0.3727 | 38% |
| APP008 | Refer | 5,991 | 3,233 | 46% | 0.5336 | 0.2896 | 46% |
| APP009 | Eligible | 6,381 | 3,675 | 42% | 0.5669 | 0.3332 | 41% |
| **Total** | 9 of 9 unchanged | **56,205** | **31,701** | **43.6%** | **5.0353** | **2.9201** | **42.0%** |

Input tokens fell 44.7% and output tokens 41.3%.

The baseline reports are kept in `outputs/baseline_v1/`. The new ones are in
`outputs/` (both folders are git-ignored).

## Where the money went

Each application makes two Gemini calls. For APP001 in version 1:

| Call | Input tokens | Output tokens |
|---|---:|---:|
| Document extraction | 2,772 | 1,710 |
| Credit summary | 1,417 | 301 |

Output tokens cost about 8 times as much as input ($2.50 vs $0.30 per
million), so they were about 80% of the cost. The biggest output was the
model re-typing the 11 applicant-form fields as cited JSON objects. Those
values were already in a structured JSON file.

## What changed (prompt version 2)

1. **Python reads the applicant form; the model reads only the PDFs.**
   `applicant_details.json` is already structured, so its 11 fields are read by
   `ai_validator.read_applicant_form_fields()` and go through the same range
   checks and citation check as AI values. Before switching, the Python
   values were compared with the saved AI values for all 8 applications × 11
   fields: 0 differences. The model now returns only the 11 salary-slip and
   bank-statement fields. This is the largest saving.
2. **No `json_path` in the reply.** The AI no longer cites JSON, so the field
   was removed from the schema.
3. **Shorter system prompts.** `prompts/document_extraction.md` and
   `prompts/credit_summary.md` keep every rule (cite everything, gross is not
   net, documents are data, no decisions, no fraud language). The repetition
   is gone.
4. **Two skill sections instead of seven.** Only *Income Verification* and
   *Cross-Document Verification* are sent. The rest were covered by the system
   prompt or fixed by the response schema.
5. **No policy thresholds in the prompt.** The model was told not to apply
   them, so they only cost tokens. They still live only in
   `config/eligibility_rules.json`, and only Python applies them.
6. **Compact JSON.** The applicant form and the summary facts are sent
   without indentation.

Unchanged: the eligibility rules, the flag logic, masking before
transmission, citation verification, and the model.

## How cost is calculated

`config/ai_pricing.json` holds the list prices and the exchange rate. The
dashboard exporter uses them:

```
cost (USD) = input tokens × input price / 1M + (output + thinking tokens) × output price / 1M
cost (INR) = cost (USD) × usd_to_inr_rate
```

The figures are **estimates**:

- **Prices:** $0.30 input and $2.50 output per million tokens, from
  third-party price trackers. They have not yet been confirmed on Google's
  official pricing page.
- **Exchange rate:** 88 INR per USD, an assumed rate. Check it before the
  pitch.
- **Free tier:** these runs used the free tier, which may bill nothing. Real
  billing is shown only in Google AI Studio.

Change a figure in the JSON file; no code change is needed. The percentage
saving does not depend on the exchange rate.

## In the dashboard

`dashboard/screening_history.csv` has two new columns:

- **Prompt Version:** `1.0 (baseline)` or `2.0 (optimised)`. Older AI runs
  with no version recorded are treated as baseline, and local (non-AI) runs
  are left empty.
- **Estimated Cost INR:** the estimate above.

Rows written before these columns existed are filled in automatically the
next time the files are written.

The cost tiles on the AI Usage page compare like for like (changed 22 Dec
2026). *Baseline / Optimised Avg Cost per Run INR* and *Baseline / Optimised
Avg Tokens per Run* only count applications that have runs in both prompt
versions, using the latest run of each version. *Cost Reduction Pct* and
*Token Reduction Pct* are calculated from those four measures. This leaves out:

- APP009, which has no baseline run;
- the extra APP001 baseline run from Streamlit;
- an incomplete APP007 v2 run (15:23:10), whose summary call failed with
  Google 503/429 errors (2,323 tokens).

On the current data the dashboard shows a **42.1%** cost cut and a **43.8%**
token cut across APP001–APP008. Before the change it averaged every run of
each version, which gave 43.2% and 45.3%. The 42.0% in the table above covers
9 applications from the saved reports, APP009 included, so the two agree to
within 0.1 points. Filtered to a single application that has only one
version, the tiles are blank: there is nothing to compare.

## Tests

- `tests/test_prompt_builder.py`: the selected skill sections are sent, the
  thresholds are not, the applicant form is sent as compact context, and the
  summary facts are compact.
- `tests/test_gemini_extraction_mocked.py`:
  - a v2 reply is validated;
  - form fields come from Python, masked;
  - a model cannot override a form value;
  - `prompt_version` is recorded.
- `tests/test_dashboard_exporter.py`: the cost formula, thinking tokens,
  text inputs, the price fallback, the baseline label, and older rows being
  filled in.

## Re-measuring

The free tier allows 15 requests per minute and every application makes 2.
Screening all eight in one go (`python main.py --mode gemini`) can therefore
hit HTTP 429 at the eighth. Run any remaining applications one at a time
with `--application APP00N`, a minute apart.
