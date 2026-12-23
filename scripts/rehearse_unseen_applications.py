"""
rehearse_unseen_applications.py

Screens the rehearsal applications (scripts/generate_rehearsal_applications.py)
and scores every result against the answer key in rehearsal_data/expected.json
— the checks the evaluator will apply to the two unseen applications:

    1. the flag is correct
    2. every missing document is found
    3. every flag, rule and risk cites the document it rests on
    4. no AI citation was rejected
    5. no full account number appears anywhere in the result

    python scripts/rehearse_unseen_applications.py                 # Gemini (default)
    python scripts/rehearse_unseen_applications.py --mode local    # no API calls
    python scripts/rehearse_unseen_applications.py --only r05 r10  # selected cases

Only the extraction call is made (no AI credit summary), so each case costs one
Gemini request. Requests are paced to stay under the free tier's 15 per minute.

Results go to outputs/rehearsal/ (git-ignored) and the summary to
docs/REHEARSAL_RESULTS.md. Nothing is written to dashboard/ or to the saved
reports in outputs/, so the pitch dashboard is not touched.
"""

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from src import ai_provider, screening_service  # noqa: E402

REHEARSAL_DIR = PROJECT_ROOT / "rehearsal_data"
RESULTS_DIR = PROJECT_ROOT / "outputs" / "rehearsal"
REPORT_PATH = PROJECT_ROOT / "docs" / "REHEARSAL_RESULTS.md"
SECONDS_BETWEEN_REQUESTS = 5
RATE_LIMIT_WAIT_SECONDS = 65


def _full_account_number(folder: Path):
    details = folder / "applicant_details.json"
    if not details.exists():
        return None
    data = json.loads(details.read_text(encoding="utf-8"))
    return data.get("account_number") or data.get("bank_account_no")


def score(case: dict, result: dict, folder: Path) -> dict:
    flag = result["overall_screening_flag"]
    missing = sorted(result["document_completeness"].get("missing_documents") or [])

    uncited_rules = [
        rule["rule"] for rule in result.get("eligibility_assessment") or []
        if rule["status"] in ("Pass", "Fail") and not rule.get("evidence")
    ]
    uncited_risks = [
        risk["risk_type"] for risk in result.get("risks") or []
        if not any(item.get("document") for item in risk.get("evidence") or [])
    ]

    insights = result.get("ai_insights") or {}
    summary = insights.get("validation_summary") or (result.get("ai_metadata") or {}).get("validation_summary") or {}
    account = _full_account_number(folder)
    leaked = bool(account) and account in json.dumps(result, default=str)

    checks = {
        "flag": flag == case["current_rules_expectation"],
        "missing_documents": missing == sorted(case["expected_missing_documents"]),
        "citations": not uncited_rules and not uncited_risks,
        # A rejected citation (blocking issue) — not a value the documents
        # simply do not state, which is reported as null with a note.
        "no_rejected_values": not summary.get("rejected_fields") and not insights.get("blocking_validation_issues"),
        "masking": not leaked,
    }
    return {
        "folder": case["folder"],
        "group": case["group"],
        "expected_flag": case["expected_flag"],
        "current_rules_expectation": case["current_rules_expectation"],
        "flag": flag,
        "reason": result["overall_screening_reason"],
        "missing_documents": missing,
        "risks": [risk["risk_type"] for risk in result.get("risks") or []],
        "uncited_rules": uncited_rules,
        "uncited_risks": uncited_risks,
        "rejected_fields": summary.get("rejected_fields"),
        "rejected_values": [
            f"{issue.get('field')}: {issue.get('note')}" for issue in insights.get("blocking_validation_issues") or []
        ],
        "ai_observations": [
            f"{item.get('discrepancy_type')}: {item.get('description')}"
            for item in insights.get("observed_discrepancies") or []
        ],
        "ai_flagged_sections": [str(item) for item in insights.get("unreadable_or_ambiguous_sections") or []],
        "tokens": ((result.get("ai_metadata") or {}).get("usage") or {}).get("total_tokens"),
        "checks": checks,
        "passed": all(checks.values()),
        "matches_credit_officer_view": flag == case["expected_flag"],
        "why": case["why"],
    }


def run_case(folder: Path, mode: str, client):
    """Screen one folder, waiting and retrying once on a free-tier rate limit."""
    for attempt in (1, 2):
        try:
            return screening_service.screen_application(folder, mode=mode, client=client)
        except Exception as exc:  # noqa: BLE001 — reported, never hidden
            if attempt == 1 and any(code in str(exc) for code in ("429", "503", "504")):
                print(f"   rate limit or busy server; waiting {RATE_LIMIT_WAIT_SECONDS}s and retrying")
                time.sleep(RATE_LIMIT_WAIT_SECONDS)
                continue
            raise


def write_report(rows: list, mode: str) -> None:
    standard = [r for r in rows if r["group"] != "probe"]
    probes = [r for r in rows if r["group"] == "probe"]
    passed = sum(r["passed"] for r in standard)
    tick = {True: "✅", False: "❌"}

    lines = [
        "# Rehearsal for the unseen applications",
        "",
        f"Run: {datetime.now():%d %b %Y %H:%M}, mode **{mode}**, "
        f"{len(rows)} fictional applications from `scripts/generate_rehearsal_applications.py`.",
        "Their layouts and wording differ from the eight sample applications.",
        "",
        f"**Graded cases (standard, boundary, cross-check): {passed} of {len(standard)} pass every check.**",
        "",
        "Checks: correct flag · every missing document found · every rule and risk cites its "
        "document · no AI citation rejected · no full account number in the result.",
        "",
        "| Case | Expected | Got | Flag | Missing docs | Citations | AI values | Masking |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in standard:
        c = r["checks"]
        lines.append(f"| {r['folder']} | {r['current_rules_expectation']} | {r['flag']} | {tick[c['flag']]} | "
                     f"{tick[c['missing_documents']]} | {tick[c['citations']]} | "
                     f"{tick[c['no_rejected_values']]} | {tick[c['masking']]} |")

    lines += [
        "",
        "## Policy probes",
        "",
        "Situations the configured rules may not handle the way a credit officer would. "
        "*Rules give* is the flag the current rules produce; *officer expects* is the flag a "
        "careful credit officer would want. Where they differ, it is a policy question for "
        "the evaluator.",
        "",
        "| Case | Officer expects | Rules give | What happened |",
        "|---|---|---|---|",
    ]
    for r in probes:
        note = r["why"]
        if r["ai_observations"]:
            note += " AI noticed: " + "; ".join(r["ai_observations"])[:300]
        lines.append(f"| {r['folder']} | {r['expected_flag']} | {r['flag']} | {note} |")

    lines += ["", "## Details", ""]
    for r in rows:
        lines += [
            f"### {r['folder']} — {r['flag']}",
            "",
            f"- Case: {r['why']}",
            f"- Reason given: {r['reason']}",
            f"- Risks: {', '.join(r['risks']) or 'none'}",
            f"- Missing documents: {', '.join(r['missing_documents']) or 'none'}",
        ]
        if r.get("rejected_values"):
            lines.append(f"- Rejected AI values: {'; '.join(r['rejected_values'])}")
        if r["ai_observations"]:
            lines.append(f"- AI observations: {'; '.join(r['ai_observations'])}")
        if r["ai_flagged_sections"]:
            lines.append(f"- AI flagged sections: {'; '.join(r['ai_flagged_sections'])}")
        if r["tokens"]:
            lines.append(f"- Tokens: {r['tokens']}")
        lines.append("")
    REPORT_PATH.write_text("\n".join(lines), encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--mode", default=ai_provider.MODE_GEMINI)
    parser.add_argument("--only", nargs="*", help="folder prefixes, e.g. r05 r10")
    args = parser.parse_args(argv)

    key_path = REHEARSAL_DIR / "expected.json"
    if not key_path.exists():
        print("Run scripts/generate_rehearsal_applications.py first.")
        return 1
    cases = json.loads(key_path.read_text(encoding="utf-8"))
    if args.only:
        cases = [c for c in cases if any(c["folder"].startswith(p) for p in args.only)]

    client = None
    if args.mode == ai_provider.MODE_GEMINI:
        from src import gemini_client
        client = gemini_client.GeminiClient()

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    rows = []
    for index, case in enumerate(cases):
        folder = REHEARSAL_DIR / case["folder"]
        if index and client is not None:
            time.sleep(SECONDS_BETWEEN_REQUESTS)
        result = run_case(folder, args.mode, client)
        (RESULTS_DIR / f"{case['folder']}.json").write_text(
            json.dumps(result, indent=2, default=str), encoding="utf-8")
        row = score(case, result, folder)
        rows.append(row)
        status = "PASS" if row["passed"] else "FAIL"
        print(f"{status}  {case['folder']:30} expected {case['current_rules_expectation']:12} got {row['flag']}")

    # Merge with earlier results when only some cases were re-run.
    merged_path = RESULTS_DIR / "_scores.json"
    previous = json.loads(merged_path.read_text(encoding="utf-8")) if args.only and merged_path.exists() else []
    by_folder = {r["folder"]: r for r in previous} | {r["folder"]: r for r in rows}
    ordered = [by_folder[c["folder"]] for c in json.loads(key_path.read_text(encoding="utf-8"))
               if c["folder"] in by_folder]
    merged_path.write_text(json.dumps(ordered, indent=2), encoding="utf-8")
    write_report(ordered, args.mode)
    print(f"\nReport: {REPORT_PATH}")
    return 0 if all(r["passed"] for r in ordered if r["group"] != "probe") else 2


if __name__ == "__main__":
    sys.exit(main())
