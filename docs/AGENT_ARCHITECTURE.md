# Agent Architecture: from LLM Workflow to Gemini Agent

The Loan Pre-screener has two ways to screen an application. Both use the
same business rules, the same Gemini model and the same database:

| Engine | Setting | Who decides the next step |
|---|---|---|
| **Fixed workflow** (default) | `SCREENING_ENGINE = "workflow"` | Python: a fixed sequence of steps |
| **Gemini agent** | `SCREENING_ENGINE = "agent"`, or `python main.py --mode agent` | Gemini, by calling tools (native function calling) |

This is a **Gemini** agent built on the Gemini API's function calling. It is
not Claude Managed Agents, which this project still has no access to (see
`docs/CMA_INTEGRATION.md`).

---

## 1. Why the change

The evaluator's point was correct. In the fixed workflow
(`screening_service.screen_application`, Gemini mode), Python runs every step
in a fixed order and asks Gemini for only two things: a structured extraction
and the credit summary. The model never chooses an action, never sees what an
action returned, and never decides what to do next. That is an LLM-assisted
workflow, not an agent.

An agent needs four things:
- a goal;
- tools it can call;
- a loop in which it sees each tool's result;
- the freedom to choose its next action from that result.

The new `src/screening_agent.py` provides all four. Python remains in charge
of what must never be left to a model: the policy, the evidence checks and the
final flag.

## 2. The agent at a glance

```
           ┌──────────── Gemini orchestrator (function calling, mode AUTO) ────────────┐
 goal  ───►│ system instructions: goal + rules + policy (eligibility_rules.json)        │
 SKILL.md  │                     + SKILL.md §1 Business Objective                       │
           │      ▲ tool results (short JSON)              │ function calls             │
           └──────┼────────────────────────────────────────┼────────────────────────────┘
                  │                                        ▼
        AgentSession (own session ID + state + trace) ─ Python tool executor + guardrails
            read_application_documents        check_document_completeness
            extract_financial_information ──► existing Gemini extraction (prompt v2)
                                               + automatic citation validation
            validate_extracted_evidence       check_eligibility_and_consistency
            determine_screening_outcome ────► existing Python rule engine (the flag)
            generate_credit_summary ────────► existing validated Gemini summary
```

| Element | What it is in this project |
|---|---|
| **Goal** | "Produce a complete, evidence-backed preliminary screening of one application by using the tools." |
| **System instructions** | Goal, rules ("never approve or reject, never decide or restate a different flag, never invent values"), the approved policy read from `config/eligibility_rules.json`, and `SKILL.md` section 1. About 450 tokens. |
| **Tools** | 7 Python functions, declared to Gemini as `FunctionDeclaration`s (section 3). |
| **Execution environment** | The app's own Python process, on Streamlit Community Cloud or a local machine. The agent has no shell, file system or network access. It can only call the 7 tools, and they work only on the documents of its own session. |
| **Model** | `gemini-3.5-flash-lite` (unchanged), temperature 0, at most 1,024 output tokens per orchestration turn. Function calling was confirmed live on 24 Dec 2026. |
| **Session** | Every run gets an ID such as `AGENT-3F9C1A2B7D40` and its own `AgentSession`: documents, results so far, counters and trace. Nothing is shared between runs or users. |

## 3. The tools

Each tool reuses an existing, tested function, so no business logic was
rewritten. A tool returns a **short** result to the model, and the full data
stays in the session. This is also why document text is not resent on every
turn, which keeps the cost down.

| Tool | Reuses | Needs first | Returns to the model |
|---|---|---|---|
| `read_application_documents` | `document_reader.read_application_documents` | — | Each document: present / readable, number of pages |
| `check_document_completeness` | `completeness_checker.check_completeness` | read | Complete / Incomplete, what's missing |
| `extract_financial_information` | `gemini_extractor.extract_with_gemini` (prompt v2) | read | How many fields were verified, rejected or not found |
| `validate_extracted_evidence` | `ai_validator` results (validation runs inside extraction) | extract | Each value, whether it was verified, its source page, blocking issues |
| `check_eligibility_and_consistency` | `eligibility_checker`, `risk_checker` | completeness, validation | Each rule's Pass/Fail, and the risks found (salary, name, EMI, tenure) |
| `determine_screening_outcome` | `screening_service.assemble_result` → `_determine_overall_flag` | eligibility | The flag and its reason, marked "decided by the Python rule engine" |
| `generate_credit_summary` | `ai_summary_generator.generate_ai_credit_summary` | outcome | Whether the AI summary passed validation, or the template was used |

`validate_extracted_evidence` takes one optional argument, `field_names`,
which limits the fields reported in detail. The other tools take no
arguments. All arguments are validated with pydantic, and unknown arguments
are refused.

## 4. Guardrails: what Python enforces

The agent chooses the order and grouping of the steps. It cannot skip a step,
weaken a check or change the outcome.

| Guardrail | How it is enforced |
|---|---|
| Mandatory steps | Every tool lists its prerequisites. A call made too early is refused with "Run X first". The run counts as complete only when all 7 tools have run; if the agent stops early, it is told which steps are still missing (at most 2 reminders). |
| Evidence validation can't be skipped | Citation checking runs **inside** extraction, whatever the agent does. A failed citation withholds that value from the rules and forces **Refer**. |
| The flag is Python's | `determine_screening_outcome` calls the same `_determine_overall_flag` as the workflow (Refer > Not eligible > Eligible). The agent's text is never read for a decision, and the tool takes no arguments, so a `screening_flag` argument is refused. |
| Policy can't be changed | Thresholds come only from `config/eligibility_rules.json`. No tool accepts a threshold. |
| Summary is checked | The AI summary must pass the existing fact validator, or the template summary is used. If the agent never asks for a summary, Python uses the template without making another model call. |
| No unknown actions | Tools that don't exist (e.g. `approve_loan`) are refused. |
| Privacy | Account numbers are never included in tool results. Documents are masked before extraction, as before. The model's private reasoning is never requested or stored; only the count of thinking tokens is kept. |

## 5. Limits, errors and fallback

| Limit | Value |
|---|---|
| Model turns | 10 |
| Tool calls | 14 |
| Calls of the same tool | 3 (a repeat returns the earlier result) |
| Failures of the same tool | 2 (extraction may be retried once) |
| Invalid calls in a row | 3 (unknown tool, bad arguments or missing prerequisite) |
| Whole run | 180 seconds |
| Each Gemini request | 90 seconds, plus 2 retries on 429 or 5xx errors (unchanged) |

**Fallback.** If the agent stops **before** the outcome is determined, the
fixed workflow screens the application instead. That covers an API error, a
limit being reached or repeated invalid calls. The result says so plainly:
- `agent_run.status = "fallback"`, with the reason;
- the execution mode reads "… — fallback after the agent stopped";
- the prompt version is `3.0 (agent fallback)`, so these runs never mix with
  the 2.0 benchmark in Power BI.

The failed agent attempt's tokens are included in that run's usage.

If the agent stops **after** the outcome is determined, the run is kept with
status `completed_by_guardrail`, and Python supplies the template summary.

## 6. The agent loop

```
contents = [task]
for turn in 1..10:
    reply = Gemini(system instructions, contents, 7 function declarations)
    contents += reply.content            # unchanged: keeps Gemini 3 thought signatures
    if reply has function calls:
        for each call: validate name + arguments + prerequisites → run tool → short result
        contents += function responses   # the agent sees every result
        stop if 3 invalid calls in a row
    elif all 7 mandatory tools have run:
        done                             # closing sentence kept for the trace
    else:
        remind the agent which steps are missing (at most 2 times)
raise AgentError("turn limit")  →  fallback
```

Gemini 3 models attach a **thought signature** to each function call. The
model's reply is appended to the conversation exactly as received, so the
signature goes back with the next request, as the API requires.

## 7. What the user sees

- **Results page**: a new expander, **"Agent execution trace"**, showing:
  - the session ID, the status, the number of model turns and tool calls, and
    the time taken;
  - one table row per step: who acted (Gemini, Tool, Guardrail or Fallback),
    the step, its status (ok, error or refused), a one-line result, the
    seconds taken, and tokens for the steps that called Gemini.
- **Screening status panel**: each agent step appears live as it happens.
- **Command line**: `python main.py --mode agent --application APP001
  --authorize-external-ai` prints the same trace.

## 8. Dashboard, PostgreSQL and Power BI

Agent runs produce the same 28-column record through the same
`dashboard_storage`. The PostgreSQL write, duplicate prevention (Run ID) and
newer-only status updates are therefore unchanged, and Power BI needs no
change:

| Column | Agent run | Fallback run |
|---|---|---|
| Execution Mode | `Gemini Agent (function calling)` | `Gemini AI (Google Gemini API) — fallback after the agent stopped` |
| Prompt Version | `3.0 (agent)` | `3.0 (agent fallback)` |
| Tokens / Estimated Cost | All requests: orchestration turns, extraction and summary | Including the failed agent attempt |

The existing cost-reduction measures compare versions `1.0 (baseline)` and
`2.0 (optimised)` only, so the 42% benchmark is unaffected. Agent runs appear
in the totals and the run history.

## 9. Measured results

### Benchmark, 24 Dec 2026: 24 of 24 cases pass

Run with `python scripts/benchmark_agent.py`, with the fallback disabled so
every result is the agent's own. Nothing was written to the dashboard. The
per-case detail is in [AGENT_BENCHMARK.md](AGENT_BENCHMARK.md).

- **Cases:** 8 sample applications, the APP009 layout variant, and the 15
  graded rehearsal cases (the policy probe excluded).
- **Checks** (as in the rehearsal): the correct flag, every missing document
  found, every rule and risk citing its document, no AI citation rejected, no
  full account number in the result, and the agent completing on its own.
- **Result: 24 / 24 pass.** All 24 flags match. All 24 runs completed without
  fallback and without a guardrail finishing a step. All 24 credit summaries
  are Gemini summaries that passed validation.
- **Behaviour.** The agent used **2 to 6 model turns** (average 3.3):

  | Turns | Cases |
  |---|---|
  | 2 | 7 |
  | 3 | 7 |
  | 4 | 7 |
  | 5 | 2 |
  | 6 | 1 |

  Sometimes it planned several steps at once; sometimes it read each result
  first.
- **Guardrail at work.** In 2 cases (r01, r12) the agent tried to pass its own
  summary text into `generate_credit_summary`. Python refused it as an
  invalid argument, and the agent then called the tool correctly.

### Cost, compared like-for-like

Each figure covers everything for one application: extraction, the summary
and, for the agent, the orchestration turns.

| Engine | Average tokens | Average cost | vs baseline v1.0 |
|---|---|---|---|
| Baseline v1.0 | 6,226 | ₹0.558 | — |
| **Optimised workflow v2.0** (default) | 3,671 | **₹0.331** | **−41%** |
| **Gemini agent**, 9 sample applications | 9,180 | **₹0.494** | −11.5% |
| Gemini agent, all 24 cases | 8,788 | ₹0.490 (₹0.38–0.61) | −12% |

Where the agent's tokens go, per case on average:

| Part | Tokens |
|---|---|
| Orchestration turns | 4,837 |
| Extraction tool (same as the workflow) | 2,580 |
| Summary tool (same as the workflow) | 1,371 |

**Conclusions:**
- The agent costs about **49% more than the optimised workflow**, and all of
  the difference is the orchestration. Every turn resends the instructions,
  the 7 tool declarations and the conversation so far.
- It still costs less than the original v1.0 workflow, but it does **not**
  meet the 30% cost-reduction target. The workflow does, which is why the
  workflow stays the default.
- No thinking tokens were reported. 7 requests out of 134 were retried after
  transient errors, and each retry is counted in the figures above.

## 10. Technical walkthrough: workflow vs agent

**The same application, both ways.**

*Fixed workflow*: Python is the orchestrator.
```
Python: read documents
Python: Gemini call 1 — extract fields (structured JSON)
Python: validate citations → completeness → eligibility → risks → flag
Python: Gemini call 2 — credit summary
```
The model is called twice and never decides anything.

*Agent*: Gemini is the orchestrator, and Python is the toolbox and the referee.
```
Gemini turn 1: "call read_application_documents, check_document_completeness,
               extract_financial_information, validate_extracted_evidence,
               check_eligibility_and_consistency, determine_screening_outcome,
               generate_credit_summary"
Python:        runs each call in order, checking prerequisites
               (extraction → Gemini sub-call; summary → Gemini sub-call)
               → 7 short results back to Gemini
Gemini turn 2: reads the results → "The loan application screening is complete."
Python:        every mandatory step ran → result stored, flag = Eligible (rule engine)
```

**What changed, and what did not:**

| | Workflow | Agent |
|---|---|---|
| Who chooses the next step | Python code | Gemini |
| Model sees the step results | No | Yes, every tool result |
| Can react to a problem | No | Yes: a refused call, a failed extraction or missing documents come back as results, and the agent acts on them (offline tests cover each case) |
| Mandatory checks | Hard-coded order | Prerequisites and a completion check |
| Who decides the flag | Python rule engine | **The same Python rule engine** |
| Thresholds, prompts v2, masking, evidence validation | — | **Unchanged and reused** |
| Gemini requests per application | 2 | 4–8 (2–6 orchestration turns + 2 tool sub-calls); benchmark average 5.3 |
| Cost per application (benchmark) | **₹0.331** | ₹0.494 |
| Default | **Yes** | Switch on with `SCREENING_ENGINE = "agent"` |

**Why the flag stays with Python.** A lending pre-screen must be repeatable
and auditable. The model's judgement is used where it helps: choosing the
steps, reading documents and writing the summary. It is never used where a
regulator would ask "which rule?", which is the eligibility decision.

## 11. Files

| File | Role |
|---|---|
| `src/screening_agent.py` | Goal, instructions, tools, guardrails, loop, limits, fallback, trace |
| `src/gemini_client.py` | `generate_with_tools()` (new), and `_send()`, the shared retry loop |
| `src/ai_provider.py` | `agent` mode and the `SCREENING_ENGINE` switch |
| `src/screening_service.py` | `assemble_result()`, shared by both engines; `mode="agent"` routes to the agent |
| `app.py` | Engine choice, live step display, "Agent execution trace" expander |
| `main.py` | `--mode agent` and the printed trace |
| `tests/test_screening_agent.py` | 35 offline tests |
| `scripts/benchmark_agent.py` | The 24-case benchmark (fallback disabled; no dashboard writes) |
