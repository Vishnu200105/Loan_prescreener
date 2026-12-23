# Complete Beginner Learning Guide

This guide teaches every concept this project uses, from first principles,
and points at the real code in this repository that demonstrates it. Read it
alongside `docs/CODE_WALKTHROUGH.md`, which walks through the files in
execution order.

---

## Part 1 — Python Fundamentals

**Python** is the programming language this whole project is written in —
readable, beginner-friendly, and dominant in AI/data tooling.

**Virtual environment (`.venv`)** — an isolated copy of Python and its
installed packages, kept separate from the rest of your machine, so this
project's dependencies never conflict with another project's. You created
yours with `python -m venv .venv` and activate it before running anything.

**pip** — Python's package installer. `pip install -r requirements.txt`
reads `requirements.txt` and installs every listed package at the pinned
version.

**Libraries / packages** — reusable code someone else wrote (`pypdf`,
`reportlab`, `streamlit`, `python-dotenv`, `pytest`) that you install instead
of writing yourself.

**Imports** — `from src import screening_service` at the top of `app.py` and
`main.py` makes that module's functions usable in this file.

**Variables** — named storage, e.g. `result = screening_service.screen_application(...)`
in `main.py`.

**Data types** — `str` (text, e.g. an applicant name), `int`/`float`
(numbers, e.g. `45000` for income), `bool` (`True`/`False`, e.g.
`field["available"]`), `None` (explicitly "no value", used throughout this
project instead of a fake zero).

**Strings** — text values, built with f-strings everywhere in this project,
e.g. `f"Net Salary: INR {net_salary}"` in `scripts/generate_sample_data.py`.

**Numbers** — used for every financial figure; see
`eligibility_checker._check_emi_ratio()` for arithmetic on them
(`total_emi = existing + proposed`).

**Lists** — ordered collections, e.g. `result["risks"]` is a list of risk
dictionaries, and `completeness["missing_documents"]` is a list of file
names.

**Dictionaries** — key/value collections, the single most-used data
structure in this project. Every extracted field, every risk, every
eligibility rule result is a dict. Example from `mock_extractor.py`:
```python
{"value": 45000, "available": True, "source_document": "salary_slip.pdf",
 "page_number": 1, "json_path": None, "supporting_text": "Net Salary: INR 45000"}
```

**Tuples** — fixed-size, ordered, immutable groupings; used in
`screening_service._determine_overall_flag()`, which returns
`(flag, reason)` — two related values as one object.

**Functions** — named, reusable blocks of code, e.g. `mask_account_number()`
in `src/masking.py`.

**Function parameters** — the inputs a function accepts, e.g.
`check_eligibility(fields, rules)` takes the extracted fields and the parsed
rules config.

**Return values** — what a function hands back to its caller, e.g.
`check_eligibility()` returns a `list` of three rule-result dicts.

**Conditions (`if` / `elif` / `else`)** — branch on a value, e.g. in
`eligibility_checker._check_minimum_income()`:
```python
if not income_field.get("available"):
    ...  # Not evaluated
elif not _is_valid_positive_number(value):
    ...  # Not evaluated
else:
    passed = value >= threshold  # Pass or Fail
```

**Loops (`for`)** — repeat over a collection, e.g.
`for document_name in required_documents:` in `completeness_checker.py`.

**Exception handling (`try` / `except`)** — catch and handle an error
instead of crashing, e.g. `document_reader.read_json_document()` catches
`json.JSONDecodeError` to report a malformed file as "unreadable" rather
than letting the whole application crash.

**Modules** — a single `.py` file, e.g. `src/masking.py` is one module.

**Packages** — a folder of modules with an `__init__.py`, e.g. `src/` is a
package, which is why other files can `from src import masking`.

**`__init__.py`** — an (often empty) file that marks a folder as an
importable Python package. `src/__init__.py` and `tests/__init__.py` in this
project are empty — their only job is to exist.

**`if __name__ == "__main__":`** — a guard that only runs the code inside it
when the file is executed directly (`python main.py`), not when it is
imported by something else. See the bottom of `main.py` and
`scripts/generate_sample_data.py`.

---

## Part 2 — Document Processing

**JSON** — a text format for structured data (`{"key": "value"}`), used for
`applicant_details.json` and `config/eligibility_rules.json`.

**JSON objects** — the `{...}` structure itself; in Python, a JSON object
becomes a `dict` once parsed.

**JSON reading** — `json.loads(text)` (from a string) or `json.load(file)`
(from an open file); see `document_reader.read_json_document()`.

**JSON writing** — `json.dump(data, file, indent=2)`; see
`summary_generator.generate_json_report()`.

**File handling** — opening, reading and writing files; this project mostly
uses `pathlib.Path` methods (`path.read_text()`, `path.write_bytes()`)
instead of the older `open(...)` pattern.

**Pathlib** — Python's modern, object-oriented way of working with
filesystem paths (`Path("data") / "application_001" / "salary_slip.pdf"`),
used everywhere in this project instead of string concatenation — it also
handles Windows vs. other path separators automatically.

**PDF documents** — a page-based document format. `pypdf` can open one and
pull out its text content, page by page.

**Text-based PDFs** — a PDF where the text was placed as actual text (as
ReportLab does when generating `salary_slip.pdf`), so it can be extracted
directly, character by character.

**Scanned PDFs** — a PDF that is really just a picture of a document, with
no real text layer. `pypdf` can open the file but `extract_text()` comes
back empty. `document_reader.read_pdf_document()` detects this
(`STATUS_SCANNED_UNSUPPORTED`) and reports it honestly instead of pretending
OCR happened.

**pypdf** — the library this project uses to open PDFs and extract text
page by page (`PdfReader(path).pages[i].extract_text()`).

**PDF page extraction** — reading one page's text at a time, which lets this
project cite an exact page number as evidence (see the `page_number` field
everywhere).

**Regular expressions (regex)** — a pattern language for finding text, e.g.
`r"Net Salary:\s*INR\s*([\d,]+)"` in `mock_extractor.py` finds the label
"Net Salary: INR" followed by a number and captures just the number.

**Structured information extraction** — turning unstructured text ("Net
Salary: INR 45000") into a structured value (the integer `45000`, with
evidence of where it came from) — this is the entire job of
`mock_extractor.py`.

---

## Part 3 — Application Development

**Modular programming** — splitting a program into separate files, each with
one job (`document_reader.py` only reads, `masking.py` only masks, etc.), so
each piece is easy to understand, test and replace on its own.

**Separation of responsibilities** — the specific discipline behind this
project's `src/` layout: reading, extracting, checking completeness,
evaluating rules, assessing risk, masking and reporting are all different
files, and `screening_service.py` is the only place that combines them.

**Configuration-driven development** — numeric business thresholds live in
`config/eligibility_rules.json`, not hardcoded in Python, so a policy change
never requires editing code.

**Business rules** — the three eligibility checks (income, EMI ratio,
tenure) plus the required-document list; documented in plain language in
`skills/loan-eligibility/SKILL.md` and implemented in
`eligibility_checker.py` / `completeness_checker.py`.

**Validation** — checking that data is present, well-typed and sane before
trusting it, e.g. `completeness_checker.MANDATORY_JSON_FIELDS` and the
`_is_valid_positive_number()` checks in `eligibility_checker.py`.

**Application orchestration** — one function that calls the others in the
right order and combines their results: `screening_service.screen_application()`.

**Data masking** — hiding part of a sensitive value, e.g.
`masking.mask_account_number()` turning `000000004521` into `XXXXXXXX4521`.

**Evidence** — a record of exactly where a value came from (document, page
or JSON path, and the actual text/value) — see `evidence_manager.py`.

**Citations** — evidence attached to a specific claim (a rule result or a
risk), so a credit officer can verify it against the source document
themselves rather than trusting the software blindly.

**Report generation** — producing a human-readable PDF (`ReportLab`) and a
machine-readable JSON file from the same result dict; see
`summary_generator.py`.

**Error handling** — see "Exception handling" above; applied throughout
`document_reader.py` so a bad file never crashes the whole screening run.

**Logging** — this project keeps things simple and prints to the console
(`main.py`) rather than using Python's `logging` module; anything printed
goes through the same masked result dict, so sensitive values are never
exposed even in console output.

**Testing** — see Part 5 ("Testing," below, in the AI section is wrong —
testing is covered in depth in `docs/CODE_WALKTHROUGH.md`'s per-module
sections and in `docs/TEST_RESULTS.md`).

---

## Part 4 — Streamlit

**What is Streamlit?** A Python library that turns a plain `.py` script into
an interactive web application — no HTML, CSS or JavaScript required (though
this project adds a little CSS for styling, in `app.py`'s `inject_css()`).

**How does Streamlit create a web app?** Running `streamlit run app.py`
starts a small local web server; your browser connects to it and renders
whatever Streamlit commands (`st.header`, `st.button`, etc.) your script
calls, top to bottom.

**How does the browser interact with Python?** Every time you click a
button or change a widget, Streamlit re-runs your entire script from top to
bottom in the background and sends the browser the new output — this is why
`st.session_state` (below) matters: it is the only thing that survives
between those re-runs.

**How does file upload work?** `st.file_uploader(...)` gives you back an
in-memory file-like object (or `None` if nothing was uploaded) — see the
three uploaders in `app.py`'s `render_new_application_page()`.

**What is session state?** `st.session_state` is a dict-like object that
Streamlit keeps alive across re-runs for one browser session. This project
stores the last screening result in
`st.session_state["screening_result"]` so clicking a download button later
does not lose it or trigger a re-screen.

**What is a widget?** Any interactive UI element Streamlit provides —
`st.button`, `st.file_uploader`, `st.radio`, `st.download_button`, etc.

**What is a sidebar?** A persistent panel on the left; this project uses
`st.sidebar.radio(...)` for page navigation in `app.py`'s `main()`.

**How are KPI cards created?** This project has no built-in "card" widget,
so `app.py`'s `kpi_card()` builds one with a small HTML/CSS snippet and
renders it via `st.markdown(..., unsafe_allow_html=True)`.

**How are tables displayed?** `st.table(list_of_dicts)` — see the Document
Completeness and Eligibility Assessment tables in
`render_screening_results_page()`.

**How are download buttons implemented?** `st.download_button(label, data=bytes, file_name=...)`
— this project generates the PDF/JSON bytes in memory (never writing to
disk) via `summary_generator.generate_pdf_summary_bytes()` /
`generate_json_report_bytes()`.

**How does Streamlit call the screening service?** Directly — `app.py`
imports `src.screening_service` and calls
`screening_service.screen_application(...)` or
`screening_service.screen_uploaded_files(...)`, exactly like `main.py` does.
There is no HTTP call involved.

**What happens when the screening button is clicked?** Streamlit re-runs the
script; the `if run_clicked:` block executes, calls
`screening_service.screen_uploaded_files()`, stores the result in
`st.session_state`, and the next re-run (triggered by Streamlit itself)
renders the success message.

---

## Part 5 — AI Fundamentals

**Artificial intelligence (AI)** — software that performs tasks normally
requiring human judgment, such as reading a document and deciding whether it
is complete.

**Large language models (LLMs)** — AI models (like Claude) trained on huge
amounts of text, able to read, reason about and generate natural language.
**This project's current extraction (`mock_extractor.py`) is NOT an LLM** —
it is plain regex pattern matching. The LEARNING_GUIDE and the application UI
are both explicit about this distinction.

**Prompts** — the instructions/text you give an LLM to get a response.

**Context** — the text an LLM has available when generating a response
(the conversation so far, any documents provided, etc.).

**Tokens** — the small chunks of text (roughly parts of words) an LLM
processes and is billed by.

**API (in the AI sense)** — see Part 1; here specifically the Claude API,
Anthropic's HTTP interface to its models.

**API key** — see Part 1; `ANTHROPIC_API_KEY` in `.env`, never committed,
never printed, not yet configured in this environment.

**SDK** — see Part 1; Anthropic's official Python SDK for calling the Claude
API conveniently from Python.

**AI agents** — an LLM given a goal, tools, and the ability to take multiple
steps toward that goal, rather than a single prompt/response turn.

**Tools** — functions an agent is allowed to call to do something in the
real world (read a file, search the web, run code).

**Skills** — structured business-knowledge documents an agent can draw on;
see `skills/loan-eligibility/SKILL.md` and `docs/CMA_INTEGRATION.md` Section
1.

**Plugins** — packaged extensions to Claude Code / Claude's tooling that add
new capabilities (not directly used by this project today).

**Agent environments** — the sandboxed execution context a managed agent
runs inside (see `docs/CMA_INTEGRATION.md`).

**Agent sessions** — one run of an agent inside its environment (see
`docs/CMA_INTEGRATION.md`).

**Claude Chat** — Anthropic's conversational web/app interface to Claude.

**Claude Code** — the CLI-based coding assistant used to build this very
project.

**Claude Cowork** — Anthropic's collaborative workspace product for using
Claude alongside a team.

**Claude Managed Agents** — see `docs/CMA_INTEGRATION.md` in full; the
platform this project's extraction module is designed to eventually plug
into.

**Local extraction versus AI extraction** — the single most important
distinction in this whole project: everything running today is deterministic
Python/regex code with no model involved (`APP_MODE=mock`). A future,
genuinely AI-driven extraction step (`APP_MODE=live`, via Claude Managed
Agents) has not been built yet — `src/claude_agent.py` raises a clear error
rather than pretending otherwise. The application always displays "Local /
Mock" as its execution mode while this remains true.
