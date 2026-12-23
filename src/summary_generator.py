"""
summary_generator.py

Generates the two downloadable reports for a screened application:

1. A one-page "credit officer summary" PDF (via ReportLab) — a condensed,
   readable overview for a human reviewer.
2. A structured JSON report — the complete result, including every risk and
   every piece of evidence, with nothing summarized away.

The PDF intentionally stays short: if there are more risks than fit on one
page, it lists the first few and points the reader at the JSON report for
the rest. Material risks are never silently dropped — they are always in
the JSON report, which the PDF explicitly references.

Both report builders accept an optional `ai_summary` (from
src/ai_summary_generator.py). When one is supplied, its narrative replaces
the PDF's stock closing paragraph and is added to the JSON report — always
labelled with its `source`, so a reader can tell at a glance whether they are
looking at AI-written prose that passed validation, or the deterministic
template. The PDF never carries an unlabelled AI narrative, and the
ReportLab layout itself is unchanged.
"""

import io
import json
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

DISCLAIMER = (
    "This report is a preliminary loan application screening aid. Final credit "
    "decisions remain with an authorized human credit officer."
)

MAX_RISKS_ON_PDF = 6
PAGE_WIDTH, PAGE_HEIGHT = letter
LEFT_MARGIN = 50
RIGHT_MARGIN = PAGE_WIDTH - 50
BOTTOM_MARGIN = 45


class _PageWriter:
    """Small helper that writes lines top-to-bottom and tracks remaining space on one page."""

    def __init__(self, pdf_canvas: canvas.Canvas):
        self.pdf_canvas = pdf_canvas
        self.y = PAGE_HEIGHT - 40

    def line(self, text: str, size: int = 9, bold: bool = False, gap: int = 12, color=None):
        if self.y < BOTTOM_MARGIN:
            return  # Out of room: stay on one page rather than overflowing.
        font = "Helvetica-Bold" if bold else "Helvetica"
        self.pdf_canvas.setFont(font, size)
        if color:
            self.pdf_canvas.setFillColor(color)
        else:
            self.pdf_canvas.setFillColorRGB(0, 0, 0)
        self.pdf_canvas.drawString(LEFT_MARGIN, self.y, _truncate(text))
        self.y -= gap

    def space(self, gap: int = 6):
        self.y -= gap


def _truncate(text, max_len: int = 108) -> str:
    text = str(text)
    if len(text) > max_len:
        return text[: max_len - 1] + "…"
    return text


def _value_or_unavailable(fields: dict, field_name: str):
    field = fields.get(field_name, {})
    if not field.get("available"):
        return "Not available"
    return field["value"]


def _format_amount(value, currency: str) -> str:
    if value == "Not available" or value is None:
        return "Not available"
    return f"{currency} {value}"


def _ai_summary_lines(ai_summary: dict | None) -> list:
    """
    Flatten an AI (or template) summary into short labelled lines for the PDF.

    Returns an empty list when no summary was supplied, so the PDF layout is
    byte-for-byte the same as before in Local mode.
    """
    if not ai_summary or not ai_summary.get("available") or not ai_summary.get("sections"):
        return []
    sections = ai_summary["sections"]
    order = [
        ("financial_overview", "Financial overview"),
        ("eligibility_assessment", "Eligibility"),
        ("key_risks", "Key risks"),
        ("document_completeness", "Documents"),
        ("evidence_references", "Evidence"),
        ("recommended_human_review_action", "Recommended review"),
    ]
    lines = []
    for key, label in order:
        body = str(sections.get(key, "")).strip()
        if body:
            lines.append(f"{label}: {body}")
    return lines


def _build_pdf_summary_bytes(result: dict, currency: str = "INR",
                             ai_summary: dict | None = None) -> bytes:
    buffer = io.BytesIO()
    pdf_canvas = canvas.Canvas(buffer, pagesize=letter)
    page = _PageWriter(pdf_canvas)
    fields = result.get("fields", {})
    completeness = result.get("document_completeness", {})
    eligibility = result.get("eligibility_assessment", [])
    risks = result.get("risks", [])

    page.line("Loan Application Pre-screener — Credit Officer Summary", size=14, bold=True, gap=16)
    page.line(f"Execution mode: {result.get('execution_mode')}   |   "
              f"Policy version {result.get('policy_version')} ({result.get('policy_approval_status')})",
              size=8, gap=16)

    page.line("Application Information", size=11, bold=True, gap=14)
    page.line(f"Application ID: {result.get('application_id')}")
    page.line(f"Applicant Name: {result.get('applicant_name')}")
    page.line(f"Loan Type: {result.get('loan_type')}")
    page.line(f"Requested Loan Amount: {_format_amount(result.get('requested_loan_amount'), currency)}")
    page.space()

    income = _value_or_unavailable(fields, "monthly_net_salary")
    existing_emi = _value_or_unavailable(fields, "existing_monthly_emi")
    proposed_emi = _value_or_unavailable(fields, "proposed_monthly_emi")
    total_emi = existing_emi + proposed_emi if isinstance(existing_emi, (int, float)) and isinstance(proposed_emi, (int, float)) else "Not available"
    ratio_rule = next((r for r in eligibility if r["rule"] == "Maximum EMI-to-income ratio"), {})
    tenure = _value_or_unavailable(fields, "employment_tenure_months_declared")

    page.line("Financial Overview", size=11, bold=True, gap=14)
    page.line(f"Verified Monthly Net Income: {_format_amount(income, currency)}")
    page.line(f"Existing Monthly EMI: {_format_amount(existing_emi, currency)}   |   "
              f"Proposed Monthly EMI: {_format_amount(proposed_emi, currency)}")
    ratio_display = f"{ratio_rule.get('actual_value')}%" if ratio_rule.get("actual_value") is not None else "Not evaluated"
    page.line(f"Total Monthly EMI: {_format_amount(total_emi, currency)}   |   EMI-to-Income Ratio: {ratio_display}")
    page.line(f"Employment Tenure: {tenure} months" if tenure != "Not available" else "Employment Tenure: Not available")
    page.space()

    page.line("Document Completeness", size=11, bold=True, gap=14)
    page.line(f"Required: {completeness.get('required_documents')}   |   "
              f"Available: {completeness.get('available_documents')}   |   "
              f"Status: {completeness.get('document_status')}")
    missing = completeness.get("missing_documents") or []
    unreadable = [d["document"] for d in completeness.get("unreadable_documents", [])]
    if missing or unreadable:
        page.line(f"Missing: {', '.join(missing) or 'none'}   |   Unreadable: {', '.join(unreadable) or 'none'}")
    page.space()

    page.line("Eligibility Assessment", size=11, bold=True, gap=14)
    for rule in eligibility:
        page.line(f"- {rule['rule']}: required {rule['required_value']}, actual {rule['actual_value']} -> {rule['status']}", size=8)
    page.space()

    page.line(f"Risk Flags ({len(risks)} identified)", size=11, bold=True, gap=14)
    if not risks:
        page.line("No risks identified.", size=8)
    for risk in risks[:MAX_RISKS_ON_PDF]:
        page.line(f"- [{risk['risk_type']}] {risk['description']}", size=8)
    if len(risks) > MAX_RISKS_ON_PDF:
        page.line(f"... and {len(risks) - MAX_RISKS_ON_PDF} more risk(s). "
                  f"Full details and evidence are in the accompanying JSON report.", size=8)
    page.space()

    narrative_lines = _ai_summary_lines(ai_summary)
    if narrative_lines:
        page.line(f"Credit Summary — {ai_summary['source']}", size=11, bold=True, gap=14)
        for line in narrative_lines:
            page.line(f"- {line}", size=7, gap=9)
        page.space()

    page.line("Final Screening Summary", size=11, bold=True, gap=14)
    page.line(f"Overall Screening Flag: {result.get('overall_screening_flag')}", bold=True)
    page.line(f"Reason: {result.get('overall_screening_reason')}", size=8)
    page.line("Recommended Next Action: Manual credit officer review of the full JSON report "
              "and source documents before any decision.", size=8)
    page.space(10)

    page.line(DISCLAIMER, size=7, gap=10)

    pdf_canvas.showPage()
    pdf_canvas.save()
    return buffer.getvalue()


def generate_pdf_summary(result: dict, output_path: Path, currency: str = "INR",
                         ai_summary: dict | None = None) -> Path:
    """Write the one-page credit officer summary PDF to disk and return its path."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(_build_pdf_summary_bytes(result, currency, ai_summary=ai_summary))
    return output_path


def generate_pdf_summary_bytes(result: dict, currency: str = "INR",
                               ai_summary: dict | None = None) -> bytes:
    """Build the one-page credit officer summary PDF in memory (for download buttons)."""
    return _build_pdf_summary_bytes(result, currency, ai_summary=ai_summary)


def _build_json_report_text(result: dict, ai_summary: dict | None = None) -> str:
    if ai_summary:
        result = dict(result)
        result["credit_summary_narrative"] = {
            "source": ai_summary.get("source"),
            "ai_generated": bool(ai_summary.get("available")) and "Gemini" in str(ai_summary.get("source", "")),
            "sections": ai_summary.get("sections"),
            "validation_problems": ai_summary.get("problems") or [],
        }
    return json.dumps(result, indent=2, default=str)


def generate_json_report(result: dict, output_path: Path,
                         ai_summary: dict | None = None) -> Path:
    """Write the complete structured JSON report (including all evidence) to disk and return its path."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(_build_json_report_text(result, ai_summary), encoding="utf-8")
    return output_path


def generate_json_report_bytes(result: dict, ai_summary: dict | None = None) -> bytes:
    """Build the complete structured JSON report in memory (for download buttons)."""
    return _build_json_report_text(result, ai_summary).encode("utf-8")
