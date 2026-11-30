"""Read-only BotHub billing snapshots via the provider-held exe.dev proxy."""
import datetime as dt
import hashlib
import io
import json
import re
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from decimal import Decimal, InvalidOperation

BASE = "https://bothub-billing.int.exe.xyz"
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
LIMIT = 16 * 1024 * 1024
REQUIRED = {"Type", "model_id", "CAPS", "Amount, RUB", "Prompt tokens",
            "Completion Tokens", "Cached Tokens", "API Key", "Provider"}


def parse_rows(data):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(item.file_size for item in archive.infolist()) > LIMIT:
                raise ValueError("report exceeds expanded size limit")
            strings = []
            if "xl/sharedStrings.xml" in archive.namelist():
                shared = ET.fromstring(archive.read("xl/sharedStrings.xml"))
                strings = ["".join(t.text or "" for t in s.iter(NS + "t"))
                           for s in shared.findall(NS + "si")]
            sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
            rows = []
            for row in sheet.iter(NS + "row"):
                cells = {}
                for cell in row.findall(NS + "c"):
                    match = re.fullmatch(r"([A-Z]+)[1-9][0-9]*", cell.get("r", ""))
                    if not match or match[1] in cells:
                        raise ValueError("invalid cell address")
                    value = cell.findtext(NS + "v", "")
                    if cell.get("t") == "s" and value:
                        value = strings[int(value)]
                    elif cell.get("t") == "inlineStr":
                        value = "".join(t.text or "" for t in cell.iter(NS + "t"))
                    cells[match[1]] = value
                if cells:
                    rows.append(cells)
    except (zipfile.BadZipFile, ET.ParseError, KeyError, IndexError, OverflowError) as exc:
        raise ValueError("invalid billing workbook") from exc
    if not rows:
        raise ValueError("missing billing header")
    header = rows[0]
    if not REQUIRED <= set(header.values()) or len(set(header.values())) != len(header):
        raise ValueError("billing schema mismatch")
    return [{name: row.get(col, "") for col, name in header.items()} for row in rows[1:]]


def number(value):
    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("invalid billing number") from exc
    if not result.is_finite() or result < 0:
        raise ValueError("invalid billing number")
    return result


def tokens(value):
    result = number(value)
    if result != result.to_integral_value():
        raise ValueError("fractional token count")
    return int(result)


def key_id(value):
    # Provider report may contain a name or credential. Never emit its raw value.
    return hashlib.sha256(value.encode()).hexdigest()[:24] if value else "unknown"


def aggregate(rows):
    groups = {}
    for row in rows:
        if row["Type"] != "Write-off":
            raise ValueError("unrecognized report transaction type")
        model, provider = row["model_id"], row["Provider"]
        if not model or not provider:
            raise ValueError("missing model or provider")
        identity = (model, provider, key_id(row["API Key"]))
        group = groups.setdefault(identity, {"model": model, "provider": provider,
                                  "api_key_id": identity[2], "requests": 0,
                                  "caps": Decimal(0), "rub": Decimal(0),
                                  "prompt_tokens": 0, "completion_tokens": 0,
                                  "cached_tokens": 0, "cache_known_rows": 0})
        group["requests"] += 1
        group["caps"] += number(row["CAPS"])
        group["rub"] += number(row["Amount, RUB"])
        group["prompt_tokens"] += tokens(row["Prompt tokens"])
        group["completion_tokens"] += tokens(row["Completion Tokens"])
        if row["Cached Tokens"] != "":
            cached = tokens(row["Cached Tokens"])
            if cached > tokens(row["Prompt tokens"]):
                raise ValueError("cache exceeds prompt")
            group["cached_tokens"] += cached
            group["cache_known_rows"] += 1
    result = []
    for _, group in sorted(groups.items()):
        group["caps"] = str(group["caps"])
        group["rub"] = str(group["rub"])
        if group["cache_known_rows"] != group["requests"]:
            group["cached_tokens"] = None
        result.append(group)
    return result


def snapshot(rows, account, start, end):
    if start >= end:
        raise ValueError("invalid report window")
    subscription = account.get("subscription") or {}
    plan = subscription.get("plan") or {}
    available = subscription.get("availableBalance")
    balance = subscription.get("balance")
    allowance = plan.get("tokens")
    price = plan.get("price") if plan.get("currency") == "RUB" else None
    return {"read_ok": 1, "window_start_unix": start, "window_end_unix": end,
            "last_success_timestamp_seconds": int(dt.datetime.now(dt.UTC).timestamp()),
            "available_caps": str(number(available)) if available is not None else None,
            "balance_caps": str(number(balance)) if balance is not None else None,
            "plan_tokens": str(number(allowance)) if allowance is not None else None,
            "plan_price_rub": str(number(price)) if price is not None else None,
            "plan_type": plan.get("type"),
            "groups": aggregate(rows)}


def fetch(path):
    # Credential injection at fixed private proxy; no redirect to other host.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = urllib.request.build_opener(NoRedirect())
    with opener.open(BASE + path, timeout=30) as response:
        data = response.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("response exceeds size limit")
    return data


def collect():
    end = dt.datetime.now(dt.UTC).replace(microsecond=0)
    start = end - dt.timedelta(days=7)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    account = json.loads(fetch("/api/v2/auth/me"))
    report = fetch("/api/v2/transaction/usage-report?from=" + start.strftime(fmt)
                   + "&to=" + end.strftime(fmt))
    return snapshot(parse_rows(report), account, int(start.timestamp()), int(end.timestamp()))


if __name__ == "__main__":
    # No raw transactions, raw key labels, or account response are logged.
    # Do not publish stdout to a public CI artifact.
    try:
        print(json.dumps(collect(), ensure_ascii=True, allow_nan=False))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"read_ok": 0, "error_class": type(exc).__name__}))
        raise SystemExit(1) from None
