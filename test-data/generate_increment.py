"""Make the increment: a second set of files for the agency landing folder.

Run test-data/generate.py first, load that folder, then copy the increment into the same folder.
The increment has 5 new kinds of tables and 5 changes to the tables that exist. The data is
invented. The output is the same each time. The expected result of each file is in
INCREMENT below and in docs/testing.md.

Usage:
    python test-data/generate_increment.py [output folder]

The default output folder is test-data/out/increment. The script makes <output folder>/agency_x/.
Copy it with --overwrite, because one change replaces a loaded file with the same name.
"""

from __future__ import annotations

import bz2
import gzip
import json
import random
import shutil
import sys
from datetime import date, timedelta
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from generate import DEPARTMENTS, FIRST, LAST, write

SEED = 20261023

# Each file of the increment, with what it tests. "new" is a new table, "change" changes a table that exists.
INCREMENT = [
    ("new", "finance/vendors/vendors_20261023.csv", "CSV with ; and a UTF-8 BOM, 2 bad rows: Bad rows Drop"),
    ("new", "finance/payments/payments_20261023.csv", 'CSV with quoted commas, "" and line breaks: multiLine'),
    ("new", "ops/work_orders/work_orders_20261023.xml", "XML with attributes: row element order, columns _id"),
    ("new", "ops/meter_readings/reading_date=2026-10-22/part-00000.snappy.parquet", "Parquet in partition folders"),
    ("new", "ops/meter_readings/reading_date=2026-10-23/part-00000.snappy.parquet", "Parquet, second partition"),
    ("new", "ops/inspections/inspections_20261023.jsonl.bz2", "JSON Lines compressed with bzip2"),
    ("change", "finance/gl/journal/journal_20261009.txt.gz", "A new daily file: Run now loads it"),
    ("change", "ops/events/year=2026/month=11/events_11_0.json", "A new partition folder: Run now loads it"),
    ("change", "finance/claims/claims_202610.csv", "A new month with one more column: approved_by"),
    ("change", "finance/budget/budget_2026.json", "The same name, new content: a changed file"),
    ("change", "ops/feedback/FEEDBACK_20261023.tsv", "Another form of name: a file that no table reads"),
]


# 5 new kinds of tables ---------------------------------------------------------------------


def vendors(root: Path) -> None:
    """Semicolon CSV with a byte order mark. One row in the middle and the trailer have other field counts."""
    lines = ["vendor_id;vendor_name;uen;payment_terms;country"]
    for i in range(1, 16):
        lines.append(f"V{i:04d};{LAST[i % len(LAST)]} Supplies Pte Ltd;2019{i:05d}K;30 days;SG")
        if i == 8:
            lines.append("V9999;Broken row without the other fields")
    lines.append("TRAILER;15")
    write(root / "finance/vendors/vendors_20261023.csv", "﻿" + "\n".join(lines) + "\n")


def payments(root: Path) -> None:
    """CSV whose quoted fields have commas, doubled quotes and line breaks."""
    lines = ["payment_id,vendor_id,amount,paid_on,remarks"]
    remarks = [
        '"Paid in full, thank you"',
        '"Second part of ""Phase 2"" works"',
        '"Two lines:\nfirst instalment"',
        "Standard payment",
    ]
    for i in range(1, 13):
        lines.append(f"P{i:05d},V{1 + i % 15:04d},{150 * i}.25,2026-10-{10 + i:02d},{remarks[i % len(remarks)]}")
    write(root / "finance/payments/payments_20261023.csv", "\n".join(lines) + "\n")


def work_orders(root: Path, rnd: random.Random) -> None:
    """XML with attributes on the row element. Spark gives attributes the prefix _."""
    rows = []
    for i in range(1, 13):
        priority = rnd.choice(["low", "normal", "high"])
        rows.append(
            f'  <order id="W{i:04d}" priority="{priority}">'
            f"<site>{rnd.choice(['Tuas', 'Jurong', 'Changi', 'Woodlands'])}</site>"
            f"<opened>2026-10-{i + 1:02d}</opened><status>{'Closed' if i % 3 else 'Open'}</status></order>\n"
        )
    text = '<?xml version="1.0" encoding="UTF-8"?>\n<work_orders>\n' + "".join(rows) + "</work_orders>\n"
    write(root / "ops/work_orders/work_orders_20261023.xml", text)


def meter_readings(root: Path, rnd: random.Random) -> None:
    """Parquet files in Hive partition folders reading_date=<date>."""
    for day in ("2026-10-22", "2026-10-23"):
        folder = root / f"ops/meter_readings/reading_date={day}"
        folder.mkdir(parents=True, exist_ok=True)
        table = pa.table(
            {
                "meter_id": pa.array([f"M{i:03d}" for i in range(1, 21)]),
                "kwh": pa.array([round(rnd.uniform(10, 900), 2) for _ in range(20)], pa.float64()),
                "reading_hour": pa.array([i % 24 for i in range(20)], pa.int32()),
            }
        )
        pq.write_table(table, folder / "part-00000.snappy.parquet")


def inspections(root: Path, rnd: random.Random) -> None:
    """JSON Lines compressed with bzip2."""
    rows = []
    start = date(2026, 10, 1)
    for i in range(1, 26):
        rows.append(
            json.dumps(
                {
                    "inspection_id": f"I{i:05d}",
                    "inspected_on": (start + timedelta(days=i % 22)).isoformat(),
                    "inspector": f"{rnd.choice(FIRST)} {rnd.choice(LAST)}",
                    "department": rnd.choice(DEPARTMENTS),
                    "passed": i % 4 != 0,
                }
            )
        )
    write(root / "ops/inspections/inspections_20261023.jsonl.bz2", bz2.compress(("\n".join(rows) + "\n").encode()))


# 5 changes to the tables that exist -------------------------------------------------------


def journal_new_day(root: Path, rnd: random.Random) -> None:
    """The next daily file of the journal: same form of name, so the table filter matches it."""
    lines = ["journal_id|posting_date|account_no|debit|credit|memo"]
    for row in range(60):
        amount = f"{rnd.randint(10, 90000)}.{rnd.randint(0, 99):02d}"
        debit, credit = (amount, "0.00") if row % 2 else ("0.00", amount)
        lines.append(f"J08{row:04d}|2026-10-09|{rnd.randint(1, 999):06d}|{debit}|{credit}|Daily posting")
    data = gzip.compress(("\n".join(lines) + "\n").encode(), mtime=0)
    write(root / "finance/gl/journal/journal_20261009.txt.gz", data)


def events_new_partition(root: Path, rnd: random.Random) -> None:
    """A new month partition of the events table. It is a partition folder, so it is not an alert."""
    rows = []
    for i in range(30):
        rows.append(
            json.dumps(
                {
                    "event_id": f"E110{i:03d}",
                    "event_time": f"2026-11-{1 + i % 28:02d}T09:{i % 60:02d}:00",
                    "site": rnd.choice(["Tuas", "Jurong", "Changi", "Woodlands"]),
                    "type": rnd.choice(["inspection", "repair", "alarm"]),
                    "duration_min": rnd.randint(5, 240),
                }
            )
        )
    write(root / "ops/events/year=2026/month=11/events_11_0.json", "\n".join(rows) + "\n")


def claims_new_column(root: Path) -> None:
    """The next month of claims with one more column at the end, and the trailer row again."""
    lines = ["claim_id,staff_id,amount,claim_date,category,approved_by"]
    for i in range(1, 16):
        lines.append(f"C1{i:04d},{1000 + i},{30 * i}.75,2026-10-{i:02d},Meals,{LAST[i % len(LAST)]}")
    lines.append("TRAILER,15")
    write(root / "finance/claims/claims_202610.csv", "\n".join(lines) + "\n")


def budget_changed(root: Path) -> None:
    """The same file name as in the first set of files, with new amounts and one more row.

    Auto Loader does not load it again.
    """
    items = [{"cost_centre": f"CC{i:03d}", "year": 2026, "amount": 1100 * i, "owner": "Planning"} for i in range(1, 10)]
    write(root / "finance/budget/budget_2026.json", json.dumps(items, indent=2) + "\n")


def feedback_other_name(root: Path) -> None:
    """A feedback file with the name in capitals: the table filter does not match it."""
    lines = ["ticket_id\tchannel\tscore\tcomment"]
    for i in range(11, 21):
        lines.append(f"T{i:04d}\temail\t{i % 5 + 1}\tQuick reply")
    write(root / "ops/feedback/FEEDBACK_20261023.tsv", "\n".join(lines) + "\n", encoding="utf-16")


def main() -> None:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "out" / "increment"
    root = out / "agency_x"
    if root.exists():
        shutil.rmtree(root)
    rnd = random.Random(SEED)
    vendors(root)
    payments(root)
    work_orders(root, rnd)
    meter_readings(root, rnd)
    inspections(root, rnd)
    journal_new_day(root, rnd)
    events_new_partition(root, rnd)
    claims_new_column(root)
    budget_changed(root)
    feedback_other_name(root)
    files = sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())
    expected = sorted(path for _, path, _ in INCREMENT)
    if files != expected:
        raise SystemExit(f"The increment has other files than INCREMENT: {sorted(set(files) ^ set(expected))}")
    for kind, path, what in INCREMENT:
        print(f"{kind:<7}{path}  ({what})")
    print(f"Wrote {len(files)} files to {root}")


if __name__ == "__main__":
    main()
