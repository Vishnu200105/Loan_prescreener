"""
response_schema.py

The CONTRACT between Google Gemini and the rest of this application.

Gemini is asked to reply as JSON that matches the Pydantic models below.
Those same models are then used to validate the reply before any value is
allowed anywhere near the Python business rules.

Why Pydantic and not a hand-written dict check?
    - `model_json_schema()` turns a Pydantic class into a JSON Schema
      document, which is exactly what the Gemini API's
      `response_json_schema` configuration parameter expects. One class
      therefore defines both what we ask for AND what we accept back.
    - `model_validate_json()` then re-checks the reply: field names, data
      types, required fields, and value ranges.

IMPORTANT — a schema-valid answer is NOT a correct answer. Structured output
only guarantees the SHAPE of the reply. It cannot guarantee that the numbers
inside it were really in the documents. Factual verification is done
separately, in src/ai_validator.py, by checking every citation against the
source document text. Both steps must pass before a value is used.

Every extracted value is returned with its own evidence (which document,
which PDF page, and the exact supporting text), because the downstream
modules in this project refuse to treat an uncited value as verified.

What the model is asked for (cost optimisation, prompt version 2)
    The model reads only the employer's salary slip and the bank statement:
    documents whose layout and wording vary, where reading them needs
    judgement. The lender's own application form, applicant_details.json, is
    structured data with fixed keys, so ai_validator reads those fields
    directly (APPLICANT_FORM_FIELDS below) and runs them through the same
    checks. Asking the model to copy a JSON file back out, with a citation per
    field, was about half of every reply -- and reply tokens are the most
    expensive part of a request.
"""

from typing import List, Literal, Optional

from pydantic import BaseModel, Field

# The literal strings the model is allowed to use for a document name. Keeping
# this closed means the model cannot cite a document that does not exist in
# this application's document inventory.
DocumentName = Literal[
    "applicant_details.json",
    "salary_slip.pdf",
    "bank_statement.pdf",
]

# The documents the model extracts values from. The application form is read
# by Python, so a value can only be cited to one of these.
PdfDocumentName = Literal[
    "salary_slip.pdf",
    "bank_statement.pdf",
]


class EvidencedNumber(BaseModel):
    """One financial / numeric value, together with where it was read from."""

    value: Optional[float] = Field(
        default=None,
        description=(
            "The numeric value exactly as stated in the document, with any "
            "thousands separators and currency symbols removed. Use null if "
            "the value is not stated in the provided documents. Never "
            "estimate, infer or calculate a value that is not written down."
        ),
    )
    source_document: Optional[PdfDocumentName] = Field(
        default=None,
        description="File name of the PDF this value was read from, or null if value is null.",
    )
    page_number: Optional[int] = Field(
        default=None,
        ge=1,
        description="1-based PDF page number the value appears on.",
    )
    supporting_text: Optional[str] = Field(
        default=None,
        description=(
            "The exact line of text from that page containing this value, "
            "copied character for character."
        ),
    )


class EvidencedText(BaseModel):
    """One textual value (a name, a period, a type), with where it was read from."""

    value: Optional[str] = Field(
        default=None,
        description="The text exactly as stated in the document, or null if not stated.",
    )
    source_document: Optional[PdfDocumentName] = None
    page_number: Optional[int] = Field(default=None, ge=1)
    supporting_text: Optional[str] = Field(
        default=None,
        description="The exact line of text this value was read from.",
    )


class ObservedDiscrepancy(BaseModel):
    """
    One possible inconsistency the model noticed across the documents.

    These are OBSERVATIONS, not findings. They are shown separately from
    Python-confirmed rule violations and are always marked as requiring human
    verification until this application has independently confirmed them.
    """

    discrepancy_type: str = Field(
        description="Short label, e.g. 'Salary inconsistency' or 'Employment information conflict'."
    )
    description: str = Field(
        description="Plain-language description of what appears inconsistent, and between which documents."
    )
    source_documents: List[DocumentName] = Field(
        default_factory=list,
        description="The documents involved in this observation.",
    )
    supporting_text: Optional[str] = Field(
        default=None,
        description="An exact quote from one of those documents that shows the issue, if available.",
    )


class ExtractionResponse(BaseModel):
    """
    The complete structured reply this application asks Gemini for: one
    object per application, covering every field read from the salary slip
    and the bank statement, plus the model's own observations. The
    application-form fields are read by Python (APPLICANT_FORM_FIELDS).
    """

    # --- Salary slip evidence ---
    applicant_name_salary_slip: EvidencedText
    employer_name_salary_slip: EvidencedText
    salary_month: EvidencedText = Field(
        description="The pay period the salary slip covers, however the document words it."
    )
    employment_tenure_months_salary_slip: EvidencedNumber = Field(
        description="Employment tenure in months stated on the salary slip, however the document words it."
    )
    monthly_gross_salary: EvidencedNumber = Field(
        description="Gross (pre-deduction) monthly salary from the salary slip."
    )
    monthly_net_salary: EvidencedNumber = Field(
        description=(
            "Net (post-deduction, take-home) monthly salary from the salary slip. "
            "This is the document-verified income. It is NOT the gross salary and "
            "NOT the declared income."
        )
    )

    # --- Bank statement evidence ---
    applicant_name_bank_statement: EvidencedText
    account_number_bank_statement: EvidencedText
    bank_statement_period: EvidencedText
    bank_salary_credit: EvidencedNumber = Field(
        description="The salary credit amount on the bank statement for the statement period."
    )
    bank_recurring_loan_repayment_total: EvidencedNumber = Field(
        description=(
            "Total of debits on the bank statement that are clearly recurring loan "
            "repayments (EMI / instalment / loan repayment). Do NOT include utility "
            "bills, shopping, transfers or any debit whose purpose is unclear. Use "
            "null if no debit is clearly a loan repayment. When the total adds up "
            "several debits, supporting_text quotes each debit line exactly, "
            "separated by ' || '."
        )
    )

    # --- The model's own assessment ---
    missing_mandatory_fields: List[str] = Field(
        default_factory=list,
        description="Names of required fields that are genuinely absent from the provided documents.",
    )
    observed_discrepancies: List[ObservedDiscrepancy] = Field(
        default_factory=list,
        description="Possible inconsistencies noticed across documents. Observations only, never conclusions.",
    )
    unreadable_or_ambiguous_sections: List[str] = Field(
        default_factory=list,
        description="Document sections that could not be read or understood with confidence.",
    )


class CreditSummarySections(BaseModel):
    """
    The structured credit summary this application asks Gemini to write from
    the ALREADY-VALIDATED screening result. The model is a writer here, not a
    decision maker: it restates validated facts in readable prose.
    """

    screening_flag_restated: str = Field(
        description=(
            "The overall screening flag exactly as it appears in the validated "
            "screening result: 'Eligible', 'Not eligible' or 'Refer'. Copy it "
            "character for character. This is not your judgement to make — it was "
            "already determined by the application's rule engine. Do not substitute "
            "a different value and do not leave this empty."
        )
    )
    financial_overview: str = Field(
        description="2-3 sentences on verified income, EMI obligations and the EMI-to-income ratio."
    )
    eligibility_assessment: str = Field(
        description="2-3 sentences on each configured rule's result and why."
    )
    key_risks: str = Field(
        description="The confirmed risk flags in plain language, or an explicit statement that none were found."
    )
    document_completeness: str = Field(
        description="1-2 sentences on which required documents were available and readable."
    )
    evidence_references: str = Field(
        description="Which documents, pages or JSON fields the key figures came from."
    )
    recommended_human_review_action: str = Field(
        description=(
            "What the human credit officer should check next. Never an approval or "
            "rejection: this application does not make credit decisions."
        )
    )


# Pre-computed JSON Schema documents, so the HTTP request body is built once
# instead of on every API call.
EXTRACTION_JSON_SCHEMA = ExtractionResponse.model_json_schema()
CREDIT_SUMMARY_JSON_SCHEMA = CreditSummarySections.model_json_schema()

# Field-by-field map: Gemini response attribute -> the field name the existing
# Python pipeline (eligibility_checker, risk_checker, summary_generator,
# app.py) already looks up. Keeping the names identical to
# mock_extractor.extract_application_fields() is what lets Gemini mode reuse
# the whole existing rule engine without changing a single rule.
RESPONSE_FIELD_TO_PIPELINE_FIELD = {
    "applicant_name_salary_slip": "applicant_name_salary_slip",
    "employer_name_salary_slip": "employer_name_salary_slip",
    "salary_month": "salary_month",
    "employment_tenure_months_salary_slip": "employment_tenure_months_salary_slip",
    "monthly_gross_salary": "monthly_gross_salary",
    "monthly_net_salary": "monthly_net_salary",
    "applicant_name_bank_statement": "applicant_name_bank_statement",
    "account_number_bank_statement": "account_number_bank_statement",
    "bank_statement_period": "bank_statement_period",
    "bank_salary_credit": "bank_salary_credit",
    "bank_recurring_loan_repayment_total": "bank_recurring_loan_repayment_total",
}

# The application-form fields: pipeline field name -> JSON path in
# applicant_details.json. Read directly by ai_validator (no model call) and
# verified with the same citation check as everything else.
APPLICANT_FORM_DOCUMENT = "applicant_details.json"
APPLICANT_FORM_FIELDS = {
    "application_id": "$.application_id",
    "applicant_name_declared": "$.applicant_name",
    "loan_type": "$.loan_type",
    "employment_type": "$.employment_type",
    "employer_name_declared": "$.employer_name",
    "account_number_declared": "$.account_number",
    "requested_loan_amount": "$.requested_loan_amount",
    "declared_monthly_income": "$.declared_monthly_income",
    "existing_monthly_emi": "$.existing_monthly_emi",
    "proposed_monthly_emi": "$.proposed_monthly_emi",
    "employment_tenure_months_declared": "$.employment_tenure_months",
}

# Every field the screening pipeline receives, form fields first.
ALL_PIPELINE_FIELDS = list(APPLICANT_FORM_FIELDS) + list(RESPONSE_FIELD_TO_PIPELINE_FIELD.values())

# Fields whose value must be a number for the Python rules to use them.
NUMERIC_PIPELINE_FIELDS = {
    "requested_loan_amount",
    "declared_monthly_income",
    "existing_monthly_emi",
    "proposed_monthly_emi",
    "employment_tenure_months_declared",
    "employment_tenure_months_salary_slip",
    "monthly_gross_salary",
    "monthly_net_salary",
    "bank_salary_credit",
    "bank_recurring_loan_repayment_total",
}

# Plausibility bounds, used to reject obviously impossible extracted numbers
# (for example a net salary of 45,000,000 read from a misparsed table).
# These are sanity limits on EXTRACTION, not business policy thresholds —
# business thresholds live only in config/eligibility_rules.json.
NUMERIC_PLAUSIBLE_RANGES = {
    "requested_loan_amount": (0, 100_000_000),
    "declared_monthly_income": (0, 10_000_000),
    "existing_monthly_emi": (0, 10_000_000),
    "proposed_monthly_emi": (0, 10_000_000),
    "employment_tenure_months_declared": (0, 720),
    "employment_tenure_months_salary_slip": (0, 720),
    "monthly_gross_salary": (0, 10_000_000),
    "monthly_net_salary": (0, 10_000_000),
    "bank_salary_credit": (0, 10_000_000),
    "bank_recurring_loan_repayment_total": (0, 10_000_000),
}
