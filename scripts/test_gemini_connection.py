"""
test_gemini_connection.py

Checks whether this machine can actually talk to the Google Gemini API.

Run it before using Gemini mode for the first time, and whenever something
stops working:

    python scripts/test_gemini_connection.py            # configuration check only
    python scripts/test_gemini_connection.py --live     # also make one real request

Why two levels?
    Without --live this script makes NO network call at all. It only reports
    what is configured, so you can check your setup without spending any
    free-tier quota.

    With --live it sends one tiny request (a few dozen tokens, no document
    content) and reports the real response and the real token usage. This
    script never claims the connection works unless a real request actually
    succeeded.

Nothing here ever prints your API key — only whether one is present.
"""

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from src import gemini_client  # noqa: E402  (path setup must come first)
from src.response_schema import CREDIT_SUMMARY_JSON_SCHEMA  # noqa: E402

RULE = "-" * 68


def _print_header(title: str) -> None:
    print()
    print(title)
    print(RULE)


def check_configuration() -> dict:
    """Report the local configuration without contacting anything."""
    status = gemini_client.configuration_status()

    _print_header("1. Configuration check (no network call)")
    print(f"  SDK                        : {status['sdk']} {status['sdk_version']}")
    print(f"  Configured model           : {status['model']}")
    print(f"  GEMINI_API_KEY configured  : {'yes' if status['api_key_configured'] else 'NO'}"
          + (f" (length {status['api_key_length']})" if status["api_key_configured"] else ""))
    print(f"  ALLOW_EXTERNAL_AI          : {'true' if status['external_ai_allowed'] else 'false'}")
    print(f"  GEMINI_SEND_NATIVE_PDF     : {'true' if status['native_pdf_allowed'] else 'false'}")

    problems = []
    warnings = []
    if status["sdk_version"] == "not installed":
        problems.append("The google-genai SDK is not installed. Run: pip install -r requirements.txt")
    if not status["api_key_configured"]:
        problems.append(
            "GEMINI_API_KEY is empty. Add it to .env — get a free key at "
            "https://aistudio.google.com/apikey"
        )
    elif status["api_key_length"] < 30:
        # A warning, not a blocker. Google AI Studio keys are normally ~39
        # characters, but this script must not refuse to try a credential the
        # user says is valid — only the provider can decide that.
        warnings.append(
            f"GEMINI_API_KEY is only {status['api_key_length']} characters long. Google AI "
            "Studio keys are normally around 39 characters and start with 'AIza'. If the "
            "live request below fails with an authentication error, check .env first."
        )
    if not status["external_ai_allowed"]:
        problems.append(
            "ALLOW_EXTERNAL_AI is not 'true'. Gemini mode is blocked until you explicitly "
            "authorize sending the fictional documents to an external AI provider."
        )

    if warnings:
        print()
        print("  Warnings (not blocking):")
        for warning in warnings:
            print(f"    - {warning}")

    if problems:
        print()
        print("  Issues found:")
        for problem in problems:
            print(f"    - {problem}")
    elif not warnings:
        print()
        print("  Configuration looks complete.")

    return {"status": status, "problems": problems, "warnings": warnings}


def check_live_connection() -> int:
    """
    Make one real, minimal Gemini request. Returns a process exit code.

    The request deliberately contains no document content: it asks the model
    to fill in a tiny fixed structure, which is enough to prove that the key,
    the model name and the structured-output path all work.
    """
    _print_header("2. Model availability check (real metadata request)")
    try:
        client = gemini_client.GeminiClient()
    except gemini_client.GeminiConfigurationError as exc:
        print(f"  FAILED: {exc}")
        return 1

    model_info = client.verify_model()
    if not model_info["available"]:
        print(f"  FAILED: {model_info['error']}")
        return 1

    print(f"  Model '{model_info['model']}' is available to this API key.")
    if model_info.get("display_name"):
        print(f"  Display name               : {model_info['display_name']}")
    if model_info.get("input_token_limit"):
        print(f"  Input token limit          : {model_info['input_token_limit']}")
        print(f"  Output token limit         : {model_info['output_token_limit']}")

    _print_header("3. Live structured-output request (real API call)")
    print("  Sending one minimal request (no document content)...")

    try:
        result = client.generate_structured(
            purpose="connection_test",
            system_instructions=(
                "You are responding to an automated connection test. Fill every field "
                "of the response schema with one short, neutral sentence confirming "
                "that you received this request. Do not mention loans, credit or "
                "finance. Output only the JSON object."
            ),
            prompt="Connection test. Reply with short confirmation sentences.",
            json_schema=CREDIT_SUMMARY_JSON_SCHEMA,
            temperature=0.0,
        )
    except gemini_client.GeminiRequestError as exc:
        print(f"  FAILED: {exc}")
        print()
        print("  Usage for the attempted request(s):")
        _print_usage(client.usage.to_dict())
        return 1

    print("  SUCCESS — a real Gemini request completed.")
    print(f"  Model that responded       : {result['model']}")
    print(f"  Round-trip duration        : {result['duration_seconds']:.2f}s")
    print()
    print("  Safe excerpt of the response:")
    first_value = next(iter(result["data"].values()), "")
    print(f"    {str(first_value)[:160]}")

    _print_header("4. Actual token usage reported by the API")
    _print_usage(client.usage.to_dict())
    return 0


def _print_usage(usage: dict) -> None:
    def show(value):
        return value if value is not None else "not reported by the API"

    print(f"  API requests (incl. retries): {usage['api_requests_total']}")
    print(f"  Distinct model calls        : {usage['model_calls']}")
    print(f"  Retries                     : {usage['retries']}")
    print(f"  Input tokens                : {show(usage['input_tokens'])}")
    print(f"  Output tokens               : {show(usage['output_tokens'])}")
    print(f"  Thinking tokens             : {show(usage['thinking_tokens'])}")
    print(f"  Total tokens                : {show(usage['total_tokens'])}")
    print(f"  Total duration              : {usage['total_duration_seconds']}s")
    print(f"  Billing cost                : {usage['billing_cost']}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Check the Google Gemini API configuration and, optionally, the live connection."
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Make one real API request. Without this flag no network call is made.",
    )
    args = parser.parse_args()

    print("Google Gemini connection test")
    print("=" * 68)

    configuration = check_configuration()

    if not args.live:
        _print_header("Live request")
        print("  Skipped. Re-run with --live to make one real API request.")
        print()
        print("  No connection claim is made without a successful live request.")
        return 0 if not configuration["problems"] else 1

    if configuration["problems"]:
        _print_header("Live request")
        print("  Not attempted: fix the configuration issues listed above first.")
        return 1

    return check_live_connection()


if __name__ == "__main__":
    raise SystemExit(main())
