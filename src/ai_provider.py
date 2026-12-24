"""
ai_provider.py

Chooses which extraction engine runs, and refuses to run any of them
dishonestly.

This application has three execution modes. They are deliberately kept
separate and are never blended:

    MODE_LOCAL  "Local Rule-Based Mode"
        src/mock_extractor.py. Regular expressions, no network, no API key
        needed. This is the original Phase 1 behaviour and it still works
        exactly as it did.

    MODE_GEMINI "Gemini AI Mode"
        src/gemini_extractor.py. A real Google Gemini API request per
        application, with structured output, citation verification and token
        accounting. Requires GEMINI_API_KEY *and* explicit authorization to
        send documents to an external provider.

    MODE_CMA    "Claude Managed Agents — Access Pending"
        src/claude_agent.py. Not implemented, because no Anthropic API key or
        CMA access has been provided. Selecting it raises a clear error. It
        never simulates a session and never reports success.

Two rules this module exists to enforce:

  1. **No silent fallback.** If Gemini mode is selected and the request
     fails, the failure is raised. Local regex output is never returned and
     labelled as AI output. The mode recorded on a result is always the mode
     that actually produced it.

  2. **No un-authorized external calls.** Gemini mode requires
     ALLOW_EXTERNAL_AI=true (or the equivalent in-app authorization). Without
     it, the mode refuses to start rather than quietly reverting to local.
"""

import os

from dotenv import load_dotenv

load_dotenv()

MODE_LOCAL = "local"
MODE_GEMINI = "gemini"
MODE_CMA = "cma"
MODE_AGENT = "agent"

# Which engine the Streamlit frontend uses, from SCREENING_ENGINE:
#   workflow  the fixed, Python-ordered Gemini pipeline (the default)
#   agent     the Gemini function-calling agent (src/screening_agent.py)
ENGINE_WORKFLOW = "workflow"
ENGINE_AGENT = "agent"

# Accepted spellings for each mode, including the Phase 1 names ("mock",
# "live") so existing .env files and scripts keep working.
_MODE_ALIASES = {
    "mock": MODE_LOCAL,
    "local": MODE_LOCAL,
    "regex": MODE_LOCAL,
    "gemini": MODE_GEMINI,
    "ai": MODE_GEMINI,
    "google": MODE_GEMINI,
    "cma": MODE_CMA,
    "live": MODE_CMA,
    "claude": MODE_CMA,
    "agent": MODE_AGENT,
    "gemini_agent": MODE_AGENT,
    "gemini-agent": MODE_AGENT,
}

# The label shown in the UI, the CLI, the PDF and the JSON report. The result
# is stamped with the mode that genuinely produced it.
MODE_LABELS = {
    MODE_LOCAL: "Local / Rule-Based (Regex)",
    MODE_GEMINI: "Gemini AI (Google Gemini API)",
    MODE_CMA: "Claude Managed Agents — Access Pending",
    MODE_AGENT: "Gemini Agent (function calling)",
}

MODE_DESCRIPTIONS = {
    MODE_LOCAL: (
        "Deterministic regular-expression extraction. No external API call is "
        "made and no API key is needed. Works offline."
    ),
    MODE_GEMINI: (
        "Real Google Gemini API requests. The model reads the documents, returns "
        "structured JSON, and every value is verified against its cited source "
        "before the Python rule engine uses it."
    ),
    MODE_AGENT: (
        "A Gemini agent: the model decides which screening tool to call next, "
        "Python runs the tools and enforces every mandatory check, and the "
        "screening flag is still decided by the Python rule engine."
    ),
    MODE_CMA: (
        "Not available. No Anthropic API key or Claude Managed Agents access has "
        "been provided, so no agent, environment or session has ever been created "
        "or executed."
    ),
}


class UnknownModeError(ValueError):
    """APP_MODE (or a requested mode) is not one this application recognises."""


class ModeUnavailableError(RuntimeError):
    """The requested mode exists but cannot run right now, and will not be faked."""


def normalize_mode(mode: str | None) -> str:
    """Map any accepted spelling to one of MODE_LOCAL / MODE_GEMINI / MODE_CMA."""
    key = (mode or "").strip().lower()
    if not key:
        return MODE_LOCAL
    if key not in _MODE_ALIASES:
        raise UnknownModeError(
            f"Unknown mode '{mode}'. Expected one of: "
            f"local/mock, gemini, agent, cma/live."
        )
    return _MODE_ALIASES[key]


def get_configured_mode() -> str:
    """The mode from APP_MODE in the environment (.env), defaulting to local."""
    return normalize_mode(os.getenv("APP_MODE", "mock"))


def get_screening_engine(env: dict | None = None) -> str:
    """
    The engine the frontend screens with, from SCREENING_ENGINE.
    Anything other than "agent" means the fixed workflow, the default.
    """
    env = os.environ if env is None else env
    value = (env.get("SCREENING_ENGINE") or "").strip().lower()
    return ENGINE_AGENT if value == ENGINE_AGENT else ENGINE_WORKFLOW


def mode_label(mode: str) -> str:
    return MODE_LABELS[normalize_mode(mode)]


def describe_mode(mode: str) -> dict:
    """Everything the frontend needs to display one mode honestly."""
    from src import gemini_client

    normalized = normalize_mode(mode)
    info = {
        "mode": normalized,
        "label": MODE_LABELS[normalized],
        "description": MODE_DESCRIPTIONS[normalized],
        "uses_external_api": normalized in (MODE_GEMINI, MODE_AGENT),
        "available": True,
        "unavailable_reason": None,
    }

    if normalized == MODE_CMA:
        info["available"] = False
        info["unavailable_reason"] = (
            "Claude Managed Agents access has not been provided. This mode is a "
            "documented integration contract only — see docs/CMA_INTEGRATION.md."
        )
        return info

    if normalized in (MODE_GEMINI, MODE_AGENT):
        status = gemini_client.configuration_status()
        info["provider"] = "Google Gemini"
        info["model"] = status["model"]
        info["sdk"] = f"{status['sdk']} {status['sdk_version']}"
        info["api_key_configured"] = status["api_key_configured"]
        info["external_ai_allowed"] = status["external_ai_allowed"]
        reasons = []
        if not status["api_key_configured"]:
            reasons.append("GEMINI_API_KEY is not set in .env")
        if not status["external_ai_allowed"]:
            reasons.append(
                "external AI processing is not authorized (ALLOW_EXTERNAL_AI is not true)"
            )
        if status["sdk_version"] == "not installed":
            reasons.append("the google-genai SDK is not installed")
        if reasons:
            info["available"] = False
            info["unavailable_reason"] = f"{MODE_LABELS[normalized]} cannot start because " + "; ".join(reasons) + "."

    return info


def available_modes() -> list:
    """Describe all three modes, for the frontend's mode selector."""
    return [describe_mode(m) for m in (MODE_LOCAL, MODE_GEMINI, MODE_CMA)]


def ensure_mode_runnable(mode: str) -> str:
    """
    Normalise a mode and confirm it can actually run.

    Raises ModeUnavailableError with an actionable message rather than
    starting a run that would have to pretend.
    """
    normalized = normalize_mode(mode)
    info = describe_mode(normalized)
    if not info["available"]:
        raise ModeUnavailableError(info["unavailable_reason"])
    return normalized
