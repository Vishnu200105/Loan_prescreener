"""
document_reader.py

Reads the raw documents that make up a loan application: one JSON file
(applicant_details.json) and two PDF files (salary_slip.pdf,
bank_statement.pdf).

This module only READS files and reports their raw content and status. It
does not interpret business meaning (that is mock_extractor.py's job) and it
does not evaluate eligibility (eligibility_checker.py's job). Keeping this
module single-purpose makes it easy to reuse, test and later swap the PDF
text with OCR or Claude Managed Agents output without touching the rest of
the application.
"""

import json
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PdfReadError, FileNotDecryptedError

# Statuses a document can be reported in. Centralised here so every caller
# compares against the same strings instead of re-typing them.
STATUS_AVAILABLE = "available"
STATUS_MISSING = "missing"
STATUS_UNREADABLE = "unreadable"
STATUS_PASSWORD_PROTECTED = "password_protected"
STATUS_SCANNED_UNSUPPORTED = "scanned_unsupported"
STATUS_UNSUPPORTED_FORMAT = "unsupported_format"


def read_json_document(path: Path) -> dict:
    """
    Read a JSON document (normally applicant_details.json).

    Returns a dict with:
        document: the file name
        path:     the full path it was read from (used by Gemini mode when
                  native PDF input is explicitly enabled)
        status:   one of STATUS_AVAILABLE / STATUS_MISSING / STATUS_UNREADABLE
        error:    None, or a human-readable explanation of what went wrong
        data:     the parsed JSON (a dict) if status is STATUS_AVAILABLE, else None
    """
    path = Path(path)
    result = {"document": path.name, "path": str(path), "status": None, "error": None, "data": None}

    if not path.exists():
        result["status"] = STATUS_MISSING
        result["error"] = f"{path.name} was not found in the application folder."
        return result

    if path.stat().st_size == 0:
        result["status"] = STATUS_UNREADABLE
        result["error"] = f"{path.name} is empty."
        return result

    try:
        raw_text = path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        result["status"] = STATUS_UNREADABLE
        result["error"] = f"{path.name} is not valid JSON: {exc}"
        return result
    except OSError as exc:
        result["status"] = STATUS_UNREADABLE
        result["error"] = f"{path.name} could not be read: {exc}"
        return result

    if not isinstance(data, dict):
        result["status"] = STATUS_UNREADABLE
        result["error"] = f"{path.name} does not contain a JSON object."
        return result

    result["status"] = STATUS_AVAILABLE
    result["data"] = data
    return result


def read_pdf_document(path: Path) -> dict:
    """
    Read a PDF document (salary_slip.pdf or bank_statement.pdf) page by page.

    Returns a dict with:
        document: the file name
        path:     the full path it was read from
        status:   one of STATUS_AVAILABLE / STATUS_MISSING / STATUS_UNREADABLE /
                   STATUS_PASSWORD_PROTECTED / STATUS_SCANNED_UNSUPPORTED
        error:    None, or a human-readable explanation of what went wrong
        pages:    a list of {"document", "page_number", "text"} dicts,
                  one per page, preserving the original page numbers (from 1)
    """
    path = Path(path)
    result = {"document": path.name, "path": str(path), "status": None, "error": None, "pages": []}

    if not path.exists():
        result["status"] = STATUS_MISSING
        result["error"] = f"{path.name} was not found in the application folder."
        return result

    if path.stat().st_size == 0:
        result["status"] = STATUS_UNREADABLE
        result["error"] = f"{path.name} is empty."
        return result

    try:
        reader = PdfReader(str(path))
    except FileNotDecryptedError:
        result["status"] = STATUS_PASSWORD_PROTECTED
        result["error"] = f"{path.name} is password protected and cannot be opened."
        return result
    except PdfReadError as exc:
        result["status"] = STATUS_UNREADABLE
        result["error"] = f"{path.name} could not be parsed as a PDF: {exc}"
        return result
    except OSError as exc:
        result["status"] = STATUS_UNREADABLE
        result["error"] = f"{path.name} could not be read: {exc}"
        return result

    if getattr(reader, "is_encrypted", False):
        result["status"] = STATUS_PASSWORD_PROTECTED
        result["error"] = f"{path.name} is password protected and cannot be opened."
        return result

    pages = []
    try:
        for page_number, page in enumerate(reader.pages, start=1):
            text = page.extract_text() or ""
            pages.append(
                {
                    "document": path.name,
                    "page_number": page_number,
                    "text": text,
                }
            )
    except (PdfReadError, FileNotDecryptedError) as exc:
        result["status"] = STATUS_UNREADABLE
        result["error"] = f"{path.name} could not be parsed as a PDF: {exc}"
        return result

    if not pages:
        result["status"] = STATUS_UNREADABLE
        result["error"] = f"{path.name} contains no pages."
        return result

    combined_text = "".join(page["text"] for page in pages).strip()
    if not combined_text:
        # No extractable text usually means the PDF is a scanned image.
        # We are explicit that OCR has not been performed, rather than
        # pretending the document was read successfully.
        result["status"] = STATUS_SCANNED_UNSUPPORTED
        result["error"] = (
            f"{path.name} contains no extractable text. It may be a scanned "
            "image-only PDF. OCR is not available in Local / Mock mode — this "
            "document requires manual review."
        )
        result["pages"] = pages
        return result

    result["status"] = STATUS_AVAILABLE
    result["pages"] = pages
    return result


def read_document(path: Path) -> dict:
    """
    Convenience dispatcher: reads a .json file with read_json_document and a
    .pdf file with read_pdf_document. Any other extension is reported as
    STATUS_UNSUPPORTED_FORMAT instead of being guessed at.
    """
    path = Path(path)
    suffix = path.suffix.lower()

    if suffix == ".json":
        return read_json_document(path)
    if suffix == ".pdf":
        return read_pdf_document(path)

    return {
        "document": path.name,
        "path": str(path),
        "status": STATUS_UNSUPPORTED_FORMAT,
        "error": f"{path.name} has an unsupported file format ({suffix or 'no extension'}).",
        "data": None,
        "pages": [],
    }


def read_application_documents(application_dir: Path) -> dict:
    """
    Read the three standard documents of one application folder.

    application_dir is expected to contain (some of):
        applicant_details.json
        salary_slip.pdf
        bank_statement.pdf

    Returns a dict keyed by the canonical file name, each value being the
    result of read_document() for that file.
    """
    application_dir = Path(application_dir)
    file_names = ["applicant_details.json", "salary_slip.pdf", "bank_statement.pdf"]
    return {name: read_document(application_dir / name) for name in file_names}
