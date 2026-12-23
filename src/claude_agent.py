"""
claude_agent.py

PLACEHOLDER for the future Claude Managed Agents (CMA) extraction
integration. No Anthropic API key or CMA access is available in this
environment yet, so this module intentionally does not call any API.

Nothing here changed when Google Gemini support was added. Gemini is an
ALTERNATIVE large-language-model integration, built because CMA access was
not available — it does not satisfy, replace or partially satisfy the
CMA-specific requirement. The two are separate providers:

    src/gemini_extractor.py  — a real, working LLM integration (Google Gemini)
    src/claude_agent.py      — the CMA contract, still pending access

What this module is NOT allowed to do (per project requirements):
  - It must not invent Anthropic SDK methods or CMA API endpoints.
  - It must not make any external network call.
  - It must not claim to have created an agent, an environment, or a
    session, or to have executed one.
  - It must not silently fall back to the local mock extractor, or to Gemini.

What this module IS for:
  - Documenting the integration contract so that, once CMA access exists,
    a real implementation can replace extract_application_fields() below
    without any other module (completeness_checker, eligibility_checker,
    risk_checker, summary_generator, app.py, main.py) needing to change.
  - Making CMA mode fail loudly and clearly, instead of pretending to work,
    until that real implementation exists.

See docs/CMA_INTEGRATION.md for the full explanation of what an agent, an
environment, a session and a skill are, and how this integration is
intended to work once Claude Managed Agents access is granted.
"""

import os


class ClaudeManagedAgentsNotAvailableError(RuntimeError):
    """Raised when CMA mode is selected before CMA integration exists."""


def get_app_mode() -> str:
    """
    Read APP_MODE from the environment (set via .env), defaulting to 'mock'.

    Kept for backward compatibility with Phase 1 code and documentation.
    New code should use src.ai_provider.get_configured_mode(), which
    understands all three modes.
    """
    mode = os.getenv("APP_MODE", "mock")
    return (mode or "mock").strip().lower()


def extract_application_fields(documents: dict) -> dict:
    """
    Integration contract (not yet implemented):

    Input:
        documents — the exact same structure that
        document_reader.read_application_documents() produces: a dict keyed
        by canonical file name ("applicant_details.json", "salary_slip.pdf",
        "bank_statement.pdf"), each value carrying a read status and either
        parsed JSON data or per-page PDF text.

    Required output (once implemented):
        A flat dict of field_name -> field dict, using exactly the shape
        documented in mock_extractor.EXTRACTION_FIELD_SHAPE:
        {"value", "available", "source_document", "page_number",
         "json_path", "supporting_text"}.
        src/gemini_extractor.py already returns exactly this shape (plus the
        two optional keys "verified" and "verification_note"), which proves
        the contract works for a real LLM provider and is what a future CMA
        implementation should target.

    Today, this function only raises a clear, actionable error — it never
    silently substitutes mock or Gemini data for a CMA result.
    """
    raise ClaudeManagedAgentsNotAvailableError(
        "Claude Managed Agents mode was selected, but CMA integration has not been "
        "implemented yet (no Anthropic API key or CMA access is configured in this "
        "environment). No agent, environment or session has been created or executed. "
        "Use APP_MODE=mock for the local rule-based extractor, or APP_MODE=gemini for "
        "the Google Gemini integration (which is a different provider and does NOT "
        "satisfy the CMA requirement). See docs/CMA_INTEGRATION.md for what remains "
        "to be built before this mode can work."
    )


def get_extraction_function():
    """
    Factory that picks the active extractor based on APP_MODE.

    Retained for backward compatibility with Phase 1. It only understands the
    two original modes; src.screening_service now routes through
    src.ai_provider instead, which also knows about Gemini mode.
    """
    from src import mock_extractor  # local import avoids a circular import

    mode = get_app_mode()
    if mode in ("mock", "local"):
        return mock_extractor.extract_application_fields
    if mode in ("live", "cma", "claude"):
        return extract_application_fields
    raise ValueError(
        f"Unknown APP_MODE '{mode}' for this legacy factory. Expected 'mock' or 'live'. "
        "Gemini mode is routed through src.ai_provider / src.screening_service instead."
    )
