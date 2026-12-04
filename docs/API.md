# Bridge API

A small JSON-over-HTTP service (`bridge/`, Python standard library only) that sits between n8n and the two repositories. n8n is its only intended client; it listens on `127.0.0.1:8088` by default.

**Authentication:** every route except `/healthz` needs the header `X-API-Key: <BRIDGE_API_KEY>`. The check happens *before* routing, so an unauthenticated caller cannot even learn which routes exist (`401` for everything, including unknown paths).

**Idempotency:** the `POST` routes accept `Idempotency-Key: <8-128 chars [A-Za-z0-9._:-]>`. The first request is executed and its answer stored; the same key with the same body returns the stored answer with `"idempotent_replay": true` and does **not** execute again; the same key with a *different* body returns `422 idempotency_conflict`. Answers with status ≥ 500 are not stored (they are retryable).

**Errors** always have the shape `{"error": "<code>", "message": "<text>"}`. Unexpected failures return `500 internal_error` with no details (the exception *type* goes to the log, never the content).

| Route | Purpose | Body → answer |
|-------|---------|---------------|
| `GET /healthz` | Liveness, public | `{"status":"ok"}` |
| `POST /invoices/process` | Run facturas-chile on one invoice text | `{"text": str ≤ 20000, "source": str ≤ 200?}` → `{"decision":"auto_approved"\|"needs_review","codes":[...],"invoice":{...},"issues":[...]}` |
| `GET /invoices/review-queue` | Invoices waiting for a person | `{"items":[{"id","source","issues"}]}` |
| `POST /tickets/triage` | Run agente-soporte-hitl on one message | `{"email": valid address, "subject": str ≤ 300?, "body": str ≤ 10000}` → ticket view (`id, state, route, route_reasons, required_role, flags, draft, ...`) |
| `GET /tickets/pending` | Tickets in `PENDING_APPROVAL` or `ESCALATED` | `{"items":[ticket view]}` |
| `POST /tickets/{id}/decision` | A human approves or rejects | `{"action":"approve"\|"reject","reviewer_name":str,"reviewer_role":"agent"\|"supervisor"\|"manager","reason":str (reject),"edited_text":str?}` → ticket view |
| `GET /metrics` | Support KPIs + invoice counts | `{"tickets","automation_rate","approval_rate","sla_breaches",...,"invoices":{...}}` |

| Status | Error code | When |
|-------:|------------|------|
| 400 | `invalid_input`, `invalid_json`, `invalid_idempotency_key` | Malformed body, wrong types, empty text, unknown action/role |
| 401 | `unauthorized` | Missing or wrong `X-API-Key` |
| 403 | `forbidden` | The reviewer's role is below what the ticket requires (decided by agente-soporte-hitl) |
| 404 | `not_found` | Unknown route or ticket |
| 409 | `invalid_state` | The ticket cannot make that transition (e.g. approving twice) |
| 413 | `too_large` | Body over 256 KB or a field over its limit |
| 422 | `idempotency_conflict` | Same key, different request |
| 500 | `internal_error` | Unexpected; see the bridge log |

The bridge never decides business rules: *whether* an invoice is valid, *which route* a ticket takes and *who may approve* are answered by the two repositories.
