"""Detection test cases D01 to D24 (spec/07-tests.md)."""

from __future__ import annotations

import io

import pyarrow as pa
import pyarrow.parquet as pq
from openpyxl import Workbook

from ingest_studio.detect import globs
from ingest_studio.detect.columnar import avro_columns

from conftest import gz, only, put, run_scan, zip_bytes


def test_d01_csv_comma_header(tmp_path):
    put(tmp_path / "customers/customers_1.csv", "id,name,joined\n1,Ann,2024-01-02\n2,Bob,2024-02-03\n")
    put(tmp_path / "customers/customers_2.csv", "id,name,joined\n3,Cid,2024-03-04\n")
    d = only(run_scan(tmp_path))
    assert d.format == "csv"
    assert d.options["sep"] == ","
    assert d.options["header"] == "true"
    assert d.state == "ready"
    assert d.table == "customers"
    assert d.file_count == 2
    assert d.glob == "customers{_[0-9],_[0-9][0-9]}.csv"
    assert d.options["pathGlobFilter"] == "customers{_[0-9],_[0-9][0-9]}.csv"


def test_d02_gzip_pipe(tmp_path):
    put(tmp_path / "journal/journal_20261001.txt.gz", gz("a|b|amount\nx|y|1.5\nz|w|2.5\n"))
    d = only(run_scan(tmp_path))
    assert d.format == "csv"
    assert d.options["sep"] == "|"
    assert d.compression == "gzip"
    assert "gzip" in d.chips
    assert d.state == "ready"


def test_d03_cp1252(tmp_path):
    put(tmp_path / "acc/acc.csv", "code,name,amount\n1,Café,10\n2,Crème,20\n", encoding="cp1252")
    d = only(run_scan(tmp_path))
    assert d.state == "check"
    assert d.options["encoding"] == "windows-1252"
    assert [r.code for r in d.reasons] == ["encoding"]


def test_d04_utf16(tmp_path):
    put(tmp_path / "fb/fb.tsv", "a\tb\tscore\nx\ty\t1\nz\tw\t2\n", encoding="utf-16")
    d = only(run_scan(tmp_path))
    assert d.options["encoding"] == "UTF-16"
    assert d.options["sep"] == "\t"
    assert d.options["multiLine"] == "true"
    assert "utf16" in [r.code for r in d.reasons]


def test_d05_spark_output_parquet(tmp_path):
    folder = tmp_path / "salary"
    folder.mkdir()
    table = pa.table({"id": [1, 2], "amount": [1.0, 2.0]})
    pq.write_table(table, folder / "part-00000-abc.snappy.parquet")
    pq.write_table(table, folder / "part-00001-abc.snappy.parquet")
    put(folder / "_SUCCESS", b"")
    d = only(run_scan(tmp_path))
    assert d.format == "parquet"
    assert d.columns == ["id", "amount"]
    assert d.file_count == 2
    assert d.sample_rows[0] == ["1", "1.0"]


def test_d06_json_lines_partitions(tmp_path):
    put(tmp_path / "events/year=2024/month=01/e1.json", '{"id": 1, "kind": "a"}\n{"id": 2, "kind": "b"}\n')
    put(tmp_path / "events/year=2024/month=02/e2.json", '{"id": 3, "kind": "c"}\n')
    d = only(run_scan(tmp_path))
    assert d.format == "json"
    assert d.partitioned
    assert d.folder.endswith("/events/")
    assert d.columns == ["id", "kind"]
    assert "multiLine" not in d.options


def test_d07_json_document(tmp_path):
    put(tmp_path / "budget/budget.json", '[\n  {"a": 1},\n  {"a": 2}\n]\n')
    d = only(run_scan(tmp_path))
    assert d.options["multiLine"] == "true"
    assert d.columns == ["a"]


def test_d08_xml_row_tag(tmp_path):
    put(
        tmp_path / "st/st.xml",
        "<?xml version='1.0'?>\n<root>\n<record><a>1</a></record>\n<record><a>2</a></record>\n</root>\n",
    )
    d = only(run_scan(tmp_path))
    assert d.format == "xml"
    assert d.options["rowTag"] == "record"
    assert d.columns == ["a"]
    assert d.state == "check"


def test_d09_excel_sheets(tmp_path):
    book = Workbook()
    book.active.title = "Periods"
    book.active.append(["period", "status"])
    book.active.append(["2026-01", "Open"])
    rates = book.create_sheet("Rates")
    rates.append(["currency", "rate"])
    rates.append(["USD", 1.34])
    buffer = io.BytesIO()
    book.save(buffer)
    put(tmp_path / "periods/periods.xlsx", buffer.getvalue())
    result = run_scan(tmp_path)
    sheets = {d.sheet: d for d in result.datasets}
    assert set(sheets) == {"Periods", "Rates"}
    assert sheets["Periods"].options["dataAddress"] == "Periods"
    assert sheets["Periods"].options["headerRows"] == "1"
    assert sheets["Periods"].options["cloudFiles.schemaEvolutionMode"] == "none"
    assert sheets["Periods"].table == "periods"
    assert sheets["Periods"].columns == ["period", "status"]
    assert sheets["Rates"].table == "periods_rates"


def test_d10_fixed_width(tmp_path):
    put(tmp_path / "legacy/x.dat", "".join(f"{i:06d}NAME{i:04d}  SG\n" for i in range(10)))
    d = only(run_scan(tmp_path))
    assert d.format == "text"
    assert [r.code for r in d.reasons] == ["fixed_width"]
    assert d.table == "legacy"


def test_d11_archives(tmp_path):
    put(tmp_path / "a/backup.zip", zip_bytes())
    put(tmp_path / "a/old.7z", b"7z\xbc\xaf\x27\x1c" + b"\x00" * 20)
    put(tmp_path / "a/old.rar", b"Rar!\x1a\x07\x00" + b"\x00" * 20)
    tar = bytearray(600)
    tar[257:262] = b"ustar"
    put(tmp_path / "a/old.tar", bytes(tar))
    result = run_scan(tmp_path)
    assert result.datasets == []
    assert len(result.inventory) == 1
    item = result.inventory[0]
    assert item.kind == "archive"
    assert item.file_count == 4
    assert item.message == "Archives are not unpacked"


def test_d12_pdf_and_images(tmp_path):
    put(tmp_path / "m/a.pdf", b"%PDF-1.4\n...")
    put(tmp_path / "m/b.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 30)
    result = run_scan(tmp_path)
    assert {i.kind for i in result.inventory} == {"pdf", "image"}
    assert all(i.message == "Not a table" for i in result.inventory)


def test_d13_delta_folder(tmp_path):
    put(tmp_path / "assets/_delta_log/00000000000000000000.json", "{}\n")
    put(tmp_path / "assets/part-0.parquet", b"PAR1")
    result = run_scan(tmp_path)
    assert result.datasets == []
    assert result.inventory[0].kind == "delta"
    assert result.inventory[0].severity == "block"


def test_d14_orc(tmp_path):
    put(tmp_path / "o/data.orc", b"ORC" + b"\x00" * 50)
    result = run_scan(tmp_path)
    assert result.inventory[0].kind == "orc"
    assert result.inventory[0].severity == "block"


def test_d15_gzip_without_extension(tmp_path):
    put(tmp_path / "g/data.csv", gz("a,b\n1,2\n"))
    result = run_scan(tmp_path)
    assert result.datasets == []
    assert result.inventory[0].kind == "bad_compression"
    assert "Rename the file" in result.inventory[0].message


def test_d16_families_and_excel_in_one_folder(tmp_path):
    put(tmp_path / "hr/employees_20261022.csv", "id,name,age\n1,A,30\n")
    put(tmp_path / "hr/employees_20261023.csv", "id,name,age\n2,B,31\n")
    book = Workbook()
    book.active.title = "Periods"
    book.active.append(["period", "n"])
    book.active.append(["p1", 1])
    buffer = io.BytesIO()
    book.save(buffer)
    put(tmp_path / "hr/periods.xlsx", buffer.getvalue())
    result = run_scan(tmp_path)
    by_table = {d.table: d for d in result.datasets}
    assert set(by_table) == {"employees", "periods"}
    assert by_table["employees"].glob == "employees_[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9].csv"
    assert by_table["employees"].options["pathGlobFilter"] == "employees_[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9].csv"
    assert by_table["employees"].file_count == 2
    assert by_table["periods"].glob.startswith("periods{,[ \\-._]")
    assert globs.match("periods_20261023.xlsx", by_table["periods"].glob)


def test_d17_trailer(tmp_path):
    put(tmp_path / "c/claims.csv", "id,amount,day\n1,2.5,2026-01-01\n2,3.5,2026-01-02\nTRAILER,2\n")
    d = only(run_scan(tmp_path))
    assert "trailer" in [r.code for r in d.reasons]


def test_d18_column_names_with_spaces(tmp_path):
    put(tmp_path / "s/s.csv", "Staff ID,Full Name,Age\n1,A,30\n2,B,40\n")
    d = only(run_scan(tmp_path))
    assert d.table_properties == {"delta.columnMapping.mode": "name"}


def test_d19_d20_leading_zeros_and_dates(tmp_path):
    put(tmp_path / "a/a.csv", "account_no,open_date,amount\n00123,25/12/2021,1.5\n00456,03/01/2019,2.5\n")
    d = only(run_scan(tmp_path))
    assert d.leading_zero_columns == ["account_no"]
    assert d.date_columns == ["open_date"]
    assert d.date_format == "dd/MM/yyyy"


def test_d21_same_folder_names(tmp_path):
    put(tmp_path / "hr/employees/e.csv", "id,n,x\n1,a,1\n")
    put(tmp_path / "finance/employees/e.csv", "id,n,x\n1,a,1\n")
    names = sorted(d.table for d in run_scan(tmp_path).datasets)
    assert names == ["finance_employees", "hr_employees"]


def test_d22_name_starts_with_number(tmp_path):
    put(tmp_path / "2024 Sales/s.csv", "id,n,x\n1,a,1\n")
    assert only(run_scan(tmp_path)).table == "t_2024_sales"


def test_d23_avro(agency):
    head = (agency / "ops/sensors/readings_202610.avro").read_bytes()
    assert avro_columns(head) == ["sensor_id", "reading"]


def test_d24_same_result_twice(agency):
    first = run_scan(agency).to_dict()
    second = run_scan(agency).to_dict()
    first.pop("seconds")
    second.pop("seconds")
    assert first == second


def test_sample_folder_overview(agency):
    result = run_scan(agency)
    tables = {d.table: d for d in result.datasets}
    assert tables["employees"].state == "ready"
    assert tables["journal"].compression == "gzip"
    assert tables["accounts"].state == "check"
    assert tables["salary_history"].format == "parquet"
    assert tables["events"].partitioned
    assert tables["sensors"].format == "avro"
    assert tables["legacy_extract"].format == "text"
    assert {i.kind for i in result.inventory} == {"archive", "delta", "pdf"}
    assert result.counts() == {"ready": 8, "check": 5, "not_processed": 3}


def test_d08b_xml_attributes_are_columns(tmp_path):
    """Spark reads the attributes of the row element as columns _<name>. Namespace declarations are not columns."""
    put(
        tmp_path / "w/orders.xml",
        '<?xml version="1.0"?>\n<orders xmlns:g="urn:geo">\n'
        '  <order id="W1" g:zone="E" xmlns:x="urn:x"><site>Tuas</site></order>\n'
        '  <order id="W2" g:zone="W"><site>Changi</site></order>\n</orders>\n',
    )
    d = only(run_scan(tmp_path))
    assert d.format == "xml" and d.options["rowTag"] == "order"
    assert d.columns == ["_id", "_zone", "site"]
