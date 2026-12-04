# What Companies Ask, Require and Need to Understand

## Security and access

| Question | Answer | Honest gap |
|----------|--------|------------|
| Who can trigger the flows? | Only callers with the intake key; the check is the first node and a test enforces the order | One shared key, no per-caller identity or audit of *who* called |
| Where are secrets? | In `.env` / the orchestrator's secret store; the workflow files only reference `$env.*` and a test scans for secrets | n8n is configured so workflow editors can read `$env`; on a shared instance use credentials or a vault |
| Is anything exposed to the internet? | No: all ports bind to `127.0.0.1` | Production needs TLS, a reverse proxy and network policy |
| Can a rogue approver approve anything? | No: the support service checks the role against the ticket's required role (`403`) | The role is asserted by the caller; real identity (SSO) is a pilot step |

## Reliability and operations

| Question | Answer | Honest gap |
|----------|--------|------------|
| What happens if the AI service is down? | 3 retries, then `502` to the caller and an alert to a person; nothing is half-recorded | No queue: a caller must resend (safe with an idempotency key) |
| Can a retry duplicate work? | Not with idempotency keys; verified at the unit and end-to-end level | Keys are stored in SQLite without expiry |
| How do you know it is working? | Daily report (volumes, SLA, queue) plus failure alerts | No dashboards or paging integration |
| Backups and recovery? | Everything is in two Docker volumes | No backup job is provided |
| Upgrading n8n? | Pinned tag; change it deliberately and run the end-to-end test | No automated upgrade pipeline |

## Data and compliance

| Question | Answer | Honest gap |
|----------|--------|------------|
| Is personal data sent to a third party? | Not by default: rules/regex run locally; Ollama is local; Gemini is an explicit opt-in, test data only | n8n itself is self-hosted; a cloud n8n would change this answer |
| What do alerts contain? | Flow name, node, execution id, short error message; never the payload | Error messages from upstream could contain fragments; they are cut to 300 characters |
| Retention? | n8n executions (which contain the data) are pruned after 14 days (`EXECUTIONS_DATA_MAX_AGE`); the services keep their own records | No retention or deletion job for the services' SQLite data |
| Audit trail? | n8n execution history + ticket events and invoice decisions in the services | Not exported to an immutable store |
| Which risk tier and controls? | See [risk-matrix.md](risk-matrix.md) | Scores are my judgement |

## Cost and ownership

| Question | Answer |
|----------|--------|
| Running cost? | $0: self-hosted n8n community edition, standard-library bridge, local models optional. A hosted n8n or a paid LLM would add cost; the services' call volume is the driver, not the workflows |
| Who maintains it? | Operations owns the workflows (JSON in git, regenerated from one script); engineering owns the services. The contract between them is the [API](API.md) |
| Licence note | n8n's community edition uses the Sustainable Use License: fine for internal automation; reselling n8n as a product has restrictions. Check before building a commercial offer on it |
| Time to adapt to a client | Replace the two services' rules (policy and validators), keep the guards; typically days, not weeks, for a pilot |
