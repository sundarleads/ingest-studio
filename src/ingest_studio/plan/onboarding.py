"""Write the sdp-meta onboarding file from a plan."""

from __future__ import annotations

import json

from .plan import assign_flow_ids, reader_options

ENV = "prod"
SOURCE_SYSTEM = "ingest_studio"


def onboarding_rows(plan: dict, catalog: str) -> list[dict]:
    """One onboarding object for each included table, in flow id order."""
    assign_flow_ids(plan)
    rows = []
    for table in sorted((t for t in plan["tables"] if t.get("include")), key=lambda t: int(t["data_flow_id"])):
        row: dict = {
            "data_flow_id": table["data_flow_id"],
            "data_flow_group": plan["name"],
            "source_system": SOURCE_SYSTEM,
            "source_format": "cloudFiles",
            "source_details": {f"source_path_{ENV}": table["folder"].rstrip("/") + "/"},
            f"bronze_catalog_{ENV}": catalog,
            f"bronze_database_{ENV}": plan["bronze_schema"],
            "bronze_table": table["table"],
        }
        if table.get("description"):
            row["bronze_table_comment"] = table["description"]
        row["bronze_reader_options"] = reader_options(table)
        clustering = table.get("clustering", {})
        if clustering.get("mode") == "columns" and clustering.get("columns"):
            row["bronze_cluster_by"] = list(clustering["columns"])
        elif clustering.get("mode") == "auto":
            row["bronze_cluster_by_auto"] = True
        if table.get("table_properties"):
            row["bronze_table_properties"] = dict(sorted(table["table_properties"].items()))
        rows.append(row)
    return rows


def onboarding_json(plan: dict, catalog: str) -> str:
    """The onboarding file text. The same plan always gives the same text."""
    return json.dumps(onboarding_rows(plan, catalog), indent=2, ensure_ascii=False) + "\n"
