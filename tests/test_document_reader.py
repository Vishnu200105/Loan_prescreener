"""Tests for src/document_reader.py: JSON and PDF reading, and every error case."""

from pathlib import Path

from pypdf import PdfWriter
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

from src import document_reader as dr

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def test_read_json_missing_file(tmp_path):
    result = dr.read_json_document(tmp_path / "does_not_exist.json")
    assert result["status"] == dr.STATUS_MISSING
    assert result["data"] is None


def test_read_json_valid_file():
    result = dr.read_json_document(DATA_DIR / "application_001" / "applicant_details.json")
    assert result["status"] == dr.STATUS_AVAILABLE
    assert result["data"]["application_id"] == "APP001"


def test_read_json_empty_file(tmp_path):
    path = tmp_path / "empty.json"
    path.write_text("", encoding="utf-8")
    result = dr.read_json_document(path)
    assert result["status"] == dr.STATUS_UNREADABLE


def test_read_json_malformed(tmp_path):
    path = tmp_path / "malformed.json"
    path.write_text("{not valid json", encoding="utf-8")
    result = dr.read_json_document(path)
    assert result["status"] == dr.STATUS_UNREADABLE
    assert "not valid JSON" in result["error"]


def test_read_json_not_an_object(tmp_path):
    path = tmp_path / "list.json"
    path.write_text("[1, 2, 3]", encoding="utf-8")
    result = dr.read_json_document(path)
    assert result["status"] == dr.STATUS_UNREADABLE


def test_read_pdf_missing_file(tmp_path):
    result = dr.read_pdf_document(tmp_path / "does_not_exist.pdf")
    assert result["status"] == dr.STATUS_MISSING


def test_read_pdf_valid_file_preserves_page_numbers():
    result = dr.read_pdf_document(DATA_DIR / "application_001" / "salary_slip.pdf")
    assert result["status"] == dr.STATUS_AVAILABLE
    assert len(result["pages"]) == 1
    assert result["pages"][0]["page_number"] == 1
    assert result["pages"][0]["document"] == "salary_slip.pdf"
    assert "Net Salary" in result["pages"][0]["text"]


def test_read_pdf_empty_file(tmp_path):
    path = tmp_path / "empty.pdf"
    path.write_bytes(b"")
    result = dr.read_pdf_document(path)
    assert result["status"] == dr.STATUS_UNREADABLE


def test_read_pdf_corrupted_file(tmp_path):
    path = tmp_path / "corrupted.pdf"
    path.write_bytes(b"this is not a real pdf file" * 5)
    result = dr.read_pdf_document(path)
    assert result["status"] == dr.STATUS_UNREADABLE


def test_read_pdf_scanned_image_only(tmp_path):
    # A page with no text drawn on it stands in for a scanned, image-only PDF:
    # pypdf extracts no text from it either way.
    path = tmp_path / "scanned.pdf"
    pdf_canvas = canvas.Canvas(str(path), pagesize=letter)
    pdf_canvas.showPage()
    pdf_canvas.save()

    result = dr.read_pdf_document(path)
    assert result["status"] == dr.STATUS_SCANNED_UNSUPPORTED
    assert "OCR" in result["error"]


def test_read_pdf_password_protected(tmp_path):
    source_path = DATA_DIR / "application_001" / "salary_slip.pdf"
    encrypted_path = tmp_path / "encrypted.pdf"

    writer = PdfWriter()
    writer.append(str(source_path))
    writer.encrypt(user_password="secret", owner_password="secret")
    with open(encrypted_path, "wb") as handle:
        writer.write(handle)

    result = dr.read_pdf_document(encrypted_path)
    assert result["status"] == dr.STATUS_PASSWORD_PROTECTED


def test_read_document_unsupported_format(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("hello", encoding="utf-8")
    result = dr.read_document(path)
    assert result["status"] == dr.STATUS_UNSUPPORTED_FORMAT


def test_read_application_documents_reports_missing_file():
    documents = dr.read_application_documents(DATA_DIR / "application_006")
    assert documents["applicant_details.json"]["status"] == dr.STATUS_AVAILABLE
    assert documents["salary_slip.pdf"]["status"] == dr.STATUS_AVAILABLE
    assert documents["bank_statement.pdf"]["status"] == dr.STATUS_MISSING
