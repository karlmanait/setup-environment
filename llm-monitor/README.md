# LLM usage monitoring

A local Prometheus + Grafana stack that tracks token usage, estimated cost and
sessions for LLM tools. Claude Code is the only client so far; the layout leaves
room for more.

## How metrics arrive

There are two paths, and a client can use either or both:

- **OTLP push:** a client with built-in OpenTelemetry support sends its metrics
  straight to Prometheus. No exporter is involved.
- **Exporter:** for anything the client doesn't send, a small script in
  `exporters/` reads it from elsewhere (local files, an API, ...) and Prometheus
  scrapes it.

```
client ──────────── OTLP push ──────────▶ Prometheus ──▶ Grafana
local files / API ──▶ exporter ◀─ scrape ─┘
```

| Client      | OTLP push           | Exporter                   | Dashboard     |
|-------------|---------------------|----------------------------|---------------|
| Claude Code | tokens, cost, usage | session titles and details | `claude.json` |

## Requirements

- Docker with the Compose plugin, and Python 3
- The clients run on the same machine as the stack
- `claude-exporter` runs as UID/GID `1000:1000`. If yours differs (check with
  `id`), change `user:` in `docker-compose.yaml` so it can read your transcripts.

## Usage

    ./setup.py                 # configure every client and start the stack
    docker compose down        # stop (data is kept)

`./setup.py --help` lists the options, such as configuring a single client or
skipping Docker.

| Service    | URL                   | Reachable from                |
|------------|-----------------------|-------------------------------|
| Grafana    | http://localhost:3000 | any network the machine is on |
| Prometheus | http://localhost:9090 | this machine only             |

From another computer, open Grafana with this machine's address instead of
`localhost`.

> **Warning:** Grafana has no login, and every visitor is an admin. The
> dashboards show session titles and project names. On an untrusted network,
> change the port mapping in `docker-compose.yaml` to `127.0.0.1:3000:3000`.

Data is stored in Docker volumes, and Prometheus keeps metrics for 2 years.
`docker compose down -v` **deletes the data**.

## Claude Code

Open the "Claude Code usage" dashboard (the Grafana home page).

### Client settings

`setup.py` merges these into the `env` section of `~/.claude/settings.json`.
Other settings are kept, and the previous file is saved as `settings.json.bak`.

    "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
    "OTEL_METRICS_EXPORTER": "otlp",
    "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
    "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT": "http://localhost:9090/api/v1/otlp/v1/metrics",
    "OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE": "cumulative",
    "OTEL_METRIC_EXPORT_INTERVAL": "10000"

Only sessions started after this send metrics, so restart Claude Code (or start
a new session in your editor).

### What is pushed

Claude Code sends these to Prometheus itself:

- `claude_code_token_usage_tokens_total` (label `type`: input / output /
  cacheRead / cacheCreation)
- `claude_code_cost_usage_USD_total`
- `claude_code_session_count_total`
- `claude_code_active_time_seconds_total`

Cost is Claude Code's estimate at API prices, not what a subscription bills.

### What the exporter adds

The pushed metrics identify a session only by `session_id`.
`exporters/claude.py` reads the transcripts in
`~/.claude/projects/<project>/<session_id>.jsonl` and their subagent transcripts
(mounted read-only), and serves:

- `claude_code_session_info{session_id, title, project, models}`
- each session's start and last-activity times

Prometheus scrapes it every 30 s. The title is the one Claude Code gives the
session (or your own, if you renamed it), falling back to the start of the first
prompt. The "Per thread" table joins this to the token and cost metrics by
`session_id`.

### How the counting works

- `created-timestamp-zero-ingestion` writes a 0 sample at each counter's start
  time. Without it, a short session sends only one sample, and `increase()`
  reads it as 0.
- Queries use `increase(...[range] anchored)`, from the
  `promql-extended-range-selectors` feature. Plain `increase()` extrapolates
  past the last sample and overcounts short sessions (for example, 30k instead
  of 20k).

## Adding a client

Use the same `<client>` name everywhere (e.g. `claude`, `openai`).

1. **Setup:** write a `configure_<client>()` function in `setup.py` and add it to
   `CLIENTS`. `merge_json()` updates a JSON config file without touching other
   keys.
2. **OTLP push**, if the client supports it: point it at
   `http://localhost:9090/api/v1/otlp/v1/metrics`.
3. **Exporter**, if you need data the client doesn't push:
   - add `exporters/<client>.py` serving `/metrics`, using only the Python
     standard library so it runs on the plain `python:3-alpine` image
   - add a `<client>-exporter` service in `docker-compose.yaml` (copy
     `claude-exporter`)
   - add a scrape job in `prometheus/prometheus.yml`
4. **Dashboard:** add `grafana/dashboards/<client>.json` with its own `uid`.
   Grafana picks it up on its own. To change the home page, edit
   `GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH` in `docker-compose.yaml`.
5. **README:** add a row to the table above and a section for the client.
