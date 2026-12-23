"""
build_powerbi_report.py

Writes the Power BI dashboard's theme and report pages straight into the
Power BI Project (PBIR format), so the whole layout is code: reviewable,
repeatable, and rebuilt the same way every time.

    python scripts/build_powerbi_report.py            # build theme + pages
    python scripts/build_powerbi_report.py --check    # validate only, write nothing

Layout of every page (standard 1280 x 720 canvas)
  * header: title, subtitle, policy thresholds, and Power BI's page navigator
    (labelled buttons for every page, the current page highlighted)
  * filter bar: dropdown filters, a date range and "Clear all filters"
  * a row of KPI tiles, a row of charts, and a detail table

Pages
  1. Overview                status tiles, flag split, risks by type, income vs
                             EMI burden, and the colour-coded application table
  2. AI Usage & Performance  cost before/after the prompt optimisation, tokens by
                             prompt version, and the colour-coded run history
  3. Application Detail      pick one application: its flag, figures, missing
                             documents, risks, AI usage and the full reason

Safety
  * Refuses to run while Power BI Desktop is open: Desktop would overwrite
    the files on its next save.
  * Every table, column and measure used must exist in the saved semantic
    model (the .tmdl files), so a typo can never produce a broken visual.
  * Every page and visual file, report.json and pages.json is validated
    against Microsoft's published JSON schema for its type.
  * Only this script's own pages are replaced. Any other page you add in
    Power BI Desktop is kept. Edits you make to THESE pages in Desktop are
    overwritten if you run the script again: ask for them to be added here.
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
REPORT_DIR = PROJECT_ROOT / "LoanScreeningDashboard.Report"
MODEL_DIR = PROJECT_ROOT / "LoanScreeningDashboard.SemanticModel"
PAGES_DIR = REPORT_DIR / "definition" / "pages"
REPORT_JSON = REPORT_DIR / "definition" / "report.json"
THEME_NAME = "LoanScreeningTheme.json"
THEME_PATH = REPORT_DIR / "StaticResources" / "RegisteredResources" / THEME_NAME
RULES_PATH = PROJECT_ROOT / "config" / "eligibility_rules.json"

SCHEMA_BASE = "https://developer.microsoft.com/json-schemas/fabric/item/report/definition"
VISUAL_SCHEMA = f"{SCHEMA_BASE}/visualContainer/2.13.0/schema.json"
PAGE_SCHEMA = f"{SCHEMA_BASE}/page/2.1.0/schema.json"
PAGES_SCHEMA = f"{SCHEMA_BASE}/pagesMetadata/1.1.0/schema.json"

# ---- Layout (Power BI's standard 16:9 page) -----------------------------
PAGE_WIDTH = 1280
PAGE_HEIGHT = 720
MARGIN = 16
GAP = 8
HEADER_HEIGHT = 80                           # three lines: title, subtitle, policy
FILTER_Y = HEADER_HEIGHT + GAP               # slim filter bar under the header
FILTER_HEIGHT = 80                           # a date range needs room for its title, dates and slider
TILE_Y = FILTER_Y + FILTER_HEIGHT + GAP
TILE_HEIGHT = 76
CHART_Y = TILE_Y + TILE_HEIGHT + GAP
CHART_HEIGHT = 220
TABLE_Y = CHART_Y + CHART_HEIGHT + GAP
MAIN_X = MARGIN
MAIN_WIDTH = PAGE_WIDTH - 2 * MARGIN

# ---- Colours: deep navy and slate, with muted status colours ---------------
NAVY = "#0B2545"          # header, table headers, primary figures
SLATE = "#3D5A80"         # main series colour
STEEL = "#98C1D9"         # secondary series colour
INK = "#1B263B"
MUTED = "#5C677D"
BORDER = "#DDE3EA"
PAGE_BG = "#F4F6F9"
WHITE = "#FFFFFF"
FLAG_COLOURS = {"Eligible": "#2F855A", "Not eligible": "#C53030", "Refer": "#D69E2E"}

# Fixed page IDs, so a rebuild replaces the same pages instead of adding new ones.
OVERVIEW_PAGE = "790177ed771360b6a685"   # the page Power BI Desktop created
USAGE_PAGE = "a1usage0performance01"
DETAIL_PAGE = "a2application0detail1"
PAGE_TITLES = {
    OVERVIEW_PAGE: "Overview",
    USAGE_PAGE: "AI Usage & Performance",
    DETAIL_PAGE: "Application Detail",
}

STATUS = "application_status"
HISTORY = "screening_history"
RISKS = "risk_breakdown"


# ----------------------------------------------------------------------
# PBIR building blocks
# ----------------------------------------------------------------------

def measure(table: str, name: str, label: str | None = None) -> dict:
    return {"kind": "measure", "table": table, "name": name, "label": label}


def column(table: str, name: str, label: str | None = None) -> dict:
    return {"kind": "column", "table": table, "name": name, "label": label}


def _field_expr(field: dict) -> dict:
    key = "Measure" if field["kind"] == "measure" else "Column"
    return {key: {"Expression": {"SourceRef": {"Entity": field["table"]}}, "Property": field["name"]}}


def _projection(field: dict) -> dict:
    projection = {
        "field": _field_expr(field),
        "queryRef": f"{field['table']}.{field['name']}",
        "nativeQueryRef": field["name"],
    }
    if field.get("label"):
        projection["displayName"] = field["label"]   # the name shown in the visual
    return projection


def lit(value) -> dict:
    """A PBIR literal: text in single quotes, numbers with a D suffix, booleans bare."""
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, (int, float)):
        text = f"{value}D"
    else:
        text = "'" + str(value).replace("'", "''") + "'"
    return {"expr": {"Literal": {"Value": text}}}


def colour(hex_value: str) -> dict:
    return {"solid": {"color": lit(hex_value)}}


def colour_from_measure(field: dict) -> dict:
    """A colour taken from a measure that returns a hex code (conditional formatting)."""
    return {"solid": {"color": {"expr": _field_expr(field)}}}


def props(**values) -> dict:
    """Turn keyword arguments into PBIR properties; plain values become literals."""
    return {key: (value if isinstance(value, dict) else lit(value)) for key, value in values.items()}


def category_selector(field: dict, value: str) -> dict:
    """Select one category value, e.g. the 'Refer' slice of a donut."""
    return {"data": [{"scopeId": {"Comparison": {
        "ComparisonKind": 0,
        "Left": _field_expr(field),
        "Right": {"Literal": {"Value": "'" + value + "'"}},
    }}}]}


def flag_colours(field: dict) -> list:
    """dataPoint entries that colour each screening flag consistently."""
    return [{"properties": {"fill": colour(hex_value)}, "selector": category_selector(field, flag)}
            for flag, hex_value in FLAG_COLOURS.items()]


def container(name: str, box: tuple, visual: dict, z: int, container_objects: dict | None = None) -> dict:
    x, y, width, height = box
    if container_objects:
        visual["visualContainerObjects"] = {**visual.get("visualContainerObjects", {}), **container_objects}
    return {
        "$schema": VISUAL_SCHEMA,
        "name": name,
        "position": {"x": x, "y": y, "z": z, "height": height, "width": width, "tabOrder": z},
        "visual": visual,
    }


def data_visual(visual_type: str, roles: dict, title: str | None = None,
                objects: dict | None = None) -> dict:
    visual = {
        "visualType": visual_type,
        "query": {"queryState": {
            role: {"projections": [_projection(field) for field in fields]}
            for role, fields in roles.items()
        }},
        "drillFilterOtherVisuals": True,
    }
    if objects:
        visual["objects"] = objects
    if title:
        visual["visualContainerObjects"] = {
            "title": [{"properties": props(show=True, text=title)}],
            "subTitle": [{"properties": props(show=False)}],
        }
    return visual


def text_runs(*runs) -> dict:
    """A textbox. Each run is (text, size_pt, bold, colour); each run is its own paragraph."""
    paragraphs = []
    for text, size, bold, hex_value in runs:
        style = {"fontSize": f"{size}pt", "color": hex_value}
        if bold:
            style["fontWeight"] = "bold"
        paragraphs.append({"textRuns": [{"value": text, "textStyle": style}]})
    return {"visualType": "textbox", "objects": {"general": [{"properties": {"paragraphs": paragraphs}}]}}


def card(field: dict, value_colour: str | dict = NAVY, size: int = 20, full_numbers: bool = True) -> dict:
    """A KPI tile. full_numbers shows 3,00,000 instead of 300K."""
    fill = value_colour if isinstance(value_colour, dict) else colour(value_colour)
    labels = props(color=fill, fontSize=size)
    if full_numbers:
        labels["labelDisplayUnits"] = lit(1)
    return data_visual("card", {"Values": [field]}, objects={
        "labels": [{"properties": labels}],
        "categoryLabels": [{"properties": props(show=True, color=colour(MUTED), fontSize=9)}],
    })


def dropdown(field: dict, label: str, single: bool = False) -> dict:
    return data_visual("slicer", {"Values": [field]}, objects={
        "data": [{"properties": props(mode="Dropdown")}],
        "selection": [{"properties": props(singleSelect=single, selectAllCheckboxEnabled=not single)}],
        "header": [{"properties": props(show=True, text=label, fontColor=colour(MUTED), fontSize=9,
                                        bold=True)}],
    })


def date_range(field: dict, label: str) -> dict:
    return data_visual("slicer", {"Values": [field]}, objects={
        "data": [{"properties": props(mode="Between")}],
        "header": [{"properties": props(show=True, text=label, fontColor=colour(MUTED), fontSize=9,
                                        bold=True)}],
    })


def clear_filters_button() -> dict:
    return {
        "visualType": "actionButton",
        "objects": {
            "icon": [{"properties": props(shapeType="blank"), "selector": {"id": "default"}}],
            "text": [{"properties": props(show=True, text="Clear all filters", fontColor=colour(WHITE),
                                          fontSize=10, bold=True),
                      "selector": {"id": "default"}}],
            "fill": [{"properties": props(show=True, fillColor=colour(SLATE), transparency=0),
                      "selector": {"id": "default"}}],
            "outline": [{"properties": props(show=False), "selector": {"id": "default"}}],
        },
        "visualContainerObjects": {
            "visualLink": [{"properties": props(show=True, type="ClearAllSlicers")}],
        },
    }


def page_navigator() -> dict:
    """Power BI's built-in page navigator: one labelled button per page, the current one highlighted."""
    return {
        "visualType": "pageNavigator",
        "objects": {
            "text": [
                {"properties": props(fontColor=colour("#CBD5E1"), fontSize=9, bold=True),
                 "selector": {"id": "default"}},
                {"properties": props(fontColor=colour(NAVY)), "selector": {"id": "selected"}},
                {"properties": props(fontColor=colour(WHITE)), "selector": {"id": "hover"}},
            ],
            "fill": [
                {"properties": props(show=True, fillColor=colour(SLATE), transparency=0),
                 "selector": {"id": "default"}},
                {"properties": props(fillColor=colour(WHITE), transparency=0), "selector": {"id": "selected"}},
                {"properties": props(fillColor=colour("#4B6B94"), transparency=0), "selector": {"id": "hover"}},
            ],
            "outline": [{"properties": props(show=False), "selector": {"id": "default"}}],
        },
    }


def table_visual(fields: list, title: str, status_field: dict, colour_measure: dict,
                 wrap: bool = False) -> dict:
    """A table whose screening-flag cells are shaded by flag, with no Total row."""
    objects = {
        "values": [{
            "properties": {"backColor": colour_from_measure(colour_measure)},
            "selector": {
                "data": [{"dataViewWildcard": {"matchingOption": 1}}],
                "metadata": f"{status_field['table']}.{status_field['name']}",
            },
        }],
        "total": [{"properties": props(totals=False)}],
    }
    if wrap:
        objects["values"].append({"properties": props(wordWrap=True)})
        objects["columnHeaders"] = [{"properties": props(wordWrap=True)}]
    return data_visual("tableEx", {"Values": fields}, title=title, objects=objects)


NO_CHROME = {
    "background": [{"properties": props(show=False)}],
    "border": [{"properties": props(show=False)}],
    "dropShadow": [{"properties": props(show=False)}],
    "title": [{"properties": props(show=False)}],
}


def split(x: int, width: int, parts: list) -> list:
    """Split a width into (x, width) boxes by relative weights, GAP apart."""
    usable = width - (len(parts) - 1) * GAP
    total = sum(parts)
    boxes, cursor = [], x
    for index, weight in enumerate(parts):
        part = usable * weight // total if index < len(parts) - 1 else x + width - cursor
        boxes.append((cursor, part))
        cursor += part + GAP
    return boxes


# ----------------------------------------------------------------------
# Shared page parts
# ----------------------------------------------------------------------

def policy_line() -> str:
    rules = json.loads(RULES_PATH.read_text(encoding="utf-8"))
    return (f"Policy v{rules.get('policy_version')} ({rules.get('approval_status', '').lower()})  ·  "
            f"income ≥ ₹{rules['minimum_monthly_income']:,}  ·  "
            f"EMI ≤ {rules['maximum_emi_to_income_ratio']}% of income  ·  "
            f"tenure ≥ {rules['minimum_employment_tenure_months']} months")


class Page:
    """Collects the visuals of one page, numbering their layer order."""

    def __init__(self, page_id: str, prefix: str):
        self.page_id = page_id
        self.prefix = prefix
        self.visuals = []

    def add(self, name: str, box: tuple, visual: dict, container_objects: dict | None = None):
        self.visuals.append(container(f"{self.prefix}_{name}", box, visual, len(self.visuals),
                                      container_objects))

    def header(self, subtitle: str):
        band = text_runs(
            (f"Loan Application Pre-screener  |  {PAGE_TITLES[self.page_id]}", 14, True, WHITE),
            (subtitle, 8, False, "#CBD5E1"),
            (policy_line(), 8, False, STEEL),
        )
        self.add("header", (0, 0, PAGE_WIDTH, HEADER_HEIGHT), band, {
            "background": [{"properties": props(show=True, color=colour(NAVY), transparency=0)}],
            "border": [{"properties": props(show=False)}],
            "dropShadow": [{"properties": props(show=False)}],
            "padding": [{"properties": props(top=6, bottom=4, left=12, right=12)}],
        })
        width = 570                       # wide enough for "AI Usage & Performance" in full
        self.add("navigator", (PAGE_WIDTH - MARGIN - width, 22, width, 34), page_navigator(), NO_CHROME)

    def filter_bar(self, filters: list):
        """
        filters: (field, label, kind, weight) with kind "dropdown" or "dates".
        Laid out left to right, then the Clear all filters button.
        """
        boxes = split(MAIN_X, MAIN_WIDTH, [weight for *_rest, weight in filters] + [1.4])
        for index, ((field, label, kind, _weight), (x, width)) in enumerate(zip(filters, boxes)):
            visual = date_range(field, label) if kind == "dates" else dropdown(field, label)
            self.add(f"filter_{index}", (x, FILTER_Y, width, FILTER_HEIGHT), visual)
        x, width = boxes[-1]
        self.add("clear_filters", (x, FILTER_Y + (FILTER_HEIGHT - 36) // 2, width, 36),
                 clear_filters_button(), NO_CHROME)

    def tiles(self, tiles: list, y: int = TILE_Y, height: int = TILE_HEIGHT, name: str = "tile"):
        boxes = split(MAIN_X, MAIN_WIDTH, [1] * len(tiles))
        for index, ((field, value_colour), (x, width)) in enumerate(zip(tiles, boxes)):
            self.add(f"{name}_{index}", (x, y, width, height), card(field, value_colour))


# ----------------------------------------------------------------------
# Pages
# ----------------------------------------------------------------------

def overview_page() -> list:
    page = Page(OVERVIEW_PAGE, "ov")
    page.header("Latest screening result of each application. The tool screens; "
                "the credit decision always stays with a credit officer.")
    page.filter_bar([
        (column(STATUS, "Eligibility Status"), "Screening flag", "dropdown", 2),
        (column(RISKS, "Risk Category"), "Risk type", "dropdown", 2),
        (column(STATUS, "Application ID"), "Application", "dropdown", 2),
        (column(STATUS, "Screened At"), "Screening date", "dates", 3),
    ])
    page.tiles([
        (measure(STATUS, "Applications Screened", "Applications screened"), NAVY),
        (measure(STATUS, "Eligible %", "Eligible"), FLAG_COLOURS["Eligible"]),
        (measure(STATUS, "Not Eligible %", "Not eligible"), FLAG_COLOURS["Not eligible"]),
        (measure(STATUS, "Refer %", "Refer to credit officer"), FLAG_COLOURS["Refer"]),
        (measure(STATUS, "Applications With Missing Documents", "With missing documents"), NAVY),
        (measure(STATUS, "Total Requested Amount", "Total amount requested"), NAVY),
    ])

    (x1, w1), (x2, w2), (x3, w3) = split(MAIN_X, MAIN_WIDTH, [27, 33, 40])
    flag = column(STATUS, "Eligibility Status", "Screening flag")
    page.add("flag_split", (x1, CHART_Y, w1, CHART_HEIGHT), data_visual(
        "donutChart",
        {"Category": [flag], "Y": [measure(STATUS, "Applications Screened", "Applications")]},
        title="Screening flag split",
        objects={"dataPoint": flag_colours(flag),
                 "labels": [{"properties": props(show=True, labelStyle="Data value")}],
                 "legend": [{"properties": props(show=True, position="Bottom")}]},
    ))
    page.add("risks", (x2, CHART_Y, w2, CHART_HEIGHT), data_visual(
        "clusteredBarChart",
        {"Category": [column(RISKS, "Risk Category", "Risk")],
         "Y": [measure(RISKS, "Risk Occurrences", "Applications")]},
        title="Risks found, by type",
        objects={"dataPoint": [{"properties": {"fill": colour(SLATE)}}],
                 "labels": [{"properties": props(show=True)}],
                 "valueAxis": [{"properties": props(show=False)}],
                 "categoryAxis": [{"properties": props(showAxisTitle=False)}]},
    ))
    page.add("burden", (x3, CHART_Y, w3, CHART_HEIGHT), data_visual(
        "scatterChart",
        {"Category": [column(STATUS, "Application ID", "Application")],
         "Series": [flag],
         "X": [measure(STATUS, "Avg Net Monthly Income", "Net monthly income (₹)")],
         "Y": [measure(STATUS, "Avg EMI To Income Ratio Pct", "EMI % of income")]},
        title="Income vs EMI burden",
        objects={"dataPoint": flag_colours(flag),
                 "categoryLabels": [{"properties": props(show=True)}],
                 "legend": [{"properties": props(show=True, position="Bottom")}]},
    ))

    status_field = column(STATUS, "Eligibility Status", "Flag")
    page.add("applications", (MAIN_X, TABLE_Y, MAIN_WIDTH, PAGE_HEIGHT - TABLE_Y - MARGIN), table_visual([
        column(STATUS, "Application ID", "Application"),
        status_field,
        column(STATUS, "Loan Type", "Loan type"),
        column(STATUS, "Requested Loan Amount", "Amount requested"),
        column(STATUS, "Net Monthly Income", "Net income"),
        column(STATUS, "EMI To Income Ratio Pct", "EMI % of income"),
        column(STATUS, "Employment Tenure Months", "Tenure (months)"),
        column(STATUS, "Missing Documents", "Missing documents"),
        column(STATUS, "Risk Categories", "Risks"),
        column(STATUS, "Screened At", "Screened at"),
    ], "Applications — latest screening", status_field, measure(STATUS, "Status Colour")))
    return page.visuals


def usage_page() -> list:
    page = Page(USAGE_PAGE, "us")
    page.header("Every screening run, with its tokens and estimated AI cost. Prompt version 1.0 is the "
                "baseline; 2.0 is the optimised prompt (target: at least 30% cheaper per run).")
    page.filter_bar([
        (column(HISTORY, "Prompt Version"), "Prompt version", "dropdown", 2),
        (column(HISTORY, "Application ID"), "Application", "dropdown", 2),
        (column(HISTORY, "Record Source"), "Run source", "dropdown", 2),
        (column(HISTORY, "Screened At"), "Run date", "dates", 3),
    ])
    saving = FLAG_COLOURS["Eligible"]
    page.tiles([
        (measure(HISTORY, "Baseline Avg Cost per Run INR", "Cost per run, v1.0"), MUTED),
        (measure(HISTORY, "Optimised Avg Cost per Run INR", "Cost per run, v2.0"), NAVY),
        (measure(HISTORY, "Cost Reduction Pct", "Cost reduction"), saving),
        (measure(HISTORY, "Token Reduction Pct", "Token reduction"), saving),
        (measure(HISTORY, "Total Estimated Cost INR", "Total est. cost"), SLATE),
        (measure(HISTORY, "AI Screening Runs", "AI runs"), NAVY),
        (measure(HISTORY, "Avg Processing Seconds", "Avg seconds per run"), NAVY),
    ])

    (x1, w1), (x2, w2) = split(MAIN_X, MAIN_WIDTH, [40, 60])
    version = column(HISTORY, "Prompt Version", "Prompt version")
    page.add("tokens", (x1, CHART_Y, w1, CHART_HEIGHT), data_visual(
        "clusteredColumnChart",
        {"Category": [version],
         "Y": [measure(HISTORY, "Avg Input Tokens per Run", "Input tokens"),
               measure(HISTORY, "Avg Output Tokens per Run", "Output tokens")]},
        title="Average tokens per run: before and after",
        objects={"legend": [{"properties": props(show=True, position="Top")}],
                 "labels": [{"properties": props(show=True)}],
                 "categoryAxis": [{"properties": props(showAxisTitle=False)}],
                 "valueAxis": [{"properties": props(show=False)}]},
    ))
    page.add("cost", (x2, CHART_Y, w2, CHART_HEIGHT), data_visual(
        "clusteredColumnChart",
        {"Category": [column(HISTORY, "Application ID", "Application")],
         "Series": [version],
         "Y": [measure(HISTORY, "Avg Cost per Run INR", "Cost per run (INR)")]},
        title="Estimated cost per run (INR), by application and prompt version",
        objects={"legend": [{"properties": props(show=True, position="Top")}],
                 "categoryAxis": [{"properties": props(showAxisTitle=False)}],
                 "valueAxis": [{"properties": props(showAxisTitle=False)}]},
    ))

    status_field = column(HISTORY, "Eligibility Status", "Flag")
    page.add("runs", (MAIN_X, TABLE_Y, MAIN_WIDTH, PAGE_HEIGHT - TABLE_Y - MARGIN), table_visual([
        column(HISTORY, "Screened At", "Screened at"),
        column(HISTORY, "Application ID", "Application"),
        status_field,
        column(HISTORY, "Prompt Version", "Prompt version"),
        column(HISTORY, "Input Tokens", "Input tokens"),
        column(HISTORY, "Output Tokens", "Output tokens"),
        column(HISTORY, "Total Tokens", "Total tokens"),
        column(HISTORY, "Estimated Cost INR", "Est. cost (INR)"),
        column(HISTORY, "Processing Time Seconds", "Seconds"),
        column(HISTORY, "Record Source", "Source"),
    ], "Screening run history", status_field, measure(HISTORY, "Run Status Colour")))
    return page.visuals


def detail_page() -> list:
    page = Page(DETAIL_PAGE, "dt")
    page.header("One application at a time: why it got its flag, the figures the rules used, "
                "and what the credit officer should look at.")

    (xp, wp), (xh, wh) = split(MAIN_X, MAIN_WIDTH, [1, 3])
    page.add("picker", (xp, FILTER_Y, wp, FILTER_HEIGHT),
             dropdown(column(STATUS, "Application ID"), "Choose an application", single=True))
    page.add("hint", (xh, FILTER_Y + 8, wh, FILTER_HEIGHT - 8), text_runs(
        ("Pick one application to see its full screening result. Every flag cites the document it is "
         "based on; the full evidence is in each application's PDF and JSON report.", 9, False, MUTED),
    ), NO_CHROME)

    page.tiles([
        (measure(STATUS, "Selected Application", "Application"), NAVY),
        (measure(STATUS, "Selected Flag", "Screening flag"),
         colour_from_measure(measure(STATUS, "Selected Flag Colour"))),
        (measure(STATUS, "Selected Screened At", "Screened at"), MUTED),
        (measure(STATUS, "Selected Total Tokens", "Tokens used"), SLATE),
        (measure(STATUS, "Selected Processing Seconds", "Processing seconds"), SLATE),
    ], name="who")
    row2 = TILE_Y + TILE_HEIGHT + GAP
    page.tiles([
        (measure(STATUS, "Selected Requested Amount", "Amount requested"), NAVY),
        (measure(STATUS, "Selected Net Monthly Income", "Verified net income"), NAVY),
        (measure(STATUS, "Selected Existing EMI", "Existing EMI"), NAVY),
        (measure(STATUS, "Selected Proposed EMI", "Proposed EMI"), NAVY),
        (measure(STATUS, "Selected EMI To Income Ratio", "EMI % of income"), NAVY),
        (measure(STATUS, "Selected Tenure Months", "Tenure (months)"), NAVY),
    ], y=row2, name="figure")
    row3 = row2 + TILE_HEIGHT + GAP
    page.tiles([
        (measure(STATUS, "Selected Missing Documents", "Missing documents"), INK),
        (measure(STATUS, "Selected Risks", "Risks found"), INK),
    ], y=row3, name="issues")

    # The reason in full: a table wraps long text, where a card would cut it off.
    table_y = row3 + TILE_HEIGHT + GAP
    status_field = column(STATUS, "Eligibility Status", "Flag")
    page.add("reason", (MAIN_X, table_y, MAIN_WIDTH, PAGE_HEIGHT - table_y - MARGIN), table_visual([
        column(STATUS, "Application ID", "Application"),
        status_field,
        column(STATUS, "Screening Reason", "Screening reason"),
        column(STATUS, "Missing Documents", "Missing documents"),
        column(STATUS, "Risk Categories", "Risks"),
    ], "Screening reason", status_field, measure(STATUS, "Status Colour"), wrap=True))
    return page.visuals


PAGES = [
    (OVERVIEW_PAGE, overview_page),
    (USAGE_PAGE, usage_page),
    (DETAIL_PAGE, detail_page),
]


# ----------------------------------------------------------------------
# Theme
# ----------------------------------------------------------------------

def theme() -> dict:
    chrome = {
        "background": [{"show": True, "color": {"solid": {"color": WHITE}}, "transparency": 0}],
        "border": [{"show": True, "color": {"solid": {"color": BORDER}}, "radius": 6}],
        "dropShadow": [{"show": False}],
        "padding": [{"top": 6, "bottom": 6, "left": 10, "right": 10}],
        "title": [{"show": True, "fontColor": {"solid": {"color": INK}}, "fontSize": 11, "bold": True,
                   "fontFamily": "Segoe UI Semibold"}],
        "subTitle": [{"show": False}],
    }
    no_chrome = {
        "background": [{"show": False}], "border": [{"show": False}],
        "dropShadow": [{"show": False}], "title": [{"show": False}],
    }
    return {
        "name": "Loan Screening — Professional",
        "dataColors": [SLATE, STEEL, NAVY, FLAG_COLOURS["Eligible"], FLAG_COLOURS["Refer"],
                       FLAG_COLOURS["Not eligible"], "#5C677D", "#8D99AE"],
        "background": WHITE,
        "foreground": INK,
        "tableAccent": NAVY,
        "good": FLAG_COLOURS["Eligible"],
        "neutral": FLAG_COLOURS["Refer"],
        "bad": FLAG_COLOURS["Not eligible"],
        "textClasses": {
            "callout": {"fontFace": "Segoe UI Semibold", "fontSize": 20, "color": NAVY},
            "title": {"fontFace": "Segoe UI Semibold", "fontSize": 11, "color": INK},
            "header": {"fontFace": "Segoe UI Semibold", "fontSize": 10, "color": INK},
            "label": {"fontFace": "Segoe UI", "fontSize": 9, "color": "#374151"},
        },
        "visualStyles": {
            "*": {"*": chrome},
            "page": {"*": {
                "background": [{"color": {"solid": {"color": PAGE_BG}}, "transparency": 0}],
                "outspace": [{"color": {"solid": {"color": PAGE_BG}}, "transparency": 0}],
            }},
            "tableEx": {"*": {
                "columnHeaders": [{"backColor": {"solid": {"color": NAVY}},
                                   "fontColor": {"solid": {"color": WHITE}}, "bold": True, "fontSize": 9}],
                "values": [{"fontSize": 9, "backColorSecondary": {"solid": {"color": "#F8FAFC"}}}],
                "grid": [{"rowPadding": 3, "gridHorizontalColor": {"solid": {"color": BORDER}}}],
                "total": [{"totals": False}],
            }},
            "slicer": {"*": {"items": [{"fontColor": {"solid": {"color": INK}}, "fontSize": 9}]}},
            "textbox": {"*": no_chrome},
            "actionButton": {"*": no_chrome},
            "pageNavigator": {"*": no_chrome},
        },
    }


def report_with_theme() -> dict:
    """report.json with the custom theme registered (everything else unchanged)."""
    report = json.loads(REPORT_JSON.read_text(encoding="utf-8"))
    base = report.get("themeCollection", {}).get("baseTheme", {})
    report.setdefault("themeCollection", {})["customTheme"] = {
        "name": THEME_NAME,
        "reportVersionAtImport": base.get("reportVersionAtImport",
                                          {"visual": "2.13.0", "report": "3.4.0", "page": "2.3.1"}),
        "type": "RegisteredResources",
    }
    packages = [p for p in report.get("resourcePackages", []) if p.get("name") != "RegisteredResources"]
    packages.append({
        "name": "RegisteredResources",
        "type": "RegisteredResources",
        "items": [{"name": THEME_NAME, "path": THEME_NAME, "type": "CustomTheme"}],
    })
    report["resourcePackages"] = packages
    return report


# ----------------------------------------------------------------------
# Checks
# ----------------------------------------------------------------------

def power_bi_desktop_running() -> bool:
    if sys.platform != "win32":
        return False
    output = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq PBIDesktop.exe", "/NH"],
        capture_output=True, text=True,
    ).stdout
    return "PBIDesktop.exe" in output


def model_fields() -> dict:
    """{table: {"measures": set, "columns": set}} read from the saved .tmdl files."""
    fields = {}
    pattern = re.compile(r"^\t(measure|column)\s+('(?:[^']|'')+'|[^\s=]+)", re.MULTILINE)
    for path in (MODEL_DIR / "definition" / "tables").glob("*.tmdl"):
        text = path.read_text(encoding="utf-8")
        # A table may be preceded by a "///" description line, so search, not match.
        header = re.search(r"^table\s+('(?:[^']|'')+'|\S+)", text, re.MULTILINE)
        if not header:
            continue
        table = header.group(1).strip("'").replace("''", "'")
        entry = fields.setdefault(table, {"measures": set(), "columns": set()})
        for kind, name in pattern.findall(text):
            entry["measures" if kind == "measure" else "columns"].add(name.strip("'").replace("''", "'"))
    return fields


def _referenced_fields(node):
    """Every Measure / Column reference anywhere in a visual (queries AND formatting)."""
    if isinstance(node, dict):
        for key in ("Measure", "Column"):
            ref = node.get(key)
            if isinstance(ref, dict) and "Property" in ref and "Expression" in ref:
                yield key, ref["Expression"]["SourceRef"]["Entity"], ref["Property"]
        for value in node.values():
            yield from _referenced_fields(value)
    elif isinstance(node, list):
        for item in node:
            yield from _referenced_fields(item)


def check_fields(documents: dict) -> list:
    known = model_fields()
    problems = []
    for relative, document in documents.items():
        for kind, table, name in _referenced_fields(document):
            bucket = "measures" if kind == "Measure" else "columns"
            if name not in known.get(table, {}).get(bucket, set()):
                problems.append(f"{relative}: {kind.lower()} {table}[{name}] is not in the saved model")
    return problems


def check_layout(documents: dict) -> list:
    """Every visual must sit fully inside the page."""
    problems = []
    for relative, document in documents.items():
        position = document.get("position")
        if not position:
            continue
        if (position["x"] < 0 or position["y"] < 0
                or position["x"] + position["width"] > PAGE_WIDTH
                or position["y"] + position["height"] > PAGE_HEIGHT):
            problems.append(f"{relative}: visual extends beyond the {PAGE_WIDTH}x{PAGE_HEIGHT} page")
    return problems


_SCHEMA_CACHE = {}


def _fetch_schema(url: str) -> dict:
    if url not in _SCHEMA_CACHE:
        with urllib.request.urlopen(url, timeout=30) as response:
            _SCHEMA_CACHE[url] = json.loads(response.read().decode("utf-8"))
    return _SCHEMA_CACHE[url]


def validate(document: dict, schema_url: str) -> list:
    """Errors from validating one document against its published schema."""
    try:
        import jsonschema
        from referencing import Registry, Resource
    except ImportError:
        return ["jsonschema is not installed, so the schema check was skipped"]

    def retrieve(uri: str):
        return Resource.from_contents(_fetch_schema(uri))

    schema = _fetch_schema(schema_url)
    validator_class = jsonschema.validators.validator_for(schema)
    validator = validator_class(schema, registry=Registry(retrieve=retrieve))
    return [f"{'/'.join(map(str, error.absolute_path)) or '(root)'}: {error.message}"
            for error in validator.iter_errors(document)]


# ----------------------------------------------------------------------
# Writing
# ----------------------------------------------------------------------

def build_documents() -> dict:
    """{relative path under pages/: document} for every page and visual this script owns."""
    documents = {}
    for page_id, build in PAGES:
        documents[f"{page_id}/page.json"] = {
            "$schema": PAGE_SCHEMA,
            "name": page_id,
            "displayName": PAGE_TITLES[page_id],
            "displayOption": "FitToPage",
            "height": PAGE_HEIGHT,
            "width": PAGE_WIDTH,
        }
        names = set()
        for visual in build():
            if visual["name"] in names:
                raise ValueError(f"duplicate visual name {visual['name']}")
            names.add(visual["name"])
            documents[f"{page_id}/visuals/{visual['name']}/visual.json"] = visual
    return documents


def pages_metadata() -> dict:
    path = PAGES_DIR / "pages.json"
    existing = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    ours = [page_id for page_id, _build in PAGES]
    others = [page for page in existing.get("pageOrder", []) if page not in ours]
    return {"$schema": PAGES_SCHEMA, "pageOrder": ours + others, "activePageName": OVERVIEW_PAGE}


def _write_json(path: Path, document: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the Power BI dashboard's theme and pages.")
    parser.add_argument("--check", action="store_true", help="Validate only; write nothing.")
    args = parser.parse_args(argv)

    if not REPORT_DIR.exists() or not MODEL_DIR.exists():
        print(f"Power BI project not found in {PROJECT_ROOT}.")
        return 1

    documents = build_documents()
    metadata = pages_metadata()
    report = report_with_theme()

    problems = check_fields(documents) + check_layout(documents)
    for relative, document in documents.items():
        problems += [f"{relative}: {error}" for error in validate(document, document["$schema"])]
    problems += [f"pages.json: {error}" for error in validate(metadata, PAGES_SCHEMA)]
    problems += [f"report.json: {error}" for error in validate(report, report["$schema"])]

    if problems:
        print("Not written. Problems found:")
        for problem in problems:
            print(f"  - {problem}")
        return 1

    visual_count = sum(1 for path in documents if path.endswith("visual.json"))
    print(f"Checked {len(PAGES)} pages and {visual_count} visuals: every field exists in the model, "
          "every visual fits the page, and every file matches its schema.")
    if args.check:
        return 0

    if power_bi_desktop_running():
        print("Power BI Desktop is open. Save and close it, then run this again "
              "(Desktop would overwrite these files on its next save).")
        return 1

    for page_id, _build in PAGES:
        shutil.rmtree(PAGES_DIR / page_id / "visuals", ignore_errors=True)
    for relative, document in documents.items():
        _write_json(PAGES_DIR / relative, document)
    _write_json(PAGES_DIR / "pages.json", metadata)
    _write_json(THEME_PATH, theme())
    _write_json(REPORT_JSON, report)
    print(f"Written: theme, {len(PAGES)} pages, {visual_count} visuals. "
          "Open LoanScreeningDashboard.pbip in Power BI Desktop.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
