"""Generates workflows/*.json (the importable n8n files).

Why a generator: the four flows share the same guards (authentication, validation, error shape). Writing the
JSON by hand would copy that logic four times and let the copies drift. `tests/test_workflows.py` checks that the
committed JSON equals what this script produces, so nobody edits one without the other.

    python tools/build_workflows.py          # rewrite workflows/*.json
    python tools/build_workflows.py --check  # exit 1 if the committed files are out of date
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "workflows"
ERROR_WORKFLOW_ID = "wf-error-handler"

# Shared JavaScript (runs inside n8n's Code node). Constant-time comparison so the key is not leaked by timing.
AUTH_JS = """function safeEqual(a, b) {
  if (typeof a !== 'string' || typeof b !== 'string' || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}
const expected = $env.INTAKE_API_KEY || '';
const headers = $json.headers || {};
const authorised = expected.length >= 16 && safeEqual(String(headers['x-api-key'] || ''), expected);
const fail = (status, error, message) => [{ json: { ok: false, status, body: { error, message } } }];
if (!authorised) return fail(401, 'unauthorized', 'missing or invalid X-API-Key');
const body = $json.body;
if (body === null || typeof body !== 'object' || Array.isArray(body)) return fail(400, 'invalid_input', 'body must be a JSON object');
"""

IDEM_JS = """const idem = String(headers['idempotency-key'] || ('n8n-' + $execution.id + '-' + STEP));"""


def node(name, type_, version, params, pos, **extra):
    n = {"parameters": params, "id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"n8n-flujos-ia/{name}")),
         "name": name, "type": f"n8n-nodes-base.{type_}", "typeVersion": version, "position": pos}
    n.update(extra)
    return n


def webhook(name, path, pos):
    return node(name, "webhook", 2.1, {"httpMethod": "POST", "path": path, "responseMode": "responseNode", "options": {}},
                pos, webhookId=str(uuid.uuid5(uuid.NAMESPACE_URL, f"n8n-flujos-ia/hook/{path}")))


def code(name, js, pos, **extra):
    return node(name, "code", 2, {"jsCode": js}, pos, **extra)


def if_ok(name, pos, field="ok"):
    return node(name, "if", 2.2, {
        "conditions": {
            "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict", "version": 2},
            "conditions": [{"id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"cond/{name}")),
                            "leftValue": f"={{{{ $json.{field} }}}}", "rightValue": "",
                            "operator": {"type": "boolean", "operation": "true", "singleValue": True}}],
            "combinator": "and"},
        "options": {}}, pos)


def respond(name, pos):
    return node(name, "respondToWebhook", 1.4, {
        "respondWith": "json", "responseBody": "={{ $json.body }}",
        "options": {"responseCode": "={{ $json.status }}"}}, pos)


def bridge_call(name, method, path, body_expr, pos, *, idempotent=False, retry=True, pass_status=False):
    headers = [{"name": "X-API-Key", "value": "={{ $env.BRIDGE_API_KEY }}"}]
    if idempotent:
        headers.append({"name": "Idempotency-Key", "value": "={{ $json.idempotencyKey }}"})
    params = {"method": method, "url": f"={{{{ $env.BRIDGE_URL }}}}{path}", "sendHeaders": True,
              "headerParameters": {"parameters": headers}, "options": {"timeout": 15000}}
    if pass_status:  # keep 4xx/5xx as data so the flow can pass the bridge's answer on
        params["options"]["response"] = {"response": {"fullResponse": True, "neverError": True}}
    if body_expr:
        params.update({"sendBody": True, "specifyBody": "json", "jsonBody": body_expr})
    extra = {}
    if retry:
        extra.update({"retryOnFail": True, "maxTries": 3, "waitBetweenTries": 2000})
    if not pass_status:
        extra["onError"] = "continueErrorOutput"
    return node(name, "httpRequest", 4.2, params, pos, **extra)


def stop_and_error(name, message, pos):
    return node(name, "stopAndError", 1, {"errorMessage": message}, pos)


def conn(*pairs):
    """conn(("A", "B"), ("B", "C", 1)) -> n8n connections object; the optional third item is the output index."""
    out: dict = {}
    for p in pairs:
        src, dst = p[0], p[1]
        idx = p[2] if len(p) > 2 else 0
        slots = out.setdefault(src, {"main": []})["main"]
        while len(slots) <= idx:
            slots.append([])
        slots[idx].append({"node": dst, "type": "main", "index": 0})
    return out


def workflow(wid, name, nodes, connections, *, active=True, tags=None):
    for n in nodes:  # node ids are scoped to their workflow so the same step name in two flows never collides
        n["id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, f"n8n-flujos-ia/{wid}/{n['name']}"))
    return {"id": wid, "name": name, "active": active, "nodes": nodes, "connections": connections,
            "settings": {"executionOrder": "v1", "errorWorkflow": ERROR_WORKFLOW_ID,
                         "saveDataErrorExecution": "all", "saveDataSuccessExecution": "all",
                         "saveExecutionProgress": False, "executionTimeout": 120},
            "pinData": {}, "tags": [], "meta": {"templateCredsSetupCompleted": True}}


# -- 00: error handler ------------------------------------------------------------------------------------------
def error_handler():
    summary = """// Redaction first: never forward payloads, only where and why it failed.
const e = $json;
const msg = String((e.execution && e.execution.error && e.execution.error.message) || 'unknown error').slice(0, 300);
const text = `[n8n] workflow "${e.workflow && e.workflow.name}" failed at node "${e.execution && e.execution.lastNodeExecuted}" `
  + `(execution ${e.execution && e.execution.id}): ${msg}`;
return [{ json: { text, hasWebhook: Boolean($env.ALERT_WEBHOOK_URL) } }];"""
    nodes = [
        node("Error Trigger", "errorTrigger", 1, {}, [0, 0]),
        code("Summarise (no payload)", summary, [240, 0]),
        if_ok("Alert URL configured?", [480, 0], "hasWebhook"),
        node("Send alert", "httpRequest", 4.2, {
            "method": "POST", "url": "={{ $env.ALERT_WEBHOOK_URL }}", "sendBody": True, "specifyBody": "json",
            "jsonBody": "={{ JSON.stringify({ text: $json.text }) }}", "options": {"timeout": 10000}},
            [720, -80], retryOnFail=True, maxTries=3, waitBetweenTries=2000),
    ]
    w = workflow(ERROR_WORKFLOW_ID, "00 - Error handler", nodes,
                 conn(("Error Trigger", "Summarise (no payload)"), ("Summarise (no payload)", "Alert URL configured?"),
                      ("Alert URL configured?", "Send alert")), tags=["governance"])
    w["settings"].pop("errorWorkflow")  # a handler must not point at itself
    return w


# -- 01: invoice intake -----------------------------------------------------------------------------------------
def invoice_intake():
    validate = AUTH_JS + """const text = body.text;
if (typeof text !== 'string' || !text.trim()) return fail(400, 'invalid_input', "'text' must be a non-empty string");
if (text.length > 20000) return fail(413, 'too_large', "'text' exceeds 20000 characters");
const source = typeof body.source === 'string' && body.source ? body.source.slice(0, 200) : 'n8n';
const STEP = 'invoice';
""" + IDEM_JS + """
return [{ json: { ok: true, text, source, idempotencyKey: idem } }];"""
    shape = """const r = $json;
const base = { decision: r.decision, codes: r.codes, invoice: r.invoice, source: r.source };
if (r.decision === 'auto_approved') return [{ json: { status: 200, body: { ...base, next: 'none' } } }];
return [{ json: { status: 202, body: { ...base, next: 'human_review', message: 'queued for a person to review' } } }];"""
    upstream = """return [{ json: { status: 502, body: { error: 'upstream_unavailable', message: 'the invoice service did not answer; the request was retried and nothing was recorded twice' } } }];"""
    nodes = [
        webhook("Webhook: invoice-intake", "invoice-intake", [0, 0]),
        code("Authenticate + validate", validate, [240, 0]),
        if_ok("Request OK?", [480, 0]),
        bridge_call("Bridge: process invoice", "POST", "/invoices/process",
                    "={{ JSON.stringify({ text: $json.text, source: $json.source }) }}", [720, -100], idempotent=True),
        code("Shape result", shape, [960, -160]),
        respond("Respond", [1200, 0]),
        code("Shape upstream error", upstream, [960, 60]),
        respond("Respond 502", [1200, 160]),
        stop_and_error("Fail execution (alerts)", "invoice service unavailable after retries", [1440, 160]),
    ]
    c = conn(("Webhook: invoice-intake", "Authenticate + validate"), ("Authenticate + validate", "Request OK?"),
             ("Request OK?", "Bridge: process invoice", 0), ("Request OK?", "Respond", 1),
             ("Bridge: process invoice", "Shape result", 0), ("Bridge: process invoice", "Shape upstream error", 1),
             ("Shape result", "Respond"), ("Shape upstream error", "Respond 502"), ("Respond 502", "Fail execution (alerts)"))
    return workflow("wf-invoice-intake", "01 - Invoice intake", nodes, c, tags=["facturas-chile"])


# -- 02: support intake -----------------------------------------------------------------------------------------
def support_intake():
    validate = AUTH_JS + """const email = body.email, subject = body.subject === undefined ? '' : body.subject, text = body.body;
if (typeof email !== 'string' || !/^[^@\\s]{1,64}@[^@\\s]{1,255}$/.test(email)) return fail(400, 'invalid_input', "'email' is not a valid address");
if (typeof subject !== 'string' || subject.length > 300) return fail(400, 'invalid_input', "'subject' must be a string up to 300 chars");
if (typeof text !== 'string' || !text.trim()) return fail(400, 'invalid_input', "'body' must be a non-empty string");
if (text.length > 10000) return fail(413, 'too_large', "'body' exceeds 10000 characters");
const STEP = 'ticket';
""" + IDEM_JS + """
return [{ json: { ok: true, email, subject, text, idempotencyKey: idem } }];"""
    shape = """const t = $json;
// The policy engine in agente-soporte-hitl decided the route; this flow only reports it.
const needsHuman = t.route !== 'auto_send';
return [{ json: { status: needsHuman ? 202 : 200, body: {
  ticket_id: t.id, state: t.state, route: t.route, reasons: t.route_reasons, required_role: t.required_role,
  next: needsHuman ? 'human_approval' : 'none',
  approve_with: needsHuman ? 'POST /webhook/ticket-decision' : undefined } } }];"""
    upstream = """return [{ json: { status: 502, body: { error: 'upstream_unavailable', message: 'the support service did not answer; the request was retried without creating a second ticket' } } }];"""
    nodes = [
        webhook("Webhook: support-intake", "support-intake", [0, 0]),
        code("Authenticate + validate", validate, [240, 0]),
        if_ok("Request OK?", [480, 0]),
        bridge_call("Bridge: triage ticket", "POST", "/tickets/triage",
                    "={{ JSON.stringify({ email: $json.email, subject: $json.subject, body: $json.text }) }}",
                    [720, -100], idempotent=True),
        code("Shape result", shape, [960, -160]),
        respond("Respond", [1200, 0]),
        code("Shape upstream error", upstream, [960, 60]),
        respond("Respond 502", [1200, 160]),
        stop_and_error("Fail execution (alerts)", "support service unavailable after retries", [1440, 160]),
    ]
    c = conn(("Webhook: support-intake", "Authenticate + validate"), ("Authenticate + validate", "Request OK?"),
             ("Request OK?", "Bridge: triage ticket", 0), ("Request OK?", "Respond", 1),
             ("Bridge: triage ticket", "Shape result", 0), ("Bridge: triage ticket", "Shape upstream error", 1),
             ("Shape result", "Respond"), ("Shape upstream error", "Respond 502"), ("Respond 502", "Fail execution (alerts)"))
    return workflow("wf-support-intake", "02 - Support intake (triage)", nodes, c, tags=["agente-soporte-hitl"])


# -- 03: ticket decision (the human step) -------------------------------------------------------------------------
def ticket_decision():
    validate = AUTH_JS + """const id = body.ticket_id;
if (!Number.isInteger(id) || id < 1) return fail(400, 'invalid_input', "'ticket_id' must be a positive integer");
if (!['approve', 'reject'].includes(body.action)) return fail(400, 'invalid_input', "'action' must be 'approve' or 'reject'");
const out = { action: body.action, reviewer_name: body.reviewer_name, reviewer_role: body.reviewer_role };
if (body.action === 'reject') out.reason = body.reason;
if (body.edited_text !== undefined) out.edited_text = body.edited_text;
// The role is checked by the support service, not here: this flow cannot grant authority it does not have.
const STEP = 'decision-' + id;
""" + IDEM_JS + """
return [{ json: { ok: true, ticketId: id, decision: out, idempotencyKey: idem } }];"""
    shape = """const r = $json;
const ok = r.statusCode === 200;
if (r.statusCode >= 500) return [{ json: { status: 502, body: { error: 'upstream_error', message: 'the support service failed; retry with the same Idempotency-Key' } } }];
if (!ok) return [{ json: { status: r.statusCode, body: r.body } }];
const t = r.body;
return [{ json: { status: 200, body: { ticket_id: t.id, state: t.state,
  result: t.state === 'SENT' ? 'reply sent' : 'closed without sending' } } }];"""
    nodes = [
        webhook("Webhook: ticket-decision", "ticket-decision", [0, 0]),
        code("Authenticate + validate", validate, [240, 0]),
        if_ok("Request OK?", [480, 0]),
        node("Bridge: record decision", "httpRequest", 4.2, {
            "method": "POST", "url": "={{ $env.BRIDGE_URL }}/tickets/{{ $json.ticketId }}/decision",
            "sendHeaders": True,
            "headerParameters": {"parameters": [{"name": "X-API-Key", "value": "={{ $env.BRIDGE_API_KEY }}"},
                                                {"name": "Idempotency-Key", "value": "={{ $json.idempotencyKey }}"}]},
            "sendBody": True, "specifyBody": "json", "jsonBody": "={{ JSON.stringify($json.decision) }}",
            "options": {"timeout": 15000, "response": {"response": {"fullResponse": True, "neverError": True}}}},
            [720, -100]),
        code("Pass the answer on", shape, [960, -100]),
        respond("Respond", [1200, 0]),
    ]
    c = conn(("Webhook: ticket-decision", "Authenticate + validate"), ("Authenticate + validate", "Request OK?"),
             ("Request OK?", "Bridge: record decision", 0), ("Request OK?", "Respond", 1),
             ("Bridge: record decision", "Pass the answer on"), ("Pass the answer on", "Respond"))
    return workflow("wf-ticket-decision", "03 - Ticket decision (human in the loop)", nodes, c,
                    tags=["agente-soporte-hitl", "governance"])


# -- 04: daily report -------------------------------------------------------------------------------------------
def daily_report():
    build = """const m = $('Bridge: metrics').first().json;
const pending = $('Bridge: pending tickets').first().json.items || [];
const queue = $('Bridge: invoice review queue').first().json.items || [];
const pct = (v) => v === null || v === undefined ? 'n/a' : Math.round(v * 100) + '%';
const lines = [
  '*Daily operations report*',
  `Tickets: ${m.tickets} | automated: ${pct(m.automation_rate)} | escalated: ${pct(m.escalation_rate)}`,
  `Human review: approval ${pct(m.approval_rate)}, edits ${pct(m.edit_rate_among_approved)}, rejection ${pct(m.rejection_rate)}`,
  `SLA breaches: ${m.sla_breaches} (${m.open_tickets_past_sla} still open) | oldest pending: ${m.oldest_pending_minutes} min`,
  `Waiting for a person: ${pending.length} ticket(s), ${queue.length} invoice(s)`,
  `Invoices processed: ${JSON.stringify(m.invoices)}`,
];
const alerts = [];
if (m.open_tickets_past_sla > 0) alerts.push(`${m.open_tickets_past_sla} ticket(s) already past SLA`);
if (queue.length >= 10) alerts.push(`invoice review queue has ${queue.length} items`);
return [{ json: { text: lines.join('\\n'), alerts, hasWebhook: Boolean($env.ALERT_WEBHOOK_URL) } }];"""
    nodes = [
        node("Every day 08:00", "scheduleTrigger", 1.2, {"rule": {"interval": [{"field": "cronExpression", "expression": "0 8 * * 1-5"}]}}, [0, 0]),
        node("Run manually", "manualTrigger", 1, {}, [0, 160]),
        bridge_call("Bridge: metrics", "GET", "/metrics", None, [240, 80]),
        bridge_call("Bridge: pending tickets", "GET", "/tickets/pending", None, [480, 80]),
        bridge_call("Bridge: invoice review queue", "GET", "/invoices/review-queue", None, [720, 80]),
        code("Build report", build, [960, 80]),
        if_ok("Alert URL configured?", [1200, 80], "hasWebhook"),
        node("Send report", "httpRequest", 4.2, {
            "method": "POST", "url": "={{ $env.ALERT_WEBHOOK_URL }}", "sendBody": True, "specifyBody": "json",
            "jsonBody": "={{ JSON.stringify({ text: $json.text + ($json.alerts.length ? '\\nALERTS: ' + $json.alerts.join('; ') : '') }) }}",
            "options": {"timeout": 10000}}, [1440, 0], retryOnFail=True, maxTries=3, waitBetweenTries=2000),
    ]
    # The report is read-only: it never changes a ticket or an invoice.
    c = conn(("Every day 08:00", "Bridge: metrics"), ("Run manually", "Bridge: metrics"),
             ("Bridge: metrics", "Bridge: pending tickets"), ("Bridge: pending tickets", "Bridge: invoice review queue"),
             ("Bridge: invoice review queue", "Build report"), ("Build report", "Alert URL configured?"),
             ("Alert URL configured?", "Send report", 0))
    return workflow("wf-daily-report", "04 - Daily report (read-only)", nodes, c, tags=["reporting"])


FILES = {
    "00-error-handler.json": error_handler,
    "01-invoice-intake.json": invoice_intake,
    "02-support-intake.json": support_intake,
    "03-ticket-decision.json": ticket_decision,
    "04-daily-report.json": daily_report,
}


def render() -> dict[str, str]:
    return {name: json.dumps(fn(), indent=2, ensure_ascii=False) + "\n" for name, fn in FILES.items()}


def main(argv: list[str]) -> int:
    rendered = render()
    if "--check" in argv:
        stale = [n for n, text in rendered.items() if not (OUT / n).exists() or (OUT / n).read_text(encoding="utf-8") != text]
        print("out of date: " + ", ".join(stale) if stale else "workflows are up to date")
        return 1 if stale else 0
    OUT.mkdir(exist_ok=True)
    for name, text in rendered.items():
        (OUT / name).write_text(text, encoding="utf-8", newline="\n")
        print("wrote", OUT / name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
