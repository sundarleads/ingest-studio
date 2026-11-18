"""Detection rules that keep data safe, and the security limits of the scan."""

from __future__ import annotations

import io
import time
import zipfile

import pytest
from openpyxl import Workbook

from ingest_studio.ai.assistant import _safe_columns, clean_error
from ingest_studio.detect import globs, text
from ingest_studio.detect.columnar import ExcelTooLarge, excel_sheets
from ingest_studio.plan import plan as p
from ingest_studio.storage import LocalStorage

from conftest import gz, only, put, run_scan

# Data safety -----------------------------------------------------------------


def test_c1_folder_with_files_and_sub_folders_is_blocked(tmp_path):
    put(tmp_path / "land/orders.csv", "id,amount,day\n1,2.5,2026-01-01\n")
    put(tmp_path / "land/sub/customers.csv", "id,name,day\n1,Ann,2026-01-01\n")
    result = run_scan(tmp_path)
    assert [d.rel_folder for d in result.datasets] == ["land/sub/"]
    nested = [i for i in result.inventory if i.kind == "nested"]
    assert nested and nested[0].rel_folder == "land/" and nested[0].severity == "block"


def test_c1_child_delta_folder_blocks_the_parent(tmp_path):
    put(tmp_path / "t/data.csv", "id,amount,day\n1,2.5,2026-01-01\n")
    put(tmp_path / "t/old/_delta_log/0.json", "{}\n")
    result = run_scan(tmp_path)
    assert result.datasets == []
    assert {i.kind for i in result.inventory} == {"nested", "delta"}


def test_c1_hidden_and_partition_folders_do_not_block(tmp_path):
    put(tmp_path / "t/_checkpoint/x.txt", "x")
    put(tmp_path / "t/.tmp/y.txt", "y")
    put(tmp_path / "t/year=2024/events_1.json", '{"a": 1}\n')
    put(tmp_path / "t/events_2.json", '{"a": 2}\n')
    d = only(run_scan(tmp_path))
    assert d.partitioned and d.format == "json"


def test_c2_upper_case_names_match(tmp_path):
    for day in range(10, 13):
        put(tmp_path / f"e/Employees_202610{day}.CSV", "id,name,day\n1,Ann,2026-01-01\n")
    put(tmp_path / "e/codes.csv", "code,label,n\nA,B,1\n")
    result = run_scan(tmp_path)
    employees = next(d for d in result.datasets if d.family == "employees")
    assert employees.glob == "Employees_[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9].CSV"
    assert globs.match("Employees_20261099.CSV", employees.glob)
    assert not globs.match("codes.csv", employees.glob)


def test_c2_overlapping_families_get_a_digit_guard(tmp_path):
    put(tmp_path / "o/orders_20261022.csv", "id,amount,day\n1,2.5,2026-01-01\n")
    put(tmp_path / "o/orders_items_20261022.csv", "id,item,n\n1,pen,2\n")
    result = run_scan(tmp_path)
    by_family = {d.family: d for d in result.datasets}
    assert by_family["orders"].glob == "orders_[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9].csv"
    assert not globs.match("orders_2026_returns.csv", by_family["orders"].glob)
    assert globs.match("orders_20261023.csv", by_family["orders"].glob)
    assert not globs.match("orders_items_20261023.csv", by_family["orders"].glob)
    assert globs.match("orders_items_20261023.csv", by_family["orders_items"].glob)


def test_c2_special_characters_are_escaped(tmp_path):
    put(tmp_path / "r/report[final]_2024.csv", "id,amount,day\n1,2.5,2026-01-01\n")
    put(tmp_path / "r/other.csv", "a,b,c\n1,2,3\n")
    result = run_scan(tmp_path)
    report = next(d for d in result.datasets if d.family.startswith("report"))
    assert globs.match("report[final]_2024.csv", report.glob)
    assert globs.match("report[final]_2025.csv", report.glob)
    assert not globs.match("other.csv", report.glob)


def test_c2_no_fixed_file_lists():
    own = ["a_1.csv", "a_2.csv"]
    glob = globs.build(own, 1, [".csv", ".csv"], ["a_x.csv"])
    assert glob == "a{_[0-9],_[0-9][0-9]}.csv"
    # A family without a number gets a guarded filter: the family alone, or with a date or a number.
    guarded = globs.build(["x.csv"], 1, [".csv"], ["x.csv.bak", "xy.csv"])
    for later in ("x_20261023.csv", "x-2026-10-23.csv", "x 20261023.csv"):
        assert globs.match(later, guarded)
    for other in ("xy.csv", "x_returns.csv", "x.csv.bak", "x_1_returns.csv", "x_2024.bak.csv"):
        assert not globs.match(other, guarded)
    # No filter separates the files: the app does not use a list of names.
    assert globs.build(["x.csv"], 1, [".csv"], ["x_20261023.csv"]) is None


def test_c3_every_dataset_has_a_filter_and_a_stable_id(tmp_path):
    put(tmp_path / "payroll/emp_1001.csv", "id,name,day\n1,Ann,2026-01-01\n")
    first = only(run_scan(tmp_path))
    assert first.glob == "emp{_[0-9][0-9][0-9][0-9],_[0-9][0-9][0-9][0-9][0-9]}.csv"
    put(tmp_path / "payroll/readme.pdf", b"%PDF-1.4\n")
    second = only(run_scan(tmp_path))
    assert second.id == first.id
    assert second.table == first.table == "payroll"
    assert not globs.match("readme.pdf", second.glob)


@pytest.mark.parametrize(
    "header",
    ["id,name,amount,", "id,amount,amount", "id,name,note"],
)
def test_c4_header_lines_are_not_data(tmp_path, header):
    width = len(header.split(","))
    body = "\n".join(",".join(["7", "Ann", "2.5", "9"][:width]) for _ in range(3))
    put(tmp_path / "t/t.csv", header + "\n" + body + "\n")
    d = only(run_scan(tmp_path))
    assert d.options["header"] == "true"


def test_c4_header_with_a_number_needs_a_check(tmp_path):
    put(tmp_path / "t/t.csv", "id,name,2024\n1,Ann,5\n2,Bob,6\n")
    d = only(run_scan(tmp_path))
    assert {r.code for r in d.reasons} & {"header", "no_header"}


def test_h2_gzip_extension_must_be_gz(tmp_path):
    put(tmp_path / "g/data.csv.gzip", gz("a,b,c\n1,2,3\n"))
    result = run_scan(tmp_path)
    assert result.datasets == []
    assert result.inventory[0].kind == "bad_compression"


def test_m2_utf16_json_lines_are_blocked(tmp_path):
    # Spark reads UTF-16 JSON Lines only with multiLine, and then it reads only the first record.
    put(tmp_path / "j/j.json", '{"a": 1}\n{"a": 2}\n', encoding="utf-16")
    result = run_scan(tmp_path)
    assert result.datasets == []
    assert result.inventory[0].kind == "utf16_json_lines" and result.inventory[0].severity == "block"


def test_m2_utf16_json_document_loads(tmp_path):
    put(tmp_path / "j/j.json", '[{"a": 1},\n {"a": 2}]\n', encoding="utf-16")
    d = only(run_scan(tmp_path))
    assert d.options["encoding"] == "UTF-16" and d.options["multiLine"] == "true"


def test_m2_json_lines_in_other_encodings_get_a_line_separator(tmp_path):
    put(tmp_path / "j/j.json", '{"a": "Café"}\n{"a": "Thé"}\n', encoding="cp1252")
    d = only(run_scan(tmp_path))
    assert d.options["encoding"] == "windows-1252" and "multiLine" not in d.options
    # The line separator is added when the app writes the reader options, so a later encoding change removes it.
    from ingest_studio.plan import plan as plan_ops

    table = {"format": "json", "base_options": d.options, "overrides": {}}
    assert plan_ops.reader_options(table)["lineSep"] == "\n"
    table["overrides"] = {"encoding": "UTF-8"}
    assert "lineSep" not in plan_ops.reader_options(table)


def test_m3_fixed_width_not_utf8_is_blocked(tmp_path):
    put(tmp_path / "f/x.dat", "".join(f"{i:06d}Café{i:04d}  SG\n" for i in range(10)), encoding="cp1252")
    result = run_scan(tmp_path)
    assert result.datasets == []
    assert result.inventory[0].kind == "fixed_width_encoding"


def test_deep_partitions_stop_the_scan(tmp_path):
    path = tmp_path / "t"
    for i in range(15):
        path = path / f"p{i}=1"
    put(path / "a.json", '{"a": 1}\n')
    assert run_scan(tmp_path).too_large


def test_rows_of_other_tables_are_not_given_to_a_table():
    from ingest_studio.web.service import Studio

    class Ws:
        def flow_rows(self, warehouse, name):
            return {"u1": {"`c`.`b`.`orders_items`": {"rows": 5}, "`c`.`b`.`orders`": {"rows": 2}}}

    class Store:
        def settings(self):
            return {"warehouse": {"warehouse_id": "a59984df2f4473d9"}}

    studio = Studio.__new__(Studio)
    studio.ws, studio.store, studio.default_warehouse, studio.catalog = Ws(), Store(), "", "c"
    plan = {"bronze_schema": "b", "tables": [{"table": "orders"}]}
    flows = studio._flows_by_table("x_ingest", plan)
    assert flows["u1"] == {"orders": {"rows": 2}}
    # A flow of another schema with the same table name is not this table.
    studio.catalog = "other"
    assert studio._flows_by_table("x_ingest", plan) == {}


# Security --------------------------------------------------------------------


def test_xml_tag_scan_is_linear():
    started = time.monotonic()
    shape = text.analyse("<" + "a" * 300_000, complete=True)
    assert time.monotonic() - started < 2
    assert shape.structure == "xml"


def test_glob_match_is_linear():
    pattern = "".join("{a,b}" for _ in range(40)) + "x.csv"
    started = time.monotonic()
    assert not globs.match("a" * 40 + "y.csv", pattern)
    assert time.monotonic() - started < 1


def test_file_names_with_braces_are_safe(tmp_path):
    put(tmp_path / "t" / ("{a,b}" * 20 + "x.csv"), "id,name,day\n1,Ann,2026-01-01\n")
    put(tmp_path / "t/other.csv", "a,b,c\n1,2,3\n")
    started = time.monotonic()
    run_scan(tmp_path)
    assert time.monotonic() - started < 3


def test_excel_bomb_is_not_opened(tmp_path):
    book = Workbook()
    book.active.title = "Big"
    book.active.append(["a", "b"])
    buffer = io.BytesIO()
    book.save(buffer)
    source = zipfile.ZipFile(io.BytesIO(buffer.getvalue()))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            target.writestr(item, source.read(item))
        target.writestr("xl/sharedStrings2.xml", "x" * 30_000_000)
    path = put(tmp_path / "bomb.xlsx", out.getvalue())
    started = time.monotonic()
    with pytest.raises(ExcelTooLarge) as error:
        excel_sheets(LocalStorage(), str(path), path.stat().st_size)
    assert time.monotonic() - started < 3
    assert [s.name for s in error.value.sheets] == ["Big"]


def test_ai_gets_no_values_from_an_uncertain_header():
    table = {"format": "csv", "columns": ["Tan Ah Kow", "S1234567D"], "header_certain": False, "confirmed": []}
    assert _safe_columns(table) == ["_c0", "_c1"]
    table["confirmed"] = ["header"]
    assert _safe_columns(table) == ["Tan Ah Kow", "S1234567D"]


def test_error_lines_lose_values():
    line = "Malformed record. Record: S1234567D,Tan Ah Kow, value 'Diabetes' in column \"notes\""
    cleaned = clean_error(line)
    for secret in ("S1234567D", "Tan Ah Kow", "Diabetes"):
        assert secret not in cleaned


def test_encoding_allow_list():
    assert p.OVERRIDE_RULES["encoding"]("windows-1252")
    for bad in ("rot13", "zlib", "base64", "hex"):
        assert not p.OVERRIDE_RULES["encoding"](bad)


def test_schema_hints_skip_backtick_names():
    table = {
        "format": "csv",
        "infer_types": True,
        "leading_zero_columns": ["ok", "bad`name"],
        "base_options": {},
        "overrides": {},
    }
    assert p.reader_options(table)["cloudFiles.schemaHints"] == "`ok` STRING"
