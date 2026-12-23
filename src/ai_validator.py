"""
ai_validator.py

Independent verification of everything Gemini says.

This module exists because of one fact that is easy to miss: **structured
output guarantees the shape of a reply, not its truth.** A reply can match
the JSON schema perfectly and still contain a number that was never in the
document. So nothing the model returns is used until it has passed through
here.

Three layers of checking, in order:

1. **Schema validation** — `ExtractionResponse.model_validate()` confirms the
   field names, the data types and the required fields.
2. **Value validation** — numbers must be finite, non-negative and inside a
   plausible range (a "net salary" of 45,000,000 is rejected as a misread,
   not accepted as a rich applicant).
3. **Citation validation** — the heart of this module. For a PDF value: the
   document must be in this application's real inventory, the cited page must
   exist, the quoted supporting text must genuinely appear on that page, and
   the value must appear inside that quoted text. For a JSON value: the field
   path must exist and the cited value must match the file.

A value that fails any layer is NOT silently dropped and NOT silently used.
It is returned with `available: False` and `verified: False`, carrying a
`verification_note` that says exactly what failed. Because the existing
Python rules refuse to evaluate an unavailable field, the application then
reports "Not evaluated" and refers it for human review — which is the correct
outcome for information this tool could not confirm.

Citations are checked against the SAME text that was sent to the model
(account-masked, pypdf page text), so a mismatch can only mean the model
quoted something it was not given.
"""

import math
import re

from src.document_reader import STATUS_AVAILABLE
from src.masking import mask_text
from src.response_schema import (
    ALL_PIPELINE_FIELDS,
    APPLICANT_FORM_DOCUMENT,
    APPLICANT_FORM_FIELDS,
    NUMERIC_PIPELINE_FIELDS,
    NUMERIC_PLAUSIBLE_RANGES,
    RESPONSE_FIELD_TO_PIPELINE_FIELD,
    ExtractionResponse,
)

# Issue severities used in the validation report.
SEVERITY_BLOCKING = "blocking"      # the value cannot be used at all
SEVERITY_ADVISORY = "advisory"      # worth telling a human, value still usable


class AIResponseValidationError(ValueError):
    """The AI reply could not be validated into a usable extraction result."""


# ----------------------------------------------------------------------
# Text normalisation
# ----------------------------------------------------------------------

def normalize_whitespace(text: str) -> str:
    """
    Collapse all runs of whitespace to a single space and trim.

    PDF text extraction introduces inconsistent spacing and line breaks, so
    comparing raw strings would reject correct citations. Normalising
    whitespace is the only leniency allowed — the words and digits themselves
    must still match exactly.
    """
    if not isinstance(text, str):
        return ""
    return re.sub(r"\s+", " ", text).strip()


def _normalize_for_compare(text: str) -> str:
    """Whitespace-normalised and lower-cased, for case-insensitive text matching."""
    return normalize_whitespace(text).lower()


# Fields whose value may be the SUM of several lines of one document (e.g.
# two loan repayments on one statement). Their supporting_text may quote each
# line, separated by MULTI_QUOTE_SEPARATOR; see _validate_summed_quotes().
SUMMABLE_FIELDS = {"bank_recurring_loan_repayment_total"}
MULTI_QUOTE_SEPARATOR = "||"
_AMOUNT_PATTERN = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _amounts_in(text: str) -> list:
    """Every number written in a quote: 'EMI 16,000 50,400' -> [16000.0, 50400.0]."""
    return [float(match.replace(",", "")) for match in _AMOUNT_PATTERN.findall(text)]


def _validate_summed_quotes(value, document_name: str, quotes: list, documents: dict,
                            mask_identifiers: bool) -> tuple:
    """
    Verify a total built from several quoted lines.

    Every quote must appear, exactly, on a page of the cited document, and
    the value must equal the sum of ONE amount taken from each quote. So the
    model can only add up figures that are really printed, line by line.
    """
    document = documents.get(document_name) or {}
    pages = [
        mask_text(page.get("text") or "") if mask_identifiers else (page.get("text") or "")
        for page in document.get("pages", [])
    ]
    page_texts = [normalize_whitespace(text).lower() for text in pages]
    for quote in quotes:
        if not any(normalize_whitespace(quote).lower() in text for text in page_texts):
            return False, (
                f"The quoted line {normalize_whitespace(quote)[:120]!r} does not appear in "
                f"{document_name}."
            )

    totals = {0.0}
    for quote in quotes:
        amounts = _amounts_in(quote)
        if not amounts:
            return False, f"The quoted line {normalize_whitespace(quote)[:120]!r} contains no amount."
        totals = {total + amount for total in totals for amount in amounts}
    if not any(math.isclose(total, float(value), abs_tol=0.5) for total in totals):
        return False, (
            f"The value {value} is not the sum of one amount from each of the "
            f"{len(quotes)} quoted lines in {document_name}."
        )
    return True, f"Confirmed as the sum of {len(quotes)} quoted lines in {document_name}."


def _digits_of(value) -> str:
    """'45,000' / 45000.0 / 45000 -> '45000'. Used to match an amount inside a quoted line."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return re.sub(r"[^\d]", "", str(value))


# ----------------------------------------------------------------------
# Source lookup helpers
# ----------------------------------------------------------------------

def _page_text(documents: dict, document_name: str, page_number: int, mask_identifiers: bool) -> str | None:
    """Return the text of one page of one document, or None if it does not exist."""
    document = documents.get(document_name)
    if not document or document.get("status") != STATUS_AVAILABLE:
        return None
    for page in document.get("pages", []):
        if page.get("page_number") == page_number:
            text = page.get("text") or ""
            return mask_text(text) if mask_identifiers else text
    return None


def _page_count(documents: dict, document_name: str) -> int:
    document = documents.get(document_name) or {}
    return len(document.get("pages", []))


def resolve_json_path(data: dict, json_path: str):
    """
    Resolve a simple `$.field_name` path against applicant_details.json.

    Only the flat `$.field` form this project uses is supported; anything
    else is reported as unresolvable rather than guessed at. Returns
    (found: bool, value).
    """
    if not isinstance(json_path, str) or not json_path.startswith("$."):
        return False, None
    key = json_path[2:]
    if not key or "." in key or "[" in key:
        return False, None
    if not isinstance(data, dict) or key not in data:
        return False, None
    return True, data[key]


# ----------------------------------------------------------------------
# Per-field citation validation
# ----------------------------------------------------------------------

def _validate_number_range(field_name: str, value: float) -> str | None:
    """Return a problem description, or None if the number is plausible."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return f"the extracted value {value!r} is not a number"
    if math.isnan(value) or math.isinf(value):
        return "the extracted value is not a finite number"
    bounds = NUMERIC_PLAUSIBLE_RANGES.get(field_name)
    if bounds:
        low, high = bounds
        if value < low or value > high:
            return (
                f"the extracted value {value} is outside the plausible range "
                f"{low}–{high} for this field, which indicates a misread document"
            )
    return None


def validate_citation(field_name: str, raw_field: dict, documents: dict,
                      mask_identifiers: bool = True) -> tuple:
    """
    Verify one extracted field against its cited source.

    Returns (verified: bool, note: str). `note` explains what was checked when
    verification succeeded, or exactly what failed when it did not.
    """
    value = raw_field.get("value")
    document_name = raw_field.get("source_document")
    page_number = raw_field.get("page_number")
    json_path = raw_field.get("json_path")
    supporting_text = raw_field.get("supporting_text")

    if value is None:
        return False, "No value was extracted for this field."

    if not document_name:
        return False, "The model returned a value without naming a source document."

    document = documents.get(document_name)
    if document is None:
        return False, (
            f"The model cited '{document_name}', which is not one of this "
            f"application's documents ({', '.join(documents.keys())})."
        )
    if document.get("status") != STATUS_AVAILABLE:
        return False, (
            f"The model cited '{document_name}', but that document is "
            f"'{document.get('status')}' in this application and was not readable."
        )

    # --- JSON-sourced value ---
    if document_name.endswith(".json"):
        if not json_path:
            return False, (
                f"A value cited to {document_name} must include a json_path such as "
                "$.field_name, but none was given."
            )
        found, source_value = resolve_json_path(document.get("data") or {}, json_path)
        if not found:
            return False, f"The cited JSON path '{json_path}' does not exist in {document_name}."

        if mask_identifiers:
            # The model was shown a masked copy of the JSON, so compare against
            # the masked form of the source value.
            source_compare = mask_text(str(source_value))
        else:
            source_compare = str(source_value)

        if field_name in NUMERIC_PIPELINE_FIELDS:
            if _digits_of(value) != _digits_of(source_compare):
                return False, (
                    f"The cited value {value} does not match {json_path} in "
                    f"{document_name}, which holds {source_value!r}."
                )
        elif _normalize_for_compare(str(value)) != _normalize_for_compare(source_compare):
            return False, (
                f"The cited value {value!r} does not match {json_path} in "
                f"{document_name}, which holds {source_value!r}."
            )
        return True, f"Confirmed against {document_name} {json_path}."

    # --- PDF-sourced value ---
    if page_number is None:
        return False, (
            f"A value cited to {document_name} must include the page number it was "
            "read from, but none was given."
        )
    if not isinstance(page_number, int) or page_number < 1:
        return False, f"The cited page number {page_number!r} is not a valid 1-based page number."

    page_text = _page_text(documents, document_name, page_number, mask_identifiers)
    if page_text is None:
        return False, (
            f"The model cited page {page_number} of {document_name}, but that document "
            f"has {_page_count(documents, document_name)} page(s)."
        )

    if not supporting_text:
        return False, (
            f"A value cited to {document_name} page {page_number} must quote the "
            "supporting line of text, but no quote was given."
        )

    if field_name in SUMMABLE_FIELDS and MULTI_QUOTE_SEPARATOR in supporting_text:
        quotes = [q.strip() for q in supporting_text.split(MULTI_QUOTE_SEPARATOR) if q.strip()]
        if len(quotes) > 1:
            return _validate_summed_quotes(value, document_name, quotes, documents, mask_identifiers)

    if normalize_whitespace(supporting_text).lower() not in normalize_whitespace(page_text).lower():
        return False, (
            f"The quoted supporting text does not appear on page {page_number} of "
            f"{document_name}. The quote was: {normalize_whitespace(supporting_text)[:160]!r}"
        )

    # The quote is genuine — now confirm the value really is inside that quote,
    # so a correct quote cannot be used to support an unrelated number.
    if field_name in NUMERIC_PIPELINE_FIELDS:
        if _digits_of(value) not in _digits_of(supporting_text):
            return False, (
                f"The value {value} does not appear in the quoted supporting text "
                f"{normalize_whitespace(supporting_text)[:160]!r}."
            )
    else:
        if _normalize_for_compare(str(value)) not in _normalize_for_compare(supporting_text):
            return False, (
                f"The value {value!r} does not appear in the quoted supporting text "
                f"{normalize_whitespace(supporting_text)[:160]!r}."
            )

    return True, f"Confirmed on page {page_number} of {document_name}."


# ----------------------------------------------------------------------
# Whole-response validation
# ----------------------------------------------------------------------

def _to_pipeline_number(field_name: str, value: float):
    """
    Present whole numbers as ints.

    The schema asks for floats (JSON Schema has one number type), but every
    amount and month count in this domain is a whole number, and the existing
    rules, reports and tests all compare against ints.
    """
    if field_name in NUMERIC_PIPELINE_FIELDS and isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def validate_extraction_response(raw_response: dict, documents: dict,
                                 mask_identifiers: bool = True) -> dict:
    """
    Validate one complete Gemini extraction reply.

    raw_response: the parsed JSON dict returned by gemini_client
    documents:    the real document inventory from document_reader

    Returns:
        {
          "fields": {field_name: <field dict in the project's standard shape>},
          "observed_discrepancies": [...],       # model observations, unconfirmed
          "model_reported_missing_fields": [...],
          "unreadable_or_ambiguous_sections": [...],
          "validation_issues": [{field, severity, note}, ...],
          "validation_summary": {verified_fields, rejected_fields, null_fields},
        }

    The field dicts use exactly the shape mock_extractor produces — plus two
    extra keys, `verified` and `verification_note` — so the existing
    completeness, eligibility, risk, evidence and reporting modules work
    unchanged.

    Raises AIResponseValidationError if the reply does not match the schema at
    all, because there is then nothing safe to salvage.
    """
    try:
        parsed = ExtractionResponse.model_validate(raw_response)
    except Exception as exc:  # pydantic.ValidationError and friends
        raise AIResponseValidationError(
            "The AI response did not match the required extraction schema and was "
            f"rejected without being used: {exc}"
        ) from exc

    fields = {}
    validation_issues = []
    verified_count = 0
    rejected_count = 0
    null_count = 0

    # The application-form fields are read from applicant_details.json here,
    # not by the model, then go through exactly the same checks below.
    raw_fields = read_applicant_form_fields(documents, mask_identifiers=mask_identifiers)
    for response_attribute, pipeline_name in RESPONSE_FIELD_TO_PIPELINE_FIELD.items():
        raw_fields[pipeline_name] = getattr(parsed, response_attribute).model_dump()

    for pipeline_name in ALL_PIPELINE_FIELDS:
        raw_field = raw_fields[pipeline_name]
        value = raw_field.get("value")

        if value is None:
            null_count += 1
            fields[pipeline_name] = _unavailable_field(
                raw_field.get("not_found_note")
                or "The model did not find this value in the provided documents."
            )
            continue

        # Layer 2: value plausibility (numbers only).
        if pipeline_name in NUMERIC_PIPELINE_FIELDS:
            problem = _validate_number_range(pipeline_name, value)
            if problem:
                rejected_count += 1
                note = f"Value rejected: {problem}."
                validation_issues.append(
                    {"field": pipeline_name, "severity": SEVERITY_BLOCKING, "note": note}
                )
                fields[pipeline_name] = _unavailable_field(note)
                continue

        # Layer 3: citation verification.
        verified, note = validate_citation(
            pipeline_name, raw_field, documents, mask_identifiers=mask_identifiers
        )
        if not verified:
            rejected_count += 1
            validation_issues.append(
                {"field": pipeline_name, "severity": SEVERITY_BLOCKING,
                 "note": f"Citation could not be verified: {note}"}
            )
            fields[pipeline_name] = _unavailable_field(
                f"Citation could not be verified: {note}"
            )
            continue

        verified_count += 1
        fields[pipeline_name] = {
            "value": _to_pipeline_number(pipeline_name, value),
            "available": True,
            "source_document": raw_field.get("source_document"),
            "page_number": raw_field.get("page_number"),
            "json_path": raw_field.get("json_path"),
            "supporting_text": (
                normalize_whitespace(raw_field["supporting_text"])
                if raw_field.get("supporting_text") else None
            ),
            "verified": True,
            "verification_note": note,
        }

    # Model observations are kept separate and are never promoted to findings
    # here. screening_service decides which, if any, this application can
    # independently confirm.
    observations = []
    for discrepancy in parsed.observed_discrepancies:
        record = discrepancy.model_dump()
        quote = record.get("supporting_text")
        if quote:
            quote_verified = _quote_exists_anywhere(quote, documents, mask_identifiers)
            record["quote_verified"] = quote_verified
            if not quote_verified:
                validation_issues.append({
                    "field": f"observation:{record['discrepancy_type']}",
                    "severity": SEVERITY_ADVISORY,
                    "note": "The quote supporting this observation was not found in any "
                            "provided document, so the observation is shown as unverified.",
                })
        else:
            record["quote_verified"] = False
        record["requires_human_verification"] = True
        observations.append(record)

    return {
        "fields": fields,
        "observed_discrepancies": observations,
        "model_reported_missing_fields": list(parsed.missing_mandatory_fields),
        "unreadable_or_ambiguous_sections": list(parsed.unreadable_or_ambiguous_sections),
        "validation_issues": validation_issues,
        "validation_summary": {
            "verified_fields": verified_count,
            "rejected_fields": rejected_count,
            "null_fields": null_count,
            "total_fields": len(ALL_PIPELINE_FIELDS),
        },
    }


def read_applicant_form_fields(documents: dict, mask_identifiers: bool = True) -> dict:
    """
    Read the application-form fields straight from applicant_details.json.

    Returns {pipeline field name: raw field} in the same shape a model reply
    has, so each one is then verified by validate_citation() exactly like an
    AI-extracted value. A field the form does not hold comes back with value
    None and a note saying why, which the pipeline reports as missing.
    """
    document = documents.get(APPLICANT_FORM_DOCUMENT) or {}
    available = document.get("status") == STATUS_AVAILABLE
    data = document.get("data") or {}

    raw_fields = {}
    for pipeline_name, json_path in APPLICANT_FORM_FIELDS.items():
        raw = {"value": None, "source_document": APPLICANT_FORM_DOCUMENT,
               "page_number": None, "json_path": json_path, "supporting_text": None}
        if not available:
            raw["not_found_note"] = f"{APPLICANT_FORM_DOCUMENT} is not available in this application."
            raw_fields[pipeline_name] = raw
            continue
        found, value = resolve_json_path(data, json_path)
        if not found or value is None or (isinstance(value, str) and not value.strip()):
            raw["not_found_note"] = f"{json_path} is not present in {APPLICANT_FORM_DOCUMENT}."
        elif pipeline_name in NUMERIC_PIPELINE_FIELDS:
            number = _as_number(value)
            if number is None:
                raw["not_found_note"] = (
                    f"{json_path} in {APPLICANT_FORM_DOCUMENT} holds {value!r}, which is not a number."
                )
            else:
                raw["value"] = number
        else:
            # The masked form, exactly as a model reading the masked file would return it.
            raw["value"] = mask_text(str(value)) if mask_identifiers else str(value)
        raw_fields[pipeline_name] = raw
    return raw_fields


def _as_number(value):
    """A number from a JSON value: 45000, 45000.0 or "45,000" -> float; anything else -> None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        cleaned = value.replace(",", "").strip()
        try:
            return float(cleaned)
        except ValueError:
            return None
    return None


def _unavailable_field(note: str) -> dict:
    """A field the pipeline must treat as missing, with the reason recorded."""
    return {
        "value": None,
        "available": False,
        "source_document": None,
        "page_number": None,
        "json_path": None,
        "supporting_text": None,
        "verified": False,
        "verification_note": note,
    }


def _quote_exists_anywhere(quote: str, documents: dict, mask_identifiers: bool) -> bool:
    """Check whether a quote appears in any available document (PDF page or JSON text)."""
    import json as json_module

    needle = _normalize_for_compare(quote)
    if not needle:
        return False

    for document in documents.values():
        if document.get("status") != STATUS_AVAILABLE:
            continue
        for page in document.get("pages", []):
            text = page.get("text") or ""
            if mask_identifiers:
                text = mask_text(text)
            if needle in _normalize_for_compare(text):
                return True
        if document.get("data") is not None:
            text = json_module.dumps(document["data"], indent=2)
            if mask_identifiers:
                text = mask_text(text)
            if needle in _normalize_for_compare(text):
                return True
    return False
