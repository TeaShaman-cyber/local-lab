import io
import json
import unittest
import zipfile
from decimal import Decimal
from xml.sax.saxutils import escape

from collect import aggregate, parse_rows, snapshot

HEAD = ["Type", "model_id", "CAPS", "Amount, RUB", "Prompt tokens",
        "Completion Tokens", "Cached Tokens", "API Key", "Provider"]


def workbook(rows):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        xml = '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        for i, row in enumerate([HEAD, *rows], 1):
            xml += '<row>'
            for j, value in enumerate(row):
                xml += f'<c r="{chr(65+j)}{i}" t="inlineStr"><is><t>{escape(value)}</t></is></c>'
            xml += '</row>'
        archive.writestr("xl/worksheets/sheet1.xml", xml + '</sheetData></worksheet>')
    return buffer.getvalue()


class CollectorTests(unittest.TestCase):
    def test_actual_cost_and_cache_by_key_without_disclosing_keys(self):
        data = workbook([
            ["Write-off", "m", "1.25", "0.01", "100", "3", "50", "secret-a", "p"],
            ["Write-off", "m", "2.75", "0.02", "200", "4", "100", "secret-a", "p"],
            ["Write-off", "m", "4", "0.03", "300", "5", "", "secret-b", "p"],
        ])
        groups = aggregate(parse_rows(data))
        assert len(groups) == 2
        assert sum(Decimal(g["caps"]) for g in groups) == Decimal("8")
        first = next(g for g in groups if g["requests"] == 2)
        assert first["rub"] == "0.03"
        assert first["cached_tokens"] == 150
        assert next(g for g in groups if g["requests"] == 1)["cached_tokens"] is None
        assert "secret-" not in json.dumps(groups)


    def test_missing_or_invalid_cost_is_not_zero(self):
        for value in ("", "NaN", "broken", "-1"):
            rows = [dict(zip(HEAD, ["Write-off", "m", value, "0.01", "100", "3", "50", "k", "p"]))]
            with self.assertRaises(ValueError):
                aggregate(rows)


    def test_explicit_report_window_and_unknown_balance(self):
        result = snapshot([], {}, 10, 20)
        assert result["window_start_unix"] == 10
        assert result["window_end_unix"] == 20
        assert result["read_ok"] == 1
        assert result["available_caps"] is None
        assert result["groups"] == []


    def test_reject_invalid_workbook(self):
        with self.assertRaises(ValueError):
            parse_rows(b"not xlsx")

    def test_existing_account_metrics_preserved(self):
        account = {"subscription": {"availableBalance": 3, "balance": 4,
                                    "plan": {"tokens": 5, "price": 6, "currency": "RUB", "type": "x"}}}
        result = snapshot([], account, 10, 20)
        assert result["available_caps"] == "3"
        assert result["balance_caps"] == "4"
        assert result["plan_tokens"] == "5"
        assert result["plan_price_rub"] == "6"
        assert result["plan_type"] == "x"
