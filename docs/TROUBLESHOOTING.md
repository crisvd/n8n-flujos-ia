# Troubleshooting and error guide

## What the caller sees

| Response | Meaning | What to do |
|----------|---------|-----------|
| `401 unauthorized` | Missing/wrong `X-API-Key`, or `INTAKE_API_KEY` is shorter than 16 characters | Send the key from `.env`; check the variable reached n8n (`docker compose exec n8n printenv INTAKE_API_KEY`) |
| `400 invalid_input` | The body failed validation (empty text, bad email, bad `ticket_id`) | Fix the request; retrying will not help |
| `202` from intake flows | **Not an error.** A person must review/approve (`next` says which) | Use `GET /tickets/pending` or the review queue; approve through `ticket-decision` |
| `403 forbidden` | The reviewer's role is too low for this ticket | A supervisor or manager must decide |
| `409 invalid_state` | The ticket was already decided | Do not retry; read the ticket |
| `502 upstream_unavailable` | The bridge did not answer after 3 tries | The error workflow already alerted; check `docker compose logs bridge`; resend (the idempotency key prevents duplicates only for *the same* execution or the same header, so send an `Idempotency-Key` if you will resend manually) |
| n8n's own `404 ... webhook is not registered` | The workflow is not published | Re-run the import (`docker compose up n8n-import`) or publish it in the UI |

## What the operator sees

| Symptom | Cause | Fix |
|---------|-------|-----|
| Compose stops with "set BRIDGE_API_KEY in .env" | A required secret is missing (intentional: it refuses to run unprotected) | Create `.env` from `.env.example` |
| `n8n-import` fails with `UNIQUE constraint failed: tag_entity.name` | Several workflow files declare the same tag with no id | The pack ships without tags; do not add tags to the JSON, add them in the UI |
| `The "--activeState=fromJson" flag can only be used ... queue mode` | n8n 3.x only auto-activates in queue mode | `scripts/import.sh` imports, then publishes each flow with `n8n publish:workflow --id` |
| `n8n execute` says "Task Broker's port 5679 is already in use" | The running n8n already owns that port | `docker compose exec -e N8N_RUNNERS_BROKER_PORT=5680 n8n n8n execute --id=wf-daily-report` |
| A flow reads an empty `$env.X` | `N8N_BLOCK_ENV_ACCESS_IN_NODE` is not `false`, or the variable is not in the compose `environment:` block | Check `docker-compose.yml`; recreate with `docker compose up -d` |
| The daily report does not arrive | `ALERT_WEBHOOK_URL` empty or unreachable | Run `04 - Daily report` manually in the UI and read the execution; remember that from inside Docker `localhost` is the container |
| Alert/report fails with `ECONNREFUSED 192.168...:PORT` | `host.docker.internal` resolves but nothing listens on that port on your machine | Start the listener or use a public webhook URL |
| The end-to-end test fails on the first check after a previous run | The bridge keeps its SQLite data in a volume: the same invoice is now a duplicate | `docker compose down -v && docker compose up -d --build` for a fresh stack |

## Where to look

1. **n8n → Executions**: each run with its data (this is also why the alert carries no payload: the evidence is here, behind a login).
2. `docker compose logs bridge`: one line per request (method, path without query, status) and the *type* of any unexpected exception.
3. The `audit` data of the two services: ticket events in `tickets.db`, invoice decisions in `invoices.db` (volume `bridge_data`).

## Retry semantics in one paragraph

n8n retries a node only when the call *throws* (connection refused, timeout, 5xx). The invoice and ticket calls therefore carry an `Idempotency-Key` (`n8n-<execution id>-<step>` unless the caller sent its own): if the first attempt reached the bridge but the answer was lost, the retry gets the stored answer instead of creating a second ticket or flagging the invoice as its own duplicate. The decision call does not retry inside the flow because a `403` or `409` is a legitimate answer; the caller can retry safely with the same `Idempotency-Key`.
