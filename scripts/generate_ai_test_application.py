"""
generate_ai_test_application.py

Generates ONE extra fictional application (APP009) whose documents say the
same things as the other eight, in different words and a different layout.

Purpose: to compare fixed-pattern extraction against semantic document
understanding on a document the regex extractor was not written for.

What is different about APP009's documents:

    "Net Salary: INR 45000"        becomes  a "Take Home Pay" row in a table
    "Employment Tenure: 24 months" becomes  "Length of Service"
    "EMI Debit - Existing Loan"    becomes  "Loan Repayment"
    label-per-line layout          becomes  a two-column amount table

All three substitutions are ordinary real-world payslip and bank-statement
wording — they are not nonsense invented to trip the regex up. The financial
information itself stays internally consistent (gross − deductions = take
home; opening + credits − debits = closing), so a reader of either document
style should arrive at the same figures.

Honesty note: this file does NOT weaken the regex extractor, and the regex
extractor was not edited to make the AI look better. The regexes in
src/mock_extractor.py are exactly the ones written for the original eight
applications. Whether they happen to match this layout, and whether Gemini
reads it correctly, is measured and reported in docs/AI_TEST_RESULTS.md —
not assumed.

Expected outcome under the configured policy (income 48,000; existing EMI
9,000; proposed EMI 7,000; ratio 33.33%; tenure 30 months): all three
eligibility rules pass, so a complete and consistent extraction should
produce "Eligible". An extractor that cannot read the take-home pay cannot
verify income, so it must report "Refer" instead — that is the correct, safe
behaviour for an extractor that did not understand the document, not a bug.

Run with:
    python scripts/generate_ai_test_application.py
"""

import json
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AI_TEST_DATA_DIR = PROJECT_ROOT / "ai_test_data"

FICTIONAL_NOTICE = "FICTIONAL DOCUMENT FOR DEMONSTRATION ONLY"

APPLICATION = {
    "folder": "application_009_layout_variant",
    "application_id": "APP009",
    "applicant_name": "Meera Raghavan",
    "loan_type": "Personal Loan",
    "requested_loan_amount": 320000,
    "employer_name": "Lakeview Precision Works Pvt Ltd",
    "employment_type": "Salaried",
    "employment_tenure_months": 30,
    "existing_monthly_emi": 9000,
    "proposed_monthly_emi": 7000,
    "take_home_pay": 48000,
    "deductions": 6000,
    "account_number": "000000010009",
    "bank_salary_credit": 48000,
    "bank_name": "Meridian Co-operative Bank",
    "pay_period": "Pay Period: 01-11-2026 to 30-11-2026",
    "statement_period": "Statement for the period 01-11-2026 through 30-11-2026",
    "opening_balance": 24000,
    "scenario": "Same financial facts, different document wording and layout",
}


def _write_applicant_details(folder: Path) -> None:
    """
    The JSON file keeps the SAME field names as the other eight applications.

    Only the PDF wording and layout change in this test. Renaming JSON keys
    would be testing a different thing (schema drift), not document
    understanding.
    """
    data = {
        "application_id": APPLICATION["application_id"],
        "applicant_name": APPLICATION["applicant_name"],
        "loan_type": APPLICATION["loan_type"],
        "requested_loan_amount": APPLICATION["requested_loan_amount"],
        "declared_monthly_income": APPLICATION["take_home_pay"],
        "existing_monthly_emi": APPLICATION["existing_monthly_emi"],
        "proposed_monthly_emi": APPLICATION["proposed_monthly_emi"],
        "employment_type": APPLICATION["employment_type"],
        "employment_tenure_months": APPLICATION["employment_tenure_months"],
        "employer_name": APPLICATION["employer_name"],
        "account_number": APPLICATION["account_number"],
    }
    (folder / "applicant_details.json").write_text(
        json.dumps(data, indent=2), encoding="utf-8"
    )


def _write_salary_slip(folder: Path) -> None:
    """A two-column 'earnings / deductions' payslip using alternative wording."""
    take_home = APPLICATION["take_home_pay"]
    deductions = APPLICATION["deductions"]
    gross = take_home + deductions
    basic = round(gross * 0.55)
    hra = round(gross * 0.25)
    other = gross - basic - hra

    pdf = canvas.Canvas(str(folder / "salary_slip.pdf"), pagesize=letter)

    def text(x, y, value, size=10, bold=False):
        pdf.setFont("Helvetica-Bold" if bold else "Helvetica", size)
        pdf.drawString(x, y, value)

    text(60, 760, f"{APPLICATION['employer_name']} - {FICTIONAL_NOTICE}", 9)
    text(60, 738, "MONTHLY REMUNERATION STATEMENT", 13, bold=True)
    text(60, 716, APPLICATION["pay_period"], 10)

    text(60, 692, "Employee Name: " + APPLICATION["applicant_name"], 10)
    text(60, 676, "Staff Code: LPW-2291", 10)
    text(60, 660, "Designation: Production Supervisor", 10)
    text(60, 644, f"Length of Service: {APPLICATION['employment_tenure_months']} months", 10)
    text(60, 628, "Mode of Payment: Bank Transfer", 10)

    # Two-column earnings / deductions table, amounts right of the label.
    text(60, 596, "EARNINGS", 10, bold=True)
    text(300, 596, "AMOUNT (INR)", 10, bold=True)
    rows = [
        ("Basic Pay", basic),
        ("House Rent Allowance", hra),
        ("Other Allowances", other),
    ]
    y = 578
    for label, amount in rows:
        text(60, y, label, 10)
        text(300, y, f"{amount:,}", 10)
        y -= 16

    text(60, y - 6, "Total Earnings", 10, bold=True)
    text(300, y - 6, f"{gross:,}", 10, bold=True)

    y -= 34
    text(60, y, "DEDUCTIONS", 10, bold=True)
    text(300, y, "AMOUNT (INR)", 10, bold=True)
    y -= 18
    text(60, y, "Provident Fund & Professional Tax", 10)
    text(300, y, f"{deductions:,}", 10)

    y -= 34
    text(60, y, "Take Home Pay", 11, bold=True)
    text(300, y, f"{take_home:,}", 11, bold=True)

    y -= 26
    text(60, y, "(Total Earnings less Deductions, credited to the account below)", 8)

    pdf.showPage()
    pdf.save()


def _write_bank_statement(folder: Path) -> None:
    """A dated, columnar transaction table using 'Loan Repayment' wording."""
    credit = APPLICATION["bank_salary_credit"]
    repayment = APPLICATION["existing_monthly_emi"]
    insurance = 1500
    groceries = 3200
    closing = APPLICATION["opening_balance"] + credit - repayment - insurance - groceries

    pdf = canvas.Canvas(str(folder / "bank_statement.pdf"), pagesize=letter)

    def text(x, y, value, size=10, bold=False):
        pdf.setFont("Helvetica-Bold" if bold else "Helvetica", size)
        pdf.drawString(x, y, value)

    text(60, 760, f"{APPLICATION['bank_name']} - {FICTIONAL_NOTICE}", 9)
    text(60, 738, "ACCOUNT ACTIVITY REPORT", 13, bold=True)
    text(60, 716, APPLICATION["statement_period"], 10)

    text(60, 692, "Account Holder Name: " + APPLICATION["applicant_name"], 10)
    text(60, 676, f"Account Number: {APPLICATION['account_number']}", 10)
    text(60, 660, "Account Type: Savings", 10)
    text(60, 644, f"Balance Brought Forward: {APPLICATION['opening_balance']:,}", 10)

    # Columnar table: date | particulars | withdrawn | deposited
    headers = [(60, "DATE"), (140, "PARTICULARS"), (380, "WITHDRAWN"), (470, "DEPOSITED")]
    for x, label in headers:
        text(x, 612, label, 9, bold=True)

    transactions = [
        ("04-11-2026", f"Salary Credit - {APPLICATION['employer_name']}", "", f"{credit:,}"),
        ("08-11-2026", "Loan Repayment - Vehicle Finance Account", f"{repayment:,}", ""),
        ("12-11-2026", "Insurance Premium - Annual Policy", f"{insurance:,}", ""),
        ("19-11-2026", "Retail Purchase - Grocery Store", f"{groceries:,}", ""),
    ]
    y = 594
    for date, particulars, withdrawn, deposited in transactions:
        text(60, y, date, 9)
        text(140, y, particulars[:40], 9)
        text(380, y, withdrawn, 9)
        text(470, y, deposited, 9)
        y -= 16

    y -= 12
    text(60, y, f"Balance Carried Forward: {closing:,}", 11, bold=True)
    y -= 22
    text(60, y, "Note: 'Loan Repayment' entries are instalments on existing credit facilities.", 8)
    y -= 14
    text(60, y, "Insurance and retail entries are not credit facility instalments.", 8)

    pdf.showPage()
    pdf.save()


def generate() -> Path:
    folder = AI_TEST_DATA_DIR / APPLICATION["folder"]
    folder.mkdir(parents=True, exist_ok=True)
    _write_applicant_details(folder)
    _write_salary_slip(folder)
    _write_bank_statement(folder)
    print(f"Generated {folder.relative_to(PROJECT_ROOT)} ({APPLICATION['application_id']})")
    print(f"  Scenario: {APPLICATION['scenario']}")
    print("  Alternative wording used: 'Take Home Pay', 'Length of Service', 'Loan Repayment'")
    return folder


if __name__ == "__main__":
    generate()
