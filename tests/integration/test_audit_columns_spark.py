"""P17: the audit transform of the runner notebook on a local Spark stream.

The test needs pyspark and Java. When pyspark is missing, pytest skips it. The result of the last
run with Spark is in tests/results/audit_spark.txt.
"""

from __future__ import annotations

import gzip
import json
from types import SimpleNamespace

import pytest

from ingest_studio.plan.plan import AUDIT_COLUMNS
from ingest_studio.platform.workspace import AUDIT_TRANSFORM

pyspark = pytest.importorskip("pyspark")


@pytest.fixture(scope="module")
def spark():
    from pyspark.sql import SparkSession

    session = (
        SparkSession.builder.master("local[1]")
        .appName("ingest_studio_audit_test")
        .config("spark.ui.enabled", "false")
        .config("spark.sql.shuffle.partitions", "1")
        .getOrCreate()
    )
    yield session
    session.stop()


def _transform(spark, pipeline_name: str | None):
    if pipeline_name:
        spark.conf.set("ingest_studio.pipeline_name", pipeline_name)
    else:
        spark.conf.unset("ingest_studio.pipeline_name")
    scope = {"spark": spark}
    exec(compile(AUDIT_TRANSFORM, "runner_notebook", "exec"), scope)  # noqa: S102 - the notebook code under test
    return scope["add_audit_columns"]


def _run(spark, fmt: str, folder, options: dict, transform, tmp_path) -> list[dict]:
    reader = spark.readStream.format(fmt).options(**options)
    if fmt in ("csv", "json"):
        reader = reader.schema(spark.read.format(fmt).options(**options).load(str(folder)).schema)
    elif fmt == "parquet":
        reader = reader.schema(spark.read.parquet(str(folder)).schema)
    spec = SimpleNamespace(dataFlowGroup="hr_payroll", readerConfigOptions={"cloudFiles.format": fmt})
    frame = transform(reader.load(str(folder)), spec)
    name = f"audit_{fmt}"
    query = (
        frame.writeStream.format("memory")
        .queryName(name)
        .option("checkpointLocation", str(tmp_path / f"cp_{fmt}"))
        .trigger(availableNow=True)
        .start()
    )
    query.awaitTermination(120)
    return [row.asDict() for row in spark.table(name).collect()]


@pytest.mark.parametrize("fmt", ["csv", "csv_gzip", "json", "parquet", "text"])
def test_p17_audit_columns_on_each_row(spark, tmp_path, fmt):
    folder = tmp_path / fmt
    folder.mkdir()
    options: dict = {}
    if fmt == "csv":
        (folder / "a.csv").write_text("id,name\n1,Ann\n2,Ben\n")
        options = {"header": "true"}
    elif fmt == "csv_gzip":
        (folder / "a.txt.gz").write_bytes(gzip.compress(b"id|name\n1|Ann\n2|Ben\n"))
        options = {"header": "true", "sep": "|"}
    elif fmt == "json":
        (folder / "a.json").write_text("\n".join(json.dumps({"id": i, "name": n}) for i, n in [(1, "Ann"), (2, "Ben")]))
    elif fmt == "parquet":
        spark.createDataFrame([(1, "Ann"), (2, "Ben")], "id INT, name STRING").coalesce(1).write.parquet(
            str(folder / "out")
        )
        folder = folder / "out"
    else:
        (folder / "a.txt").write_text("00001Ann\n00002Ben\n")
    spark_format = "csv" if fmt == "csv_gzip" else fmt
    rows = _run(spark, spark_format, folder, options, _transform(spark, "ingest_studio_hr_payroll"), tmp_path)

    assert len(rows) == 2
    for row in rows:
        assert list(row)[-len(AUDIT_COLUMNS) :] == list(AUDIT_COLUMNS)
        assert row["_source_file_path"].endswith(row["_source_file_name"])
        assert row["_source_file_name"].endswith((".csv", ".gz", ".json", ".parquet", ".txt"))
        assert row["_source_file_type"] == spark_format
        assert row["_source_file_size"] > 0
        assert row["_source_file_modified_at"] is not None
        assert row["_ingested_at"] is not None
        assert row["_ingested_by"]
        assert row["_ingestion_name"] == "hr_payroll"
        assert row["_pipeline_name"] == "ingest_studio_hr_payroll"
    # The file columns are kept, before the audit columns.
    assert "name" in rows[0] or "value" in rows[0]


def test_p17_pipeline_name_without_the_setting(spark, tmp_path):
    folder = tmp_path / "plain"
    folder.mkdir()
    (folder / "a.csv").write_text("id\n1\n")
    rows = _run(spark, "csv", folder, {"header": "true"}, _transform(spark, None), tmp_path)
    assert rows[0]["_pipeline_name"] == "ingest_studio_hr_payroll"
