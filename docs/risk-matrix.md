# Risk matrix

Scale: likelihood × severity (1–5). ≤5 low · 6–12 medium · ≥13 high. Scores are my own judgement for a pilot, not an audit.

| # | Risk | L | S | Inherent | Control | Evidence | Residual |
|---|------|--:|--:|---------:|---------|----------|---------:|
| R1 | Anyone can call a webhook and create tickets or invoices | 4 | 4 | 16 | Key checked as the first node, constant-time, ≥16 chars, fail closed | `test_webhooks_authenticate_before_doing_anything`, e2e `401` ×4 | 6 |
| R2 | A retry creates a second ticket or flags a valid invoice as duplicate | 4 | 3 | 12 | `Idempotency-Key`, stored answers, `422` on key reuse with a different body | Bridge idempotency tests, e2e retry check | 3 |
| R3 | A failure goes unnoticed | 3 | 4 | 12 | Stop-and-Error after responding, error workflow, alert | e2e chaos: bridge down → 502 → alert | 4 |
| R4 | Personal data leaks through alerts or logs | 3 | 4 | 12 | Alerts carry no payload; bridge log has no bodies or query strings | `test_alert_text_never_forwards_the_payload`, e2e payload-absent check | 3 |
| R5 | Someone approves above their authority | 3 | 5 | 15 | Role checked inside agente-soporte-hitl, not in n8n or the bridge | `test_role_is_enforced...`, e2e `403`/`200` | 3 |
| R6 | Secrets committed or visible in the workflow files | 3 | 4 | 12 | Only `$env.*` references; `.env` ignored; pattern scan in tests | `test_no_secrets_or_hardcoded_hosts_in_the_files` | 3 |
| R7 | A workflow editor reads all secrets (`$env` access enabled) | 3 | 4 | 12 | Documented trade-off; local single-user default | `CONFIGURATION.md` | **8** |
| R8 | Shared webhook key stolen or shared across callers | 3 | 4 | 12 | Rotation is one variable; **not solved**: no per-caller identity | Documented limitation | **9** |
| R9 | Oversized or hostile input exhausts the service | 3 | 3 | 9 | Field and body limits, 15 s timeouts, 120 s execution limit | Bridge input tests | 3 |
| R10 | Upstream repository changes its output and the flow breaks silently | 3 | 3 | 9 | Pinned refs; e2e test on every change | CI e2e job | 4 |
| R11 | Stack exposed to the network without TLS | 2 | 5 | 10 | Bound to `127.0.0.1` only | `docker-compose.yml` | 3 |

**Launch conditions:** close R7 and R8 (credential store, per-caller identity at a gateway) before any shared or internet-facing deployment.
