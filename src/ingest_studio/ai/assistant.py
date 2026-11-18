"""Optional AI assistance (spec/05-ai.md).

AI receives folder names, file names, column names and error messages only.
It never receives row values. Python checks each proposed change with the
same rules as a change by hand. Nothing changes until the user applies it.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable

from ..plan import plan as plan_ops

Chat = Callable[[str, str], str]

NOT_USABLE = "The AI answer is not usable. Try again."
FIX_OPTIONS = ("sep", "header", "encoding", "multiLine", "rowTag", "dateFormat", "timestampFormat")
MAX_REQUEST = 1000

SYSTEM = (
    "You help a data engineer load landing files into bronze tables on Databricks. "
    "You see folder names, file names, formats and column names. You never see data values. "
    "Answer with one JSON object only, with no other text."
)


class AiError(ValueError):
    """The AI answer cannot be used."""


def _table_facts(plan: dict) -> list[dict]:
    facts = []
    for table in plan["tables"]:
        facts.append(
            {
                "id": table["dataset_id"],
                "folder": table["rel_folder"],
                "file_filter": table.get("glob"),
                "sheet": table.get("sheet"),
                "format": table["format"],
                "columns": _safe_columns(table),
                "table": table["table"],
                "description": table.get("description", ""),
                "included": table.get("include", True),
                "clustering": table.get("clustering", {}),
            }
        )
    return facts


def _safe_columns(table: dict) -> list[str]:
    """Column names for AI. When the header is not certain, the first line can be data, so AI gets _c names."""
    columns = table.get("columns", [])[:80]
    if (
        table.get("format") in ("csv", "excel")
        and not table.get("header_certain", True)
        and "header" not in table.get("confirmed", [])
    ):
        return [f"_c{i}" for i in range(len(columns))]
    return columns


# An error class has capital letters and at least one "_", for example MALFORMED_RECORD_IN_PARSING.
# Digits are allowed only in _LEGACY_ERROR_TEMP_<number>. So an id such as [S1234567D] never matches.
_ERROR_CLASS = re.compile(
    r"\[((?:_LEGACY_ERROR_TEMP_[0-9]{1,5})|(?=[A-Z_]*_)[A-Z][A-Z_]{2,80}(?:\.(?=[A-Z_]*_)[A-Z][A-Z_]{2,80}){0,3})\]"
)
_EXCEPTION = re.compile(r"\b(?:[a-z][a-z0-9_]{0,40}\.){1,8}[A-Z][A-Za-z0-9]{0,80}(?:Exception|Error)\b")


def clean_error(line: str) -> str:
    """Make an error line safe for AI. Keep only the names of the error, never a message text.

    The app keeps the error classes (for example MALFORMED_RECORD_IN_PARSING) and the
    exception class names (for example org.apache.spark.SparkException). Message text can
    hold values from the files, so it does not go to AI.
    """
    text = line[:4000]
    parts: list[str] = []
    for match in _ERROR_CLASS.finditer(text):
        # An error class starts the line, or follows an exception name. In other places, text in
        # brackets can be a value, for example [TAN_AH_KOW].
        before = text[: match.start()]
        if before.strip() and not re.search(r"(?:Exception|Error):\s*$", before):
            continue
        if match.group(1) not in parts:
            parts.append(match.group(1))
    for match in _EXCEPTION.finditer(text):
        if match.group(0) not in parts:
            parts.append(match.group(0))
    return "; ".join(parts[:12])[:800]


def parse_json(text: str) -> dict:
    """Read the JSON object of an AI answer. Code fences are allowed."""
    cleaned = text.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1)
    try:
        value = json.loads(cleaned)
    except ValueError as error:
        raise AiError(NOT_USABLE) from error
    if not isinstance(value, dict):
        raise AiError(NOT_USABLE)
    return value


def suggest_prompt(plan: dict) -> str:
    return (
        "Suggest a short snake_case bronze table name, a one-sentence description and clustering for each table. "
        'Clustering is {"mode": "none"} or {"mode": "auto"} or {"mode": "columns", "columns": [up to 4 '
        'column names from the list]}. Answer as {"changes": [{"op": "rename", "id": ..., "value": ...}, '
        '{"op": "describe", "id": ..., "value": ...}, {"op": "cluster", "id": ..., "value": '
        "{...}}]}.\nTables:\n" + json.dumps(_table_facts(plan), indent=1)
    )


def change_prompt(plan: dict, request: str) -> str:
    request = " ".join(request.split())[:MAX_REQUEST]
    return (
        "Change the plan as the user asks. Allowed operations: rename (value: table name), describe (value: text), "
        "cluster (value: clustering object), include (value: true or false). Use the table ids from the list. "
        'Answer as {"changes": [{"op": ..., "id": ..., "value": ...}]}.\n'
        f"User request: {json.dumps(request)}\nTables:\n" + json.dumps(_table_facts(plan), indent=1)
    )


def explain_prompt(errors: list[str], tables: list[dict]) -> str:
    facts = [
        {
            "table": t["table"],
            "format": t["format"],
            "options": plan_ops.reader_options(t),
            "columns": _safe_columns(t),
        }
        for t in tables
    ]
    return (
        "A Databricks pipeline run that loads these bronze tables failed. Explain the cause in plain short sentences "
        "for an engineer. If a reader option change can fix it, give the fix. Allowed options: "
        + ", ".join(FIX_OPTIONS)
        + '. Answer as {"explanation": "...", "fix": {"table": "...", "options": {"name": "value"}} '
        "or null}.\nErrors:\n"
        + json.dumps([clean_error(e) for e in errors[:20]], indent=1)
        + "\nTables:\n"
        + json.dumps(facts, indent=1)
    )


def _apply_one(plan: dict, change: dict) -> tuple[str, str]:
    """Apply one change to the plan. Return (old, new) for display."""
    op = change.get("op")
    dataset_id = str(change.get("id", ""))
    value = change.get("value")
    table = plan_ops.find_table(plan, dataset_id)
    if op == "rename":
        old = table["table"]
        plan_ops.set_table_name(plan, dataset_id, str(value))
        return old, table["table"]
    if op == "describe":
        old = table.get("description", "")
        plan_ops.set_description(plan, dataset_id, str(value))
        return old, table["description"]
    if op == "cluster":
        if not isinstance(value, dict):
            raise plan_ops.PlanError("Clustering must be an object.")
        old = json.dumps(table.get("clustering", {}))
        columns = value.get("columns") or []
        if not isinstance(columns, list):
            raise plan_ops.PlanError("Clustering columns must be a list.")
        plan_ops.set_clustering(plan, dataset_id, str(value.get("mode", "")), [str(c) for c in columns])
        return old, json.dumps(table["clustering"])
    if op == "include":
        if not isinstance(value, bool):
            raise plan_ops.PlanError("Include must be true or false.")
        old = str(table.get("include", True)).lower()
        plan_ops.set_include(plan, dataset_id, value)
        return old, str(value).lower()
    raise plan_ops.PlanError(f"The operation '{op}' is not allowed.")


def check_changes(plan: dict, answer: dict) -> dict:
    """Check each proposed change on a copy of the plan. Return the good and the dropped changes."""
    changes = answer.get("changes")
    if not isinstance(changes, list):
        raise AiError(NOT_USABLE)
    trial = copy.deepcopy(plan)
    good, dropped = [], []
    for change in changes[:200]:
        if not isinstance(change, dict):
            dropped.append({"change": change, "reason": "Not an object."})
            continue
        try:
            table = plan_ops.find_table(trial, str(change.get("id", "")))
            old, new = _apply_one(trial, change)
            good.append({**change, "table": table["table"], "old": old, "new": new})
        except plan_ops.PlanError as error:
            dropped.append({"change": change, "reason": str(error)})
    names = [t["table"] for t in trial["tables"] if t.get("include")]
    duplicates = sorted({n for n in names if names.count(n) > 1})
    if duplicates:
        keep = []
        for change in good:
            if change.get("op") == "rename" and change["new"] in duplicates:
                dropped.append({"change": change, "reason": f"The name {change['new']} is used two times."})
            else:
                keep.append(change)
        good = keep
    return {"changes": good, "dropped": dropped}


def apply_changes(plan: dict, changes: list[dict]) -> None:
    """Apply checked changes. Each change is checked again."""
    for change in changes:
        _apply_one(plan, {"op": change.get("op"), "id": change.get("id"), "value": change.get("value")})


def check_fix(answer: dict, tables: list[dict]) -> dict:
    """Check the explanation and the fix of a failed run."""
    explanation = answer.get("explanation")
    if not isinstance(explanation, str) or not explanation.strip():
        raise AiError(NOT_USABLE)
    result = {"explanation": explanation.strip()[:3000], "fix": None, "dropped": []}
    fix = answer.get("fix")
    if not isinstance(fix, dict):
        return result
    by_name = {t["table"]: t for t in tables}
    table = by_name.get(str(fix.get("table", "")))
    options = fix.get("options")
    if table is None or not isinstance(options, dict):
        result["dropped"].append({"change": fix, "reason": "The fix does not name a table of this ingestion."})
        return result
    good = {}
    for key, value in options.items():
        rule = plan_ops.OVERRIDE_RULES.get(key)
        if key not in FIX_OPTIONS or rule is None:
            result["dropped"].append({"change": {key: value}, "reason": f"The option {key} is not allowed."})
        elif not rule(str(value)):
            result["dropped"].append({"change": {key: value}, "reason": f"'{value}' is not valid for {key}."})
        else:
            good[key] = str(value)
    if good:
        result["fix"] = {"table": table["table"], "dataset_id": table["dataset_id"], "options": good}
    return result


def run(chat: Chat, prompt: str) -> dict:
    return parse_json(chat(SYSTEM, prompt))
