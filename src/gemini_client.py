"""
gemini_client.py

The only module in this project that makes a network call to Google Gemini.

Everything to do with talking to the provider lives here: reading credentials
from the environment, building the SDK client, checking that the configured
model really exists, sending a structured-output request, retrying transient
failures, and recording the token usage the API reports back.

Verified against google-genai 3.9.0 and the official Gemini API docs
(https://aistudio.google.com/docs/structured-output, generateContent variant).
The SDK surface used here is:

    from google import genai
    from google.genai import types, errors
    client = genai.Client(api_key=...)
    client.models.get(model=...)                      # model availability
    client.models.generate_content(model=, contents=, config=)
    config = types.GenerateContentConfig(
        system_instruction=..., response_mime_type="application/json",
        response_json_schema=<a JSON Schema dict>, ...)
    response.text                                      # the JSON string
    response.usage_metadata.prompt_token_count / .candidates_token_count
                           / .thoughts_token_count / .total_token_count

Security rules enforced here:
    - The API key is only ever read from the environment (python-dotenv loads
      the local .env). It is never hardcoded, never printed, never logged,
      never put in an exception message, and never returned to the frontend.
    - _safe_error_message() strips any accidental occurrence of the key out
      of provider error text before that text is shown anywhere.
"""

import json
import os
import socket
import time
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Model preferred by this project. Confirmed present and free-tier on the
# Gemini API models/pricing pages as of December 2026. Overridable with
# GEMINI_MODEL in .env, so no paid model is ever selected silently.
DEFAULT_MODEL = "gemini-3.5-flash-lite"

# Request settings. Temperature 0 because extraction must be as repeatable as
# the provider allows — this is not a creative task.
EXTRACTION_TEMPERATURE = 0.0
SUMMARY_TEMPERATURE = 0.2
MAX_OUTPUT_TOKENS = 4096
# The agent orchestrator only picks tools and writes one closing sentence, so
# its replies are small; a low cap keeps a runaway reply cheap.
AGENT_TEMPERATURE = 0.0
AGENT_MAX_OUTPUT_TOKENS = 1024
REQUEST_TIMEOUT_MS = 90_000  # google-genai expects milliseconds.

# Retry policy for transient failures only. Kept small on purpose: the free
# tier has a low requests-per-minute allowance, and hammering it makes 429s
# worse, not better.
MAX_RETRY_ATTEMPTS = 2
RETRY_BACKOFF_SECONDS = [2.0, 5.0]
RETRYABLE_HTTP_CODES = {429, 500, 502, 503, 504}


class GeminiConfigurationError(RuntimeError):
    """The API key or model is not configured, or external AI is not authorized."""


class GeminiRequestError(RuntimeError):
    """A Gemini request failed after all permitted attempts."""


# ----------------------------------------------------------------------
# Usage tracking
# ----------------------------------------------------------------------

@dataclass
class ApiCallRecord:
    """What actually happened on one HTTP request to the provider."""

    purpose: str                    # "document_extraction" | "credit_summary" | "connection_test"
    model: str
    status: str                     # "success" | "failed"
    attempt_number: int             # 1 = first try, 2+ = a retry
    is_retry: bool
    duration_seconds: float
    input_tokens: int | None = None
    output_tokens: int | None = None
    thinking_tokens: int | None = None
    total_tokens: int | None = None
    error: str | None = None


@dataclass
class UsageTracker:
    """
    Accumulates the real usage metadata the provider returned.

    Nothing here is estimated. If the API did not report a token count, the
    value stays None and the frontend shows "not reported" rather than a
    made-up number. Billing cost is deliberately never computed: this project
    cannot verify from the API whether a request was billed on the free tier,
    so it reports cost as unverified instead of claiming zero.
    """

    calls: list = field(default_factory=list)

    def record(self, record: ApiCallRecord) -> None:
        self.calls.append(record)

    def mark(self) -> int:
        """
        A bookmark into the call log.

        One client is shared across a whole run so the run total is correct,
        but each application must still be able to report ITS OWN usage. The
        caller takes a mark before an application starts and passes it back as
        `since`, which is what keeps a batch run from showing every
        application the cumulative total.
        """
        return len(self.calls)

    def _calls_since(self, since: int = 0) -> list:
        return self.calls[since:]

    @property
    def model_calls(self) -> list:
        """First-attempt calls — i.e. distinct model requests, excluding retries."""
        return [c for c in self.calls if not c.is_retry]

    @property
    def retries(self) -> list:
        return [c for c in self.calls if c.is_retry]

    def _sum(self, attribute: str, calls: list | None = None) -> int | None:
        calls = self.calls if calls is None else calls
        values = [getattr(c, attribute) for c in calls if getattr(c, attribute) is not None]
        return sum(values) if values else None

    def to_dict(self, since: int = 0) -> dict:
        """
        Report usage. With `since`, report only the calls made after that mark —
        one application's own usage rather than the whole run's.
        """
        calls = self._calls_since(since)
        return {
            "api_requests_total": len(calls),
            "model_calls": len([c for c in calls if not c.is_retry]),
            "retries": len([c for c in calls if c.is_retry]),
            "successful_requests": len([c for c in calls if c.status == "success"]),
            "failed_requests": len([c for c in calls if c.status == "failed"]),
            "input_tokens": self._sum("input_tokens", calls),
            "output_tokens": self._sum("output_tokens", calls),
            "thinking_tokens": self._sum("thinking_tokens", calls),
            "total_tokens": self._sum("total_tokens", calls),
            "total_duration_seconds": round(sum(c.duration_seconds for c in calls), 3),
            "billing_cost": "Not verified — this application cannot confirm from the API "
                            "whether these requests were billed on the free tier. Check your "
                            "Google AI Studio usage page for actual billing.",
            "requests": [
                {
                    "purpose": c.purpose,
                    "model": c.model,
                    "status": c.status,
                    "attempt": c.attempt_number,
                    "is_retry": c.is_retry,
                    "duration_seconds": round(c.duration_seconds, 3),
                    "input_tokens": c.input_tokens,
                    "output_tokens": c.output_tokens,
                    "thinking_tokens": c.thinking_tokens,
                    "total_tokens": c.total_tokens,
                    "error": c.error,
                }
                for c in calls
            ],
        }


# ----------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------

def get_api_key() -> str | None:
    """Read GEMINI_API_KEY from the environment. Never returns a default."""
    key = os.getenv("GEMINI_API_KEY")
    return key.strip() if key and key.strip() else None


def get_model_name() -> str:
    """Read GEMINI_MODEL from the environment, falling back to the project default."""
    model = os.getenv("GEMINI_MODEL")
    return model.strip() if model and model.strip() else DEFAULT_MODEL


def external_ai_allowed() -> bool:
    """
    ALLOW_EXTERNAL_AI must be explicitly 'true' before this application sends
    anything to an external AI provider. Default is false: the user has to
    authorize external processing of the fictional documents.
    """
    return (os.getenv("ALLOW_EXTERNAL_AI", "false") or "").strip().lower() == "true"


def native_pdf_allowed() -> bool:
    """
    GEMINI_SEND_NATIVE_PDF gates sending raw PDF bytes instead of
    pypdf-extracted text. Default false, because text mode keeps account
    numbers masked before transmission and makes citations exactly checkable.
    """
    return (os.getenv("GEMINI_SEND_NATIVE_PDF", "false") or "").strip().lower() == "true"


def configuration_status() -> dict:
    """
    A credential-free description of how Gemini mode is configured, safe to
    display in the frontend. Reports only WHETHER a key exists and its
    length — never any part of the key itself.
    """
    key = get_api_key()
    return {
        "api_key_configured": key is not None,
        "api_key_length": len(key) if key else 0,
        "model": get_model_name(),
        "external_ai_allowed": external_ai_allowed(),
        "native_pdf_allowed": native_pdf_allowed(),
        "sdk": "google-genai",
        "sdk_version": _sdk_version(),
    }


def _sdk_version() -> str:
    try:
        import google.genai as genai_module

        return getattr(genai_module, "__version__", "unknown")
    except ImportError:
        return "not installed"


def _is_invalid_api_key_error(exc: BaseException) -> bool:
    """
    Detect an invalid-API-key response regardless of the HTTP status it arrives on.

    This matters because the Gemini API returns HTTP **400 INVALID_ARGUMENT**
    with reason API_KEY_INVALID for a bad key — not the 401/403 you would
    expect. Without this check a bad key gets reported as a bad model name,
    sending the user to fix the wrong setting.
    """
    text = str(exc)
    return "API_KEY_INVALID" in text or "API key not valid" in text


def _is_network_error(exc: Exception) -> bool:
    """
    True when the request never reached Google at all.

    DNS failures, dropped connections and TLS errors arrive as ordinary
    OSError/socket errors rather than API errors, and they say nothing about
    the model name or the API key. Reporting them as "could not verify the
    model" sends the user to fix the wrong setting -- the same mistake this
    project already made once with API_KEY_INVALID.
    """
    if isinstance(exc, (socket.gaierror, socket.timeout, ConnectionError, TimeoutError)):
        return True
    text = str(exc).lower()
    return any(marker in text for marker in (
        "getaddrinfo failed",
        "failed to establish a new connection",
        "name or service not known",
        "temporary failure in name resolution",
        "connection aborted",
        "connection reset",
        "connection refused",
        "max retries exceeded",
        "ssl",
    ))


NETWORK_ERROR_ADVICE = (
    "Could not reach the Gemini API at all, so neither the API key nor the "
    "model name was checked. This is a network/DNS problem on this machine, "
    "not a configuration problem: check your internet connection, VPN or "
    "proxy and try again. Underlying error: "
)


def _safe_error_message(exc: BaseException) -> str:
    """
    Turn a provider exception into text that is safe to show a user: no API
    key, and no megabytes of raw response body.
    """
    message = str(exc)
    key = get_api_key()
    if key:
        message = message.replace(key, "<redacted>")
    if len(message) > 600:
        message = message[:600] + " ...(truncated)"
    return message


# ----------------------------------------------------------------------
# Client
# ----------------------------------------------------------------------

class GeminiClient:
    """
    A thin, reusable wrapper around google-genai.

    One instance is created per screening run and shared by the extractor and
    the summary generator, so both contribute to the same UsageTracker and the
    frontend can report total usage for the run.
    """

    def __init__(self, api_key: str | None = None, model: str | None = None,
                 require_authorization: bool = True, usage: UsageTracker | None = None):
        self.model = model or get_model_name()
        self.usage = usage or UsageTracker()
        self._api_key = api_key or get_api_key()

        if require_authorization and not external_ai_allowed():
            raise GeminiConfigurationError(
                "External AI processing is not authorized. Gemini mode sends the "
                "application's fictional documents to Google's Gemini API. Set "
                "ALLOW_EXTERNAL_AI=true in your .env file (or enable the "
                "authorization checkbox in the app) to allow it."
            )

        if not self._api_key:
            raise GeminiConfigurationError(
                "GEMINI_API_KEY is not configured. Add it to your .env file "
                "(see .env.example). Get a free key at https://aistudio.google.com/apikey"
            )

        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:
            raise GeminiConfigurationError(
                "The google-genai SDK is not installed. Run: "
                "pip install -r requirements.txt"
            ) from exc

        self._types = types
        try:
            self._client = genai.Client(api_key=self._api_key)
        except Exception as exc:  # noqa: BLE001 - SDK may raise various construction errors
            raise GeminiConfigurationError(
                f"The Gemini client could not be created: {_safe_error_message(exc)}"
            ) from exc

    @property
    def types(self):
        """The google.genai.types module, for callers that need to build Parts."""
        return self._types

    # -- model availability ------------------------------------------------

    def verify_model(self) -> dict:
        """
        Confirm the configured model exists and is reachable with this key, by
        calling the models.get endpoint. This is a metadata call, so it sends
        no document content.

        Returns {"available": bool, "model": str, "display_name": str|None,
                 "error": str|None}.
        """
        from google.genai import errors

        try:
            info = self._client.models.get(model=self.model)
        except errors.ClientError as exc:
            if _is_invalid_api_key_error(exc):
                error = (
                    "Google rejected the API key: 'API key not valid'. The model name "
                    f"'{self.model}' was never checked, because authentication failed "
                    "first. Replace GEMINI_API_KEY in your .env file with a current key "
                    "from https://aistudio.google.com/apikey, and make sure the Gemini "
                    "API is enabled for that key's project."
                )
            else:
                error = (
                    f"The model '{self.model}' is not available to this API key "
                    f"({_safe_error_message(exc)}). Check the model name against "
                    "https://aistudio.google.com/docs/models, then set GEMINI_MODEL "
                    "in .env to a model your account can use. This application will "
                    "not substitute a different model on its own."
                )
            return {
                "available": False,
                "model": self.model,
                "display_name": None,
                "error": error,
            }
        except Exception as exc:  # noqa: BLE001
            if _is_network_error(exc):
                message = NETWORK_ERROR_ADVICE + _safe_error_message(exc)
            else:
                message = f"Could not verify the model: {_safe_error_message(exc)}"
            return {
                "available": False,
                "model": self.model,
                "display_name": None,
                "error": message,
            }

        return {
            "available": True,
            "model": self.model,
            "display_name": getattr(info, "display_name", None),
            "input_token_limit": getattr(info, "input_token_limit", None),
            "output_token_limit": getattr(info, "output_token_limit", None),
            "error": None,
        }

    # -- the one request method -------------------------------------------

    def generate_structured(self, *, purpose: str, system_instructions: str,
                            prompt: str, json_schema: dict,
                            temperature: float = EXTRACTION_TEMPERATURE,
                            extra_parts: list | None = None) -> dict:
        """
        Send one structured-output request and return the parsed JSON.

        purpose             a label for usage reporting ("document_extraction", ...)
        system_instructions the model's behavioural rules (prompts/*.md)
        prompt              the user turn (documents, skill text, thresholds)
        json_schema         a JSON Schema dict, e.g. MyModel.model_json_schema()
        extra_parts         optional additional content parts, used only for
                            native PDF input when that is explicitly enabled

        Returns {"data": <parsed dict>, "raw_text": <the JSON string>,
                 "model": str, "duration_seconds": float}.

        Raises GeminiRequestError if every permitted attempt failed, if the
        model returned nothing, or if the reply was not valid JSON. It never
        falls back to the local extractor — the caller decides what to do with
        a failure, and the application never labels local output as AI output.
        """
        config = self._types.GenerateContentConfig(
            system_instruction=system_instructions,
            response_mime_type="application/json",
            response_json_schema=json_schema,
            temperature=temperature,
            max_output_tokens=MAX_OUTPUT_TOKENS,
            candidate_count=1,
            http_options=self._types.HttpOptions(timeout=REQUEST_TIMEOUT_MS),
        )

        contents = [prompt] + list(extra_parts or [])
        response, duration, tokens, attempt = self._send(purpose, contents, config)
        is_retry = attempt > 1
        raw_text = (getattr(response, "text", None) or "").strip()

        if not raw_text:
            message = (
                "Gemini returned an empty response. This usually means the reply "
                "was blocked or the output token limit was reached before any "
                "JSON was produced."
            )
            self.usage.record(ApiCallRecord(
                purpose=purpose, model=self.model, status="failed",
                attempt_number=attempt, is_retry=is_retry,
                duration_seconds=duration, error=message, **tokens,
            ))
            raise GeminiRequestError(message)

        try:
            data = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            message = (
                "Gemini returned a response that is not valid JSON, so it could "
                f"not be parsed: {exc}"
            )
            self.usage.record(ApiCallRecord(
                purpose=purpose, model=self.model, status="failed",
                attempt_number=attempt, is_retry=is_retry,
                duration_seconds=duration, error=message, **tokens,
            ))
            raise GeminiRequestError(message) from exc

        self.usage.record(ApiCallRecord(
            purpose=purpose, model=self.model, status="success",
            attempt_number=attempt, is_retry=is_retry,
            duration_seconds=duration, **tokens,
        ))
        return {
            "data": data,
            "raw_text": raw_text,
            "model": getattr(response, "model_version", None) or self.model,
            "duration_seconds": duration,
        }

    def generate_with_tools(self, *, purpose: str, system_instructions: str,
                            contents: list, function_declarations: list,
                            temperature: float = AGENT_TEMPERATURE,
                            max_output_tokens: int = AGENT_MAX_OUTPUT_TOKENS) -> dict:
        """
        Send one function-calling request: the model either asks for one or
        more tool calls or answers in text. Python runs the tools; nothing is
        executed automatically by the SDK.

        contents              the conversation so far (google.genai types.Content)
        function_declarations a list of types.FunctionDeclaration

        Returns {"content": <the model's Content, exactly as received>,
                 "function_calls": [{"id", "name", "args"}], "text": str,
                 "finish_reason": str | None, "model": str,
                 "duration_seconds": float, "tokens": {...}}.

        The returned Content must be appended to the conversation unchanged:
        it carries the thought signatures Gemini 3 models require on the next
        turn. The model's private reasoning is never requested (no
        include_thoughts); only the count of thinking tokens is recorded.
        """
        types = self._types
        config = types.GenerateContentConfig(
            system_instruction=system_instructions,
            tools=[types.Tool(function_declarations=list(function_declarations))],
            tool_config=types.ToolConfig(
                function_calling_config=types.FunctionCallingConfig(mode="AUTO")
            ),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            candidate_count=1,
            http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_MS),
        )

        response, duration, tokens, attempt = self._send(purpose, list(contents), config)
        candidates = getattr(response, "candidates", None) or []
        content = getattr(candidates[0], "content", None) if candidates else None
        parts = list(getattr(content, "parts", None) or [])
        finish_reason = getattr(candidates[0], "finish_reason", None) if candidates else None

        function_calls = []
        texts = []
        for part in parts:
            call = getattr(part, "function_call", None)
            if call is not None:
                function_calls.append({
                    "id": getattr(call, "id", None),
                    "name": getattr(call, "name", None) or "",
                    "args": dict(getattr(call, "args", None) or {}),
                })
            elif getattr(part, "text", None) and not getattr(part, "thought", False):
                texts.append(part.text)

        if content is None or (not function_calls and not "".join(texts).strip()):
            message = (
                "Gemini returned an empty reply to a tool-calling request "
                f"(finish reason: {finish_reason or 'not reported'})."
            )
            self.usage.record(ApiCallRecord(
                purpose=purpose, model=self.model, status="failed",
                attempt_number=attempt, is_retry=attempt > 1,
                duration_seconds=duration, error=message, **tokens,
            ))
            raise GeminiRequestError(message)

        self.usage.record(ApiCallRecord(
            purpose=purpose, model=self.model, status="success",
            attempt_number=attempt, is_retry=attempt > 1,
            duration_seconds=duration, **tokens,
        ))
        return {
            "content": content,
            "function_calls": function_calls,
            "text": "".join(texts).strip(),
            "finish_reason": str(finish_reason) if finish_reason is not None else None,
            "model": getattr(response, "model_version", None) or self.model,
            "duration_seconds": duration,
            "tokens": tokens,
        }

    def _send(self, purpose: str, contents: list, config) -> tuple:
        """
        Send one request with the project's retry policy (transient errors
        only, small backoff). Failed attempts are recorded in the usage log;
        the caller records the successful one after checking the reply.

        Returns (response, duration_seconds, tokens, attempt_number).
        Raises GeminiRequestError when every permitted attempt failed.
        """
        from google.genai import errors

        last_error = None
        for attempt in range(1, MAX_RETRY_ATTEMPTS + 2):  # 1 initial try + MAX_RETRY_ATTEMPTS retries
            is_retry = attempt > 1
            started = time.monotonic()
            try:
                response = self._client.models.generate_content(
                    model=self.model, contents=contents, config=config
                )
            except errors.ClientError as exc:
                duration = time.monotonic() - started
                code = getattr(exc, "code", None)
                message = self._describe_client_error(code, exc)
                self.usage.record(ApiCallRecord(
                    purpose=purpose, model=self.model, status="failed",
                    attempt_number=attempt, is_retry=is_retry,
                    duration_seconds=duration, error=message,
                ))
                last_error = message
                if code in RETRYABLE_HTTP_CODES and attempt <= MAX_RETRY_ATTEMPTS:
                    time.sleep(RETRY_BACKOFF_SECONDS[attempt - 1])
                    continue
                raise GeminiRequestError(message) from exc
            except errors.ServerError as exc:
                duration = time.monotonic() - started
                message = f"Gemini server error: {_safe_error_message(exc)}"
                self.usage.record(ApiCallRecord(
                    purpose=purpose, model=self.model, status="failed",
                    attempt_number=attempt, is_retry=is_retry,
                    duration_seconds=duration, error=message,
                ))
                last_error = message
                if attempt <= MAX_RETRY_ATTEMPTS:
                    time.sleep(RETRY_BACKOFF_SECONDS[attempt - 1])
                    continue
                raise GeminiRequestError(message) from exc
            except Exception as exc:  # noqa: BLE001 - network errors, timeouts, SDK errors
                duration = time.monotonic() - started
                message = (
                    "The Gemini request could not be completed (network error or "
                    f"timeout): {_safe_error_message(exc)}"
                )
                self.usage.record(ApiCallRecord(
                    purpose=purpose, model=self.model, status="failed",
                    attempt_number=attempt, is_retry=is_retry,
                    duration_seconds=duration, error=message,
                ))
                last_error = message
                if attempt <= MAX_RETRY_ATTEMPTS:
                    time.sleep(RETRY_BACKOFF_SECONDS[attempt - 1])
                    continue
                raise GeminiRequestError(message) from exc

            return response, time.monotonic() - started, read_usage_metadata(response), attempt

        raise GeminiRequestError(last_error or "The Gemini request failed.")

    @staticmethod
    def _describe_client_error(code, exc) -> str:
        """Turn an HTTP status into an explanation a user can act on."""
        detail = _safe_error_message(exc)
        if _is_invalid_api_key_error(exc):
            # Checked before the status code, because the Gemini API reports an
            # invalid key as HTTP 400 INVALID_ARGUMENT rather than 401/403.
            return (
                "Gemini rejected the API key: 'API key not valid'. Replace "
                "GEMINI_API_KEY in your .env file with a current key from "
                "https://aistudio.google.com/apikey, and make sure the Gemini API is "
                f"enabled for that key's project. Details: {detail}"
            )
        if code == 400:
            return f"Gemini rejected the request as malformed (HTTP 400): {detail}"
        if code in (401, 403):
            return (
                "Gemini rejected the API key (HTTP "
                f"{code}). Check that GEMINI_API_KEY in .env is a current key from "
                f"https://aistudio.google.com/apikey and that the Gemini API is "
                f"enabled for it. Details: {detail}"
            )
        if code == 404:
            return (
                f"Gemini could not find the model '{get_model_name()}' (HTTP 404). "
                f"Check GEMINI_MODEL in .env against https://aistudio.google.com/docs/models. "
                f"Details: {detail}"
            )
        if code == 429:
            return (
                "Gemini rate limit or free-tier quota reached (HTTP 429). Free-tier "
                "requests-per-day quotas reset at midnight Pacific time. This "
                "application will not enable billing or switch to a paid model. "
                f"Details: {detail}"
            )
        return f"Gemini request failed (HTTP {code}): {detail}"


def read_usage_metadata(response) -> dict:
    """
    Read the real token counts off a Gemini response.

    Returns keys matching ApiCallRecord's token fields. Any count the API did
    not report stays None — it is never estimated or filled in with a guess.
    """
    metadata = getattr(response, "usage_metadata", None)
    if metadata is None:
        return {"input_tokens": None, "output_tokens": None,
                "thinking_tokens": None, "total_tokens": None}
    return {
        "input_tokens": getattr(metadata, "prompt_token_count", None),
        "output_tokens": getattr(metadata, "candidates_token_count", None),
        "thinking_tokens": getattr(metadata, "thoughts_token_count", None),
        "total_tokens": getattr(metadata, "total_token_count", None),
    }
