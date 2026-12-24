"""
main.py

Command-line entry point for the Loan Application Pre-screener.

Usage:
    python main.py
        Process all eight fictional sample applications in data/ using the
        mode configured by APP_MODE in .env (local by default).

    python main.py --application APP001
        Process a single application by its application_id (matched
        against the applicant_details.json inside each data/ subfolder).

    python main.py --mode gemini --application APP001
        Process one application through the Google Gemini API. Needs
        GEMINI_API_KEY and ALLOW_EXTERNAL_AI=true (or --authorize-external-ai).

    python main.py --mode gemini --ai-test
        Process the extra document-layout application in ai_test_data/.

Every run writes a PDF credit summary and a JSON report per application
into outputs/, using the same screening_service.screen_application()
pipeline that the Streamlit frontend and the automated tests use.

Gemini mode makes one real API request per application (plus one for the AI
credit summary), so running all eight applications uses eight applications'
worth of free-tier quota.
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

from src import (
    ai_provider,
    ai_summary_generator,
    dashboard_exporter,
    dashboard_storage,
    screening_service,
    summary_generator,
)

load_dotenv()

PROJECT_ROOT = Path(__file__).resolve().parent
DATA_DIR = PROJECT_ROOT / "data"
OUTPUTS_DIR = PROJECT_ROOT / "outputs"


def _print_mode_banner(mode: str) -> None:
    """Report the mode that will actually run, and whether it can run."""
    from src import gemini_client

    info = ai_provider.describe_mode(mode)
    print("Loan Application Pre-screener")
    print("Execution mode:", info["label"])
    print(" ", info["description"])

    if mode in (ai_provider.MODE_GEMINI, ai_provider.MODE_AGENT):
        status = gemini_client.configuration_status()
        print("Provider:", "Google Gemini")
        print("Model:", status["model"])
        print("SDK:", f"{status['sdk']} {status['sdk_version']}")
        print("GEMINI_API_KEY:", "configured" if status["api_key_configured"] else "NOT configured")
        print("External AI authorized:", "yes" if status["external_ai_allowed"] else "no")
    elif mode == ai_provider.MODE_CMA:
        print("Anthropic API key:",
              "configured" if os.getenv("ANTHROPIC_API_KEY") else "not configured")

    if not info["available"]:
        print("STATUS: unavailable —", info["unavailable_reason"])
    print("-" * 60)


def _find_application_folder(application_id: str, base_dir: Path | None = None) -> Path | None:
    base_dir = base_dir or DATA_DIR
    if not base_dir.exists():
        return None
    for folder in sorted(base_dir.iterdir()):
        if not folder.is_dir():
            continue
        details_path = folder / "applicant_details.json"
        if details_path.exists():
            try:
                data = json.loads(details_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            if data.get("application_id") == application_id:
                return folder
    return None


def _print_result_summary(result: dict) -> None:
    print(f"Application: {result['application_id']} ({result['applicant_name']})")
    print(f"Overall Screening Flag: {result['overall_screening_flag']}")
    print(f"Reason: {result['overall_screening_reason']}")
    print("Document completeness:", result["document_completeness"]["document_status"],
          f"({result['document_completeness']['available_documents']}/"
          f"{result['document_completeness']['required_documents']} available)")
    print("Eligibility assessment:")
    for rule in result["eligibility_assessment"]:
        print(f"  - {rule['rule']}: actual={rule['actual_value']} "
              f"required={rule['required_value']} status={rule['status']}")
    print(f"Risks identified: {len(result['risks'])}")
    for risk in result["risks"]:
        print(f"  - [{risk['risk_type']}] {risk['description']}")

    ai_metadata = result.get("ai_metadata")
    if ai_metadata:
        usage = ai_metadata.get("usage", {})
        validation = ai_metadata.get("validation_summary", {})

        def token(value):
            return value if value is not None else "not reported"

        print("AI execution:")
        print(f"  - Provider / model: {ai_metadata['provider']} / {ai_metadata['model_responded']}")
        print(f"  - Document processing: {ai_metadata['extraction_method']}")
        print(f"  - Citation verification: {validation.get('verified_fields')} verified, "
              f"{validation.get('rejected_fields')} rejected, {validation.get('null_fields')} not found")
        print(f"  - API requests: {usage.get('api_requests_total')} "
              f"({usage.get('model_calls')} model call(s), {usage.get('retries')} retry/retries)")
        print(f"  - Tokens: input={token(usage.get('input_tokens'))}, "
              f"output={token(usage.get('output_tokens'))}, "
              f"thinking={token(usage.get('thinking_tokens'))}, "
              f"total={token(usage.get('total_tokens'))}")
        print(f"  - Processing duration: {ai_metadata.get('total_duration_seconds')}s")
        print(f"  - Billing: {usage.get('billing_cost')}")

        insights = result.get("ai_insights", {})
        if insights.get("observed_discrepancies"):
            print("  - AI observations requiring human verification:")
            for observation in insights["observed_discrepancies"]:
                print(f"      * {observation.get('discrepancy_type')}: "
                      f"{observation.get('description')}")


def export_to_dashboard(result: dict, screened_at: str, processing_seconds: float) -> bool:
    """
    Record this run in the dashboard storage (CSV files or PostgreSQL, per
    DASHBOARD_STORAGE). A failure is printed clearly and never stops the
    batch or re-runs Gemini: the reports are already on disk. Returns True
    when the dashboard was updated.
    """
    try:
        summary = dashboard_storage.record_screening(
            result,
            record_source=dashboard_exporter.SOURCE_CLI,
            screened_at=screened_at,
            processing_seconds=processing_seconds,
        )
    except dashboard_storage.DashboardSyncError as exc:
        print(f"DASHBOARD SYNCHRONISATION FAILED - the dashboard was NOT updated: {exc}", file=sys.stderr)
        return False
    except (dashboard_exporter.DashboardExportError, OSError) as exc:
        print(f"Dashboard data was not updated: {exc}")
        return False
    where = summary.get("dashboard_dir") or summary["destination"]
    print(f"Dashboard data updated: run {summary['run_id']} in {where}")
    if summary.get("csv_mirror_error"):
        print(f"Warning: the local CSV copy was not updated: {summary['csv_mirror_error']}")
    return True


def process_application(folder: Path, mode: str, client=None) -> dict:
    started = time.perf_counter()
    screened_at = dashboard_exporter.format_timestamp()
    result = screening_service.screen_application(folder, mode=mode, client=client)

    ai_summary = None
    agent_run = result.get("agent_run") or {}
    if agent_run:
        # The agent wrote its own summary (or a Python guardrail used the template).
        ai_summary = agent_run.get("ai_summary")
        print(f"Agent session {agent_run.get('session_id')}: {agent_run.get('status')}, "
              f"{agent_run.get('model_turns')} model turns, {agent_run.get('tool_calls')} tool calls")
        for step in agent_run.get("trace") or []:
            print(f"  {step['step']:>2}. [{step['type']}] {step['name']}: {step['status']} - {step['detail']}")
    if mode in (ai_provider.MODE_GEMINI, ai_provider.MODE_AGENT) and client is not None and ai_summary is None:
        ai_summary = ai_summary_generator.generate_ai_credit_summary(result, client=client)
        if not ai_summary["available"]:
            print("AI credit summary was not used:", " ".join(ai_summary["problems"]))
            ai_summary = ai_summary_generator.build_template_summary(result)
        # Re-read usage from this application's own mark, so the extraction AND
        # summary requests are both counted — but no earlier application's are.
        metadata = result.setdefault("ai_metadata", {})
        metadata["usage"] = client.usage.to_dict(since=metadata.get("usage_mark", 0))

    OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    suffix = {ai_provider.MODE_GEMINI: "_gemini", ai_provider.MODE_AGENT: "_agent"}.get(mode, "")
    pdf_path = OUTPUTS_DIR / f"{result['application_id']}{suffix}_summary.pdf"
    json_path = OUTPUTS_DIR / f"{result['application_id']}{suffix}_report.json"
    summary_generator.generate_pdf_summary(result, pdf_path, ai_summary=ai_summary)
    summary_generator.generate_json_report(result, json_path, ai_summary=ai_summary)
    export_to_dashboard(result, screened_at, time.perf_counter() - started)
    _print_result_summary(result)
    if ai_summary:
        print(f"Credit summary narrative source: {ai_summary['source']}")
    print(f"Reports written: {pdf_path.name}, {json_path.name}")
    print("-" * 60)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Loan Application Pre-screener (CLI)")
    parser.add_argument("--application", help="Application ID to process, e.g. APP001", default=None)
    parser.add_argument(
        "--mode",
        default=None,
        help="Execution mode: local (default, from APP_MODE), gemini (fixed workflow), agent (Gemini function-calling agent), or cma.",
    )
    parser.add_argument(
        "--ai-test",
        action="store_true",
        help="Process the extra document-layout application in ai_test_data/ instead of data/.",
    )
    parser.add_argument(
        "--authorize-external-ai",
        action="store_true",
        help="Authorize sending the fictional documents to the external AI provider for this run.",
    )
    args = parser.parse_args()

    if args.authorize_external_ai:
        os.environ["ALLOW_EXTERNAL_AI"] = "true"

    try:
        mode = ai_provider.normalize_mode(args.mode) if args.mode else ai_provider.get_configured_mode()
    except ai_provider.UnknownModeError as exc:
        print(exc)
        return

    _print_mode_banner(mode)

    try:
        ai_provider.ensure_mode_runnable(mode)
    except ai_provider.ModeUnavailableError as exc:
        print("Cannot run:", exc)
        return

    client = None
    if mode in (ai_provider.MODE_GEMINI, ai_provider.MODE_AGENT):
        from src import gemini_client

        try:
            client = gemini_client.GeminiClient()
        except gemini_client.GeminiConfigurationError as exc:
            print("Cannot run:", exc)
            return
        model_info = client.verify_model()
        if not model_info["available"]:
            print("Cannot run:", model_info["error"])
            return
        print(f"Model '{model_info['model']}' confirmed available with this API key.")
        print("-" * 60)

    base_dir = screening_service.AI_TEST_DATA_DIR if args.ai_test else DATA_DIR

    if args.application:
        folder = _find_application_folder(args.application, base_dir)
        if folder is None:
            print(f"No application with ID '{args.application}' was found under {base_dir}.")
            return
        process_application(folder, mode, client=client)
        _print_run_usage(client)
        return

    if not base_dir.exists():
        print(f"No data directory found at {base_dir}. Run the matching generator script first.")
        return

    folders = sorted(p for p in base_dir.iterdir() if p.is_dir())
    if not folders:
        print(f"No application folders found under {base_dir}. Run the matching generator script first.")
        return

    for folder in folders:
        process_application(folder, mode, client=client)

    _print_run_usage(client)


def _print_run_usage(client) -> None:
    """Print the total API usage for the whole run, when an AI provider was used."""
    if client is None:
        return
    usage = client.usage.to_dict()
    print("Total API usage for this run")
    print(f"  Requests (incl. retries): {usage['api_requests_total']}")
    print(f"  Model calls: {usage['model_calls']}   Retries: {usage['retries']}")
    print(f"  Successful: {usage['successful_requests']}   Failed: {usage['failed_requests']}")
    print(f"  Input tokens: {usage['input_tokens']}   Output tokens: {usage['output_tokens']}")
    print(f"  Thinking tokens: {usage['thinking_tokens']}   Total tokens: {usage['total_tokens']}")
    print(f"  Total duration: {usage['total_duration_seconds']}s")
    print(f"  Billing: {usage['billing_cost']}")
    print("-" * 60)


def running_under_streamlit() -> bool:
    """
    True when this file was started with `streamlit run main.py`.

    Streamlit runs a script with __name__ == "__main__", so without this check
    the whole command-line batch (screen every sample application and write
    each run to the dashboard) would run again on every page visit. Only
    checks a Streamlit that is already imported; the CLI never imports it.
    """
    if "streamlit" not in sys.modules:
        return False
    try:
        from streamlit import runtime
    except ImportError:
        return False
    return runtime.exists()


def _refuse_streamlit_run() -> None:
    import streamlit as st

    st.set_page_config(page_title="Loan Application Pre-screener")
    st.error(
        "main.py is the command-line version and does not run in Streamlit. "
        "Set the app's main file to app.py (on Streamlit Community Cloud: "
        "Settings, or redeploy with app.py). Nothing was screened or written."
    )


if __name__ == "__main__":
    if running_under_streamlit():
        _refuse_streamlit_run()
    else:
        main()
