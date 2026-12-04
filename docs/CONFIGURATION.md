# Configuration

Everything is set through environment variables (`.env` → `docker-compose.yml`). Nothing sensitive lives in the workflow files: they only reference `$env.NAME`.

## Secrets (change all three before sharing anything)

| Variable | Used by | What it does | Safe to change? |
|----------|---------|--------------|-----------------|
| `INTAKE_API_KEY` | Workflows 01–03 (`$env.INTAKE_API_KEY`) | Key that callers must send as `X-API-Key` to the webhooks. A flow refuses to authenticate anyone if it is missing or shorter than 16 characters | Yes. Rotating it only requires updating the callers |
| `BRIDGE_API_KEY` | Bridge and workflows (`$env.BRIDGE_API_KEY`) | Key n8n sends to the bridge. The bridge **refuses to start** without 16+ characters | Yes, restart both services |
| `N8N_ENCRYPTION_KEY` | n8n | Encrypts credentials stored inside n8n | **Only before first start.** Changing it afterwards makes stored credentials unreadable |

Generate strong values with `python -c "import secrets; print(secrets.token_urlsafe(32))"`. `.env` is git-ignored. The values in `.env.example` are placeholders and must not be used.

## Behaviour

| Variable | Default | Effect |
|----------|---------|--------|
| `ALERT_WEBHOOK_URL` | empty | Slack/Teams/Discord-compatible incoming webhook (`{"text": ...}`). Empty = no alerts are sent (the executions are still stored in n8n). Used by the error handler and the daily report. To reach a service on your own machine use `http://host.docker.internal:PORT/...` |
| `FACTURAS_EXTRACTOR` | `regex` | `regex` (deterministic, free) · `ollama` (free, local LLM) · `gemini` (free tier; sends invoice text to a third party, test data only) |
| `SOPORTE_CLASSIFIER` / `SOPORTE_DRAFTER` | `rules` / `template` | Same idea for the support service (`ollama`, `gemini`) |
| `BRIDGE_URL` | `http://bridge:8088` (set by compose) | Address of the bridge as seen from n8n. Change only if you run the bridge elsewhere |
| `BRIDGE_TODAY` | empty | Pins "today" for invoice date validation (demos and tests). Empty = real date |
| `FACTURAS_REF` / `SOPORTE_REF` | `main` | Git ref of the two repositories built into the bridge image. **Pin to a tag or commit for reproducible builds** |

Business rules (auto-send thresholds, SLA minutes, who may approve, refund limits) are **not** configured here: they live in `agente-soporte-hitl/config/policy.json` and in the validators of facturas-chile. Changing them is a change to *those* repositories.

## Fixed inside the pack (change in `tools/build_workflows.py`, then regenerate)

| Setting | Value | Why |
|---------|-------|-----|
| Bridge call timeout | 15 s | A hung service must not hold a webhook open |
| Retries on intake flows | 3 tries, 2 s apart | Survives a restart or a blip; the idempotency key makes retries safe |
| Decision call retries | none inside the flow | A rejected decision (`403`, `409`) is an answer, not a failure; the *caller* retries with the same `Idempotency-Key` |
| Execution timeout | 120 s | Upper bound for any run |
| Report schedule | `0 8 * * 1-5` (weekdays 08:00, `America/Santiago`) | Change the cron expression in node "Every day 08:00" |
| Input limits | invoice 20,000 chars · ticket 10,000 chars · body 256 KB | Cost control and abuse resistance |

## Bridge variables (when running it without Docker)

`BRIDGE_API_KEY` (required) · `BRIDGE_HOST` (`127.0.0.1`) · `BRIDGE_PORT` (`8088`) · `BRIDGE_DATA_DIR` (`./data`, SQLite files) · `FACTURAS_PATH` / `SOPORTE_PATH` (checkouts of the two repositories).

```bash
BRIDGE_API_KEY=a-long-random-key-1234 python -m bridge.server
```

## n8n settings and why

| Setting | Value | Reason |
|---------|-------|--------|
| `N8N_BLOCK_ENV_ACCESS_IN_NODE` | `false` | n8n blocks `$env` in nodes by default. The pack reads its configuration that way so the JSON has no secrets. **Trade-off:** any workflow editor can read these variables. In a shared instance use n8n credentials or an external secret store instead |
| `N8N_DIAGNOSTICS_ENABLED`, `N8N_VERSION_NOTIFICATIONS_ENABLED`, `N8N_PERSONALIZATION_ENABLED` | `false` | No telemetry or outbound calls from a data-handling tool |
| `EXECUTIONS_DATA_PRUNE` / `EXECUTIONS_DATA_MAX_AGE` | `true` / `336` (hours) | Executions store the invoices and tickets that went through. Pruning after 14 days is the retention rule; set it to your policy |
| Image tag | `n8nio/n8n:3.4.3` | Pinned; `latest` would change behaviour silently. Upgrading is a deliberate change plus a run of the end-to-end test |
| Ports | `127.0.0.1` only | Nothing is exposed to the network. Publishing it needs TLS and a reverse proxy first |
