from pathlib import Path

import pytest
import yaml
from render_alloy_linux import migrate_file_positions, project_config

TEMPLATE = Path(__file__).resolve().parents[2] / "infra/monitoring/alloy/config.alloy"


def test_project_keeps_existing_pipelines_and_labels():
    source = TEMPLATE.read_text(encoding="utf-8")
    result = project_config(source)
    assert 'prometheus.exporter.windows "host"' not in result
    assert 'host.docker.internal:9182' in result
    assert 'job = "integrations/windows"' in result
    assert 'sys.env("WINDOWS_EXPORTER_INSTANCE")' in result
    assert 'instance = "127.0.0.1:4445"' in result
    assert 'http://theseus-docker-socket-proxy:2375' in result
    for name in ("hermes_logs", "container_logs", "tpfan_archive", "tpfan_snapshot"):
        assert f'loki.process "{name}"' in result
    assert '[REDACTED]' in result
    assert 'hermes_llm_calls_total' in result
    assert 'prometheus.scrape "alloy_self"' in result
    assert 'ignore_older_than' not in result
    assert result.count('min_poll_frequency = "30s"') == 3
    assert '/host/tpfan/spool/acpi/acpi-*.jsonl' in result
    assert 'loki.process "acpi_summary"' in result
    assert 'sys.env("GRAFANA_API_TOKEN")' in result
    assert 'password = "<PASTE_TOKEN_HERE>"' not in result


def test_projection_rejects_changed_route_instead_of_silently_dropping():
    source = TEMPLATE.read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="expected"):
        project_config(source.replace("127.0.0.1:4445", "127.0.0.1:5555"))


def test_positions_keep_offsets_and_labels_while_rewriting_only_path():
    source = """positions:
  ? path: E:\\tpfan-qa\\telemetry\\spool\\csv-a.jsonl
    labels: '{job="tpfan", stream="samples_snapshot"}'
  : "21"
  ? path: E:\\tpfan-qa\\telemetry\\spool\\events-b.jsonl
    labels: '{job="tpfan", stream="events_snapshot"}'
  : "0"
"""
    result = migrate_file_positions(source, "tpfan_snapshot")
    root = yaml.compose(result)
    entries = root.value[0][1].value
    pairs = [({k.value: v.value for k, v in key.value}, val.value) for key, val in entries]
    assert pairs == [
        ({"path": "/host/tpfan/spool/csv-a.jsonl", "labels": '{job="tpfan", stream="samples_snapshot"}'}, "21"),
        ({"path": "/host/tpfan/spool/events-b.jsonl", "labels": '{job="tpfan", stream="events_snapshot"}'}, "0"),
    ]


def test_positions_reject_unknown_path():
    source = """positions:
  ? path: C:\\elsewhere\\a.log
    labels: '{}'
  : "21"
"""
    with pytest.raises(ValueError, match="outside"):
        migrate_file_positions(source, "hermes_logs")


def test_docker_retention_guard_is_scoped():
    result = project_config(TEMPLATE.read_text(encoding='utf-8'))
    guard = '  stage.drop {\n    older_than = "167h"\n    drop_counter_reason = "docker_outside_loki_window"\n  }'
    assert result.count(guard) == 1
    assert 'loki.process "container_logs" {\n' + guard in result


def test_main_compose_preserves_cutover_volume_and_restart():
    compose = TEMPLATE.parents[2] / 'compose/alloy/docker-compose.yml'
    data = yaml.safe_load(compose.read_text(encoding='utf-8'))
    assert data['services']['alloy']['profiles'] == ['cutover']
    assert data['services']['alloy']['restart'] == 'unless-stopped'
    assert data['volumes']['state'] == {'name': 'theseus-alloy-linux-state', 'external': True}


def test_metered_projection_keeps_fast_hardware_and_reduces_housekeeping():
    import re

    result = project_config(TEMPLATE.read_text(encoding='utf-8'))
    for job, seconds in {'host': 60, 'alloy_self': 60, 'probes': 60,
                         'ohmgraphite': 30, 'hindsight_api': 30, 'honcho_api': 30}.items():
        block = re.search(r'(?ms)^prometheus\.scrape "' + job + r'" \{.*?^\}', result)
        assert block and f'scrape_interval = "{seconds}s"' in block.group()
    assert 'alloy_fanout_mapping_store_.*' in result
    assert 'loki_write_request_size_bytes_sum' in result
    assert 'loki_write_request_size_bytes_count' in result
