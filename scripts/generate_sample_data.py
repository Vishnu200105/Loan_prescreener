"""
generate_sample_data.py

Generates the eight fictional loan applications used throughout this
project (data/application_001 .. data/application_008), each as a
combination of:
    applicant_details.json
    salary_slip.pdf       (text-based PDF built with ReportLab)
    bank_statement.pdf    (text-based PDF built with ReportLab)

All names, employers, account numbers and amounts are entirely fictional
and exist only to demonstrate the screening pipeline end to end. Every
generated PDF is explicitly labelled "FICTIONAL DOCUMENT FOR DEMONSTRATION
ONLY" in its header.

The financial figures in each document are deliberately kept internally
consistent (opening balance + credits - debits = closing balance, gross -
deductions = net) EXCEPT where a scenario specifically calls for an
inconsistency (APP007's salary mismatch). Expected screening outcomes are
listed per application for use by the automated tests in
tests/test_screening.py — they are never fed into the screening logic
itself, which always derives its own result from the generated documents.

Run with:
    python scripts/generate_sample_data.py
"""

from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"

FICTIONAL_NOTICE = "FICTIONAL DOCUMENT FOR DEMONSTRATION ONLY"
BANK_NAME = "Sunrise Trust Bank"
SALARY_MONTH = "November 2026"
STATEMENT_PERIOD = "01 Nov 2026 to 30 Nov 2026"
SALARY_CREDIT_DATE = "05 Nov 2026"
EMI_DEBIT_DATE = "07 Nov 2026"
MISC_DEBIT_DATE = "15 Nov 2026"
OPENING_BALANCE = 20000
MISC_DEBIT_AMOUNT = 2000
MISC_DEBIT_DESCRIPTION = "Utility Bill Payment"

# Each application: the applicant-declared facts (-> applicant_details.json),
# the document-level facts needed to render the PDFs, and which documents to
# actually generate. "expected_flag" / "scenario" are demo/test metadata
# only; they are never used by the screening logic itself.
APPLICATIONS = [
    {
        "folder": "application_001",
        "application_id": "APP001",
        "applicant_name": "Aisha Kapoor",
        "loan_type": "Personal Loan",
        "requested_loan_amount": 300000,
        "employer_name": "Orbit Retail Solutions Pvt Ltd",
        "employment_type": "Salaried",
        "employment_tenure_months": 24,
        "existing_monthly_emi": 10000,
        "proposed_monthly_emi": 8000,
        "net_salary": 45000,
        "deductions": 5000,
        "account_number": "000000010001",
        "bank_salary_credit": 45000,
        "include_salary_slip": True,
        "include_bank_statement": True,
        "scenario": "All checks passed",
        "expected_flag": "Eligible",
    },
    {
        "folder": "application_002",
        "application_id": "APP002",
        "applicant_name": "Rohan Mehta",
        "loan_type": "Personal Loan",
        "requested_loan_amount": 400000,
        "employer_name": "Nimbus Data Systems Pvt Ltd",
        "employment_type": "Salaried",
        "employment_tenure_months": 36,
        "existing_monthly_emi": 10000,
        "proposed_monthly_emi": 8000,
        "net_salary": 60000,
        "deductions": 5000,
        "account_number": "000000010002",
        "bank_salary_credit": 60000,
        "include_salary_slip": True,
        "include_bank_statement": True,
        "scenario": "All checks passed",
        "expected_flag": "Eligible",
    },
    {
        "folder": "application_003",
        "application_id": "APP003",
        "applicant_name": "Priya Nair",
        "loan_type": "Personal Loan",
        "requested_loan_amount": 150000,
        "employer_name": "Clearwater Logistics Pvt Ltd",
        "employment_type": "Salaried",
        "employment_tenure_months": 24,
        "existing_monthly_emi": 4000,
        "proposed_monthly_emi": 3000,
        "net_salary": 20000,
        "deductions": 3000,
        "account_number": "000000010003",
        "bank_salary_credit": 20000,
        "include_salary_slip": True,
        "include_bank_statement": True,
        "scenario": "Low income",
        "expected_flag": "Not eligible",
    },
    {
        "folder": "application_004",
        "application_id": "APP004",
        "applicant_name": "Karan Shah",
        "loan_type": "Personal Loan",
        "requested_loan_amount": 350000,
        "employer_name": "Vertex Engineering Pvt Ltd",
        "employment_type": "Salaried",
        "employment_tenure_months": 24,
        "existing_monthly_emi": 16000,
        "proposed_monthly_emi": 10000,
        "net_salary": 40000,
        "deductions": 5000,
        "account_number": "000000010004",
        "bank_salary_credit": 40000,
        "include_salary_slip": True,
        "include_bank_statement": True,
        "scenario": "High EMI-to-income ratio",
        "expected_flag": "Not eligible",
    },
    {
        "folder": "application_005",
        "application_id": "APP005",
        "applicant_name": "Divya Iyer",
        "loan_type": "Personal Loan",
        "requested_loan_amount": 250000,
        "employer_name": "Brightline Media Pvt Ltd",
        "employment_type": "Salaried",
        "employment_tenure_months": 6,
        "existing_monthly_emi": 9000,
        "proposed_monthly_emi": 6000,
        "net_salary": 50000,
        "deductions": 4000,
        "account_number": "000000010005",
        "bank_salary_credit": 50000,
        "include_salary_slip": True,
        "include_bank_statement": True,
        "scenario": "Low employment tenure",
        "expected_flag": "Not eligible",
    },
    {
        "folder": "application_006",
        "application_id": "APP006",
        "applicant_name": "Arjun Rao",
        "loan_type": "Personal Loan",
        "requested_loan_amount": 200000,
        "employer_name": "Falcon Analytics Pvt Ltd",
        "employment_type": "Salaried",
        "employment_tenure_months": 18,
        "existing_monthly_emi": 8000,
        "proposed_monthly_emi": 6000,
        "net_salary": 35000,
        "deductions": 4000,
        "account_number": "000000010006",
        "bank_salary_credit": 35000,
        "include_salary_slip": True,
        "include_bank_statement": False,
        "scenario": "Missing bank statement",
        "expected_flag": "Refer",
    },
    {
        "folder": "application_007",
        "application_id": "APP007",
        "applicant_name": "Sneha Pillai",
        "loan_type": "Personal Loan",
        "requested_loan_amount": 300000,
        "employer_name": "Meridian Software Pvt Ltd",
        "employment_type": "Salaried",
        "employment_tenure_months": 24,
        "existing_monthly_emi": 8750,
        "proposed_monthly_emi": 7000,
        "net_salary": 45000,
        "deductions": 5000,
        "account_number": "000000010007",
        "bank_salary_credit": 40000,  # Intentional mismatch vs. salary slip net of 45000.
        "include_salary_slip": True,
        "include_bank_statement": True,
        "scenario": "Salary slip and bank salary mismatch",
        "expected_flag": "Refer",
    },
    {
        "folder": "application_008",
        "application_id": "APP008",
        "applicant_name": "Vikram Desai",
        "loan_type": "Personal Loan",
        "requested_loan_amount": 450000,
        "employer_name": "Horizon Textiles Pvt Ltd",
        "employment_type": "Salaried",
        "employment_tenure_months": 36,
        "existing_monthly_emi": 12000,
        "proposed_monthly_emi": 10000,
        "net_salary": 55000,  # Only used to render the bank statement credit; no salary slip exists.
        "deductions": 5000,
        "account_number": "000000010008",
        "bank_salary_credit": 55000,
        "include_salary_slip": False,
        "include_bank_statement": True,
        "scenario": "Missing salary slip",
        "expected_flag": "Refer",
    },
]


def _write_applicant_details(app: dict, folder: Path) -> None:
    import json

    data = {
        "application_id": app["application_id"],
        "applicant_name": app["applicant_name"],
        "loan_type": app["loan_type"],
        "requested_loan_amount": app["requested_loan_amount"],
        "declared_monthly_income": app["net_salary"],
        "existing_monthly_emi": app["existing_monthly_emi"],
        "proposed_monthly_emi": app["proposed_monthly_emi"],
        "employment_type": app["employment_type"],
        "employment_tenure_months": app["employment_tenure_months"],
        "employer_name": app["employer_name"],
        "account_number": app["account_number"],
    }
    with open(folder / "applicant_details.json", "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)


def _draw_lines(pdf_canvas: canvas.Canvas, lines: list) -> None:
    y = 740
    for text, size, bold in lines:
        pdf_canvas.setFont("Helvetica-Bold" if bold else "Helvetica", size)
        pdf_canvas.drawString(60, y, text)
        y -= 20


def _write_salary_slip(app: dict, folder: Path) -> None:
    gross_salary = app["net_salary"] + app["deductions"]
    basic_salary = round(gross_salary * 0.6)
    allowances = gross_salary - basic_salary

    pdf_canvas = canvas.Canvas(str(folder / "salary_slip.pdf"), pagesize=letter)
    lines = [
        (f"{app['employer_name']} - {FICTIONAL_NOTICE}", 9, False),
        ("Salary Slip", 14, True),
        ("", 10, False),
        (f"Employee Name: {app['applicant_name']}", 11, False),
        (f"Employee ID: EMP{app['application_id'][-4:]}", 11, False),
        (f"Salary Month: {SALARY_MONTH}", 11, False),
        (f"Employment Tenure: {app['employment_tenure_months']} months", 11, False),
        ("", 10, False),
        (f"Basic Salary: INR {basic_salary}", 11, False),
        (f"Allowances: INR {allowances}", 11, False),
        (f"Gross Salary: INR {gross_salary}", 11, False),
        (f"Deductions: INR {app['deductions']}", 11, False),
        (f"Net Salary: INR {app['net_salary']}", 12, True),
    ]
    _draw_lines(pdf_canvas, lines)
    pdf_canvas.showPage()
    pdf_canvas.save()


def _write_bank_statement(app: dict, folder: Path) -> None:
    credit = app["bank_salary_credit"]
    emi_debit = app["existing_monthly_emi"]
    closing_balance = OPENING_BALANCE + credit - emi_debit - MISC_DEBIT_AMOUNT

    pdf_canvas = canvas.Canvas(str(folder / "bank_statement.pdf"), pagesize=letter)
    lines = [
        (f"{BANK_NAME} - {FICTIONAL_NOTICE}", 9, False),
        ("Bank Statement", 14, True),
        ("", 10, False),
        (f"Account Holder Name: {app['applicant_name']}", 11, False),
        (f"Account Number: {app['account_number']}", 11, False),
        (f"Statement Period: {STATEMENT_PERIOD}", 11, False),
        (f"Opening Balance: INR {OPENING_BALANCE}", 11, False),
        ("", 10, False),
        ("Transactions:", 11, True),
        (f"Date: {SALARY_CREDIT_DATE} | Description: Salary Credit - {app['employer_name']} | Credit: INR {credit}", 10, False),
        (f"Date: {EMI_DEBIT_DATE} | Description: EMI Debit - Existing Loan | Debit: INR {emi_debit}", 10, False),
        (f"Date: {MISC_DEBIT_DATE} | Description: {MISC_DEBIT_DESCRIPTION} | Debit: INR {MISC_DEBIT_AMOUNT}", 10, False),
        ("", 10, False),
        (f"Closing Balance: INR {closing_balance}", 12, True),
    ]
    _draw_lines(pdf_canvas, lines)
    pdf_canvas.showPage()
    pdf_canvas.save()


def generate_all_applications() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for app in APPLICATIONS:
        folder = DATA_DIR / app["folder"]
        folder.mkdir(parents=True, exist_ok=True)

        _write_applicant_details(app, folder)

        if app["include_salary_slip"]:
            _write_salary_slip(app, folder)
        else:
            (folder / "salary_slip.pdf").unlink(missing_ok=True)

        if app["include_bank_statement"]:
            _write_bank_statement(app, folder)
        else:
            (folder / "bank_statement.pdf").unlink(missing_ok=True)

        print(f"Generated {app['folder']} ({app['application_id']}) — scenario: {app['scenario']}")


if __name__ == "__main__":
    generate_all_applications()
