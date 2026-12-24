"""
app.py

Streamlit frontend for the Loan Application Pre-screener.

This file only handles presentation (pages, widgets, layout). All business
logic — reading documents, extracting fields, checking completeness,
evaluating eligibility, identifying risks, masking and reporting — lives in
src/screening_service.py and the modules it calls, which is the same code
path used by main.py (the CLI) and the automated tests. Nothing in this
file re-implements screening logic.

Extraction always runs through the Google Gemini API. There is no execution
mode selector: the frontend is single-purpose, so nothing here asks the user
to choose an engine or reports which one was used. The other engines still
exist in the codebase — local regex via `main.py --mode local`, and the
Claude Managed Agents placeholder — and remain covered by the test suite.

Authorization to send documents to an external AI provider is governed by
ALLOW_EXTERNAL_AI in .env and enforced inside GeminiClient, not by a widget
on this page.


VISUAL DESIGN NOTES
-------------------
The data marks here follow a validated palette rather than taste:

* Status never rides on hue alone. Green #0aac23 and red #dc3c3d measure
  ΔE 4.0 under deuteranopia — a red/green pass/fail pair is invisible to a
  red-green colourblind reader. Every status therefore carries an ICON and a
  WORD as well as a colour, and the meters add a third channel (bar position
  relative to the threshold marker).
* #fbb315 (warning) sits at 1.82:1 on white, so it is only ever a mark fill,
  never text ink. Status text uses dark inks (--good-ink / --crit-ink).
* Meters use one hue, light→dark: the track is a lighter step of the same
  blue ramp as the fill, so the state reads across the whole bar.
* `tabular-nums` is applied to columns of figures only, never to large
  standalone values, where it reads loose.

Forms were chosen by the data's job, not by habit:

* Screening flag = one headline → hero figure (exactly one per view).
* Financial headlines = KPI row of stat tiles.
* Three rules, each a ratio against its own limit → meter list.
* Citation verification = one whole split into three → thin segmented bar
  with the figures listed beside it.
* Evidence = provenance rows, not a wide table: a quote column inside a
  dataframe squeezes every other column into unreadability.


Start with:
    python -m streamlit run app.py
"""

import html
import json
import time
from pathlib import Path

import streamlit as st

from src import (
    ai_provider,
    ai_summary_generator,
    dashboard_exporter,
    dashboard_storage,
    gemini_client,
    screening_service,
    summary_generator,
)

PROJECT_ROOT = Path(__file__).resolve().parent
DATA_DIR = PROJECT_ROOT / "data"

MAX_UPLOAD_SIZE_BYTES = 5 * 1024 * 1024  # 5 MB, configurable here.

# Status is icon + word + colour, in that order of importance. The icon and
# the word are what make it readable without colour vision.
FLAG_META = {
    "Eligible":     {"icon": "✓", "ink": "var(--good-ink)", "fill": "var(--good)"},
    "Not eligible": {"icon": "✕", "ink": "var(--crit-ink)", "fill": "var(--crit)"},
    "Refer":        {"icon": "!", "ink": "var(--warn-ink)", "fill": "var(--warn)"},
}

STATUS_META = {
    "Pass":          {"icon": "✓", "ink": "var(--good-ink)", "fill": "var(--good)"},
    "Fail":          {"icon": "✕", "ink": "var(--crit-ink)", "fill": "var(--crit)"},
    "Not evaluated": {"icon": "–", "ink": "var(--ink-2)",    "fill": "var(--rule)"},
}

RISK_ICONS = {
    "Missing document": "📄",
    "Unreadable document": "🗂️",
    "Missing mandatory field": "📝",
    "Salary mismatch": "💱",
    "Applicant name inconsistency": "👤",
    "Invalid financial value": "🚫",
}

PAGE_ORDER = [
    "Home",
    "Screen Application",
    "Results",
    "Eligibility Rules",
]
PAGE_ICONS = {
    "Home": "🏠",
    "Screen Application": "📝",
    "Results": "📊",
    "Eligibility Rules": "⚖️",
}

APPLICATION_HINTS = {
    "application_001": "Clean documents, strong income.",
    "application_002": "Clean documents, higher income.",
    "application_003": "Income below the policy minimum.",
    "application_004": "EMI load is high relative to income.",
    "application_005": "Short employment tenure.",
    "application_006": "Bank statement not provided.",
    "application_007": "Salary figures differ between documents.",
    "application_008": "Salary slip not provided.",
}

REQUIRED_DOC_META = [
    ("applicant_details", "applicant_details.json", "📝", "Applicant Details", "JSON file"),
    ("salary_slip", "salary_slip.pdf", "💵", "Salary Slip", "PDF file"),
    ("bank_statement", "bank_statement.pdf", "🏦", "Bank Statement", "PDF file"),
]

# Which rules are floors and which are caps. A meter cannot be read without
# this: "past the marker" is good for a floor and bad for a cap.
RULE_DIRECTION = {
    "Minimum monthly income": "floor",
    "Maximum EMI-to-income ratio": "cap",
    "Minimum employment tenure": "floor",
}

RULE_UNITS = {
    "Minimum monthly income": "currency",
    "Maximum EMI-to-income ratio": "percent",
    "Minimum employment tenure": "months",
}


# ----------------------------------------------------------------------
# Cached, read-only lookups (avoids re-reading disk on every rerun)
# ----------------------------------------------------------------------

@st.cache_data
def get_rules() -> dict:
    return screening_service.load_rules()


@st.cache_data
def get_application_folders() -> list:
    return screening_service.list_sample_applications()


@st.cache_data
def get_ai_test_application_folders() -> list:
    return screening_service.list_ai_test_applications()


@st.cache_data
def get_applicant_summary(folder_name: str, base_dir: str | None = None) -> dict:
    """Light-weight, display-only read of one application's JSON — not the real extractor."""
    folder_path = Path(base_dir or DATA_DIR) / folder_name
    details_path = folder_path / "applicant_details.json"
    available_docs = {
        doc for _key, doc, _icon, _label, _hint in REQUIRED_DOC_META
        if (folder_path / doc).exists()
    }
    name, app_id = "Unknown Applicant", folder_name
    if details_path.exists():
        try:
            data = json.loads(details_path.read_text(encoding="utf-8"))
            name = data.get("applicant_name", name)
            app_id = data.get("application_id", app_id)
        except (json.JSONDecodeError, OSError):
            pass
    return {"name": name, "application_id": app_id, "available_docs": available_docs}


# ----------------------------------------------------------------------
# CSS — design tokens first, then components built on the tokens
# ----------------------------------------------------------------------

def inject_css() -> None:
    st.markdown(
        """
        <style>
        :root {
            /* Surfaces and ink */
            --surface:   #ffffff;
            --plane:     #f7f8fa;
            --ink:       #191919;
            --ink-2:     #666666;
            --grid:      #e7e7e7;
            --rule:      #c2c2c2;
            --border:    rgba(11,11,11,0.10);

            /* Brand chrome (navigation only — never a data mark) */
            --brand:     #0b3d91;
            --brand-ink: #0b3d91;

            /* Sequential blue ramp: meter fill and its lighter track */
            --blue-450:  #257de0;
            --blue-250:  #84b9f3;
            --blue-100:  #cce3fd;

            /* Status fills. Never used as text ink — see the module docstring. */
            --good:      #0aac23;
            --warn:      #fbb315;
            --crit:      #dc3c3d;
            /* Status inks: dark enough to read on white. */
            --good-ink:  #006c10;
            --warn-ink:  #8a5a00;
            --crit-ink:  #b3201f;

            /* One spacing scale. Every gap below is a multiple of 4px. */
            --sp-1: 4px;  --sp-2: 8px;  --sp-3: 12px;
            --sp-4: 16px; --sp-5: 20px; --sp-6: 24px;
            --radius: 10px;
        }

        .main { background-color: var(--plane); }
        .block-container { padding-top: 1.4rem; padding-bottom: 2.5rem; max-width: 1400px; }

        h1, h2, h3 { color: var(--brand-ink); font-family: system-ui, -apple-system, 'Segoe UI', sans-serif; }
        .main h2 { margin: 0 0 var(--sp-4) 0 !important; font-size: 1.5rem; }
        .main h3 { margin: var(--sp-6) 0 var(--sp-3) 0 !important; font-size: 1.05rem;
                   letter-spacing: .01em; }
        hr { margin: var(--sp-5) 0 !important; border-color: var(--grid) !important; }

        /* ---------- Sidebar ---------- */
        section[data-testid="stSidebar"] {
            background: linear-gradient(180deg, #0b1f3f 0%, #0a1830 100%);
        }
        section[data-testid="stSidebar"] * { color: #e7ecf7 !important; }
        .sidebar-brand {
            font-size: 1.1rem; font-weight: 700; color: #ffffff !important;
            letter-spacing: .01em; margin-bottom: var(--sp-5); display:block;
        }
        section[data-testid="stSidebar"] button {
            text-align: left !important; justify-content: flex-start !important;
            border-radius: 8px !important; margin-bottom: var(--sp-1) !important;
            border: 1px solid rgba(255,255,255,0.10) !important;
        }
        section[data-testid="stSidebar"] button[kind="secondary"] {
            background: rgba(255,255,255,0.04) !important;
        }
        section[data-testid="stSidebar"] button[kind="primary"] {
            background: #fbbf24 !important; border: none !important;
        }
        section[data-testid="stSidebar"] button[kind="primary"] p {
            color: #1e293b !important; font-weight: 700 !important;
        }

        /* ---------- Page header ----------
           The Back button gets its OWN full-width row and sizes to its text.
           Putting it in a narrow column (the [1,14] split used before) made
           the column, not the label, decide the width: at 1/15 of the
           viewport "<- Back" wrapped to three lines. A button that sizes to
           its content cannot wrap, at any viewport width. */
        h2.page-head { margin: var(--sp-2) 0 var(--sp-5) 0 !important; }
        /* No button label may wrap. A wrapped label is always a layout bug,
           never a deliberate design, and it is what turned "<- Back" into
           three stacked lines. */
        div[data-testid="stButton"] > button { white-space: nowrap !important; }

        /* ---------- Stat tile ----------
           Content is TOP-aligned, not vertically centred, and the label has a
           fixed two-line box. That is what keeps the values on one baseline
           across a row when one label wraps and another does not. */
        .tile {
            background: var(--surface); border: 1px solid var(--border);
            border-radius: var(--radius); padding: var(--sp-4);
            height: 100%; display: flex; flex-direction: column;
            align-items: flex-start; justify-content: flex-start;
        }
        .tile-label {
            font-size: 0.72rem; color: var(--ink-2); font-weight: 600;
            text-transform: uppercase; letter-spacing: .05em;
            line-height: 1.25; min-height: 2.5em;
            display: flex; align-items: flex-start;
        }
        .tile-value {
            font-size: 1.45rem; color: var(--ink); font-weight: 650;
            line-height: 1.15; margin-top: var(--sp-1);
        }
        .tile-value.is-absent { font-size: 1rem; color: var(--ink-2); font-weight: 500; }
        .tile-note { font-size: 0.78rem; font-weight: 600; margin-top: var(--sp-2); }

        /* ---------- Hero figure: exactly one per view ---------- */
        .hero-flag {
            background: var(--surface); border: 1px solid var(--border);
            border-radius: var(--radius); padding: var(--sp-5) var(--sp-6);
            display: flex; align-items: center; gap: var(--sp-5);
        }
        .hero-mark {
            width: 56px; height: 56px; border-radius: 50%; flex: 0 0 56px;
            display: flex; align-items: center; justify-content: center;
            font-size: 1.8rem; font-weight: 700; color: #ffffff;
        }
        .hero-body { min-width: 0; }
        .hero-kicker {
            font-size: 0.72rem; color: var(--ink-2); font-weight: 600;
            text-transform: uppercase; letter-spacing: .05em;
        }
        .hero-value { font-size: 2.6rem; font-weight: 700; line-height: 1.05; margin: 2px 0; }
        .hero-reason { font-size: 0.88rem; color: var(--ink-2); line-height: 1.45; }

        /* ---------- Meter list ----------
           One row per rule: name, bar, figure. Bars share a left edge and a
           track width, so the threshold markers line up down the column and
           the rows are comparable at a glance. */
        .meter-row {
            display: grid;
            grid-template-columns: minmax(170px, 1.3fr) minmax(160px, 2.4fr) minmax(130px, 1fr);
            gap: var(--sp-4); align-items: center;
            padding: var(--sp-3) 0; border-bottom: 1px solid var(--grid);
        }
        .meter-row:last-child { border-bottom: none; }
        .meter-name { font-size: 0.88rem; color: var(--ink); font-weight: 600; }
        .meter-sub  { font-size: 0.72rem; color: var(--ink-2); margin-top: 1px; }
        .meter-track {
            position: relative; height: 8px; border-radius: 999px;
            background: var(--blue-100); overflow: visible;
        }
        .meter-fill { height: 8px; border-radius: 999px; }
        .meter-marker {
            position: absolute; top: -5px; height: 18px; width: 2px;
            background: var(--ink); border-radius: 1px;
        }
        .meter-marker-cap {
            position: absolute; top: -18px; font-size: 0.62rem; color: var(--ink-2);
            white-space: nowrap; transform: translateX(-50%);
        }
        .meter-figure {
            font-size: 0.88rem; color: var(--ink); text-align: right;
            font-variant-numeric: tabular-nums;
        }
        .meter-status { font-size: 0.78rem; font-weight: 700; margin-top: 1px; }

        /* ---------- Thin segmented bar ----------
           8px, fully rounded, no text on the bar: the figures sit beside it
           in the legend rows, so printing them twice would add nothing. */
        .seg-bar { display: flex; gap: 2px; height: 8px; margin: var(--sp-3) 0 var(--sp-4) 0; }
        .seg {
            height: 8px; border-radius: 999px; min-width: 0;
        }
        .seg-legend { display: flex; flex-direction: column; gap: var(--sp-2); }
        .seg-item {
            display: flex; align-items: center; gap: var(--sp-2);
            font-size: 0.82rem; color: var(--ink);
        }
        .seg-swatch { width: 10px; height: 10px; border-radius: 3px; flex: 0 0 10px; }
        .seg-count { margin-left: auto; font-weight: 650; font-variant-numeric: tabular-nums; }

        /* ---------- Evidence provenance ---------- */
        .prov {
            background: var(--surface); border: 1px solid var(--border);
            border-radius: var(--radius); padding: var(--sp-3) var(--sp-4);
            margin-bottom: var(--sp-2);
        }
        .prov-head {
            display: flex; align-items: baseline; gap: var(--sp-3); flex-wrap: wrap;
        }
        .prov-field { font-size: 0.78rem; color: var(--ink-2); font-weight: 600; }
        .prov-value { font-size: 1.02rem; color: var(--ink); font-weight: 650; }
        .prov-src {
            margin-left: auto; font-size: 0.72rem; color: var(--ink-2);
            background: var(--plane); border: 1px solid var(--border);
            border-radius: 999px; padding: 2px 10px; white-space: nowrap;
        }
        .prov-quote {
            margin-top: var(--sp-2); font-size: 0.8rem; color: var(--ink-2);
            font-family: ui-monospace, 'Cascadia Code', Consolas, monospace;
            line-height: 1.5; word-break: break-word;
            border-left: 2px solid var(--grid); padding-left: var(--sp-3);
        }
        .prov-quote mark {
            background: #fff3c4; color: var(--ink); font-weight: 700;
            padding: 0 2px; border-radius: 2px;
        }

        /* ---------- Application cards ----------
           A CSS grid with an explicit row structure, so a card whose chips
           wrap to two lines does not make its neighbour taller. The old
           min-height hacks could not hold the two columns level. */
        .app-card {
            background: var(--surface); border: 1px solid var(--border);
            border-radius: var(--radius); padding: var(--sp-4);
            display: grid; grid-template-rows: auto auto 1fr; gap: var(--sp-2);
            height: 100%;
        }
        .app-id { font-size: 0.72rem; color: var(--ink-2); font-weight: 600; letter-spacing: .04em; }
        .app-name { font-size: 1.02rem; font-weight: 650; color: var(--ink); line-height: 1.25; }
        .app-hint { font-size: 0.82rem; color: var(--ink-2); line-height: 1.4; }
        .chip-row { display: flex; flex-wrap: wrap; gap: var(--sp-1); align-content: flex-start; }
        .doc-chip {
            display:inline-flex; align-items:center; border-radius: 999px;
            padding: 2px 9px; font-size: 0.7rem; font-weight: 600; white-space: nowrap;
        }
        .doc-chip-ok { background: #e8f7ea; color: var(--good-ink); }
        .doc-chip-missing { background: #fdeaea; color: var(--crit-ink); }

        /* ---------- Risk & observation cards ---------- */
        .risk-card {
            border-radius: 8px; padding: var(--sp-3) var(--sp-4); margin-bottom: var(--sp-2);
            border-left: 3px solid var(--warn); background: #fffaf0;
        }
        .risk-title { font-weight: 700; color: var(--warn-ink); font-size: 0.9rem; }
        .risk-body { font-size: 0.86rem; color: var(--ink); margin-top: 2px; }
        .obs-card {
            border-radius: 8px; padding: var(--sp-3) var(--sp-4); margin-bottom: var(--sp-2);
            border-left: 3px solid var(--blue-450); background: #f2f7fe;
        }
        .obs-title { font-weight: 700; color: #1757ac; font-size: 0.9rem; }

        .status-pill {
            display:inline-flex; align-items:center; gap: 6px;
            border-radius: 999px; padding: 3px 10px;
            font-size: 0.75rem; font-weight: 700;
        }

        .section-note { font-size: 0.8rem; color: var(--ink-2); margin: -4px 0 var(--sp-3) 0; }
        .footer-note { font-size: 0.78rem; color: var(--ink-2); margin-top: var(--sp-5); }

        /* Make Streamlit's own columns stretch so cards in a row match height */
        div[data-testid="stHorizontalBlock"] { align-items: stretch; }
        div[data-testid="stVerticalBlock"] > div:has(> .tile),
        div[data-testid="stVerticalBlock"] > div:has(> .app-card) { height: 100%; }
        </style>
        """,
        unsafe_allow_html=True,
    )


# ----------------------------------------------------------------------
# Presentation components
# ----------------------------------------------------------------------

def _esc(value) -> str:
    return html.escape(str(value), quote=True)


def _fmt(value, unit: str = "") -> str:
    """Format a figure for display, leaving non-numbers alone."""
    if value is None:
        return "Not available"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        if unit == "percent":
            return f"{value:g}%"
        if unit == "months":
            return f"{value:g} mo"
        return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}"
    return str(value)


def stat_tile(label: str, value, note: str | None = None, note_tone: str | None = None) -> str:
    """
    A KPI stat tile: label (sentence case, no trailing colon) and value.

    Absent values are styled down rather than shown as a big bold
    "Not available", which would otherwise shout louder than the real figures
    sitting next to it.
    """
    absent = value in (None, "Not available", "Not evaluated")
    value_class = "tile-value is-absent" if absent else "tile-value"
    tone_ink = {
        "good": "var(--good-ink)", "warn": "var(--warn-ink)",
        "bad": "var(--crit-ink)", None: "var(--ink-2)",
    }.get(note_tone, "var(--ink-2)")
    note_html = (
        f'<div class="tile-note" style="color:{tone_ink};">{_esc(note)}</div>' if note else ""
    )
    return (
        f'<div class="tile"><div class="tile-label">{_esc(label)}</div>'
        f'<div class="{value_class}">{_esc(value)}</div>{note_html}</div>'
    )


def status_pill(status: str) -> str:
    """Status as icon + word + colour — never colour alone (see module docstring)."""
    meta = STATUS_META.get(status, STATUS_META["Not evaluated"])
    tint = {
        "Pass": "#e8f7ea", "Fail": "#fdeaea", "Not evaluated": "var(--plane)",
    }.get(status, "var(--plane)")
    return (
        f'<span class="status-pill" style="background:{tint};color:{meta["ink"]};">'
        f'{meta["icon"]} {_esc(status)}</span>'
    )


def hero_flag(flag: str, reason: str) -> str:
    """The one headline number of the view, as a hero figure."""
    meta = FLAG_META.get(
        flag, {"icon": "•", "ink": "var(--ink-2)", "fill": "var(--rule)"}
    )
    return (
        f'<div class="hero-flag">'
        f'<div class="hero-mark" style="background:{meta["fill"]};">{meta["icon"]}</div>'
        f'<div class="hero-body">'
        f'<div class="hero-kicker">Overall screening flag</div>'
        f'<div class="hero-value" style="color:{meta["ink"]};">{_esc(flag)}</div>'
        f'<div class="hero-reason">{_esc(reason)}</div>'
        f"</div></div>"
    )


def meter_row_html(rule: dict) -> str:
    """
    One row of the meter list: name, bar against its own limit, figure.

    The threshold marker sits at a fixed 50% of every track, so a bar reaching
    halfway means "exactly at the limit" on every row and the markers line up
    down the column. Whether reaching past it is good depends on the rule, so
    the row states "minimum"/"maximum" in words and carries a Pass/Fail pill —
    the bar is never the only thing that tells you the answer.
    """
    name = rule["rule"]
    status = rule["status"]
    actual = rule.get("actual_value")
    limit = rule.get("required_value")
    unit = RULE_UNITS.get(name, "")
    direction = RULE_DIRECTION.get(name, "floor")
    meta = STATUS_META.get(status, STATUS_META["Not evaluated"])

    if isinstance(actual, (int, float)) and isinstance(limit, (int, float)) and limit:
        fill_pct = min(max(actual / limit, 0) * 50.0, 100.0)
    else:
        fill_pct = 0.0

    fill_color = {
        "Pass": "var(--blue-450)", "Fail": "var(--crit)",
    }.get(status, "var(--blue-250)")

    direction_word = "minimum" if direction == "floor" else "maximum"
    sub = f"{direction_word} {_fmt(limit, unit)}"

    bar = (
        f'<div class="meter-track">'
        f'<div class="meter-fill" style="width:{fill_pct:.1f}%;background:{fill_color};"></div>'
        f'<div class="meter-marker" style="left:50%;"></div>'
        f'<div class="meter-marker-cap" style="left:50%;">limit</div>'
        f"</div>"
    )

    return (
        f'<div class="meter-row">'
        f'<div><div class="meter-name">{_esc(name)}</div>'
        f'<div class="meter-sub">{_esc(sub)}</div></div>'
        f"<div>{bar}</div>"
        f'<div><div class="meter-figure">{_esc(_fmt(actual, unit))}</div>'
        f'<div class="meter-status" style="color:{meta["ink"]};text-align:right;">'
        f'{meta["icon"]} {_esc(status)}</div></div>'
        f"</div>"
    )


def segmented_bar(parts: list) -> str:
    """
    A thin segmented bar: 8px, rounded ends, no text on the bar.

    `parts` is a list of (label, count, fill, ink). A part at zero draws
    nothing, per the mark spec. The counts are listed beside the bar, with a
    swatch per row standing in for a legend.
    """
    total = sum(max(count, 0) for _label, count, _fill, _ink in parts)
    segments = ""
    if total:
        for _label, count, fill, _ink in parts:
            if count <= 0:
                continue  # a part at zero draws nothing
            segments += f'<div class="seg" style="flex:{count} 1 0;background:{fill};"></div>'
    else:
        segments = '<div class="seg" style="flex:1;background:var(--grid);"></div>'

    rows = ""
    for label, count, fill, ink in parts:
        rows += (
            f'<div class="seg-item">'
            f'<span class="seg-swatch" style="background:{fill};"></span>'
            f'<span style="color:{ink};">{_esc(label)}</span>'
            f'<span class="seg-count">{count}</span>'
            f"</div>"
        )

    return f'<div class="seg-bar">{segments}</div><div class="seg-legend">{rows}</div>'


def _highlight(quote: str, value) -> str:
    """
    Escape a quote and highlight the extracted value inside it.

    This is the point of the whole citation check made visible: the reader can
    see the number sitting in the document text it was taken from. Several
    renderings of the same number are tried, because a document may print
    48,000 where the extracted value is 48000.
    """
    safe = _esc(quote)
    if value is None:
        return safe
    candidates = []
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        as_int = int(value) if float(value).is_integer() else None
        if as_int is not None:
            candidates += [f"{as_int:,}", str(as_int)]
        candidates.append(f"{value:g}")
    candidates.append(str(value))
    for candidate in candidates:
        needle = _esc(candidate)
        if needle and needle in safe:
            return safe.replace(needle, f"<mark>{needle}</mark>", 1)
    return safe


def provenance_card(field_name: str, record: dict) -> str:
    """One evidence row: value, where it came from, and the quote it came from."""
    reference = (
        f"page {record['page_number']}" if record.get("page_number")
        else record.get("json_path") or "—"
    )
    source = record.get("source_document") or "—"
    quote = record.get("supporting_text")
    quote_html = (
        f'<div class="prov-quote">{_highlight(quote, record.get("value"))}</div>'
        if quote else ""
    )
    return (
        f'<div class="prov"><div class="prov-head">'
        f'<span class="prov-field">{_esc(field_name)}</span>'
        f'<span class="prov-value">{_esc(_fmt(record.get("value")))}</span>'
        f'<span class="prov-src">{_esc(source)} · {_esc(reference)}</span>'
        f"</div>{quote_html}</div>"
    )


def field_value(result: dict, field_name: str, default="Not available"):
    field = result.get("fields", {}).get(field_name, {})
    return field["value"] if field.get("available") else default


def set_active_result(result: dict, source_label: str, ai_summary: dict | None = None) -> None:
    """
    Store a fresh screening result AND its two reports, generated once here —
    not regenerated on every rerun — so later interactions on the Results
    page (expanding a risk, switching tabs) stay instant.

    Caching the finished result in session state is also what stops Streamlit
    reruns from firing another Gemini API request every time a widget is
    touched: the screening runs once per button press, never per rerun.
    """
    st.session_state["screening_result"] = result
    st.session_state["screening_source"] = source_label
    st.session_state["ai_summary"] = ai_summary
    st.session_state["pdf_bytes"] = summary_generator.generate_pdf_summary_bytes(
        result, ai_summary=ai_summary
    )
    st.session_state["json_bytes"] = summary_generator.generate_json_report_bytes(
        result, ai_summary=ai_summary
    )


def export_to_dashboard(result: dict, screened_at: str, processing_seconds: float,
                        status_box=None) -> bool:
    """
    Record a finished run in the dashboard storage (CSV files or PostgreSQL,
    per DASHBOARD_STORAGE), once.

    run_screening() only executes once per button press, and the storage
    itself skips a Run ID it already holds. The session-state set below is a
    third guard: whatever reruns Streamlit performs, one run is written once.
    A failure never discards the result and never re-runs Gemini: it is shown
    as an error, and in PostgreSQL mode the dashboard row is kept for a later
    re-send. Returns True when the dashboard was updated.
    """
    run_id = dashboard_exporter.compute_run_id(result, screened_at)
    exported = st.session_state.setdefault("dashboard_exported_run_ids", set())
    if run_id in exported:
        return True
    try:
        summary = dashboard_storage.record_screening(
            result,
            record_source=dashboard_exporter.SOURCE_FRONTEND,
            screened_at=screened_at,
            processing_seconds=processing_seconds,
        )
    except dashboard_storage.DashboardSyncError as exc:
        st.error(
            f"Dashboard synchronisation failed: the dashboard was NOT updated. {exc}\n\n"
            "The screening result below is complete and unaffected; it was not sent to Gemini again."
        )
        return False
    except (dashboard_exporter.DashboardExportError, OSError) as exc:
        st.warning(f"The screening result is fine, but the dashboard data was not updated: {exc}")
        return False
    exported.add(run_id)
    if summary.get("csv_mirror_error"):
        st.warning(
            "The run is stored in PostgreSQL, but the local CSV copy for Power BI was not updated: "
            f"{summary['csv_mirror_error']}"
        )
    if status_box is not None:
        status_box.write(f"Dashboard data updated ({summary['destination']}).")
    return True


# ----------------------------------------------------------------------
# Screening execution (always Gemini)
# ----------------------------------------------------------------------

def run_screening(run_callable, source_label: str) -> bool:
    """
    Execute one screening run through the Gemini API and store the result.

    Every status message below corresponds to a step that genuinely happened —
    nothing is simulated, and no progress is shown for an operation that was
    not performed. If the AI run fails, no result is stored: this application
    never substitutes regex output for a failed AI run and presents it as AI
    output.

    Returns True on success.
    """
    status_box = st.status("Screening...", expanded=True)
    started = time.perf_counter()
    screened_at = dashboard_exporter.format_timestamp()

    try:
        # The authorization gate lives inside GeminiClient (ALLOW_EXTERNAL_AI),
        # so it is enforced in one place for the CLI, the tests and this page
        # alike, rather than re-asked as a widget here.
        client = gemini_client.GeminiClient()

        status_box.write(f"Verifying model `{client.model}`...")
        model_info = client.verify_model()
        if not model_info["available"]:
            status_box.update(label="Model unavailable", state="error")
            st.error(model_info["error"])
            return False

        if ai_provider.get_screening_engine() == ai_provider.ENGINE_AGENT:
            status_box.write("Starting a Gemini agent session: the model chooses each screening tool...")

            def show_step(step: dict) -> None:
                if step["type"] in ("tool", "guardrail", "fallback"):
                    status_box.write(f"Agent step {step['step']}: `{step['name']}` — {step['status']}")

            result = run_callable(ai_provider.MODE_AGENT, client, progress=show_step)
            if (result.get("agent_run") or {}).get("status") == "fallback":
                status_box.write("The agent stopped early, so the fixed workflow completed this screening.")
        else:
            status_box.write("Reading documents and sending the extraction request...")
            result = run_callable(ai_provider.MODE_GEMINI, client)

        summary = result.get("ai_metadata", {}).get("validation_summary", {})
        status_box.write(
            f"Response validated: {summary.get('verified_fields', 0)} field(s) verified "
            f"against their cited source, {summary.get('rejected_fields', 0)} rejected, "
            f"{summary.get('null_fields', 0)} not found in the documents."
        )

        status_box.write("Applying the eligibility rules to the verified values...")
        # An agent run has already written its summary (validated, or the
        # template), so it is used as-is rather than requested a second time.
        ai_summary = (result.get("agent_run") or {}).get("ai_summary")
        if ai_summary is None:
            ai_summary = ai_summary_generator.generate_ai_credit_summary(result, client=client)
            if not ai_summary["available"]:
                status_box.write(
                    "AI summary was not used — showing the template summary instead. Reason: "
                    f"{ai_summary['problems'][0] if ai_summary['problems'] else 'unknown'}"
                )
                ai_summary = ai_summary_generator.build_template_summary(result)

        # Re-read usage from this screening's own mark, so the figures shown
        # cover the extraction AND summary requests for THIS run only.
        metadata = result.setdefault("ai_metadata", {})
        metadata["usage"] = client.usage.to_dict(since=metadata.get("usage_mark", 0))

        set_active_result(result, source_label=source_label, ai_summary=ai_summary)
        synced = export_to_dashboard(result, screened_at, time.perf_counter() - started, status_box)
        status_box.update(
            label=(
                f"Screening complete in {time.perf_counter() - started:.1f}s"
                + ("" if synced else " (dashboard not updated)")
            ),
            state="complete",
        )
        return True

    except gemini_client.GeminiConfigurationError as exc:
        status_box.update(label="Not configured", state="error")
        st.error(str(exc))
        return False

    except Exception as exc:  # noqa: BLE001 - every failure is reported, never hidden
        status_box.update(label="Screening failed", state="error")
        st.error(f"Screening could not be completed: {exc}")
        st.caption(
            "No result is shown, because a failed AI run is never replaced with "
            "locally extracted values presented as AI output."
        )
        return False


# ----------------------------------------------------------------------
# Navigation
# ----------------------------------------------------------------------

def navigate_to(page_name: str) -> None:
    """Switch pages, remembering where we came from so Back works like real navigation."""
    current = st.session_state.get("nav_page")
    if current and current != page_name:
        st.session_state.setdefault("nav_stack", []).append(current)
    st.session_state["nav_page"] = page_name
    st.rerun()


def go_back() -> None:
    stack = st.session_state.get("nav_stack", [])
    previous = stack.pop() if stack else "Home"
    st.session_state["nav_page"] = previous
    st.rerun()


def page_header(icon: str, title: str, show_back: bool = True) -> None:
    """
    A quiet back link above the page title.

    Not st.columns. A Streamlit button fills whatever container holds it, so
    a narrow column makes the COLUMN decide the label width - at [1, 14] the
    label "<- Back" wrapped onto three lines. Given a full-width row the
    button sizes to its own text instead, which no viewport width can break.
    """
    if show_back:
        if st.button("←  Back", key=f"back_{title}"):
            go_back()
    st.markdown(f'<h2 class="page-head">{icon} {_esc(title)}</h2>',
                unsafe_allow_html=True)


def section(title: str, note: str | None = None) -> None:
    st.markdown(f"### {title}")
    if note:
        st.markdown(f'<div class="section-note">{_esc(note)}</div>', unsafe_allow_html=True)


# ----------------------------------------------------------------------
# Page: Home
# ----------------------------------------------------------------------

def render_home_page() -> None:
    st.markdown("## 🏦 Loan Application Pre-screener")
    st.markdown(
        '<div class="section-note">Automated completeness, eligibility and risk screening '
        "with document-level evidence for every figure. This tool screens an application; "
        "it never approves or rejects a loan.</div>",
        unsafe_allow_html=True,
    )

    last_result = st.session_state.get("screening_result")
    if last_result:
        st.markdown(
            hero_flag(
                last_result["overall_screening_flag"],
                f"{last_result['application_id']} — {last_result['applicant_name']}. "
                f"{last_result['overall_screening_reason']}",
            ),
            unsafe_allow_html=True,
        )
        st.write("")
        action_cols = st.columns([1, 1, 3])
        if action_cols[0].button("View full results →", key="cta_last_result", type="primary"):
            navigate_to("Results")
        if action_cols[1].button("Screen another", key="cta_another"):
            navigate_to("Screen Application")
    else:
        rules = get_rules()
        tiles = st.columns(3, gap="medium")
        tiles[0].markdown(
            stat_tile("Applications available", len(get_application_folders())),
            unsafe_allow_html=True,
        )
        tiles[1].markdown(
            stat_tile("Minimum monthly income",
                      f"{rules.get('currency', 'INR')} {rules['minimum_monthly_income']:,}"),
            unsafe_allow_html=True,
        )
        tiles[2].markdown(
            stat_tile("Maximum EMI-to-income ratio",
                      f"{rules['maximum_emi_to_income_ratio']}%"),
            unsafe_allow_html=True,
        )
        st.write("")
        if st.button("▶  Screen an application", type="primary"):
            navigate_to("Screen Application")

    st.markdown(
        '<div class="footer-note">Every figure used by the rule engine was verified against '
        "the document it was quoted from. Anything that could not be verified is withheld "
        "and the application is referred for human review.</div>",
        unsafe_allow_html=True,
    )


# ----------------------------------------------------------------------
# Page: Screen Application
# ----------------------------------------------------------------------

def _validate_upload(uploaded_file, expected_suffix: str) -> str | None:
    """Return an error message, or None if the upload is acceptable."""
    if uploaded_file is None:
        return None
    if Path(uploaded_file.name).suffix.lower() != expected_suffix:
        return f"'{uploaded_file.name}' must be a {expected_suffix} file."
    if uploaded_file.size > MAX_UPLOAD_SIZE_BYTES:
        return f"'{uploaded_file.name}' is too large (max {MAX_UPLOAD_SIZE_BYTES // (1024 * 1024)} MB)."
    return None


def render_choose_application_section(folders: list | None = None,
                                      base_dir: Path | None = None) -> None:
    folders = get_application_folders() if folders is None else folders
    base_dir = DATA_DIR if base_dir is None else base_dir
    if not folders:
        st.warning("No applications are available to screen yet.")
        return

    grid_cols = st.columns(2, gap="medium")
    for idx, folder_name in enumerate(folders):
        summary = get_applicant_summary(folder_name, str(base_dir))
        with grid_cols[idx % 2]:
            chip_html = '<div class="chip-row">'
            for _key, doc_name, icon, label, _hint in REQUIRED_DOC_META:
                if doc_name in summary["available_docs"]:
                    chip_html += f'<span class="doc-chip doc-chip-ok">{icon} {label}</span>'
                else:
                    chip_html += f'<span class="doc-chip doc-chip-missing">{icon} {label} missing</span>'
            chip_html += "</div>"

            st.markdown(
                f'<div class="app-card">'
                f'<div><div class="app-id">{_esc(summary["application_id"])}</div>'
                f'<div class="app-name">{_esc(summary["name"])}</div></div>'
                f'<div class="app-hint">{_esc(APPLICATION_HINTS.get(folder_name, ""))}</div>'
                f"{chip_html}"
                f"</div>",
                unsafe_allow_html=True,
            )

            action_cols = st.columns([3, 2], vertical_alignment="center")
            if action_cols[0].button("▶ Run screening", key=f"run_{folder_name}",
                                     type="primary", use_container_width=True):
                st.session_state["pending_run"] = {
                    "kind": "folder",
                    "folder": str(base_dir / folder_name),
                    "label": summary["application_id"],
                }
                st.rerun()

            with action_cols[1].popover("⬇ Files", use_container_width=True):
                for doc_name in sorted(summary["available_docs"]):
                    doc_path = base_dir / folder_name / doc_name
                    st.download_button(
                        label=f"Download {doc_name}",
                        data=doc_path.read_bytes(),
                        file_name=doc_name,
                        key=f"download_{folder_name}_{doc_name}",
                    )
            st.write("")


def render_upload_application_section() -> None:
    st.markdown(
        '<div class="section-note">Missing documents are allowed — they show up as missing '
        "in the result instead of blocking the run.</div>",
        unsafe_allow_html=True,
    )

    uploads = {}
    upload_cols = st.columns(3, gap="medium")
    for step_num, (key, _doc_name, icon, label, hint) in enumerate(REQUIRED_DOC_META, start=1):
        with upload_cols[step_num - 1]:
            st.markdown(f"**{icon} {label}**")
            st.caption(hint)
            file_type = ["json"] if key == "applicant_details" else ["pdf"]
            uploads[key] = st.file_uploader(
                label, type=file_type, key=f"upload_{key}", label_visibility="collapsed"
            )

    errors = []
    for key, _doc_name, _icon, _label, _hint in REQUIRED_DOC_META:
        expected_suffix = ".json" if key == "applicant_details" else ".pdf"
        error = _validate_upload(uploads[key], expected_suffix)
        if error:
            errors.append(error)

    provided_count = sum(1 for v in uploads.values() if v is not None)
    st.progress(provided_count / 3, text=f"{provided_count} of 3 documents provided")

    for error in errors:
        st.error(error)

    run_clicked = st.button(
        "▶  Run loan pre-screening", type="primary",
        disabled=bool(errors) or provided_count == 0,
    )

    if run_clicked:
        succeeded = run_screening(
            lambda mode, client, **kw: screening_service.screen_uploaded_files(
                uploads, mode=mode, client=client, **kw
            ),
            source_label="Uploaded application",
        )
        if succeeded:
            navigate_to("Results")


def render_pending_run() -> None:
    """
    Execute a run that a button press queued, then clear it.

    Queuing the run and executing it on the next rerun keeps the step-by-step
    status panel at the top of the page instead of buried inside a card, and
    guarantees exactly one execution per click.
    """
    pending = st.session_state.pop("pending_run", None)
    if not pending:
        return

    if pending["kind"] == "folder":
        folder = Path(pending["folder"])
        succeeded = run_screening(
            lambda mode, client, **kw: screening_service.screen_application(
                folder, mode=mode, client=client, **kw
            ),
            source_label=pending["label"],
        )
        if succeeded:
            navigate_to("Results")


def render_screen_application_page() -> None:
    page_header("📝", "Screen an Application")

    render_pending_run()

    options = ["🗂️  Pick an application", "📤  Upload new"]
    variant_folders = get_ai_test_application_folders()
    if variant_folders:
        options.append("🧪  Document-layout test")

    choice = st.segmented_control(
        "Choose how to start",
        options=options,
        default=options[0],
        label_visibility="collapsed",
        key="screen_mode",
    )

    st.write("")
    if choice == "📤  Upload new":
        render_upload_application_section()
    elif choice == "🧪  Document-layout test":
        st.markdown(
            '<div class="section-note">The same financial facts written in different '
            "wording and layout — \"Take Home Pay\" instead of \"Net Salary\", "
            "\"Length of Service\" instead of \"Employment Tenure\".</div>",
            unsafe_allow_html=True,
        )
        render_choose_application_section(
            folders=variant_folders, base_dir=screening_service.AI_TEST_DATA_DIR
        )
    else:
        render_choose_application_section()


# ----------------------------------------------------------------------
# Page: Results
# ----------------------------------------------------------------------

def render_results_page() -> None:
    page_header("📊", "Screening Results")

    result = st.session_state.get("screening_result")
    if not result:
        st.info("No screening result yet. Go to 'Screen Application' to get started.")
        if st.button("📝  Screen an application →"):
            navigate_to("Screen Application")
        return

    completeness = result["document_completeness"]
    eligibility = result["eligibility_assessment"]
    risks = result["risks"]
    insights = result.get("ai_insights") or {}
    validation = insights.get("validation_summary") or {}

    # --- Hero: the one headline of this view -------------------------------
    st.markdown(
        hero_flag(result["overall_screening_flag"], result["overall_screening_reason"]),
        unsafe_allow_html=True,
    )
    st.write("")

    # --- Identity -----------------------------------------------------------
    ident = st.columns(4, gap="medium")
    ident[0].markdown(stat_tile("Application", result["application_id"]), unsafe_allow_html=True)
    ident[1].markdown(stat_tile("Applicant", result["applicant_name"]), unsafe_allow_html=True)
    ident[2].markdown(stat_tile("Loan type", result["loan_type"]), unsafe_allow_html=True)
    ident[3].markdown(
        stat_tile("Amount requested",
                  f"{result.get('currency', 'INR')} {_fmt(result.get('requested_loan_amount'))}"),
        unsafe_allow_html=True,
    )

    # --- Financial headline figures ----------------------------------------
    income = field_value(result, "monthly_net_salary", None)
    existing_emi = field_value(result, "existing_monthly_emi", None)
    proposed_emi = field_value(result, "proposed_monthly_emi", None)
    total_emi = (
        existing_emi + proposed_emi
        if isinstance(existing_emi, (int, float)) and isinstance(proposed_emi, (int, float))
        else None
    )
    tenure = field_value(result, "employment_tenure_months_declared", None)

    section("Financial position")
    fin = st.columns(4, gap="medium")
    fin[0].markdown(
        stat_tile("Verified monthly income", _fmt(income),
                  "verified against source" if income is not None else "not verified",
                  "good" if income is not None else "warn"),
        unsafe_allow_html=True,
    )
    fin[1].markdown(
        stat_tile("Existing monthly EMI", _fmt(existing_emi)), unsafe_allow_html=True
    )
    fin[2].markdown(
        stat_tile("Proposed monthly EMI", _fmt(proposed_emi)), unsafe_allow_html=True
    )
    fin[3].markdown(
        stat_tile("Total monthly EMI", _fmt(total_emi)), unsafe_allow_html=True
    )

    # --- Meter list: three rules, each against its own limit ----------------
    section(
        "Eligibility rules",
        "Each bar is measured against that rule's own limit, marked at the centre of "
        "every track. Whether passing the marker is good depends on the rule, so each "
        "row states the limit in words and carries its own result.",
    )
    with st.container(border=True):
        st.markdown(
            "".join(meter_row_html(rule) for rule in eligibility),
            unsafe_allow_html=True,
        )

    # --- Evidence verification + document completeness, side by side --------
    left, right = st.columns([1, 1], gap="large")

    with left:
        section("Document completeness")
        doc_parts = []
        for _key, doc, icon, label, _hint in REQUIRED_DOC_META:
            if doc in completeness["missing_documents"]:
                state, pill = "Missing", status_pill("Fail")
            elif doc in [d["document"] for d in completeness["unreadable_documents"]]:
                state, pill = "Unreadable", status_pill("Fail")
            else:
                state, pill = "Readable", status_pill("Pass")
            doc_parts.append(
                f'<div class="seg-item" style="padding:6px 0;">'
                f"<span>{icon} {_esc(label)}</span>"
                f'<span style="margin-left:auto;">{pill}</span></div>'
            )
        st.markdown("".join(doc_parts), unsafe_allow_html=True)
        if completeness["missing_fields"]:
            st.warning(
                "Missing mandatory fields in applicant_details.json: "
                + ", ".join(completeness["missing_fields"])
            )

    with right:
        if validation:
            section(
                "Evidence verification",
                "Every value the model returned, checked against the document it quoted.",
            )
            st.markdown(
                segmented_bar([
                    ("Verified against source", validation.get("verified_fields", 0),
                     "var(--good)", "var(--good-ink)"),
                    ("Citation rejected", validation.get("rejected_fields", 0),
                     "var(--crit)", "var(--crit-ink)"),
                    ("Not stated in documents", validation.get("null_fields", 0),
                     "var(--rule)", "var(--ink-2)"),
                ]),
                unsafe_allow_html=True,
            )

    # --- Risks ---------------------------------------------------------------
    section(f"Risks identified ({len(risks)})")
    if not risks:
        st.markdown(
            f'{status_pill("Pass")} &nbsp; No risks identified.', unsafe_allow_html=True
        )
    for risk in risks:
        icon = RISK_ICONS.get(risk["risk_type"], "⚠️")
        st.markdown(
            f'<div class="risk-card">'
            f'<div class="risk-title">{icon} {_esc(risk["risk_type"])}</div>'
            f'<div class="risk-body">{_esc(risk["description"])}</div></div>',
            unsafe_allow_html=True,
        )
        with st.expander(f"Evidence — {risk['risk_type']}"):
            st.markdown(f"**Actual value:** {risk['actual_value']}")
            st.markdown(f"**Expected value:** {risk['expected_value']}")
            st.markdown(f"**Recommended action:** {risk['recommended_action']}")
            if risk["evidence"]:
                for evidence in risk["evidence"]:
                    st.json(evidence)
            else:
                st.caption("No document evidence is available for this risk.")

    # --- Evidence trail: where each figure came from -------------------------
    if insights:
        render_evidence_trail(result, insights)

    # --- Credit summary -------------------------------------------------------
    ai_summary = st.session_state.get("ai_summary")
    if ai_summary and ai_summary.get("available"):
        section("Credit officer summary")
        with st.container(border=True):
            for key, label in ai_summary_generator.SECTION_ORDER:
                body = ai_summary["sections"].get(key)
                if body:
                    st.markdown(f"**{label}.** {body}")

    st.markdown(
        '<div class="footer-note"><strong>Recommended next action:</strong> manual credit '
        "officer review of the full report and the source documents before any decision. "
        "This report is a preliminary screening aid; the credit decision remains with an "
        "authorized human credit officer.</div>",
        unsafe_allow_html=True,
    )

    st.write("")
    actions = st.columns([1, 1, 3], gap="small")
    actions[0].download_button(
        "📄 Summary PDF", data=st.session_state["pdf_bytes"],
        file_name=f"{result['application_id']}_summary.pdf",
        mime="application/pdf", use_container_width=True,
    )
    actions[1].download_button(
        "🗎 JSON report", data=st.session_state["json_bytes"],
        file_name=f"{result['application_id']}_report.json",
        mime="application/json", use_container_width=True,
    )
    if result.get("ai_metadata"):
        render_ai_execution_expander(result["ai_metadata"])
    if result.get("agent_run"):
        render_agent_trace_expander(result["agent_run"])


# ----------------------------------------------------------------------
# AI execution details and AI Insights page
# ----------------------------------------------------------------------

def _token(value):
    """Show a token count, or say plainly that the API did not report one."""
    return value if value is not None else "not reported"


def render_ai_execution_expander(ai_metadata: dict) -> None:
    """
    Real model and token figures for the run that just happened, collapsed so
    they stay out of the credit officer's way.

    Token counts come from the API's own usage metadata. A count the API did
    not report is shown as "not reported", never as zero, and billing is
    reported as unverified because the response carries no billing field.
    """
    usage = ai_metadata.get("usage", {})
    validation = ai_metadata.get("validation_summary", {})

    with st.expander("AI execution details"):
        cols = st.columns(2)
        cols[0].markdown(
            f"**Model:** `{ai_metadata.get('model_responded', '—')}`  \n"
            f"**Processing time:** {ai_metadata.get('total_duration_seconds', '—')}s  \n"
            f"**API requests:** {usage.get('api_requests_total', 0)} "
            f"({usage.get('retries', 0)} retry/retries)  \n"
            f"**Fields verified:** {validation.get('verified_fields', 0)}"
            f"/{validation.get('total_fields', 0)} "
            f"({validation.get('rejected_fields', 0)} rejected)"
        )
        cols[1].markdown(
            f"**Input tokens:** {_token(usage.get('input_tokens'))}  \n"
            f"**Output tokens:** {_token(usage.get('output_tokens'))}  \n"
            f"**Thinking tokens:** {_token(usage.get('thinking_tokens'))}  \n"
            f"**Total tokens:** {_token(usage.get('total_tokens'))}"
        )
        st.caption(f"Billing: {usage.get('billing_cost', 'unavailable')}")


def render_agent_trace_expander(agent_run: dict) -> None:
    """
    What the Gemini agent did, step by step: which tool it called, the
    result or status, time and tokens. Only actions are shown; the model's
    private reasoning is never requested or displayed.
    """
    status_text = {
        "completed": "Completed by the agent",
        "completed_by_guardrail": "Completed, with a Python guardrail finishing a step",
        "fallback": "Agent stopped; the fixed workflow completed the screening",
    }.get(agent_run.get("status"), agent_run.get("status"))
    with st.expander("Agent execution trace"):
        st.markdown(
            f"**Session:** `{agent_run.get('session_id')}`  \n"
            f"**Status:** {status_text}  \n"
            f"**Model turns:** {agent_run.get('model_turns')} · "
            f"**Tool calls:** {agent_run.get('tool_calls')} "
            f"({agent_run.get('refused_calls', 0)} refused) · "
            f"**Time:** {agent_run.get('duration_seconds')}s"
        )
        if agent_run.get("failure"):
            st.caption(f"Why the agent stopped: {agent_run['failure']}")
        rows = []
        for step in agent_run.get("trace") or []:
            tokens = step.get("tokens") or {}
            rows.append({
                "#": step["step"],
                "Actor": {"model": "Gemini", "tool": "Tool", "guardrail": "Guardrail",
                          "fallback": "Fallback"}.get(step["type"], step["type"]),
                "Step": step["name"],
                "Status": step["status"],
                "Result": step["detail"],
                "Seconds": step["duration_seconds"],
                "Tokens": tokens.get("total_tokens"),
            })
        st.dataframe(rows, hide_index=True, use_container_width=True)
        st.caption(
            "Tool steps that call Gemini themselves (extraction, credit summary) show their own "
            "tokens. The flag is decided by the Python rule engine, not by the agent."
        )


def render_evidence_trail(result: dict, insights: dict) -> None:
    """
    Where every figure on the results page came from.

    This was a separate "AI Insights" page. It is not a separate subject: it
    is the proof behind the numbers already on screen, so it belongs under
    them, where an officer who doubts a figure is already looking. The
    verified / rejected / not-stated bar is not repeated here - it is further
    up this same page, beside document completeness.
    """
    section(
        "Where these figures came from",
        "Every figure below was returned by the model with a citation, then checked "
        "against the document it named. The highlighted text is the exact wording the "
        "value was read from.",
    )
    if insights["human_review_required"]:
        st.warning(
            "This application has observations or unverified values that a human credit "
            "officer must check. Nothing here is a confirmed finding unless the rule "
            "engine confirmed it under 'Risks identified' above."
        )

    verified = insights["verified_values"]
    if verified:
        numeric_first = sorted(
            verified.items(),
            key=lambda kv: (kv[1].get("supporting_text") is None, kv[0]),
        )
        for field_name, record in numeric_first:
            st.markdown(provenance_card(field_name, record), unsafe_allow_html=True)
    else:
        st.info("No value passed citation verification for this application.")

    if insights["unverified_values"]:
        section(
            "Withheld from the rule engine",
            "Returned by the model but not confirmed against the source documents.",
        )
        st.dataframe(
            [
                {
                    "Field": name,
                    "Value returned": record["value"] if record["value"] is not None else "—",
                    "Why it was not used": record.get("verification_note") or "—",
                }
                for name, record in insights["unverified_values"].items()
            ],
            use_container_width=True,
            hide_index=True,
        )

    # --- Model observations -------------------------------------------------
    section(
        "Model observations",
        "What the model noticed but the rule engine has not confirmed. Anything the "
        "rule engine did confirm is already under 'Risks identified' above.",
    )
    if insights["observed_discrepancies"]:
        for observation in insights["observed_discrepancies"]:
            verified_chip = (
                f'<span class="status-pill" style="background:#e8f7ea;color:var(--good-ink);">'
                f"✓ quote found in a document</span>"
                if observation.get("quote_verified")
                else f'<span class="status-pill" style="background:#fdeaea;color:var(--crit-ink);">'
                     f"✕ quote not found</span>"
            )
            quote_html = (
                f'<div class="prov-quote">{_esc(observation["supporting_text"])}</div>'
                if observation.get("supporting_text") else ""
            )
            st.markdown(
                f'<div class="obs-card">'
                f'<div class="obs-title">🔍 {_esc(observation.get("discrepancy_type"))}</div>'
                f'<div class="risk-body">{_esc(observation.get("description"))}</div>'
                f'<div style="margin-top:8px;">{verified_chip}</div>'
                f"{quote_html}</div>",
                unsafe_allow_html=True,
            )
    else:
        st.caption("The model reported no discrepancy observations for this application.")

    if insights["model_reported_missing_fields"]:
        section("Fields the model reported as missing")
        st.write(", ".join(insights["model_reported_missing_fields"]))

    if insights["unreadable_or_ambiguous_sections"]:
        section("Unreadable or ambiguous document sections")
        for item in insights["unreadable_or_ambiguous_sections"]:
            st.markdown(f"- {item}")

    if insights["blocking_validation_issues"] or insights["advisory_validation_issues"]:
        with st.expander("Response validation issues in full"):
            st.dataframe(
                insights["blocking_validation_issues"]
                + insights["advisory_validation_issues"],
                use_container_width=True,
                hide_index=True,
            )

    st.markdown(
        f'<div class="footer-note">{_esc(insights["disclaimer"])}</div>',
        unsafe_allow_html=True,
    )


# ----------------------------------------------------------------------
# Page: Eligibility Rules
# ----------------------------------------------------------------------

def render_eligibility_rules_page() -> None:
    page_header("⚖️", "Eligibility Rules")

    rules = get_rules()
    currency = rules.get("currency", "INR")

    cols = st.columns(3, gap="medium")
    cols[0].markdown(
        stat_tile("Minimum monthly income",
                  f"{currency} {rules['minimum_monthly_income']:,}", "floor"),
        unsafe_allow_html=True,
    )
    cols[1].markdown(
        stat_tile("Maximum EMI-to-income ratio",
                  f"{rules['maximum_emi_to_income_ratio']}%", "cap"),
        unsafe_allow_html=True,
    )
    cols[2].markdown(
        stat_tile("Minimum employment tenure",
                  f"{rules['minimum_employment_tenure_months']} months", "floor"),
        unsafe_allow_html=True,
    )

    section("Required documents")
    for _key, doc_name, icon, label, _hint in REQUIRED_DOC_META:
        st.markdown(f"- {icon} **{label}** — `{doc_name}`")

    section("Screening flag definitions")
    for flag, definition in rules.get("screening_flag_definitions", {}).items():
        meta = FLAG_META.get(flag, {"icon": "•", "ink": "var(--ink-2)"})
        st.markdown(
            f'<div style="margin-bottom:8px;">'
            f'<span class="status-pill" style="background:var(--plane);color:{meta["ink"]};">'
            f'{meta["icon"]} {_esc(flag)}</span> &nbsp; {_esc(definition)}</div>',
            unsafe_allow_html=True,
        )

    st.markdown(
        f'<div class="footer-note">Salary mismatch tolerance '
        f"{rules['salary_mismatch_tolerance']}%. Policy version "
        f"{rules.get('policy_version')} — {rules.get('approval_status')}.</div>",
        unsafe_allow_html=True,
    )


# ----------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------

PAGES = {
    "Home": render_home_page,
    "Screen Application": render_screen_application_page,
    "Results": render_results_page,
    "Eligibility Rules": render_eligibility_rules_page,
}


def main() -> None:
    st.set_page_config(page_title="Loan Application Pre-screener", page_icon="🏦", layout="wide")
    inject_css()

    if "nav_page" not in st.session_state:
        st.session_state["nav_page"] = "Home"

    st.sidebar.markdown(
        '<div class="sidebar-brand">🏦 Loan Pre-screener</div>', unsafe_allow_html=True
    )

    for page in PAGE_ORDER:
        is_current = st.session_state["nav_page"] == page
        if st.sidebar.button(
            f"{PAGE_ICONS[page]}  {page}",
            key=f"nav_{page}",
            type="primary" if is_current else "secondary",
            use_container_width=True,
        ):
            if not is_current:
                navigate_to(page)

    # Fall back to Home rather than crashing on an unrecognised page name.
    # Streamlit keeps session state across a code reload, so a renamed or
    # removed page can leave a stale value here; indexing PAGES directly would
    # take the whole app down with a bare KeyError.
    page_name = st.session_state["nav_page"]
    if page_name not in PAGES:
        st.session_state["nav_page"] = PAGE_ORDER[0]
        page_name = PAGE_ORDER[0]
    PAGES[page_name]()


if __name__ == "__main__":
    main()
