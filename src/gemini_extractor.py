"""
gemini_extractor.py

The AI-powered replacement for src/mock_extractor.py.

Same input, same output shape, completely different mechanism:

    mock_extractor   — regular expressions written for one known PDF layout.
    gemini_extractor — the documents are read by a large language model that
                       interprets their meaning, then every value it returns
                       is verified against the source text before use.

The pipeline for one application:

    1. prompt_builder  builds the system instructions, the skill context, the
                       live policy thresholds and the page-aware document text
    2. gemini_client   sends ONE structured-output request
    3. ai_validator    re-checks the reply: schema, value ranges, citations
    4. this module     returns fields in the project's standard shape, plus an
                       `ai_metadata` record of what actually happened

Design rules this module follows:

  * **One API request per application.** Free-tier quotas are small, so the
    whole extraction is a single call rather than one call per field.
  * **No silent fallback.** If the request or the validation fails, the error
    is raised. The application never quietly substitutes regex output and
    labels it AI-generated.
  * **No regex on financial values.** In Gemini mode the amounts come from the
    model's reading of the document, not from a pattern match. The only
    pattern matching left is in the *verification* step, which checks the
    model's quote against the page — the opposite direction.
"""

import time

from src import prompt_builder
from src.ai_validator import AIResponseValidationError, validate_extraction_response
from src.document_reader import STATUS_AVAILABLE
from src.gemini_client import GeminiClient, GeminiRequestError, native_pdf_allowed
from src.response_schema import EXTRACTION_JSON_SCHEMA

PURPOSE = "document_extraction"


class GeminiExtractionError(RuntimeError):
    """Gemini extraction could not be completed for this application."""


def _native_pdf_parts(documents: dict, client: GeminiClient) -> list:
    """
    Build inline PDF parts for native document processing.

    Only used when GEMINI_SEND_NATIVE_PDF=true. Inline bytes are used rather
    than the Files API, so nothing is stored in Google's cloud file storage
    and there is no upload to delete afterwards. Note the honest trade-off:
    raw PDF bytes cannot be account-masked the way extracted text can, which
    is why this path is off by default and is documented as being for verified
    fictional documents only.
    """
    parts = []
    for file_name, document in documents.items():
        if not file_name.endswith(".pdf") or document.get("status") != STATUS_AVAILABLE:
            continue
        path = document.get("path")
        if not path:
            continue
        try:
            data = open(path, "rb").read()
        except OSError:
            continue
        parts.append(
            client.types.Part.from_bytes(data=data, mime_type="application/pdf")
        )
    return parts


def extract_with_gemini(documents: dict, rules: dict,
                        client: GeminiClient | None = None) -> dict:
    """
    Run AI extraction for one application.

    documents: output of document_reader.read_application_documents()
    rules:     the parsed config/eligibility_rules.json
    client:    an existing GeminiClient to reuse (so the summary request shares
               the same usage tracker); a new one is created if omitted

    Returns:
        {
          "fields": {...},                      # standard field dicts
          "ai_metadata": {...},                 # provider, model, usage, validation
          "observed_discrepancies": [...],      # unverified model observations
          "model_reported_missing_fields": [...],
          "unreadable_or_ambiguous_sections": [...],
          "validation_issues": [...],
        }

    Raises GeminiExtractionError on any failure. Never returns regex output.
    """
    client = client or GeminiClient()
    send_native_pdf = native_pdf_allowed()
    # Account numbers are masked before transmission in text mode. In native
    # PDF mode the raw file bytes go as-is, so citations are verified against
    # the unmasked page text to stay consistent with what the model saw.
    mask_identifiers = not send_native_pdf

    # Bookmark the shared usage log, so the figures reported for THIS
    # application cover only its own requests even when one client is reused
    # across a whole batch.
    usage_mark = client.usage.mark()

    started = time.monotonic()
    prompt = prompt_builder.build_extraction_prompt(
        documents, rules, mask_identifiers=mask_identifiers
    )
    system_instructions = prompt_builder.load_extraction_system_instructions()
    extra_parts = _native_pdf_parts(documents, client) if send_native_pdf else None

    try:
        api_result = client.generate_structured(
            purpose=PURPOSE,
            system_instructions=system_instructions,
            prompt=prompt,
            json_schema=EXTRACTION_JSON_SCHEMA,
            extra_parts=extra_parts,
        )
    except GeminiRequestError as exc:
        raise GeminiExtractionError(str(exc)) from exc

    try:
        validated = validate_extraction_response(
            api_result["data"], documents, mask_identifiers=mask_identifiers
        )
    except AIResponseValidationError as exc:
        raise GeminiExtractionError(str(exc)) from exc

    total_duration = time.monotonic() - started

    ai_metadata = {
        "provider": "Google Gemini",
        "model_configured": client.model,
        "model_responded": api_result["model"],
        "sdk": "google-genai",
        "extraction_method": (
            "Native PDF input (inline bytes)" if send_native_pdf
            else "Page-aware text extracted with pypdf"
        ),
        "identifiers_masked_before_transmission": mask_identifiers,
        "prompt_version": prompt_builder.PROMPT_VERSION,
        "prompt_characters": len(prompt),
        "api_duration_seconds": round(api_result["duration_seconds"], 3),
        "total_duration_seconds": round(total_duration, 3),
        "usage": client.usage.to_dict(since=usage_mark),
        "usage_mark": usage_mark,
        "validation_summary": validated["validation_summary"],
        "response_validated": True,
    }

    return {
        "fields": validated["fields"],
        "ai_metadata": ai_metadata,
        "observed_discrepancies": validated["observed_discrepancies"],
        "model_reported_missing_fields": validated["model_reported_missing_fields"],
        "unreadable_or_ambiguous_sections": validated["unreadable_or_ambiguous_sections"],
        "validation_issues": validated["validation_issues"],
    }


def extract_application_fields(documents: dict, rules: dict,
                               client: GeminiClient | None = None) -> dict:
    """
    Field-only entry point, matching mock_extractor.extract_application_fields()
    for code (and tests) that only want the fields.
    """
    return extract_with_gemini(documents, rules, client=client)["fields"]
