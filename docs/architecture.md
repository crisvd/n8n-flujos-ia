# Architecture and decisions

## Components

| Component | Role | Why it exists |
|-----------|------|---------------|
| n8n workflows (5 JSON files) | Receive requests, guard, validate, call, shape the answer, report errors | The orchestration layer an operations team can read and change |
| Bridge (`bridge/`, stdlib) | One authenticated HTTP API in front of both repositories; idempotency store | The repositories are libraries/CLIs; n8n needs HTTP. Keeping the adapter separate leaves the repositories unchanged |
| facturas-chile, agente-soporte-hitl | All business rules and AI | They already have tests, evals and a policy engine; the workflows must not duplicate them |
| SQLite files (volume `bridge_data`) | Invoices, tickets, audit events, idempotency keys | Same stores as the repositories |

Flow of an intake request (invoice shown; the support flow is the same shape):

```text
Webhook ─► Authenticate + validate (Code) ─► Request OK? ──no──► Respond (401/400/413)
                                                 │yes
                                                 ▼
                                   Bridge: process (3 tries, 15 s, Idempotency-Key)
                                      │ok                          │error output
                                      ▼                            ▼
                               Shape result ─► Respond      Shape error ─► Respond 502 ─► Stop and Error ─► 00 Error handler ─► alert
```

## Decisions

1. **The workflows hold no business rules.** Whether an invoice is valid, which route a ticket takes and who may approve are answered by the repositories. Duplicating them in n8n would create two truths. Test: `test_role_is_enforced_by_the_repository_not_by_the_bridge` and the end-to-end `403`.
2. **Authentication is the first node and a test enforces it.** A webhook that does anything before checking the key is the most common finding in a review of n8n setups. `test_webhooks_authenticate_before_doing_anything` and `test_nothing_reaches_the_bridge_without_passing_the_guard` fail if someone reorders the nodes.
3. **Idempotency over "dedupe by content".** A content hash would drop a legitimate second message with identical text. The key is the caller's `Idempotency-Key` or `n8n-<execution id>-<step>`, so only *retries of the same attempt* are collapsed. Found by thinking about what a retry does to facturas-chile: its duplicate detection would flag a retried invoice as its own duplicate and send it to review.
4. **Error alerts carry no payload.** Invoices and tickets contain personal data; the alert says which flow, node and execution failed. The evidence stays in n8n behind a login. Test: `test_alert_text_never_forwards_the_payload` plus the end-to-end check that no supplier name appears in the alert.
5. **`202` is not an error.** "A person must decide" is a normal outcome and the answer tells the caller what happens next (`next: human_approval | human_review`).
6. **Respond first, then fail.** On an upstream failure the flow answers the caller `502` and *then* ends in a Stop-and-Error node so the execution is marked failed and the error workflow alerts someone. Otherwise the flow would be "handled" and nobody would be told.
7. **The report is read-only** and a test checks that every call in it is a `GET`.
8. **Generated JSON.** The shared guards are written once in `tools/build_workflows.py`; a test fails if the committed JSON differs.
9. **Pinned versions.** `n8nio/n8n:3.4.3`, and the repository refs are build arguments.
10. **Single-threaded bridge.** The repositories use SQLite connections that must not be shared between threads. Enough for a pilot; the scale-out path is the Postgres stores (see rag-hibrido-pgvector for the pattern).

## Bugs and surprises found while building (kept because they teach)

| Finding | How it showed up | Fix |
|---------|------------------|-----|
| `--activeState=fromJson` only works in queue mode | Import service exited 1 | Separate publish step (`scripts/import.sh`) |
| Same tag name in several files | `UNIQUE constraint failed: tag_entity.name` | No tags in exported JSON |
| `n8n execute` collides with the running instance | "Task Broker's port 5679 already in use" | `N8N_RUNNERS_BROKER_PORT=5680` for the one-off run |
| n8n retries only when a call *throws* | Reading the node semantics while designing retries | `neverError` only where a `4xx` is an answer (decisions); elsewhere errors go to the error output |
| End-to-end test not re-runnable | Second run: "clean invoice" is now a duplicate | Documented: run on a fresh stack; CI always does |
| n8n blocks `$env` in nodes by default | Design check against the docs | Explicit setting plus the documented trade-off |

## Next steps

Per-caller credentials or OAuth at a gateway; a real send step (SMTP/Gmail/ERP) behind a feature flag; Postgres stores and a multi-threaded bridge; a flow that sends the daily report to e-mail; contract tests that fail when a repository changes its output shape.
