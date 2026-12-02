"""Offline candidate projection for #330. Does not deploy or alter live state."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path, PureWindowsPath

import yaml
from yaml.nodes import MappingNode, ScalarNode

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "infra/monitoring/alloy/config.alloy"
PATHS = {
    "hermes_logs": (r"C:\Users\s.poklad\AppData\Local\hermes\logs", "/host/hermes"),
    "tpfan_archive": (r"E:\tpfan-qa\telemetry", "/host/tpfan"),
    "tpfan_snapshot": (r"E:\tpfan-qa\telemetry\spool", "/host/tpfan/spool"),
}


def replace_exact(text: str, old: str, new: str, count: int = 1) -> str:
    if text.count(old) != count:
        raise ValueError(f"expected {count} occurrence(s) of {old!r}")
    return text.replace(old, new)


def project_config(text: str) -> str:
    pattern = r'(?ms)^prometheus\.exporter\.windows "host" \{.*?^\}\n'
    text, count = re.subn(pattern, "", text)
    if count != 1:
        raise ValueError("expected one native Windows exporter block")
    text = replace_exact(
        text, "targets = prometheus.exporter.windows.host.targets",
        'targets = [{ __address__ = "host.docker.internal:9182", '
        'job = "integrations/windows", instance = sys.env("WINDOWS_EXPORTER_INSTANCE") }]',
    )
    for old, new in (
        ('C:/Program Files/GrafanaLabs/Alloy/blackbox.yml', '/etc/alloy/blackbox.yml'),
        ('__address__ = "127.0.0.1:4445", job = "ohmgraphite"',
         '__address__ = "host.docker.internal:4445", job = "ohmgraphite", instance = "127.0.0.1:4445"'),
        ('"127.0.0.1:8888"', '"host.docker.internal:8888"'),
        ('"127.0.0.1:8000"', '"host.docker.internal:8000"'),
    ):
        text = replace_exact(text, old, new)
    text = replace_exact(text, "http://127.0.0.1:23960", "http://theseus-docker-socket-proxy:2375", 2)
    text = replace_exact(text, "C:/Users/s.poklad/AppData/Local/hermes/logs/", "/host/hermes/", 5)
    text = replace_exact(text, "E:/tpfan-qa/telemetry/", "/host/tpfan/", 4)
    text = replace_exact(text, 'sync_period = "5s"', 'sync_period = "60s"', 2)
    for stream in ("tpfan_archive", "tpfan_snapshot"):
        text = replace_exact(
            text, f'loki.source.file "{stream}" {{',
            f'loki.source.file "{stream}" {{\n'
            '  file_watch {\n    min_poll_frequency = "30s"\n'
            '    max_poll_frequency = "30s"\n  }',
        )
    # Metered profile: preserve hardware and application cadence; slow only
    # host housekeeping, self and connectivity probes.
    for job in ("host", "alloy_self", "probes"):
        pattern = rf'(?ms)^prometheus\.scrape "{job}" \{{.*?^\}}'
        blocks = re.findall(pattern, text)
        if len(blocks) != 1:
            raise ValueError(f"expected one scrape block: {job}")
        text = replace_exact(text, blocks[0], replace_exact(
            blocks[0], 'scrape_interval = "30s"', 'scrape_interval = "60s"'))
    text = replace_exact(
        text, 'alloy_component_graph_connection|prometheus_remote_storage_.*',
        'alloy_component_graph_connection|prometheus_remote_storage_.*|'
        'alloy_fanout_mapping_store_.*|prometheus_fanout_latency_.*|'
        'prometheus_forwarded_samples_total|net_conntrack_dialer_.*',
    )
    text = replace_exact(
        text, 'prometheus_remote_storage_(bytes_total|samples_retried_total)',
        'prometheus_remote_storage_(bytes_total|metadata_bytes_total|samples_retried_total)|'
        'loki_write_request_size_bytes_sum|loki_write_request_size_bytes_count',
    )
    # These Loki counters use transport_accounting exclusively to avoid two
    # identical streams entering the same remote_write receiver.
    text = replace_exact(
        text, 'alloy_component_graph_connection|prometheus_remote_storage_.*|',
        'loki_write_request_size_bytes_(sum|count)|alloy_component_graph_connection|prometheus_remote_storage_.*|',
    )
    # Loki rejects Docker timestamps older than 168h. Keep raw logs locally.
    text = replace_exact(
        text, 'loki.process "container_logs" {',
        'loki.process "container_logs" {\n'
        '  stage.drop {\n    older_than = "167h"\n'
        '    drop_counter_reason = "docker_outside_loki_window"\n  }',
    )
    # Keep filename labels on the existing streams even though the reader sees
    # Linux paths. Snapshot's existing process stage already drops filename.
    for stream in ("hermes_logs", "tpfan_archive"):
        win, linux = PATHS[stream]
        target = f"loki.process.{stream}.receiver"
        text = replace_exact(text, f"forward_to = [{target}]",
                             f"forward_to = [loki.relabel.{stream}_filename.receiver]")
        text += (
            f'\nloki.relabel "{stream}_filename" {{\n'
            f'  forward_to = [{target}]\n'
            '  rule {\n    source_labels = ["filename"]\n'
            f'    regex = {json.dumps(linux + "/(.*)")}\n'
            '    target_label = "filename"\n'
            f'    replacement = {json.dumps(win + chr(92) + "$1")}\n'
            '  }\n}\n'
        )
    text = replace_exact(text, '"https://<LOKI_HOST>/loki/api/v1/push"',
                         '"https://" + sys.env("LOKI_HOST") + "/loki/api/v1/push"')
    text = replace_exact(text, '"https://<PROMETHEUS_HOST>/api/prom/push"',
                         '"https://" + sys.env("PROMETHEUS_HOST") + "/api/prom/push"')
    for placeholder, env, count in (
        ("GRAFANA_INSTANCE_ID", "GRAFANA_INSTANCE_ID", 1),
        ("PROMETHEUS_USER_ID", "PROMETHEUS_USER_ID", 1),
        ("PASTE_TOKEN_HERE", "GRAFANA_API_TOKEN", 2),
    ):
        text = replace_exact(text, f'"<{placeholder}>"', f'sys.env("{env}")', count)
    if re.search(r'(?m)^\s*[^/\n].*"[A-Z]:/', text) or 'prometheus.exporter.windows.host.targets' in text:
        raise ValueError("unexpected unprojected Windows path or target")
    return "// GENERATED CANDIDATE from Windows template; #330, NOT CUTOVER-APPROVED.\n" + text


def migrate_file_positions(text: str, stream: str) -> str:
    win, linux = PATHS[stream]
    root = yaml.compose(text)
    if not isinstance(root, MappingNode) or len(root.value) != 1:
        raise ValueError("expected positions mapping")
    name, entries = root.value[0]
    if name.value != "positions" or not isinstance(entries, MappingNode):
        raise ValueError("expected positions mapping")
    seen = set()
    for key, offset in entries.value:
        if not isinstance(key, MappingNode) or not isinstance(offset, ScalarNode):
            raise ValueError("expected compound position key and scalar offset")
        fields = {k.value: v for k, v in key.value}
        if set(fields) != {"path", "labels"} or len(key.value) != 2:
            raise ValueError("unexpected position key")
        path, labels = fields["path"], fields["labels"]
        if not isinstance(path, ScalarNode) or not isinstance(labels, ScalarNode):
            raise ValueError("expected scalar path and labels")
        if not offset.value.isdecimal():
            raise ValueError("invalid byte offset")
        try:
            relative = PureWindowsPath(path.value).relative_to(PureWindowsPath(win))
        except ValueError as exc:
            raise ValueError("position outside expected Windows root") from exc
        if len(relative.parts) != 1 or relative.name in (".", ".."):
            raise ValueError("position outside expected direct file set")
        path.value = f"{linux}/{relative.name}"
        identity = (path.value, labels.value)
        if identity in seen:
            raise ValueError("duplicate projected position")
        seen.add(identity)
    return yaml.serialize(root)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--template", type=Path, default=TEMPLATE)
    parser.add_argument("--positions", type=Path)
    parser.add_argument("--stream", choices=PATHS)
    args = parser.parse_args()
    if bool(args.positions) != bool(args.stream):
        parser.error("--positions and --stream must be used together")
    if args.positions:
        print(migrate_file_positions(args.positions.read_text(encoding="utf-8"), args.stream), end="")
    else:
        print(project_config(args.template.read_text(encoding="utf-8")), end="")


if __name__ == "__main__":
    main()
