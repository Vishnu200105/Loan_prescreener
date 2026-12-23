"""Tests for src/masking.py — the security requirements around sensitive data."""

from src import masking


def test_mask_account_number_keeps_last_four_digits():
    assert masking.mask_account_number("000000004521") == "XXXXXXXX4521"


def test_mask_account_number_short_value_unchanged():
    assert masking.mask_account_number("4521") == "4521"


def test_mask_account_number_none_passthrough():
    assert masking.mask_account_number(None) is None


def test_mask_text_masks_account_number_in_sentence():
    text = "Account Number: 000000004521 was verified."
    masked = masking.mask_text(text)
    assert "000000004521" not in masked
    assert "XXXXXXXX4521" in masked


def test_mask_text_does_not_touch_small_amounts():
    text = "Net Salary: INR 45000"
    assert masking.mask_text(text) == text


def test_mask_text_masks_pan_like_identifier():
    text = "PAN: ABCDE1234F on file."
    masked = masking.mask_text(text)
    assert "ABCDE1234F" not in masked
    assert masked.endswith("234F on file.") or "234F" in masked


def test_mask_text_masks_aadhaar_like_identifier():
    text = "Aadhaar: 1234 5678 9012 provided."
    masked = masking.mask_text(text)
    assert "1234 5678 9012" not in masked
    assert "9012" in masked


def test_mask_structure_recurses_through_dict_and_list():
    data = {
        "account_number": "000000004521",
        "notes": ["Account Number: 000000004521 confirmed"],
        "page_number": 1,
        "amount": 45000,
    }
    masked = masking.mask_structure(data)
    assert masked["account_number"] == "XXXXXXXX4521"
    assert "000000004521" not in masked["notes"][0]
    assert masked["page_number"] == 1  # integers are left alone
    assert masked["amount"] == 45000


def test_full_account_number_never_appears_in_screening_result():
    from pathlib import Path
    from src import screening_service

    result = screening_service.screen_application(
        Path(__file__).resolve().parent.parent / "data" / "application_001"
    )
    import json

    serialized = json.dumps(result, default=str)
    assert "000000010001" not in serialized  # the real, unmasked account number
    assert "XXXXXXXX0001" in serialized


def test_api_key_never_appears_in_screening_result(monkeypatch):
    from pathlib import Path
    from src import screening_service

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-secret-value")
    result = screening_service.screen_application(
        Path(__file__).resolve().parent.parent / "data" / "application_001"
    )
    import json

    serialized = json.dumps(result, default=str)
    assert "sk-ant-test-secret-value" not in serialized


# ----------------------------------------------------------------------
# Masking in Gemini (AI) mode
# ----------------------------------------------------------------------

def test_account_numbers_are_masked_before_being_sent_to_the_ai_provider():
    """
    The strongest privacy guarantee in Gemini mode: identifiers are masked
    in Python BEFORE the text leaves this machine, not merely masked in the
    result afterwards.
    """
    from pathlib import Path

    from src import document_reader, prompt_builder, screening_service

    data_dir = Path(__file__).resolve().parent.parent / "data"
    documents = document_reader.read_application_documents(data_dir / "application_001")
    prompt = prompt_builder.build_extraction_prompt(documents, screening_service.load_rules())

    # The real account number is in the source documents...
    assert "000000010001" in documents["bank_statement.pdf"]["pages"][0]["text"]
    # ...but never in what gets transmitted.
    assert "000000010001" not in prompt
    assert "XXXXXXXX0001" in prompt


def test_the_gemini_api_key_is_never_written_into_a_prompt(monkeypatch):
    from pathlib import Path

    from src import document_reader, prompt_builder, screening_service

    monkeypatch.setenv("GEMINI_API_KEY", "FAKE-TEST-KEY-not-a-real-credential")
    data_dir = Path(__file__).resolve().parent.parent / "data"
    documents = document_reader.read_application_documents(data_dir / "application_001")
    prompt = prompt_builder.build_extraction_prompt(documents, screening_service.load_rules())
    system = prompt_builder.load_extraction_system_instructions()

    assert "FAKE-TEST-KEY-not-a-real-credential" not in prompt
    assert "FAKE-TEST-KEY-not-a-real-credential" not in system
