"""End-to-end test against the REAL stack (n8n + bridge in Docker). Standard library only.

    docker compose up -d --build      # needs .env (see .env.example) with ALERT_WEBHOOK_URL pointing to this listener:
    ALERT_WEBHOOK_URL=http://host.docker.internal:8099/alert
    python tests/e2e.py [--chaos]

--chaos also stops the bridge to prove the 502 + retry + alert path, then starts it again.
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = "http://127.0.0.1:5678/webhook"
INVOICES = ROOT.parent / "facturas-chile" / "data" / "synthetic"
LEGAL = "Si no me responden hoy iré con mi abogado y haré una demanda"
alerts: list[str] = []
failures: list[str] = []


def env() -> dict:
    return dict(line.strip().split("=", 1) for line in (ROOT / ".env").read_text().splitlines() if "=" in line and not line.startswith("#"))


class Listener(BaseHTTPRequestHandler):
    def do_POST(self):
        alerts.append(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("utf-8"))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *a):
        pass


def post(path: str, body, key: str | None, extra: dict | None = None):
    headers = {"Content-Type": "application/json", **(extra or {})}
    if key:
        headers["X-API-Key"] = key
    req = urllib.request.Request(f"{BASE}/{path}", json.dumps(body).encode(), headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, (json.loads(raw) if raw else {})


def check(name: str, cond: bool, detail=""):
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else f"  -> {detail}"))
    if not cond:
        failures.append(name)


def compose(*args) -> str:
    return subprocess.run(["docker", "compose", *args], cwd=ROOT, capture_output=True, text=True, timeout=300).stdout


def wait_for_alert(fragment: str, seconds: int = 30) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if any(fragment in a for a in alerts):
            return True
        time.sleep(1)
    return False


def main() -> int:
    key = env()["INTAKE_API_KEY"]
    srv = HTTPServer(("0.0.0.0", 8099), Listener)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    text = (INVOICES / "001_clean.txt").read_text(encoding="utf-8")
    text2 = (INVOICES / "002_clean.txt").read_text(encoding="utf-8")

    # --- security -------------------------------------------------------------------------------------
    check("invoice: no key -> 401", post("invoice-intake", {"text": text}, None)[0] == 401)
    check("invoice: wrong key -> 401", post("invoice-intake", {"text": text}, "x" * 24)[0] == 401)
    check("support: no key -> 401", post("support-intake", {"email": "a@b.cl", "body": "hola"}, None)[0] == 401)
    check("decision: no key -> 401", post("ticket-decision", {"ticket_id": 1, "action": "approve"}, None)[0] == 401)

    # --- invoices -------------------------------------------------------------------------------------
    s, b = post("invoice-intake", {"text": text, "source": "001_clean.txt"}, key)
    check("invoice: clean -> 200 auto_approved", s == 200 and b.get("decision") == "auto_approved", (s, b))
    s, b = post("invoice-intake", {"text": text, "source": "again"}, key)
    check("invoice: same invoice later -> 202 needs_review (duplicate)", s == 202 and b.get("next") == "human_review", (s, b))
    h = {"Idempotency-Key": "client-retry-0001"}
    first = post("invoice-intake", {"text": text2, "source": "002"}, key, h)
    again = post("invoice-intake", {"text": text2, "source": "002"}, key, h)
    check("invoice: client retry with Idempotency-Key is not a duplicate",
          first[0] == again[0] == 200 and again[1].get("decision") == "auto_approved", (first, again))
    check("invoice: empty text -> 400", post("invoice-intake", {"text": " "}, key)[0] == 400)
    check("invoice: wrong type -> 400", post("invoice-intake", {"text": 5}, key)[0] == 400)
    check("invoice: garbage text -> 202 human review", post("invoice-intake", {"text": "esto no es una factura"}, key)[0] == 202)

    # --- support + human in the loop --------------------------------------------------------------------
    s, faq = post("support-intake", {"email": "ana.rojas@example.cl", "subject": "Horario", "body": "¿Cuál es el horario de atención?"}, key)
    check("support: FAQ answered without a human or asks approval", s in (200, 202) and "ticket_id" in faq, (s, faq))
    s, t = post("support-intake", {"email": "ana.rojas@example.cl", "subject": "Reclamo", "body": LEGAL}, key)
    check("support: legal threat -> 202 escalate", s == 202 and t.get("route") == "escalate", (s, t))
    check("support: bad email -> 400", post("support-intake", {"email": "nope", "body": "x"}, key)[0] == 400)
    tid = t.get("ticket_id")
    agent = {"ticket_id": tid, "action": "approve", "reviewer_name": "Marta", "reviewer_role": "agent"}
    s, b = post("ticket-decision", agent, key)
    check("decision: an agent cannot approve an escalated ticket -> 403", s == 403, (s, b))
    sup = {**agent, "reviewer_name": "Pablo", "reviewer_role": "supervisor"}
    s, b = post("ticket-decision", sup, key)
    check("decision: a supervisor can -> 200 reply sent", s == 200 and b.get("state") == "SENT", (s, b))
    s, b = post("ticket-decision", sup, key)
    check("decision: deciding twice -> 409", s == 409, (s, b))
    check("decision: unknown ticket -> 404", post("ticket-decision", {**sup, "ticket_id": 99999}, key)[0] == 404)
    check("decision: bad ticket_id -> 400", post("ticket-decision", {**sup, "ticket_id": "1; DROP"}, key)[0] == 400)

    # --- report -------------------------------------------------------------------------------------------
    alerts.clear()
    out = compose("exec", "-T", "-e", "N8N_RUNNERS_BROKER_PORT=5680", "n8n", "n8n", "execute", "--id=wf-daily-report")
    check("report: runs and posts to the alert URL", wait_for_alert("Daily operations report", 20), out[-300:])

    # --- chaos: the service behind the flow is down -----------------------------------------------------------
    if "--chaos" in sys.argv:
        alerts.clear()
        compose("stop", "bridge")
        started = time.time()
        s, b = post("invoice-intake", {"text": text, "source": "chaos"}, key)
        check("chaos: bridge down -> 502 (not a hang, not a 500 page)", s == 502 and b.get("error") == "upstream_unavailable", (s, b))
        check("chaos: it retried before giving up (>= 4 s)", time.time() - started >= 4, time.time() - started)
        check("chaos: the error workflow alerted a person (no payload in the alert)",
              wait_for_alert("01 - Invoice intake") and not any("Comercial" in a for a in alerts), alerts)
        compose("start", "bridge")
        for _ in range(30):
            if '"status": "ok"' in subprocess.run(["curl", "-s", "http://127.0.0.1:8088/healthz"], capture_output=True, text=True).stdout.replace('":"', '": "'):
                break
            time.sleep(1)
        s, b = post("invoice-intake", {"text": text2, "source": "recovered"}, key)
        check("chaos: after recovery the flow works again", s in (200, 202), (s, b))

    print(f"\n{'ALL PASSED' if not failures else str(len(failures)) + ' FAILED: ' + ', '.join(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
