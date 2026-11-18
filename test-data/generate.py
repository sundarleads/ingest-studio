"""Make a sample agency landing folder for Ingest Studio.

The folder has the file kinds that the detection rules must handle.
The data is invented. The output is the same each time.

Usage:
    python test-data/generate.py [output folder]

The default output folder is test-data/out. The script makes
<output folder>/agency_x/.
"""

from __future__ import annotations

import gzip
import io
import json
import random
import shutil
import struct
import sys
import zipfile
from datetime import date, timedelta
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from openpyxl import Workbook

SEED = 20261022
FIRST = ["Aisha", "Wei Ming", "Ravi", "Siti", "Daniel", "Mei Ling", "Arjun", "Nurul", "Kenji", "Priya"]
LAST = ["Tan", "Lim", "Kumar", "Rahman", "Ng", "Wong", "Pillai", "Ismail", "Sato", "Lee"]
DEPARTMENTS = ["Finance", "Operations", "Human Resources", "Planning", "Estates"]


def write(path: Path, data: bytes | str, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode(encoding))


def employees(root: Path, rnd: random.Random) -> None:
    folder = root / "hr_system/payroll/employees"
    employee_id = 1000
    for day in range(12):
        lines = ["employee_id,full_name,department,hire_date,monthly_salary"]
        for _ in range(40):
            employee_id += 1
            hired = date(2015, 1, 1) + timedelta(days=rnd.randint(0, 3800))
            name = f"{rnd.choice(FIRST)} {rnd.choice(LAST)}"
            lines.append(
                f"{employee_id},{name},{rnd.choice(DEPARTMENTS)},{hired.isoformat()},{rnd.randint(3200, 12800)}"
            )
        write(folder / f"employees_202610{day + 1:02d}.csv", "\n".join(lines) + "\n")


def salary_history(root: Path, rnd: random.Random) -> None:
    folder = root / "hr_system/payroll/salary_history"
    folder.mkdir(parents=True, exist_ok=True)
    for part in range(4):
        ids = [1001 + part * 100 + i for i in range(100)]
        table = pa.table(
            {
                "employee_id": pa.array(ids, pa.int64()),
                "effective_date": pa.array([date(2024, 1 + i % 12, 1) for i in range(100)]),
                "monthly_salary": pa.array([float(rnd.randint(3200, 12800)) for _ in ids]),
                "grade": pa.array([rnd.choice(["G1", "G2", "G3", "G4"]) for _ in ids]),
            }
        )
        pq.write_table(table, folder / f"part-0000{part}-7f3c2a10-1b2c-4d5e-8f90-a1b2c3d4e5f6-c000.snappy.parquet")
    write(folder / "_SUCCESS", b"")


def journal(root: Path, rnd: random.Random) -> None:
    folder = root / "finance/gl/journal"
    for day in range(8):
        lines = ["journal_id|posting_date|account_no|debit|credit|memo"]
        for row in range(60):
            amount = f"{rnd.randint(10, 90000)}.{rnd.randint(0, 99):02d}"
            debit, credit = (amount, "0.00") if row % 2 else ("0.00", amount)
            lines.append(
                f"J{day:02d}{row:04d}|2026-10-{day + 1:02d}|{rnd.randint(1, 999):06d}|{debit}|{credit}|Daily posting"
            )
        data = gzip.compress(("\n".join(lines) + "\n").encode(), mtime=0)
        write(folder / f"journal_202610{day + 1:02d}.txt.gz", data)


def accounts(root: Path) -> None:
    lines = [
        "account_no,account_name,postal_code,open_date,branch",
        "000412,Café Operations,018956,03/01/2019,Raffles Place",
        "000587,Fees and Charges,048624,17/06/2020,Tanjong Pagar",
        "001203,Grants Received,069111,25/12/2021,Outram",
        "001877,Rental Income,238859,08/02/2022,Orchard",
        "002390,Salaries Payable,409051,30/11/2023,Paya Lebar",
    ]
    write(root / "finance/gl/accounts/accounts.csv", "\r\n".join(lines) + "\r\n", encoding="cp1252")


def periods(root: Path) -> None:
    book = Workbook()
    sheet = book.active
    sheet.title = "Periods"
    sheet.append(["period", "start_date", "end_date", "status", "closed_by"])
    for month in range(1, 13):
        sheet.append(
            [
                f"2026-{month:02d}",
                f"2026-{month:02d}-01",
                f"2026-{month:02d}-28",
                "Open" if month > 9 else "Closed",
                "finance.ops",
            ]
        )
    rates = book.create_sheet("Rates")
    rates.append(["currency", "rate_to_sgd", "rate_date", "source"])
    for code, rate in [("USD", 1.34), ("EUR", 1.46), ("MYR", 0.29), ("JPY", 0.0089)]:
        rates.append([code, rate, "2026-10-01", "MAS"])
    buffer = io.BytesIO()
    book.save(buffer)
    write(root / "finance/gl/periods/periods.xlsx", buffer.getvalue())


def budget(root: Path) -> None:
    items = [{"cost_centre": f"CC{i:03d}", "year": 2026, "amount": 1000 * i, "owner": "Planning"} for i in range(1, 9)]
    write(root / "finance/budget/budget_2026.json", json.dumps(items, indent=2) + "\n")


def claims(root: Path) -> None:
    lines = ["claim_id,staff_id,amount,claim_date,category"]
    for i in range(1, 21):
        lines.append(f"C{i:05d},{1000 + i},{25 * i}.50,2026-09-{i:02d},Transport")
    lines.append("TRAILER,20")
    write(root / "finance/claims/claims_202609.csv", "\n".join(lines) + "\n")


def events(root: Path, rnd: random.Random) -> None:
    for month in (9, 10):
        folder = root / f"ops/events/year=2026/month={month:02d}"
        for batch in range(3):
            rows = []
            for i in range(30):
                rows.append(
                    json.dumps(
                        {
                            "event_id": f"E{month:02d}{batch}{i:03d}",
                            "event_time": f"2026-{month:02d}-{1 + i % 28:02d}T08:{i % 60:02d}:00",
                            "site": rnd.choice(["Tuas", "Jurong", "Changi", "Woodlands"]),
                            "type": rnd.choice(["inspection", "repair", "alarm"]),
                            "duration_min": rnd.randint(5, 240),
                        }
                    )
                )
            write(folder / f"events_{month:02d}_{batch}.json", "\n".join(rows) + "\n")


def legacy_extract(root: Path, rnd: random.Random) -> None:
    for part in range(1, 4):
        lines = []
        for i in range(25):
            lines.append(f"{part:02d}{i:06d}{rnd.choice(LAST):<12}{rnd.randint(0, 999999):>10}{'SG':<4}")
        write(root / f"ops/legacy_extract/extract_{part:02d}.dat", "\n".join(lines) + "\n")


def asset_master(root: Path) -> None:
    folder = root / "ops/asset_master"
    table = pa.table({"asset_id": ["A1", "A2"], "site": ["Tuas", "Changi"]})
    folder.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, folder / "part-00000-0d2e.snappy.parquet")
    log = {"commitInfo": {"operation": "WRITE"}}
    write(folder / "_delta_log/00000000000000000000.json", json.dumps(log) + "\n")


def backup(root: Path) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("old/readme.txt", "Backup of 2024 files.\n")
    write(root / "ops/backup_2024.zip", buffer.getvalue())


def manuals(root: Path) -> None:
    for i in range(1, 5):
        pdf = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\ntrailer << /Root 1 0 R >>\n%%EOF\n"
        write(root / f"ops/manuals/manual_{i}.pdf", pdf)


def _avro_long(value: int) -> bytes:
    value = (value << 1) ^ (value >> 63)
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _avro_string(value: str) -> bytes:
    data = value.encode()
    return _avro_long(len(data)) + data


def sensors(root: Path) -> None:
    schema = {
        "type": "record",
        "name": "Reading",
        "fields": [{"name": "sensor_id", "type": "string"}, {"name": "reading", "type": "double"}],
    }
    sync = b"0123456789abcdef"
    header = b"Obj\x01" + _avro_long(2)
    header += _avro_string("avro.schema") + _avro_string(json.dumps(schema))
    header += _avro_string("avro.codec") + _avro_string("null")
    header += _avro_long(0) + sync
    records = b"".join(_avro_string(f"S{i:03d}") + struct.pack("<d", 20.5 + i) for i in range(10))
    block = _avro_long(10) + _avro_long(len(records)) + records + sync
    write(root / "ops/sensors/readings_202610.avro", header + block)


def stations(root: Path) -> None:
    rows = "".join(
        f"  <station><code>ST{i:02d}</code><name>Station {i}</name>"
        f"<zone>{'East' if i % 2 else 'West'}</zone></station>\n"
        for i in range(1, 11)
    )
    write(
        root / "ops/stations/stations.xml", f'<?xml version="1.0" encoding="UTF-8"?>\n<stations>\n{rows}</stations>\n'
    )


def feedback(root: Path) -> None:
    lines = ["ticket_id\tchannel\tscore\tcomment"]
    for i in range(1, 11):
        lines.append(f"T{i:04d}\tportal\t{i % 5 + 1}\tService was good")
    write(root / "ops/feedback/feedback_202610.tsv", "\n".join(lines) + "\n", encoding="utf-16")


def main() -> None:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "out"
    root = out / "agency_x"
    if root.exists():
        shutil.rmtree(root)
    rnd = random.Random(SEED)
    employees(root, rnd)
    salary_history(root, rnd)
    journal(root, rnd)
    accounts(root)
    periods(root)
    budget(root)
    claims(root)
    events(root, rnd)
    legacy_extract(root, rnd)
    asset_master(root)
    backup(root)
    manuals(root)
    sensors(root)
    stations(root)
    feedback(root)
    count = sum(1 for p in root.rglob("*") if p.is_file())
    print(f"Wrote {count} files to {root}")


if __name__ == "__main__":
    main()
