"""Detection limits, file families, loaded tables and stored plan checks (data safety and security)."""

from __future__ import annotations

import copy
import io
import zipfile

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from openpyxl import Workbook

from ingest_studio.ai.assistant import _safe_columns, clean_error
from ingest_studio.detect import globs, scanner
from ingest_studio.detect.columnar import ExcelTooLarge, excel_sheets
from ingest_studio.detect.scanner import table_files
from ingest_studio.plan import plan as p
from ingest_studio.plan.naming import family_split
from ingest_studio.platform.state import clean_settings
from ingest_studio.storage import LocalStorage

from conftest import only, put, run_scan

CSV = "id,name,day\n1,Ann,2026-01-01\n2,Bob,2026-01-02\n"


def _workbook(sheets: dict[str, list[list]]) -> bytes:
    book = Workbook()
    book.remove(book.active)
    for name, rows in sheets.items():
        sheet = book.create_sheet(name)
        for row in rows:
            sheet.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


# Data: file families, filters and ids ---------------------------------------------


@pytest.mark.parametrize(
    ("name", "family"),
    [
        ("employees_20261022.csv", "employees"),
        ("employees20261022.csv", "employees"),
        ("sales_2024-01-15T10-30-00.csv", "sales"),
        ("orders.2024-01-15.csv", "orders"),
        ("table1.csv", "table1"),
        ("gl2.csv", "gl2"),
        ("orders_1_2.csv", "orders_1"),
        ("file.v1.csv", "file.v1"),
        ("x.csv.gz", "x"),
    ],
)
def test_h2_family_rule(name, family):
    assert family_split(name)[0] == family


def test_h2_short_numbers_joined_to_a_word_are_different_tables(tmp_path):
    put(tmp_path / "gl/table1.csv", CSV)
    put(tmp_path / "gl/table2.csv", "code,label,n\nA,B,1\n")
    result = run_scan(tmp_path)
    assert sorted(d.family for d in result.datasets) == ["table1", "table2"]
    first = next(d for d in result.datasets if d.family == "table1")
    assert not globs.match("table2.csv", first.glob)
    assert not globs.match("table10.csv", first.glob)


def test_h4_guarded_filter_keeps_later_families_out(tmp_path):
    put(tmp_path / "s/sales.csv", CSV)
    d = only(run_scan(tmp_path))
    assert globs.match("sales_20261023.csv", d.glob)
    assert not globs.match("sales_returns.csv", d.glob)
    assert not globs.match("salesman.csv", d.glob)


def test_c1_same_family_other_extension_gets_another_id(tmp_path):
    put(tmp_path / "o/orders_1.csv", CSV)
    put(tmp_path / "o/orders_1.txt", CSV)
    result = run_scan(tmp_path)
    assert len(result.datasets) == 2
    assert len({d.id for d in result.datasets}) == 2
    for dataset in result.datasets:
        assert sum(globs.match(n, dataset.glob) for n in ("orders_1.csv", "orders_1.txt")) == 1


def test_c1_id_does_not_change_with_compression(tmp_path):
    put(tmp_path / "o/orders_1.csv", CSV)
    first = only(run_scan(tmp_path)).id
    put(tmp_path / "o/orders_2.csv.gz", __import__("gzip").compress(CSV.encode(), mtime=0))
    assert only(run_scan(tmp_path)).id == first


def test_hadoop_negation_is_escaped():
    glob = globs.build(["!a_1.csv", "Xa_2.csv"], 2, [".csv", ".csv"], ["Ya_3.csv"])
    assert glob is not None
    assert globs.match("!a_5.csv", glob) and globs.match("Xa_5.csv", glob)
    assert not globs.match("Ya_3.csv", glob)
    assert globs.match("b.csv", "[!a].csv") and not globs.match("a.csv", "[!a].csv")


# Data: sub-folders --------------------------------------------------------------------


def test_c2_table_files_read_sub_folders_like_auto_loader(tmp_path):
    put(tmp_path / "t/e_1.csv", CSV)
    put(tmp_path / "t/archive/e_2.csv", CSV)
    put(tmp_path / "t/year=2024/e_3.csv", CSV)
    put(tmp_path / "t/_tmp/e_4.csv", CSV)
    files, extra = table_files(LocalStorage(), str(tmp_path / "t"), "e_[0-9]*.csv")
    assert sorted(f.name for f in files) == ["e_1.csv", "e_2.csv", "e_3.csv"]
    assert extra == ["archive/"]


def test_c2_folder_inside_a_partition_blocks_the_table(tmp_path):
    put(tmp_path / "t/year=2024/e_1.json", '{"a": 1}\n')
    put(tmp_path / "t/year=2024/old/e_0.json", '{"a": 0}\n')
    result = run_scan(tmp_path)
    assert all(d.rel_folder != "t/" for d in result.datasets)
    assert any(i.kind == "nested" and i.rel_folder == "t/" for i in result.inventory)


def test_partitioned_folder_is_one_table(tmp_path):
    put(tmp_path / "ev/year=2024/e1.json", '{"a": 1}\n')
    put(tmp_path / "ev/year=2025/e2.json", '{"a": 2}\n')
    d = only(run_scan(tmp_path))
    assert d.glob == "*.json" and d.file_count == 2


# Data: kinds, encodings and names -------------------------------------------------------


def test_m2_files_of_one_table_must_be_the_same_kind(tmp_path):
    put(tmp_path / "m/m_1.csv", CSV)
    put(tmp_path / "m/m_2.csv", __import__("gzip").compress(CSV.encode(), mtime=0))
    result = run_scan(tmp_path)
    assert result.datasets == []
    assert result.inventory[0].kind == "mixed"


def test_m1_column_mapping_uses_names_as_spark_sees_them(tmp_path):
    put(tmp_path / "a/a.csv", "id, name,amount\n1,Ann,2.5\n")
    assert only(run_scan(tmp_path)).table_properties == {"delta.columnMapping.mode": "name"}


def test_m1_nested_json_names(tmp_path):
    put(tmp_path / "j/j.json", '{"id": 1, "address": {"post code": "123"}}\n')
    assert only(run_scan(tmp_path)).table_properties == {"delta.columnMapping.mode": "name"}


def test_m1_nested_parquet_names(tmp_path):
    table = pa.table({"id": [1], "info": [{"home town": "x"}]})
    buffer = io.BytesIO()
    pq.write_table(table, buffer)
    put(tmp_path / "p/p.parquet", buffer.getvalue())
    assert only(run_scan(tmp_path)).table_properties == {"delta.columnMapping.mode": "name"}


def test_m1_plain_parquet_names_need_no_mapping(tmp_path):
    buffer = io.BytesIO()
    pq.write_table(pa.table({"id": [1], "name": ["x"]}), buffer)
    put(tmp_path / "p/p.parquet", buffer.getvalue())
    assert only(run_scan(tmp_path)).table_properties == {}


def test_l4_workbooks_with_other_sheets(tmp_path):
    put(tmp_path / "x/book_1.xlsx", _workbook({"Data": [["code", "n"], ["a", 1]], "Notes": [["note"], ["x"]]}))
    put(tmp_path / "x/book_2.xlsx", _workbook({"Data": [["code", "n"], ["b", 2]]}))
    result = run_scan(tmp_path)
    by_sheet = {d.sheet: d for d in result.datasets}
    assert "sheets_differ" in {r.code for r in by_sheet["Notes"].reasons}
    assert "sheets_differ" not in {r.code for r in by_sheet["Data"].reasons}


def test_m1_excel_first_row_of_data_is_not_given_to_ai(tmp_path):
    put(tmp_path / "x/x.xlsx", _workbook({"Data": [["S1234567D", 100], ["S7654321A", 200]]}))
    d = only(run_scan(tmp_path))
    assert not d.header_certain
    assert "header" in {r.code for r in d.reasons}
    table = {"format": "excel", "columns": d.columns, "header_certain": False, "confirmed": []}
    assert _safe_columns(table) == ["_c0", "_c1"]


def test_m3_zip_limits_cover_all_members(tmp_path):
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(_workbook({"S": [["a"], ["b"]]}))) as source,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target,
    ):
        for item in source.infolist():
            target.writestr(item, source.read(item))
        target.writestr("docProps/big.bin", b"\0" * 30_000_000)
    path = put(tmp_path / "b.xlsx", out.getvalue())
    with pytest.raises(ExcelTooLarge):
        excel_sheets(LocalStorage(), str(path), path.stat().st_size)


def test_m4_scan_stops_after_the_time_limit(tmp_path, monkeypatch):
    put(tmp_path / "a/a.csv", CSV)
    monkeypatch.setattr(scanner, "MAX_SECONDS", -1)
    result = run_scan(tmp_path)
    assert result.too_large and "30 minutes" in result.stop_message


# Plan: loaded tables -----------------------------------------------------------------


@pytest.fixture
def loaded(tmp_path):
    put(tmp_path / "a/a_1.csv", CSV)
    put(tmp_path / "b/b_1.csv", CSV)
    plan = p.new_plan("lab01", run_scan(tmp_path), "bronze")
    for table in plan["tables"]:
        table["loaded"] = True
        table["data_flow_id"] = str(100 + plan["tables"].index(table))
    return tmp_path, plan


def test_m6_loaded_table_keeps_its_name_and_stays(loaded):
    _, plan = loaded
    table = plan["tables"][0]
    with pytest.raises(p.PlanError):
        p.set_table_name(plan, table["dataset_id"], "other_name")
    with pytest.raises(p.PlanError):
        p.set_include(plan, table["dataset_id"], False)
    p.set_table_name(plan, table["dataset_id"], table["table"])


def test_c2_rescan_never_drops_a_loaded_table(loaded):
    root, plan = loaded
    (root / "b/b_1.csv").unlink()
    (root / "b").rmdir()
    again = p.new_plan("lab01", run_scan(root), "bronze", previous=plan)
    kept = next(t for t in again["tables"] if t["table"] == "b")
    assert kept["include"] and kept["loaded"]
    assert "missing" in {r["code"] for r in p.open_reasons(kept)}


def test_option_rules_for_encodings():
    json_lines = {"format": "json", "base_options": {}, "overrides": {}}
    assert p.option_problem(json_lines, "encoding", "UTF-16LE")
    assert p.option_problem(json_lines, "encoding", "windows-1252") is None
    assert p.reader_options({**json_lines, "overrides": {"encoding": "windows-1252"}})["lineSep"] == "\n"
    document = {"format": "json", "base_options": {"multiLine": "true"}, "overrides": {}}
    assert p.option_problem(document, "encoding", "UTF-16") is None
    assert "lineSep" not in p.reader_options({**document, "overrides": {"encoding": "UTF-16"}})
    assert p.option_problem({"format": "text", "base_options": {}, "overrides": {}}, "encoding", "UTF-16")
    csv = {"format": "csv", "base_options": {"sep": ","}, "overrides": {"encoding": "UTF-16LE"}}
    assert p.reader_options(csv)["multiLine"] == "true"


# Security: stored plans ----------------------------------------------------------------


def _safe(path: str) -> str:
    if not path.startswith("/"):
        raise p.PlanError("bad")
    return path.rstrip("/") + "/"


@pytest.fixture
def stored(tmp_path):
    put(tmp_path / "a/a_1.csv", CSV)
    plan = p.new_plan("lab01", run_scan(tmp_path), "bronze")
    plan["created_by"] = "owner@example.com"
    p.validate_stored(plan, _safe)
    return plan


@pytest.mark.parametrize(
    "change",
    [
        lambda pl: pl["tables"][0].update({"unknown": 1}),
        lambda pl: pl.update({"extra": 1}),
        lambda pl: pl["tables"][0].update({"glob": "*a*b*c*d*.csv"}),
        lambda pl: pl["tables"][0]["base_options"].update({"sep": "::"}),
        lambda pl: pl["tables"][0]["base_options"].update({"pathGlobFilter": "*"}),
        lambda pl: pl["tables"][0].update({"table_properties": {"delta.appendOnly": "true"}}),
        lambda pl: pl["tables"][0].update({"clustering": {"mode": "columns", "columns": ["nope"]}}),
        lambda pl: pl["tables"][0].update({"date_format": "'; DROP"}),
        lambda pl: pl["tables"][0].update({"data_flow_id": "1 OR 1"}),
        lambda pl: pl.update({"created_by": "<script>"}),
        lambda pl: pl.update({"schedule": {"mode": "daily", "time": "25:00"}}),
        lambda pl: pl.update({"bronze_schema": "APP"}),
        lambda pl: pl["tables"][0].update({"rel_folder": "../x/"}),
        lambda pl: pl.update({"known_folders": ["../../x/"]}),
        lambda pl: pl["tables"][0].update({"reasons": [{"code": "x", "text": "y", "z": 1}]}),
    ],
)
def test_h1_stored_plan_is_checked_field_by_field(stored, change):
    plan = copy.deepcopy(stored)
    change(plan)
    with pytest.raises(p.PlanError):
        p.validate_stored(plan, _safe)


def test_h1_glob_check():
    globs.check("employees_[0-9]*.csv")
    globs.check("employees_" + "[0-9]" * 8 + ".csv")
    for bad in ("", "a/b*.csv", "*" * 5, "a" * 1100, "[abc"):
        with pytest.raises(ValueError):
            globs.check(bad)


# Security: error lines and settings --------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "[MALFORMED_RECORD_IN_PARSING.WITHOUT_SUGGESTION] Malformed records are detected in record parsing: "
        "[S1234567D,Tan Ah Kow]. Parse Mode: FAILFAST.",
        "org.apache.spark.SparkException: Malformed records. input: S1234567D Tan Ah Kow",
        "[CAST_INVALID_INPUT] The value `Tan Ah Kow` of the type STRING cannot be cast. ROW => S1234567D",
        "Records: “Tan Ah Kow”, ‘S1234567D’",
        "Error: Tan Ah Kow S1234567D",
        "x" * 100 + " 'S1234567D " + "y" * 600 + " Tan Ah Kow'",
    ],
)
def test_h2_error_lines_keep_no_values(line):
    cleaned = clean_error(line)
    assert "S1234567D" not in cleaned and "Tan" not in cleaned


def test_h2_error_lines_keep_the_error_class():
    cleaned = clean_error("[MALFORMED_RECORD_IN_PARSING] Malformed records are detected in record parsing: [x]")
    assert cleaned == "MALFORMED_RECORD_IN_PARSING"


@pytest.mark.parametrize(
    "line",
    [
        "Failed to parse record S1234567A TAN AH KOW",
        "org.apache.spark.SparkException: Cannot convert NRIC [S1234567A] for user [TAN]",
        "cannot cast tan to int",
        "Tan is not valid",
    ],
)
def test_h2_message_text_never_goes_to_ai(line):
    cleaned = clean_error(line).lower()
    assert "s1234567a" not in cleaned and "tan" not in cleaned


def test_l7_settings_are_checked_on_read():
    settings = clean_settings(
        {
            "warehouse": {"warehouse_id": "x' OR 1", "time_zone": "Asia/Singapore", "done": True},
            "storage": {"bronze_schema": "app", "done": True},
            "compute": {"type": "serverless", "environment_version": "4", "done": True},
            "ai": "not a dict",
        }
    )
    assert settings["warehouse"]["warehouse_id"] == "" and not settings["warehouse"]["done"]
    assert settings["storage"]["bronze_schema"] == "bronze" and not settings["storage"]["done"]
    assert settings["compute"]["done"]
    assert clean_settings("broken")["storage"]["done"] is False


# Formats, sheets and the check notebook ----------------------------------------------------------------------------


def _zigzag(value: int) -> bytes:
    number = (value << 1) ^ (value >> 63)
    out = bytearray()
    while True:
        byte = number & 0x7F
        number >>= 7
        if number:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def test_r3_bad_avro_header_ends_at_once():
    import time

    from ingest_studio.detect.columnar import avro_schema

    started = time.monotonic()
    assert avro_schema(b"Obj\x01" + _zigzag(2**60) + _zigzag(-1)) == {}
    assert avro_schema(b"Obj\x01" + _zigzag(1) + _zigzag(10**9)) == {}
    assert time.monotonic() - started < 1


def test_r3_deep_json_does_not_stop_the_scan(tmp_path):
    put(tmp_path / "j/deep.json", "[" * 50_000)
    put(tmp_path / "ok/ok.csv", CSV)
    result = run_scan(tmp_path)
    assert "ok" in [d.table for d in result.datasets]
    deep = next(d for d in result.datasets if d.table == "j")
    assert deep.columns == [] and deep.table_properties == {"delta.columnMapping.mode": "name"}


def test_r3_very_wide_tables_are_not_loaded(tmp_path):
    put(tmp_path / "w/w.csv", ",".join(f"c{i}" for i in range(5001)) + "\n" + ",".join("1" * 5001) + "\n")
    result = run_scan(tmp_path)
    assert result.datasets == [] and result.inventory[0].kind == "wide"


def test_r3_csv_quote_escape(tmp_path):
    put(tmp_path / "a/a.csv", 'id,path,note\n1,"C:\\\\temp\\\\","ok"\n2,"He said ""hi""",x\n')
    d = only(run_scan(tmp_path))
    assert d.options["escape"] == '"'
    put(tmp_path / "b/b.csv", 'id,text,n\n1,"say \\"hi\\"",2\n')
    b = next(x for x in run_scan(tmp_path).datasets if x.table == "b")
    assert "escape" in {r.code for r in b.reasons}


@pytest.mark.parametrize(("sheet", "simple"), [("Data", True), ("Q1", False), ("FY24", False), ("My Sheet", False)])
def test_r3_excel_sheet_address(tmp_path, sheet, simple):
    put(tmp_path / "x/x.xlsx", _workbook({sheet: [["code", "n"], ["a", 1]]}))
    d = only(run_scan(tmp_path))
    assert d.options["dataAddress"] == (sheet if simple else f"'{sheet}'!A1:XFD1048576")


def test_r3_check_notebook_stops_on_sub_folders_and_pending_reloads():
    from ingest_studio.platform.workspace import CHECK_NOTEBOOK

    assert "reload_pending" in CHECK_NOTEBOOK and "sub-folder" in CHECK_NOTEBOOK
    assert "raise RuntimeError" in CHECK_NOTEBOOK
    compile(CHECK_NOTEBOOK, "check", "exec")


# Scan limits and XML safety ----------------------------------------------------------------------------


def test_r4_xml_entities_are_not_opened(tmp_path):
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(_workbook({"S": [["a"], ["b"]]}))) as source,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target,
    ):
        for item in source.infolist():
            data = source.read(item)
            if item.filename.endswith("sheet1.xml"):
                doctype = b'<!DOCTYPE x [<!ENTITY a "aaaaaaaaaa">]>'
                data = data.replace(b"?>", b"?>" + doctype, 1) if b"?>" in data[:200] else doctype + data
            target.writestr(item, data)
    path = put(tmp_path / "e.xlsx", out.getvalue())
    with pytest.raises(ExcelTooLarge):
        excel_sheets(LocalStorage(), str(path), path.stat().st_size)


def test_r4_chart_sheets_are_not_tables(tmp_path):
    from openpyxl.chart import BarChart

    book = Workbook()
    book.active.title = "Data"
    book.active.append(["code", "n"])
    book.active.append(["a", 1])
    chart = book.create_chartsheet("Chart")
    chart.add_chart(BarChart())
    buffer = io.BytesIO()
    book.save(buffer)
    with zipfile.ZipFile(buffer) as archive:
        from ingest_studio.detect.columnar import _sheet_names

        assert _sheet_names(archive) == ["Data"]


def test_r4_scan_memory_is_limited(tmp_path, monkeypatch):
    monkeypatch.setattr(scanner, "MAX_SAMPLE_BYTES", 50)
    for i in range(3):
        put(tmp_path / f"t{i}/t{i}.csv", "id,name,day\n" + "1,Ann Tan with a long name,2026-01-01\n" * 5)
    result = run_scan(tmp_path)
    assert sum(1 for d in result.datasets if d.sample_rows) < 3
    assert all(not hasattr(d, "_all_rows") for d in result.datasets)


def test_r4_listing_limit(tmp_path, monkeypatch):
    import ingest_studio.storage as storage_module

    monkeypatch.setattr(storage_module, "MAX_LISTING", 5)
    for i in range(10):
        put(tmp_path / f"t/a_{i}.csv", CSV)
    assert run_scan(tmp_path).too_large
    with pytest.raises(scanner.TooManyFiles):
        table_files(LocalStorage(), str(tmp_path / "t"), "b_[0-9].csv")


def test_r4_glob_groups_are_limited():
    with pytest.raises(ValueError):
        globs.check("{a,a}" * 28 + ".csv")
    with pytest.raises(ValueError):
        globs.check("{" + ",".join("abcdefghijklmnopqrstuvwxyz") + "}.csv")
    globs.check("orders{_[0-9],_[0-9][0-9]}{.csv,.CSV}")


def test_r4_error_class_must_start_the_message():
    assert clean_error("Failed for [TAN_AH_KOW] and [SECRET_PROJECT_X.ALI_BIN_ABU]") == ""
    assert clean_error("org.apache.spark.SparkException: [DIVIDE_BY_ZERO] x") == (
        "DIVIDE_BY_ZERO; org.apache.spark.SparkException"
    )


def test_r4_folder_names_with_pattern_characters_do_not_load(tmp_path):
    put(tmp_path / "x[ab]/a.csv", CSV)
    result = run_scan(tmp_path)
    assert result.datasets == [] and result.inventory[0].kind == "glob_folder"


def test_r4_family_without_number_keeps_the_date_forms():
    glob = globs.build(["sales.csv", "sales_20261023.csv"], 5, [".csv", ".csv"], [])
    assert globs.match("sales-2026-10-24.csv", glob)
