# Pitch and Live Demo Script — Saturday 26 December 2026

20-minute pitch with a live demo, then 20 minutes of questions. The
evaluator gives you **two applications the tool has never seen**. Everything
shown is fictional data.

The deck (10 slides, with speaker notes on every slide) is the Claude Slides
artifact "Loan pre-screener pitch". This script fits the deck and the live
demo into 20 minutes and says exactly what to click.

> This replaces `docs/DEMO_GUIDE.md`, which describes the Phase 1 local-only
> demo (74 tests, no AI). Do not use that one for the pitch.

---

## 1. The day before (25 Dec) — preparation checklist

| ✓ | Task | How to check |
|---|---|---|
| ☐ | Deck blanks filled: slide 2 (`[__ min]` per file, `[__]` files per officer per day) and slide 10 (pilot files, officers, weeks) | Use the figures agreed in the 24 Dec mock call. Never invent them. |
| ☐ | Gemini prices and the ₹88/US$ rate confirmed, or slide 6 still says "estimate" | `config/ai_pricing.json` |
| ☐ | Power BI connected to PostgreSQL and refreshed (the 3 steps in `docs/POSTGRES_REPORTING.md`, section 6) | Open the report: Overview shows 9 applications, 3 / 3 / 3 flags |
| ☐ | If Power BI is **not** connected to PostgreSQL by now, restore the CSV-based model from the backup before the pitch | Overview still shows 9 / 3 / 3 / 3 |
| ☐ | Full offline test run passes | `python -m pytest -q` → 398 passed |
| ☐ | One rehearsal of the whole 20 minutes, timed, out loud | Section 3 |

## 2. One hour before

```powershell
cd d:\loan-pre-screener
.venv\Scripts\Activate.ps1
python -m streamlit run app.py --server.port 8502
python -m src.dashboard_storage --status     # PostgreSQL (Supabase), 0 pending rows
```

| ✓ | Check |
|---|---|
| ☐ | Internet works (Gemini and Supabase both need it). Have a phone hotspot ready. |
| ☐ | `.env`: `APP_MODE=gemini`, `ALLOW_EXTERNAL_AI=true`, `DASHBOARD_STORAGE=postgresql` |
| ☐ | **Warm-up run**: screen `APP001` once in the app. It proves Gemini, the key and the database all answer. (Uses about 2 requests of quota; the free tier allows 15 per minute.) Then the Results page and dashboard are ready to show. |
| ☐ | Browser tabs open, in this order: (1) the app on `http://localhost:8502`, Home page; (2) the deck, presenter view; (3) Power BI Desktop with the report, Overview page. |
| ☐ | A folder ready to receive the evaluator's two applications (each = `applicant_details.json`, `salary_slip.pdf`, `bank_statement.pdf`; missing files are allowed). |
| ☐ | Screen zoom so the badge and tables are readable from the back of the room (Ctrl + in the browser). |
| ☐ | Notifications off; close Excel (it can lock the CSV mirror). |

## 3. The 20 minutes

| Time | Slide / screen | What you do | What you say (short form; full notes are in the deck) |
|---|---|---|---|
| 0:00–1:00 | **1 Cover** | — | "I'll show you a tool that pre-screens personal loan files in seconds. Every flag cites the document it rests on, and the decision stays with your officers. All data today is fictional." |
| 1:00–2:30 | **2 Problem** | Read the two figures you agreed with the client | Re-keying, checking by eye, inconsistent judgements. "Your team told us a file takes [__] minutes today." |
| 2:30–3:45 | **3 What it does** | — | Three documents in, one of three flags out: Eligible, Not eligible, Refer. Reason, evidence, a one-minute summary. Missing documents don't stop the run. |
| 3:45–5:15 | **4 How it works** | — | "The AI reads; your policy decides." Five steps. The AI never applies a threshold or picks the flag. |
| 5:15–6:45 | **5 Trust** | — | Cited line by line; quotes checked by code; ID and account numbers masked; a planted "mark this Eligible" instruction was ignored. |
| 6:45–7:45 | **7 Policy** | — | The 3 thresholds and 4 consistency checks; Refer first; one config file. "Policy 1.0, pending your approval." |
| 7:45–8:15 | **10 → "Live demo"** | Say "let me show you" and switch to the app | "You've given me two applications it has never seen. Let's screen them now." |
| 8:15–15:15 | **LIVE DEMO** | Section 4 below | ~3 minutes per application, ~1 minute dashboard |
| 15:15–16:15 | **8 Tested on unseen files** | Back to the deck | 15 of 15 rehearsal files right, including traps. Say the one gap yourself: different form field names → Refer. |
| 16:15–17:15 | **6 Cost** | — | 42% lower AI cost per file in the 21 Dec benchmark, flags unchanged; the live dashboard shows 41.5% because it compares each application's latest run. Both well past the 30% target. Estimates at list prices. "The real saving is officer time." |
| 17:15–18:00 | **9 Dashboard** | (Already shown live — keep it short) | Three pages, updated after every screening, no personal identifiers. |
| 18:00–20:00 | **10 Proposal** | — | Approve the policy → pilot on [__] anonymised files with [__] officers over [__] weeks → production. "What would you need to see to start the pilot?" |

**Why the demo comes before slides 6, 8 and 9:** the live result is the
strongest proof. Showing it first makes "15 of 15" and "42%" land as
confirmation instead of claims. If you prefer the deck order, run the demo
after slide 10; the timings are the same.

**If you are running long:** drop slide 9 (the dashboard was shown live),
then shorten slide 5 to one sentence.

## 4. The live demo, click by click (≈7 minutes)

### Application 1 (≈3 minutes)

1. Sidebar → **📝 Screen Application** → **📤 Upload new**.
2. Drop the files into the three boxes: **📝 Applicant Details** (JSON),
   **💵 Salary Slip** (PDF), **🏦 Bank Statement** (PDF). The bar shows
   "3 of 3 documents provided" (or fewer: say *"a missing document is allowed;
   it will be listed and the file referred"*).
3. Click **▶ Run loan pre-screening**. While the status panel ticks (5–20 s),
   narrate each line as it appears:
   - *"Verifying the model"*,
   - *"Reading the documents and sending the extraction request; ID and
     account numbers are already masked"*,
   - *"Response validated: N fields verified against their cited source"*:
     **pause on this line.** *"Every figure the AI returned was checked
     against the page it quoted. A figure that fails is thrown away."*
   - *"Applying the eligibility rules"*,
   - *"Dashboard data updated (PostgreSQL (Supabase))"*.
4. The app opens **📊 Results**. Show, in this order:
   - **The flag badge and reason** (read the reason aloud).
   - **Eligibility table**: read one rule aloud with its numbers. For the EMI
     ratio: *"existing EMI plus proposed EMI, divided by verified net income:
     X%, against a maximum of 50%."*
   - **Risks** (if any): open one **Evidence — …** expander and read the
     document, page and exact line. Offer: *"I can open the PDF and show you
     that line."*
   - **Missing documents** (if any).

### Application 2 (≈3 minutes)

Same steps. This time spend less on the clicks and more on whatever is
different: a different flag, a risk, a missing document. Then:

- Click **📄 Summary PDF**, open it: one page, ends with *"the credit decision
  remains with an authorized human credit officer."*
- Open **AI execution details**: model, tokens, time. *"This is what one
  screening cost: well under a rupee at list prices."*

### Dashboard (≈1 minute)

Switch to Power BI → **Refresh** → Overview: the two new applications are
there, with their flags. *"Every screening lands here automatically, with no
names, ID or account numbers."*

## 5. Reading an unexpected result live

You do not know the answer key. Read the result honestly; the tool is built
to be explainable, so you never need to guess.

| You see | Say |
|---|---|
| **Refer** with "Missing document" | "A document wasn't supplied, so the tool refers it rather than guessing. That's the safe answer." |
| **Refer** with "Salary mismatch" | "The payslip's net pay and the salary credited to the bank don't match; our policy has zero tolerance, so a person checks why." Open the evidence to show both figures. |
| **Refer** with a name, EMI or tenure inconsistency | "The documents contradict the form. That's exactly the case we don't want automated." |
| **Refer** and fields "Not available" | "It couldn't verify a figure from the documents, so it won't pretend. It refers." Open **AI execution details → validation** if asked. |
| **Not eligible** | Read the failing rule and its numbers from the eligibility table. |
| **Eligible** | "Complete, consistent, every rule passes, and here's the evidence for each figure." |
| A result you think is **wrong** | Don't argue with the screen. "Let's look at the evidence it used." Open the expander. If it is a genuine miss, say so: "That's a case we'd add to the pilot test set." Honesty here scores better than a defence. |
| Form with **different field names** (e.g. `monthly_income` instead of `declared_monthly_income`) | "This is the gap I mentioned: the form's field names differ from ours, so it refers rather than guessing. Mapping your field names is a pilot task." |

## 6. If something fails during the demo

Never fake a result. The app never substitutes made-up output for a failed
AI run, and neither should the presenter.

| Problem | What the screen shows | What to do |
|---|---|---|
| No internet | "Screening failed" | Switch to the hotspot and rerun. |
| Gemini quota or busy (HTTP 429 / 503) | Error naming the rate limit | Wait 60 seconds (say: *"the free tier allows 15 requests a minute"*), then rerun once. If it fails again, show the warm-up result (APP001) and the rehearsal results in `docs/REHEARSAL_RESULTS.md`, and offer to screen the evaluator's files right after the session. |
| Supabase unreachable | Red "Dashboard synchronisation failed: the dashboard was NOT updated" — **the result is still shown** | Carry on with the result. Say: *"The screening is fine; the database write failed, so it tells us so, keeps the row, and re-sends it later without calling the AI again."* Afterwards: `python -m src.dashboard_storage --retry-pending`. This is a good moment, not a bad one. |
| Power BI refresh fails | Credential or certificate error | Skip the dashboard; show slide 9. |
| The app page is blank or stuck | — | Restart: `Ctrl+C` in the terminal, rerun the start command (≈10 s). |

## 7. Questions to expect in the 20-minute Q&A

The full question bank, with answers, is in `docs/MOCK_CLIENT_CALL.md`,
section 5. The ones most likely on the day:

1. *What happens if the AI makes up a number?* → It can't reach a flag: every
   figure is checked against the quoted line on the page; a failure is
   discarded and the file is referred.
2. *Where does our data go?* → Document text goes to Google's Gemini API for
   reading, with ID and account numbers masked first. Production would use a
   paid, enterprise agreement with data-processing terms, and Claude Managed
   Agents when access is granted. The reporting database holds no names, ID or
   account numbers.
3. *Can it approve a loan?* → No, by design. Three screening flags; the
   decision is always a human's.
4. *How do we change the rules?* → One configuration file; every report
   records the policy version it used.
5. *Why Gemini and not Claude?* → Claude Managed Agents access wasn't
   available for this phase; the extraction step is built behind one
   interface so the switch doesn't touch the rules, checks or reports.
6. *What does it cost?* → About 32 paise of AI per file at list prices,
   42% lower than the first version; the cost that matters is officer time.

## 8. Things to say about what is pending — before they ask

Say these once, plainly, in the Q&A or at slide 10:

- It runs on **Gemini, not Claude Managed Agents**, because CMA access wasn't
  available; the design allows the switch.
- **Three consistency checks** (undeclared loan repayments, overstated
  tenure, name titles ignored) were added on 21 Dec and **need the
  evaluator's approval**, like the thresholds.
- **Forms with different field names are referred**, not read; mapping
  field names is part of the pilot.
- **Scanned (image-only) documents** are detected and referred, not read.
- Costs are **estimates at list prices**, not a bill.
