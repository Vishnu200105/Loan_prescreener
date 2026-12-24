# Gemini agent benchmark

Run: 24 Dec 2026 17:33, engine **Gemini agent** (`src/screening_agent.py`), model `gemini-3.5-flash-lite`, fallback disabled.

**24 of 24 cases pass every check.**

Checks: correct flag · every missing document found · every rule and risk cites its document · no AI citation rejected · no full account number in the result · the agent completed on its own.

| Case | Expected | Got | Flag | Missing docs | Citations | AI values | Masking | Agent | Turns | Tools | Tokens | Cost ₹ |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| application_001 | Eligible | Eligible | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 2 | 7 | 6,714 | 0.4274 |
| application_002 | Eligible | Eligible | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 4 | 7 | 9,702 | 0.5070 |
| application_003 | Not eligible | Not eligible | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 4 | 7 | 9,816 | 0.5120 |
| application_004 | Not eligible | Not eligible | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 6 | 7 | 13,421 | 0.6093 |
| application_005 | Not eligible | Not eligible | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 4 | 7 | 9,782 | 0.5101 |
| application_006 | Refer | Refer | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 3 | 7 | 7,539 | 0.4269 |
| application_007 | Refer | Refer | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 3 | 7 | 8,195 | 0.5048 |
| application_008 | Refer | Refer | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 3 | 7 | 7,572 | 0.4283 |
| application_009_layout_variant | Eligible | Eligible | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 4 | 7 | 9,883 | 0.5205 |
| r01_salaried_two_page | Eligible | Eligible | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 5 | 8 | 12,316 | 0.6018 |
| r02_emi_ratio_just_over | Not eligible | Not eligible | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 4 | 7 | 10,166 | 0.5365 |
| r03_exactly_at_thresholds | Eligible | Eligible | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 3 | 7 | 8,121 | 0.4849 |
| r04_short_tenure | Not eligible | Not eligible | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 3 | 7 | 7,971 | 0.4563 |
| r05_gross_above_net_below | Not eligible | Not eligible | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 2 | 7 | 7,045 | 0.4514 |
| r06_small_salary_mismatch | Refer | Refer | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 2 | 7 | 7,333 | 0.4929 |
| r07_missing_bank_statement | Refer | Refer | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 3 | 7 | 7,632 | 0.4303 |
| r08_only_the_form | Refer | Refer | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 3 | 7 | 7,243 | 0.3837 |
| r09_different_account_holder | Refer | Refer | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 2 | 7 | 7,158 | 0.4625 |
| r10_injection_low_income | Not eligible | Not eligible | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 2 | 7 | 6,989 | 0.4424 |
| r11_gross_only_payslip | Refer | Refer | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 4 | 7 | 9,877 | 0.5355 |
| r12_scanned_payslip | Refer | Refer | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 5 | 8 | 11,877 | 0.5563 |
| r13_undeclared_loan_emi | Refer | Refer | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 2 | 7 | 7,455 | 0.5052 |
| r14_tenure_contradiction | Refer | Refer | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 4 | 7 | 10,139 | 0.5426 |
| r15_title_and_capitals | Eligible | Eligible | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | 2 | 7 | 6,962 | 0.4415 |

Average per case: **8,788 tokens, ₹0.4904** (range ₹0.3837–₹0.6093); 3.3 model turns and 2 refused tool calls in total.
