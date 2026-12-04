import csv
import io
import json

import pytest
from thermal_pg import SPECS, batch_sql


def test_batch_sql_preserves_nulls_and_uses_static_copy():
    columns, keys = SPECS["esif"]
    row = ["a"*32, 0, 1000, 1010, None, "ok", "ok", *range(8), 3352]
    script = batch_sql("esif", [row])
    assert "BEGIN;" in script and "COMMIT;" in script
    assert "ON CONFLICT" in script and "IS DISTINCT FROM" in script
    assert "COPY incoming (payload) FROM STDIN" in script
    data = script.split("FROM STDIN WITH (FORMAT CSV);\n", 1)[1].split("\n\\.\n",1)[0]
    assert json.loads(next(csv.reader(io.StringIO(data)))[0]) == dict(zip(columns, row))
    assert keys == ("capture", "seq")


def test_unknown_table_or_malformed_batch_rejected():
    with pytest.raises(ValueError):
        batch_sql("unknown", [])
    with pytest.raises(ValueError):
        batch_sql("esif", [[1]])
    with pytest.raises(ValueError):
        batch_sql("esif", [])


def test_batch_limit_and_nonfinite_data_rejected():
    columns, _ = SPECS["esif"]
    row = [None] * len(columns)
    with pytest.raises(ValueError):
        batch_sql("esif", [row] * 10001)
    row[1] = float("nan")
    with pytest.raises(ValueError):
        batch_sql("esif", [row])
