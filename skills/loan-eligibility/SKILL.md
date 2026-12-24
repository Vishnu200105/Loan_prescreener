---
name: loan-eligibility
description: Screen fictional loan applications for completeness, eligibility, financial risks and supporting document evidence.
---

# Loan Eligibility Screening Skill

> **Status (24 Dec 2026):** The **Gemini agent** (`src/screening_agent.py`,
> `SCREENING_ENGINE=agent`) reads Section 1 of this file as part of its
> instructions; its tools implement the remaining sections in Python. See
> `docs/AGENT_ARCHITECTURE.md`. Claude Managed Agents access is still pending.
>
> **Original note:** This file documents the business knowledge that a
> Claude Managed Agent (CMA) will use once CMA access is available. Creating this
> file locally does **not** mean the skill has been registered with Claude, or that
> any agent, environment or session has executed it. Today, this same business
> logic is implemented directly in Python (see `src/eligibility_checker.py`,
> `src/risk_checker.py`, `src/completeness_checker.py`) so the application works
> fully in Local / Mock mode without API access.

## 1. Business Objective

Act as a loan application pre-screening assistant for a Banking / NBFC lender.
Given a fictional loan applicant's documents, determine whether the application:

- has all the required documents and information,
- is internally consistent across documents,
- meets configured eligibility thresholds,
- has any risks or inconsistencies that a human credit officer should review.

**This skill never approves or rejects a loan.** It only produces a preliminary
screening flag and a supporting evidence trail. The final credit decision always
remains with an authorized human credit officer.

Only fictional applications and fictional personal data may ever be processed.

## 2. Required Documents

Every application should ideally include:

1. `applicant_details.json` — applicant-declared information.
2. `salary_slip.pdf` — employer-issued proof of income.
3. `bank_statement.pdf` — bank-issued proof of salary credit and existing EMI debits.

The authoritative list of required documents, and all numeric thresholds below,
live in `config/eligibility_rules.json`. **That file is the single source of
truth for thresholds.** Do not duplicate or override thresholds elsewhere.

## 3. Required Field Extraction

From `applicant_details.json`, read: `application_id`, `applicant_name`,
`loan_type`, `requested_loan_amount`, `declared_monthly_income`,
`existing_monthly_emi`, `proposed_monthly_emi`, `employment_type`,
`employment_tenure_months`, `employer_name`, `account_number`.

From `salary_slip.pdf`, extract: employee/applicant name, employer name,
salary month, employment tenure (if stated), net salary.

From `bank_statement.pdf`, extract: account holder name, masked account number,
statement period, salary credit amount and date, EMI debit transactions,
closing balance.

Always record, for every extracted value: the **source document**, the
**page number** (PDF) or **JSON field path** (JSON), and the **supporting text
or value** that was read. A value with no evidence must never be reported as
verified.

## 4. Document Completeness

An application is **incomplete** if any required document (per
`eligibility_rules.json`) is missing, unreadable, or missing mandatory fields.
Incomplete applications are still processed as far as possible — missing
documents never block the rest of the screening pipeline, they only affect the
final flag (see Section 9).

## 5. Income Verification

- The applicant-declared income (`declared_monthly_income`) is **not** on its
  own sufficient evidence of income. It must be treated as a declared, not a
  verified, value.
- The **verified monthly net income** is the net salary read from
  `salary_slip.pdf`, if available.
- If the salary slip is missing, income cannot be verified from a primary
  document; income-dependent rules become "Not evaluated" and the application
  is referred for manual review.

## 6. EMI Calculation

```
total_monthly_emi = existing_monthly_emi + proposed_monthly_emi
emi_to_income_ratio (%) = total_monthly_emi / verified_monthly_net_income * 100
```

Example: income INR 45,000; existing EMI INR 10,000; proposed EMI INR 8,000 →
total EMI INR 18,000 → ratio 40%.

A value exactly equal to `maximum_emi_to_income_ratio` **passes** (equality is
not a failure).

Zero, missing or negative income/EMI values must never be silently treated as
zero — they must be flagged as invalid or unverifiable, not computed through.

## 7. Employment Tenure Verification

Compare `employment_tenure_months` against
`minimum_employment_tenure_months` from the rules file. A value exactly equal
to the threshold **passes**.

## 8. Cross-Document Verification

- **Salary mismatch:** compare the salary slip's net salary against the bank
  statement's salary credit amount. A difference greater than
  `salary_mismatch_tolerance` (as a percentage of the salary slip value) is a
  material inconsistency.
- **Name consistency:** compare the applicant name across
  `applicant_details.json`, the salary slip, and the bank statement. Case,
  spacing, full stops and leading titles (Mr, Mrs, Ms, Dr, Shri, Smt, ...) are
  ignored, so "Mr. Arjun Nair" matches "ARJUN NAIR". Any other difference,
  including spelling, is a material inconsistency.
- **Existing EMI consistency** *(added 21 Dec 2026, pending evaluator
  approval)*: if the loan repayments shown on the bank statement total more
  than the `existing_monthly_emi` declared in `applicant_details.json` (by more
  than `emi_mismatch_tolerance_inr`), that is a material inconsistency: the
  EMI-to-income ratio uses the declared figure, so an undeclared loan would
  otherwise go unnoticed. A statement showing less than declared is not an
  inconsistency (other loans may be paid from another account).
- **Employment tenure consistency** *(added 21 Dec 2026, pending evaluator
  approval)*: if the salary slip shows fewer months of service than the
  `employment_tenure_months` declared (by more than
  `tenure_mismatch_tolerance_months`), that is a material inconsistency. A slip
  showing more than declared is not.

## 9. Overall Screening Flag — Precedence (proposed, pending evaluator approval)

Evaluate in this order:

1. **Refer** — any required document is missing/unreadable, any mandatory
   field is missing, any extracted financial value is invalid, or a material
   cross-document inconsistency exists (salary mismatch, name mismatch,
   undeclared loan repayments, overstated employment tenure).
   Reliable automated verification could not be completed.
2. **Not eligible** — documents and information are complete and consistent,
   but one or more configured eligibility rules (income, EMI ratio, tenure)
   fails.
3. **Eligible** — documents are complete and readable, information is
   consistent, and all configured eligibility rules pass.

Even when the outcome is "Refer", every eligibility rule that *can* be
evaluated should still be evaluated and reported — do not stop early.

## 10. Handling Missing Information

Report a missing value as "Not available", never as zero or blank. Any rule
that depends on a missing value is reported as "Not evaluated", with a reason
explaining what evidence was missing.

## 11. Handling Inconsistent Information

Report every inconsistency found (not just the first). Each must state the
conflicting values, their sources, and a recommended review action. A policy
failure (e.g. low income) is a risk, not evidence of fraud — never label it as
such, and never claim fraud-detection capability this skill does not have.

## 12. Evidence and Citation Requirements

Every rule result and every risk must cite its evidence: for PDFs, document
name + page number + supporting text; for JSON, document name + field path +
value. Never invent a citation to a document that is missing. For a missing
document, cite the required-document list and the actual document inventory
instead.

## 13. Sensitive Data Handling

Mask bank account numbers and any PAN/Aadhaar-like identifiers wherever they
appear — in results, reports, evidence excerpts, and logs — showing only the
last 4 digits (e.g. `XXXXXXXX4521`). Never log or display API keys.

## 14. Credit Officer Summary

Produce a one-page summary containing: application info, financial overview
(verified income, EMIs, ratio, tenure), document completeness, eligibility
assessment per rule, every risk with evidence, and the overall screening flag
with a recommended next review action. Always include the human-decision
disclaimer below.

## 15. Human Decision Disclaimer

> This report is a preliminary loan application screening aid. Final credit
> decisions remain with an authorized human credit officer.
