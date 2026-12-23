"""
masking.py

Basic sensitive-data masking for this demonstration project.

Bank account numbers and PAN/Aadhaar-like identifiers must never be shown in
full anywhere a screening result is displayed, printed or saved — the
frontend, the PDF summary, the JSON report, evidence excerpts, and log/error
messages all go through this module.

This is intentionally simple regex-based masking suitable for a first
version with fictional data only. Full security validation (encryption at
rest, access control, audit logging, etc.) is out of scope for Phase 1 and
is tracked in docs/PHASE_1_CHECKLIST.md.
"""

import re

# A run of 8 or more digits is treated as an account-like identifier.
# Amounts in this project (salaries, EMIs, loan amounts) stay below
# 1,000,000 (6 digits) so this does not accidentally mask money figures.
_ACCOUNT_NUMBER_PATTERN = re.compile(r"\b\d{8,}\b")

# PAN-like identifier: 5 letters, 4 digits, 1 letter (e.g. ABCDE1234F).
_PAN_PATTERN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")

# Aadhaar-like identifier written as three groups of four digits.
_AADHAAR_PATTERN = re.compile(r"\b\d{4}[ -]\d{4}[ -]\d{4}\b")


def mask_account_number(value) -> str:
    """Keep only the last 4 digits of a numeric identifier, e.g. 000000004521 -> XXXXXXXX4521."""
    if value is None:
        return value
    text = str(value)
    digits = re.sub(r"\D", "", text)
    if len(digits) <= 4:
        return text
    return "X" * (len(digits) - 4) + digits[-4:]


def _mask_aadhaar_match(match: re.Match) -> str:
    digits = re.sub(r"\D", "", match.group(0))
    return "XXXX XXXX " + digits[-4:]


def _mask_pan_match(match: re.Match) -> str:
    value = match.group(0)
    return "X" * 6 + value[-4:]


def mask_text(text: str) -> str:
    """Mask any account-number-like, PAN-like or Aadhaar-like sequence inside free text."""
    if not text or not isinstance(text, str):
        return text
    text = _AADHAAR_PATTERN.sub(_mask_aadhaar_match, text)
    text = _PAN_PATTERN.sub(_mask_pan_match, text)
    text = _ACCOUNT_NUMBER_PATTERN.sub(lambda m: mask_account_number(m.group(0)), text)
    return text


def mask_structure(value):
    """
    Recursively mask every string found inside a dict / list / plain value.
    Used as the final step before a screening result is returned, printed,
    or written to a report, so masking is applied consistently everywhere.
    """
    if isinstance(value, dict):
        return {key: mask_structure(item) for key, item in value.items()}
    if isinstance(value, list):
        return [mask_structure(item) for item in value]
    if isinstance(value, str):
        return mask_text(value)
    return value
