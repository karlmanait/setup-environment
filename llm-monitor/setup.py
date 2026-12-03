#!/usr/bin/env python3
"""Point each LLM client's telemetry at this stack and start it.

1. Configures every client in CLIENTS (e.g. merges the OTLP env vars into
   ~/.claude/settings.json). Each step is idempotent and keeps unrelated
   settings.
2. Runs `docker compose up -d` in this folder.

    ./setup.py                       # configure all clients + start
    ./setup.py --client claude       # configure only this client + start
    ./setup.py --no-docker           # configure clients, don't start
    ./setup.py --docker-only         # just start the containers

To add a client (OpenAI, ...): write a configure function below, add it to
CLIENTS. If it needs an exporter, add exporters/<client>.py, a
<client>-exporter service in docker-compose.yaml and a scrape job in
prometheus/prometheus.yml. Add its dashboard to grafana/dashboards/.
"""

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

# Prometheus' OTLP receiver, for clients that push metrics themselves.
OTLP_METRICS_ENDPOINT = "http://localhost:9090/api/v1/otlp/v1/metrics"


def merge_json(path, updates, note=None):
    """Deep-merge `updates` into the JSON object in `path`.

    Rewrites the file only if something changed, keeping a .bak copy.
    """
    if path.exists():
        try:
            data = json.loads(path.read_text() or "{}")
        except ValueError as e:
            sys.exit(f"{path} is not valid JSON ({e}); fix it and rerun")
    else:
        data = {}
    if not isinstance(data, dict):
        sys.exit(f"{path} is not a JSON object; fix it and rerun")

    changed = []

    def merge(dst, src, prefix):
        for key, value in src.items():
            if isinstance(value, dict):
                if not isinstance(dst.get(key), dict):
                    dst[key] = {}
                merge(dst[key], value, f"{prefix}{key}.")
            elif dst.get(key) != value:
                dst[key] = value
                changed.append(prefix + key)

    merge(data, updates, "")
    if not changed:
        print(f"  {path}: already set")
        return

    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".bak"))
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(path)
    print(f"  {path}: set {', '.join(changed)}")
    if note:
        print(f"  {note}")


def configure_claude():
    merge_json(
        Path.home() / ".claude" / "settings.json",
        {"env": {
            "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
            "OTEL_METRICS_EXPORTER": "otlp",
            "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
            "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT": OTLP_METRICS_ENDPOINT,
            "OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE": "cumulative",
            "OTEL_METRIC_EXPORT_INTERVAL": "10000",
        }},
        note="Only Claude Code sessions started from now on send metrics "
             "(restart Claude Code, or start a new agent thread in your editor).",
    )


# name -> configure function
CLIENTS = {
    "claude": configure_claude,
}


def start_stack():
    if shutil.which("docker") is None:
        sys.exit("docker not found; run ../docker/install-docker.sh first")
    subprocess.run(["docker", "compose", "up", "-d"], cwd=HERE, check=True)
    print("Grafana: http://localhost:3000   Prometheus: http://localhost:9090")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--client", action="append", choices=sorted(CLIENTS),
                        help="configure only this client (repeatable; default: all)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--no-docker", action="store_true",
                       help="configure clients but don't start the containers")
    group.add_argument("--docker-only", action="store_true",
                       help="only start the containers")
    args = parser.parse_args()

    if not args.docker_only:
        for name in args.client or CLIENTS:
            print(f"{name}:")
            CLIENTS[name]()
    if not args.no_docker:
        start_stack()


if __name__ == "__main__":
    main()
