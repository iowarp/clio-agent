# CLIO Organization Telemetry Console (`clio_dashboard`)

Standalone organization-level operational telemetry console for CLIO. Deployed inside an organization's network, it receives OTLP/HTTP 1.3 signals forwarded by the organization's OTel Collector (or enrolled CLIO clients) and serves the read-only Organization Console UI for platform admins, team leads, finance, and security.

Metadata only: prompts, responses, tool arguments/outputs, file paths, and PII are never stored or displayed, and forbidden attributes are stripped at ingest.

## Running as a Standalone Service

Start the console with one command (no local agent/LLM runtime required):

```bash
clio-console \
  --host 0.0.0.0 \
  --port 18400 \
  --storage-dir /var/lib/clio-console \
  --ingest-token "$CLIO_CONSOLE_INGEST_TOKEN" \
  --retention-days 90
```

Or via Python module invocation:

```bash
python -m clio_dashboard --host 0.0.0.0 --port 18400 --storage-dir /var/lib/clio-console
```

### Configuration Reference

| Flag | Environment Variable | Default | Purpose |
|------|----------------------|---------|---------|
| `--host` | `CLIO_CONSOLE_HOST` | `127.0.0.1` | Bind host address |
| `--port` | `CLIO_CONSOLE_PORT` | `18400` | Bind TCP port |
| `--storage-dir` | `CLIO_CONSOLE_STORAGE_DIR` | User data dir | Hub SQLite store, Parquet archives, and `console_budgets.json` |
| `--ingest-token` | `CLIO_CONSOLE_INGEST_TOKEN` | *(unset)* | Optional Bearer / `X-CLIO-Ingest-Token` secret required on `POST /v1/otel/v1/*` |
| `--retention-days` | `CLIO_CONSOLE_RETENTION_DAYS` | `90` | Operational rollup retention window in days |

## Forwarding from an Organization OTel Collector

Add an `otlphttp` exporter pointing at the console's `/v1/otel` prefix:

```yaml
exporters:
  otlphttp/clio_console:
    endpoint: http://clio-console.internal:18400/v1/otel
    headers:
      Authorization: "Bearer ${env:CLIO_CONSOLE_INGEST_TOKEN}"

service:
  pipelines:
    traces:
      exporters: [otlphttp/clio_console]
    metrics:
      exporters: [otlphttp/clio_console]
    logs:
      exporters: [otlphttp/clio_console]
```

## QA / Demo Fleet Generator (QA Tool Only)

To populate a local QA instance with realistic 64-seat / 7-team / 30-day data over genuine OTLP/HTTP (never writing to the DB directly):

```bash
python -m clio_dashboard.demo_fleet --endpoint http://127.0.0.1:18400/v1/otel
```
