"""Correlate one Rust E490 observer receipt with a verified ETW decoder audit.

This module consumes text/JSON projections only. It never reads ETL or hardware.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any

from scheduler import (
    FocusSwitch,
    KernelInterval,
    ReadyEvent,
    SpanWindow,
    Unqualified,
    analyze_span,
)


class ReceiptError(ValueError):
    """Receipt and ETW audit cannot be safely joined."""


_EVENT = re.compile(r"^event phase=([A-Za-z0-9_]+) at_ns=([0-9]+) byte=([0-9]+)$")
_CALL = re.compile(
    r"^call operation=([A-Za-z0-9_]+) start_ns=([0-9]+) "
    r"end_ns=([0-9]+) outcome=(.*)$"
)
_ANCHOR = re.compile(
    r"^clock=qpc pid=([0-9]+) tid=([0-9]+) frequency_hz=([0-9]+) "
    r"origin_before_ticks=([0-9]+) origin_after_ticks=([0-9]+)$"
)


def _integer(value: Any, name: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ReceiptError(f"{name} must be an integer")
    result = value
    if result < minimum:
        raise ReceiptError(f"{name} is below its minimum")
    return result


def _receipt_integer(value: str, name: str) -> int:
    if not re.fullmatch(r"[0-9]+", value):
        raise ReceiptError(f"{name} must be a nonnegative integer")
    return int(value)


def _boolean(value: str, name: str) -> bool:
    if value == "true":
        return True
    if value == "false":
        return False
    raise ReceiptError(f"{name} must be true or false")


def parse_receipt(text: str) -> dict[str, Any]:
    """Parse the versioned text receipt emitted by e490-observe."""
    fields: dict[str, str] = {}
    events: list[dict[str, Any]] = []
    calls: list[dict[str, Any]] = []
    anchor: dict[str, int] | None = None

    for line in text.splitlines():
        event_match = _EVENT.fullmatch(line)
        if line.startswith("event ") and not event_match:
            raise ReceiptError("malformed event record")
        if event_match:
            phase, at_ns, byte = event_match.groups()
            value = int(byte)
            if value > 255:
                raise ReceiptError("event byte is outside the u8 range")
            events.append({"phase": phase, "at_ns": int(at_ns), "byte": value})
            continue

        call_match = _CALL.fullmatch(line)
        if line.startswith("call ") and not call_match:
            raise ReceiptError("malformed call record")
        if call_match:
            operation, start_ns, end_ns, outcome = call_match.groups()
            start = int(start_ns)
            end = int(end_ns)
            if end < start:
                raise ReceiptError("call span ends before it starts")
            calls.append(
                {
                    "operation": operation,
                    "start_ns": start,
                    "end_ns": end,
                    "outcome": outcome,
                }
            )
            continue

        anchor_match = _ANCHOR.fullmatch(line)
        if line.startswith("clock=") and not anchor_match:
            raise ReceiptError("malformed QPC anchor record")
        if anchor_match:
            if anchor is not None:
                raise ReceiptError("multiple QPC anchors in receipt")
            pid, tid, frequency, before, after = map(int, anchor_match.groups())
            anchor = {
                "pid": pid,
                "tid": tid,
                "frequency": frequency,
                "before": before,
                "after": after,
            }
            continue

        if line:
            if "=" not in line:
                raise ReceiptError("unrecognized receipt record")
            key, value = line.split("=", 1)
            if key not in {
                "schema",
                "offset",
                "started_ns",
                "verdict",
                "error",
                "transport_candidate",
                "physical_measurement_qualified",
                "lease_hold_ns",
                "lease_release_ok",
            }:
                raise ReceiptError(f"unknown receipt field or malformed record: {key}")
            if key in fields:
                raise ReceiptError(f"duplicate receipt field: {key}")
            fields[key] = value

    required = {
        "schema",
        "offset",
        "started_ns",
        "verdict",
        "error",
        "transport_candidate",
        "physical_measurement_qualified",
        "lease_hold_ns",
        "lease_release_ok",
    }
    missing = required - fields.keys()
    if missing:
        raise ReceiptError(f"missing receipt fields: {', '.join(sorted(missing))}")
    if fields["schema"] != "theseus.ec-observation.v1":
        raise ReceiptError("unsupported observer receipt schema")
    if anchor is None:
        raise ReceiptError("missing QPC anchor")
    if not calls:
        raise ReceiptError("receipt contains no DeviceIoControl spans")

    anchor["pid"] = _integer(anchor["pid"], "anchor pid", minimum=1)
    anchor["tid"] = _integer(anchor["tid"], "anchor tid", minimum=1)
    anchor["frequency"] = _integer(anchor["frequency"], "anchor frequency", minimum=1)
    anchor["before"] = _integer(anchor["before"], "anchor before")
    anchor["after"] = _integer(anchor["after"], "anchor after")
    if anchor["after"] < anchor["before"]:
        raise ReceiptError("QPC anchor is reversed")

    return {
        "schema": fields["schema"],
        "offset": fields["offset"],
        "started_ns": _receipt_integer(fields["started_ns"], "started_ns"),
        "verdict": fields["verdict"],
        "error": fields["error"],
        "transport_candidate": _boolean(fields["transport_candidate"], "transport_candidate"),
        "physical_measurement_qualified": _boolean(
            fields["physical_measurement_qualified"],
            "physical_measurement_qualified",
        ),
        "lease_hold_ns": _receipt_integer(fields["lease_hold_ns"], "lease_hold_ns"),
        "lease_release_ok": _boolean(fields["lease_release_ok"], "lease_release_ok"),
        "events": events,
        "calls": calls,
        "anchor": anchor,
    }


def _ticks_floor(nanoseconds: int, frequency: int) -> int:
    return nanoseconds * frequency // 1_000_000_000


def _ticks_ceil(nanoseconds: int, frequency: int) -> int:
    numerator = nanoseconds * frequency
    return (numerator + 999_999_999) // 1_000_000_000


def _span_window(
    name: str,
    start_ns: int,
    end_ns: int,
    anchor: dict[str, int],
) -> SpanWindow:
    if start_ns < 0 or end_ns < start_ns:
        raise ReceiptError(f"invalid nanosecond span: {name}")
    frequency = anchor["frequency"]
    duration = end_ns - start_ns
    return SpanWindow(
        name,
        anchor["before"] + _ticks_floor(start_ns, frequency),
        anchor["after"] + _ticks_ceil(start_ns, frequency),
        anchor["before"] + _ticks_floor(end_ns, frequency),
        anchor["after"] + _ticks_ceil(end_ns, frequency),
        _ticks_floor(duration, frequency),
        _ticks_ceil(duration, frequency),
    )


def correlate_observer(
    receipt_text: str,
    audit: dict[str, Any],
    *,
    expected_boot_time: str | None = None,
) -> dict[str, Any]:
    """Join one observer receipt to one decoder audit and analyze each call span."""
    receipt = parse_receipt(receipt_text)
    if not isinstance(audit, dict):
        raise ReceiptError("decoder audit must be a JSON object")
    if audit.get("schema") != "e490.scheduler.span-evidence.v2":
        raise ReceiptError("unsupported scheduler audit schema")
    if receipt["physical_measurement_qualified"]:
        raise ReceiptError("observer receipt cannot qualify a physical measurement")

    anchor = receipt["anchor"]
    identity_fields = {
        "focus_pid": anchor["pid"],
        "focus_tid": anchor["tid"],
        "qpc_frequency": anchor["frequency"],
        "anchor_frequency": anchor["frequency"],
        "anchor_before": anchor["before"],
        "anchor_after": anchor["after"],
    }
    for field, expected in identity_fields.items():
        if (
            _integer(
                audit.get(field),
                field,
                minimum=1 if field in {"focus_pid", "focus_tid", "qpc_frequency", "anchor_frequency"} else 0,
            )
            != expected
        ):
            raise ReceiptError(f"observer/ETW mismatch: {field}")

    etl_sha = audit.get("sha256")
    if not isinstance(etl_sha, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", etl_sha):
        raise ReceiptError("decoder audit has no valid ETL SHA-256")

    cpu_count = _integer(audit.get("source_cpu_count"), "source_cpu_count", minimum=1)
    window_start = _integer(audit.get("window_start_qpc"), "window_start_qpc", minimum=1)
    window_end = _integer(audit.get("window_end_qpc"), "window_end_qpc", minimum=1)
    if window_end <= window_start:
        raise ReceiptError("decoder audit window is reversed")
    if window_start > anchor["before"] or window_end < anchor["after"]:
        raise ReceiptError("decoder window does not cover QPC anchor")

    switches_data = audit.get("focus_switches")
    ready_data = audit.get("focus_ready")
    kernel_data = audit.get("kernel_intervals")
    if not all(isinstance(value, list) for value in (switches_data, ready_data, kernel_data)):
        raise ReceiptError("decoder audit is missing focus or kernel event arrays")
    if not all(isinstance(item, dict) for group in (switches_data, ready_data, kernel_data) for item in group):
        raise ReceiptError("decoder audit contains a malformed event")

    switches = tuple(
        FocusSwitch(
            _integer(item.get("qpc"), "focus switch qpc", minimum=1),
            _integer(item.get("cpu"), "focus switch cpu"),
            _integer(item.get("old"), "focus switch old"),
            _integer(item.get("new"), "focus switch new"),
        )
        for item in switches_data
    )
    ready = tuple(
        ReadyEvent(
            _integer(item.get("qpc"), "ready qpc", minimum=1),
            _integer(item.get("cpu"), "ready cpu"),
            _integer(item.get("tid"), "ready tid", minimum=1),
        )
        for item in ready_data
    )
    kernel_items: list[KernelInterval] = []
    for item in kernel_data:
        kind = item.get("kind")
        if kind not in {"DPC", "ISR", "ThreadedDPC", "TimerDPC"}:
            raise ReceiptError("decoder audit contains an unknown kernel interval kind")
        start_qpc = _integer(item.get("start_qpc"), "kernel start qpc", minimum=1)
        end_qpc = _integer(item.get("end_qpc"), "kernel end qpc", minimum=1)
        if end_qpc < start_qpc:
            raise ReceiptError("decoder audit contains a reversed kernel interval")
        kernel_items.append(
            KernelInterval(
                kind,
                _integer(item.get("cpu"), "kernel cpu"),
                start_qpc,
                end_qpc,
            )
        )
    kernel = tuple(kernel_items)

    span_results: list[dict[str, Any]] = []
    analysis_errors: list[str] = []

    def analyze(
        name: str,
        start_ns: int,
        end_ns: int,
        operation: str,
        outcome: str | None = None,
    ) -> None:
        span = _span_window(name, start_ns, end_ns, anchor)
        if span.start_min < window_start or span.end_max > window_end:
            raise ReceiptError(f"decoder window does not cover span: {name}")
        item: dict[str, Any] = {
            "name": name,
            "operation": operation,
            "start_ns": start_ns,
            "end_ns": end_ns,
            "duration_ns": end_ns - start_ns,
            "duration_us": round((end_ns - start_ns) / 1000.0, 3),
            "outcome": outcome,
            "start_qpc_bounds": [span.start_min, span.start_max],
            "end_qpc_bounds": [span.end_min, span.end_max],
        }
        try:
            result = analyze_span(
                span,
                tid=anchor["tid"],
                cpu_count=cpu_count,
                switches=switches,
                ready=ready,
                kernel=kernel,
            )
            item.update(asdict(result))
        except Unqualified as exc:
            item["analysis_error"] = str(exc)
            analysis_errors.append(f"{name}: {exc}")
        span_results.append(item)

    operation_counts: dict[str, int] = {}
    for call in receipt["calls"]:
        operation = call["operation"]
        operation_counts[operation] = operation_counts.get(operation, 0) + 1
        index = operation_counts[operation]
        name = operation if index == 1 else f"{operation}#{index}"
        analyze(
            name,
            call["start_ns"],
            call["end_ns"],
            operation,
            call["outcome"],
        )

    observation_calls = [call for call in receipt["calls"] if call["operation"] != "ModuleLoad"]
    if observation_calls:
        observation_start = min(call["start_ns"] for call in observation_calls)
        observation_end = max(call["end_ns"] for call in observation_calls)
        if observation_start < receipt["started_ns"] or observation_end < receipt["started_ns"]:
            raise ReceiptError("observation calls fall before started_ns")
        analyze(
            "Observation",
            receipt["started_ns"],
            observation_end,
            "Observation",
        )

    phase_counts: dict[str, int] = {}
    phase_bytes: dict[str, list[int]] = {}
    for event in receipt["events"]:
        phase = event["phase"]
        phase_counts[phase] = phase_counts.get(phase, 0) + 1
        phase_bytes.setdefault(phase, []).append(event["byte"])

    status_calls = [call for call in receipt["calls"] if call["operation"] == "Status"]
    module_load_ns = sum(
        call["end_ns"] - call["start_ns"] for call in receipt["calls"] if call["operation"] == "ModuleLoad"
    )
    observation_duration_ns = (
        max(call["end_ns"] for call in observation_calls) - receipt["started_ns"] if observation_calls else None
    )

    decoder_same_boot = audit.get("same_boot_verified") is True
    external_boot_match = None if expected_boot_time is None else expected_boot_time == audit.get("boot_time_local")
    same_boot_verified = decoder_same_boot or external_boot_match is True

    evidence = {
        "decoder_processed": audit.get("processed") is True,
        "decoder_qpc_clock": audit.get("clock_type") == 1,
        "decoder_structural_candidate": audit.get("structural_candidate") is True,
        "decoder_correlation_candidate": audit.get("correlation_candidate") is True,
        "decoder_window_cpu_coverage_verified": (audit.get("window_cpu_coverage_verified") is True),
        "decoder_window_lifetime_bracketed": (audit.get("window_lifetime_bracketed") is True),
        "decoder_anchor_frequency_matches_header": (audit.get("anchor_frequency_matches_header") is True),
        "decoder_anchor_inside_trace": audit.get("anchor_inside_trace") is True,
        "decoder_anchor_lifetime_bracketed": (audit.get("anchor_lifetime_bracketed") is True),
        "decoder_focus_process_lifetime_bracketed": (audit.get("focus_process_lifetime_bracketed") is True),
        "decoder_focus_thread_lifetime_bracketed": (audit.get("focus_thread_lifetime_bracketed") is True),
        "decoder_header_cpu_count_matches_source": (
            audit.get("header_cpu_count") == audit.get("source_cpu_count") and audit.get("header_cpu_count") is not None
        ),
        "decoder_cpu_coverage_complete": (
            audit.get("cpu_coverage") == audit.get("source_cpu_count")
            and audit.get("source_cpu_count") == audit.get("header_cpu_count")
        ),
        "decoder_no_reported_trace_loss": (
            audit.get("header_events_lost") == 0 and audit.get("buffers_lost") == 0 and audit.get("events_lost") == 0
        ),
        "decoder_focus_trace_complete": audit.get("focus_trace_complete") is True,
        "decoder_kernel_intervals_complete": (audit.get("kernel_intervals_complete") is True),
        "decoder_span_evidence_candidate": (audit.get("span_evidence_candidate") is True),
        "decoder_same_boot_verified": decoder_same_boot,
        "external_boot_time_match": external_boot_match,
        "same_boot_verified": same_boot_verified,
        "decoder_interval_qualified": audit.get("interval_qualified") is True,
        "focus_trace_invalid": audit.get("focus_trace_invalid"),
        "focus_trace_identity_mismatches": audit.get("focus_trace_identity_mismatches"),
        "focus_trace_dropped": audit.get("focus_trace_dropped"),
        "kernel_interval_invalid": audit.get("kernel_interval_invalid"),
        "kernel_interval_dropped": audit.get("kernel_interval_dropped"),
    }
    evidence_flags = (
        "decoder_processed",
        "decoder_qpc_clock",
        "decoder_structural_candidate",
        "decoder_correlation_candidate",
        "decoder_window_cpu_coverage_verified",
        "decoder_window_lifetime_bracketed",
        "decoder_anchor_frequency_matches_header",
        "decoder_anchor_inside_trace",
        "decoder_anchor_lifetime_bracketed",
        "decoder_focus_process_lifetime_bracketed",
        "decoder_focus_thread_lifetime_bracketed",
        "decoder_header_cpu_count_matches_source",
        "decoder_cpu_coverage_complete",
        "decoder_no_reported_trace_loss",
        "decoder_focus_trace_complete",
        "decoder_kernel_intervals_complete",
        "decoder_span_evidence_candidate",
    )
    evidence_complete = all(evidence[name] for name in evidence_flags)
    evidence_complete = evidence_complete and all(
        evidence[name] == 0
        for name in (
            "focus_trace_invalid",
            "focus_trace_identity_mismatches",
            "focus_trace_dropped",
            "kernel_interval_invalid",
            "kernel_interval_dropped",
        )
    )
    all_spans_analyzed = len(analysis_errors) == 0 and len(span_results) > 0
    calls_succeeded = all(call["outcome"].startswith("Ok(") for call in receipt["calls"])
    analysis_candidate = (
        evidence_complete
        and same_boot_verified
        and all_spans_analyzed
        and bool(observation_calls)
        and calls_succeeded
        and receipt["transport_candidate"]
        and receipt["error"] == "None"
        and receipt["lease_release_ok"]
    )

    return {
        "schema": "theseus.ec-observer-span-correlation.v1",
        "analysis_candidate": analysis_candidate,
        "etl_sha256": etl_sha.lower(),
        "observer": {
            "offset": receipt["offset"],
            "started_ns": receipt["started_ns"],
            "verdict": receipt["verdict"],
            "error": receipt["error"],
            "transport_candidate": receipt["transport_candidate"],
            "receipt_physical_measurement_qualified": (receipt["physical_measurement_qualified"]),
            "lease_hold_ns": receipt["lease_hold_ns"],
            "lease_release_ok": receipt["lease_release_ok"],
            "events": receipt["events"],
        },
        "physical_measurement_qualified": False,
        "interpretation_limit": ("scheduled remainder is unattributed time, not proof of instruction execution"),
        "anchor": anchor,
        "provenance": {
            "etl_boot_time_local": audit.get("boot_time_local"),
            "expected_boot_time": expected_boot_time,
            "external_boot_time_match": external_boot_match,
            "decoder_same_boot_verified": decoder_same_boot,
            "same_boot_verified": same_boot_verified,
        },
        "evidence": evidence,
        "summary": {
            "call_count": len(receipt["calls"]),
            "status_calls": len(status_calls),
            "status_duration_ns": sum(call["end_ns"] - call["start_ns"] for call in status_calls),
            "module_load_duration_ns": module_load_ns,
            "observation_duration_ns": observation_duration_ns,
            "phase_counts": phase_counts,
            "phase_bytes": phase_bytes,
            "analysis_errors": analysis_errors,
            "calls_succeeded": calls_succeeded,
        },
        "spans": span_results,
    }


def _safe_cli_path(
    path: Path,
    base_dir: Path,
    *,
    must_exist: bool,
    label: str,
) -> Path:
    """Resolve a CLI path and keep file access inside the invocation directory."""
    try:
        base = os.path.realpath(os.fspath(base_dir))
        candidate = os.path.realpath(os.fspath(path))
    except (OSError, RuntimeError, ValueError) as exc:
        raise ReceiptError(f"{label} path cannot be resolved safely") from exc

    normalized_base = os.path.normcase(base)
    normalized_candidate = os.path.normcase(candidate)
    base_prefix = normalized_base if normalized_base.endswith(os.sep) else normalized_base + os.sep
    if normalized_candidate == normalized_base or not normalized_candidate.startswith(base_prefix):
        raise ReceiptError(f"{label} path must stay inside the invocation directory")

    resolved = Path(candidate)
    if must_exist:
        if not resolved.is_file():
            raise ReceiptError(f"{label} path must name an existing regular file")
    elif not resolved.parent.is_dir():
        raise ReceiptError(f"{label} output parent directory must already exist")
    return resolved


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Correlate one E490 Rust observer receipt with a decoder audit.")
    parser.add_argument("--receipt", required=True, type=Path)
    parser.add_argument("--audit", required=True, type=Path)
    parser.add_argument("--expected-boot-time")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)

    try:
        invocation_dir = Path(os.path.realpath(os.getcwd()))
        receipt_path = _safe_cli_path(
            args.receipt,
            invocation_dir,
            must_exist=True,
            label="receipt",
        )
        audit_path = _safe_cli_path(
            args.audit,
            invocation_dir,
            must_exist=True,
            label="audit",
        )
        output_path = (
            _safe_cli_path(
                args.output,
                invocation_dir,
                must_exist=False,
                label="output",
            )
            if args.output
            else None
        )
        if output_path in {receipt_path, audit_path}:
            raise ReceiptError("output path must not overwrite an input file")

        result = correlate_observer(
            receipt_path.read_text(encoding="utf-8"),
            json.loads(audit_path.read_text(encoding="utf-8")),
            expected_boot_time=args.expected_boot_time,
        )
        rendered = json.dumps(result, indent=2, sort_keys=True) + "\n"
        if output_path:
            output_path.write_text(rendered, encoding="utf-8")
        else:
            sys.stdout.write(rendered)
    except (OSError, json.JSONDecodeError, ReceiptError) as exc:
        print(f"observer correlation failed: {exc}", file=sys.stderr)
        return 2
    return 0 if result["analysis_candidate"] else 4


if __name__ == "__main__":
    raise SystemExit(main())
