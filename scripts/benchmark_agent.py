"""
benchmark_agent.py

Screens the benchmark cases with the Gemini agent (src/screening_agent.py)
and scores every result with the same checks the rehearsal uses:

    1. the flag matches the expected flag
    2. every missing document is found
    3. every rule and risk cites its document
    4. no AI citation was rejected
    5. no full account number appears in the result
    plus: the agent completed on its own (no fallback, no guardrail finish)

Cases: the 8 sample applications (data/), the layout variant
(ai_test_data/application_009_layout_variant) and the 15 graded rehearsal
cases (rehearsal_data/, the policy probe excluded).

    python scripts/benchmark_agent.py                 # all 24 cases
    python scripts/benchmark_agent.py --only APP001 r05

The fallback is DISABLED here, so a result is always the agent's own; an
agent failure is reported as a failed case. Requests are paced for the free
tier. Nothing is written to dashboard/, Supabase or the saved reports:
results go to outputs/agent_benchmark/ (git-ignored) and the summary to
docs/AGENT_BENCHMARK.md.
"""

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(PROJECT_ROOT / ".env")

from scripts.rehearse_unseen_applications import score  # noqa: E402
from src import dashboard_exporter, gemini_client, screening_agent, screening_service  # noqa: E402

RESULTS_DIR = PROJECT_ROOT / "outputs" / "agent_benchmark"
REPORT_PATH = PROJECT_ROOT / "docs" / "AGENT_BENCHMARK.md"
SECONDS_BETWEEN_CASES = 15        # ~4 requests per case: stays under 15 requests a minute
RATE_LIMIT_WAIT_SECONDS = 65

SAMPLE_EXPECTED = {
    "application_001": "Eligible", "application_002": "Eligible",
    "application_003": "Not eligible", "application_004": "Not eligible",
    "application_005": "Not eligible", "application_006": "Refer",
    "application_007": "Refer", "application_008": "Refer",
}


def benchmark_cases() -> list:
    rules = screening_service.load_rules()
    cases = []
    for folder_name, flag in SAMPLE_EXPECTED.items():
        cases.append(_sample_case(PROJECT_ROOT / "data" / folder_name, flag, rules,
                                  f"Sample application {folder_name[-3:]}."))
    cases.append(_sample_case(PROJECT_ROOT / "ai_test_data" / "application_009_layout_variant", "Eligible",
                              rules, "Different document layout; all rules pass."))
    for case in json.loads((PROJECT_ROOT / "rehearsal_data" / "expected.json").read_text(encoding="utf-8")):
        if case["group"] != "probe":
            cases.append({**case, "path": PROJECT_ROOT / "rehearsal_data" / case["folder"]})
    return cases


def _sample_case(folder: Path, flag: str, rules: dict, why: str) -> dict:
    return {
        "folder": folder.name, "group": "sample", "path": folder,
        "expected_flag": flag, "current_rules_expectation": flag,
        "expected_missing_documents": [d for d in rules["required_documents"] if not (folder / d).exists()],
        "why": why,
    }


def run_case(case: dict, client) -> dict:
    for attempt in (1, 2):
        try:
            return screening_agent.screen_with_agent(case["path"], client=client, allow_fallback=False)
        except screening_agent.AgentError as exc:
            if attempt == 1 and any(code in str(exc) for code in ("429", "503", "504")):
                print(f"   rate limit or busy server; waiting {RATE_LIMIT_WAIT_SECONDS}s and retrying")
                time.sleep(RATE_LIMIT_WAIT_SECONDS)
                continue
            raise


def summarise(case: dict, result: dict) -> dict:
    row = score(case, result, case["path"])
    run = result["agent_run"]
    usage = result["ai_metadata"]["usage"]
    by_purpose = {}
    for request in usage["requests"]:
        entry = by_purpose.setdefault(request["purpose"], {"requests": 0, "input": 0, "output": 0, "thinking": 0})
        entry["requests"] += 1
        entry["input"] += request["input_tokens"] or 0
        entry["output"] += request["output_tokens"] or 0
        entry["thinking"] += request["thinking_tokens"] or 0
    row.update({
        "agent_status": run["status"],
        "model_turns": run["model_turns"],
        "tool_calls": run["tool_calls"],
        "refused_calls": run["refused_calls"],
        "tool_order": [s["name"] for s in run["trace"] if s["type"] == "tool" and s["status"] == "ok"],
        "duration_seconds": run["duration_seconds"],
        "input_tokens": usage["input_tokens"], "output_tokens": usage["output_tokens"],
        "thinking_tokens": usage["thinking_tokens"], "tokens": usage["total_tokens"],
        "requests": usage["api_requests_total"], "retries": usage["retries"],
        "by_purpose": by_purpose,
        "cost_inr": dashboard_exporter.estimate_cost_inr(
            usage["input_tokens"], usage["output_tokens"], usage["thinking_tokens"],
            model=result["ai_metadata"].get("model_responded")),
        "summary_source": (run.get("ai_summary") or {}).get("source"),
    })
    row["checks"]["agent_completed"] = run["status"] == "completed"
    row["passed"] = all(row["checks"].values())
    return row


def write_report(rows: list, failures: list) -> None:
    tick = {True: "✅", False: "❌"}
    passed = sum(r["passed"] for r in rows)
    total = len(rows) + len(failures)
    costs = [r["cost_inr"] for r in rows if r["cost_inr"] is not None]
    tokens = [r["tokens"] for r in rows if r["tokens"]]
    lines = [
        "# Gemini agent benchmark",
        "",
        f"Run: {datetime.now():%d %b %Y %H:%M}, engine **Gemini agent** (`src/screening_agent.py`), "
        f"model `{gemini_client.get_model_name()}`, fallback disabled.",
        "",
        f"**{passed} of {total} cases pass every check.**",
        "",
        "Checks: correct flag · every missing document found · every rule and risk cites its document · "
        "no AI citation rejected · no full account number in the result · the agent completed on its own.",
        "",
        "| Case | Expected | Got | Flag | Missing docs | Citations | AI values | Masking | Agent | Turns | Tools | Tokens | Cost ₹ |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        c = r["checks"]
        lines.append(
            f"| {r['folder']} | {r['current_rules_expectation']} | {r['flag']} | {tick[c['flag']]} | "
            f"{tick[c['missing_documents']]} | {tick[c['citations']]} | {tick[c['no_rejected_values']]} | "
            f"{tick[c['masking']]} | {tick[c['agent_completed']]} | {r['model_turns']} | {r['tool_calls']} | "
            f"{r['tokens']:,} | {r['cost_inr']:.4f} |"
        )
    for f in failures:
        lines.append(f"| {f['folder']} | {f['expected']} | **failed** | ❌ | | | | | ❌ | | | | |")
    if rows:
        lines += [
            "",
            f"Average per case: **{sum(tokens) / len(tokens):,.0f} tokens, ₹{sum(costs) / len(costs):.4f}** "
            f"(range ₹{min(costs):.4f}–₹{max(costs):.4f}); "
            f"{sum(r['model_turns'] for r in rows) / len(rows):.1f} model turns and "
            f"{sum(r['refused_calls'] for r in rows)} refused tool calls in total.",
        ]
    if failures:
        lines += ["", "## Failed runs", ""] + [f"- {f['folder']}: {f['error']}" for f in failures]
    REPORT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--only", nargs="*", help="case prefixes, e.g. application_001 r05")
    args = parser.parse_args(argv)

    cases = benchmark_cases()
    if args.only:
        cases = [c for c in cases if any(c["folder"].startswith(p) for p in args.only)]
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    client = gemini_client.GeminiClient()
    rows, failures = [], []

    for index, case in enumerate(cases, start=1):
        if index > 1:
            time.sleep(SECONDS_BETWEEN_CASES)
        print(f"[{index}/{len(cases)}] {case['folder']} (expected {case['current_rules_expectation']})", flush=True)
        try:
            result = run_case(case, client)
        except Exception as exc:  # noqa: BLE001 — reported, never hidden
            print(f"   FAILED: {exc}", flush=True)
            failures.append({"folder": case["folder"], "expected": case["current_rules_expectation"],
                             "error": str(exc)[:300]})
            continue
        (RESULTS_DIR / f"{case['folder']}.json").write_text(json.dumps(result, indent=2, default=str),
                                                             encoding="utf-8")
        row = summarise(case, result)
        rows.append(row)
        print(f"   {row['flag']:13} {'PASS' if row['passed'] else 'FAIL'}  turns={row['model_turns']} "
              f"tools={row['tool_calls']} refused={row['refused_calls']} tokens={row['tokens']} "
              f"cost=₹{row['cost_inr']}", flush=True)

    serialisable = [{k: v for k, v in r.items()} for r in rows]
    (RESULTS_DIR / "_scores.json").write_text(json.dumps({"rows": serialisable, "failures": failures},
                                                         indent=2, default=str), encoding="utf-8")
    write_report(rows, failures)
    print(f"\n{sum(r['passed'] for r in rows)} of {len(rows) + len(failures)} cases pass every check. "
          f"Report: {REPORT_PATH.relative_to(PROJECT_ROOT)}")
    return 0 if not failures and all(r["passed"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
