#!/usr/bin/env bash
# Synthetic-only Linux Alloy smoke. Requires local pinned image and PyYAML.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../../.." && pwd)"
tmp="$(mktemp -d)"
name="alloy330-smoke-$$"
cleanup() {
    docker rm -f "$name" >/dev/null 2>&1 || true
    if [ -d "$tmp/state" ] && [ -n "${image:-}" ]; then
        docker run --rm --network none --pull=never --entrypoint sh \
            -v "$tmp/state:/scratch" "$image" -c "chown -R $(id -u):$(id -g) /scratch"
    fi
    rm -rf -- "$tmp"
}
trap cleanup EXIT
image="$(python - "$here/docker-compose.yml" <<'PY'
import sys
import yaml
with open(sys.argv[1], encoding="utf-8") as f:
    print(yaml.safe_load(f)["services"]["alloy"]["image"])
PY
)"
docker image inspect "$image" >/dev/null
mkdir -p "$tmp/hermes" "$tmp/tpfan/spool" "$tmp/state/loki.source.file.hermes_logs"
printf 'SHOULD_NOT_REPLAY_330\nAPI call #187: model=fixture provider=custom in=12 out=3 latency=1.1s sk-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n' > "$tmp/hermes/agent.log"
printf '{"timestamp":"2026-11-29T00:00:00Z","raw":"ARCHIVE_330"}\n' > "$tmp/tpfan/tpfan-20261127.csv.jsonl"
printf '{"raw":"SNAPSHOT_330"}\n' > "$tmp/tpfan/spool/csv-fixture.jsonl"
prefix="$(printf 'SHOULD_NOT_REPLAY_330\n' | wc -c)"
cat > "$tmp/windows-positions.yml" <<EOF
positions:
  ? path: C:\Users\s.poklad\AppData\Local\hermes\logs\agent.log
    labels: '{job="hermes", log_type="agent"}'
  : "$prefix"
EOF
python "$repo/tools/contracts/render_alloy_linux.py" > "$tmp/config.alloy"
python "$repo/tools/contracts/render_alloy_linux.py" --positions "$tmp/windows-positions.yml" --stream hermes_logs > "$tmp/state/loki.source.file.hermes_logs/positions.yml"
python - "$tmp/config.alloy" "$tmp/fixture.alloy" <<'PY'
from pathlib import Path
import sys
p = Path(sys.argv[1]).read_text(encoding="utf-8")
p = p.replace("loki.write.grafana_cloud.receiver", "loki.echo.fixture.receiver")
Path(sys.argv[2]).write_text(p + '\nloki.echo "fixture" {}\n', encoding="utf-8")
PY
printf 'GRAFANA_API_TOKEN=fixture\nGRAFANA_INSTANCE_ID=fixture\nPROMETHEUS_USER_ID=fixture\nLOKI_HOST=localhost\nPROMETHEUS_HOST=localhost\n' > "$tmp/fixture.env"
ALLOY_ENV_FILE="$tmp/fixture.env" ALLOY_LINUX_CONFIG="$tmp/config.alloy" HERMES_LOG_DIR="$tmp/hermes" \
    docker compose -f "$here/docker-compose.yml" --profile cutover config --quiet
common=(--network none --pull=never --env-file "$tmp/fixture.env" -e WINDOWS_EXPORTER_INSTANCE=spoklad
    -v "$repo/infra/monitoring/alloy/blackbox.yml:/etc/alloy/blackbox.yml:ro")
docker run --rm "${common[@]}" -v "$tmp/config.alloy:/etc/alloy/config.alloy:ro" \
    "$image" validate /etc/alloy/config.alloy
docker run -d --name "$name" "${common[@]}" \
    -v "$tmp/fixture.alloy:/etc/alloy/config.alloy:ro" \
    -v "$tmp/hermes:/host/hermes:ro" -v "$tmp/tpfan:/host/tpfan:ro" \
    -v "$tmp/state:/var/lib/alloy/data" "$image" run --storage.path=/var/lib/alloy/data /etc/alloy/config.alloy >/dev/null
# Bound the wait; match only our synthetic markers.
for ((i=0; i<15; i++)); do
    docker logs "$name" > "$tmp/shadow.log" 2>&1
    if grep -q 'ARCHIVE_330' "$tmp/shadow.log" &&
       grep -q 'SNAPSHOT_330' "$tmp/shadow.log" &&
       grep -q 'API call #187' "$tmp/shadow.log"; then
        break
    fi
    sleep 1
done
docker stop -t 10 "$name" >/dev/null
docker logs "$name" > "$tmp/shadow.log" 2>&1
python - "$tmp/shadow.log" <<'PY'
from pathlib import Path
import sys
s = Path(sys.argv[1]).read_text(encoding="utf-8")
for marker in ("ARCHIVE_330", "SNAPSHOT_330", "API call #187", "[REDACTED]"):
    assert marker in s, marker
assert "SHOULD_NOT_REPLAY_330" not in s
assert "sk-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" not in s
agent = next(line for line in s.splitlines() if 'API call #187' in line)
assert "filename=" in agent and "agent.log" in agent and "C:" in agent
snapshot = next(line for line in s.splitlines() if "SNAPSHOT_330" in line)
assert "samples_snapshot" in snapshot and "filename=" not in snapshot
print("SYNTHETIC_LOG_PARITY_PASS")
PY
