"""Bridge logic: a small, dependency-free HTTP API in front of two existing repositories.

    facturas-chile      (LLM/regex extracts, code validates, a human decides on doubt)
    agente-soporte-hitl (triage with a policy engine and human approval)

n8n calls this API; all business rules stay in the two repositories. The bridge only adds what an
integration layer must add: authentication, input limits, idempotency (so that an n8n retry does not
create a second ticket or flag a duplicate invoice), and safe error codes.

`Bridge.handle()` is a pure function of (method, path, headers, body) so it is tested without sockets.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sqlite3
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

MAX_BODY_BYTES = 256 * 1024
MAX_INVOICE_CHARS = 20_000
MAX_TICKET_CHARS = 10_000
MIN_KEY_LENGTH = 16
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}$")
IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")


class ConfigError(RuntimeError):
    pass


@dataclass
class Settings:
    api_key: str
    data_dir: Path
    facturas_path: Path
    soporte_path: Path
    extractor: str = "regex"
    classifier: str = "rules"
    drafter: str = "template"
    today: date | None = None

    @classmethod
    def from_env(cls, env=os.environ) -> "Settings":
        here = Path(__file__).resolve().parent.parent
        key = env.get("BRIDGE_API_KEY", "")
        if len(key) < MIN_KEY_LENGTH:
            raise ConfigError(f"BRIDGE_API_KEY is required and must have at least {MIN_KEY_LENGTH} characters")
        today = env.get("BRIDGE_TODAY")
        return cls(
            api_key=key,
            data_dir=Path(env.get("BRIDGE_DATA_DIR", here / "data")),
            facturas_path=Path(env.get("FACTURAS_PATH", here.parent / "facturas-chile")),
            soporte_path=Path(env.get("SOPORTE_PATH", here.parent / "agente-soporte-hitl")),
            extractor=env.get("FACTURAS_EXTRACTOR", "regex"),
            classifier=env.get("SOPORTE_CLASSIFIER", "rules"),
            drafter=env.get("SOPORTE_DRAFTER", "template"),
            today=date.fromisoformat(today) if today else None,
        )


class HttpError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _require_str(data: dict, name: str, max_len: int, *, allow_empty: bool = False) -> str:
    v = data.get(name)
    if not isinstance(v, str):
        raise HttpError(400, "invalid_input", f"'{name}' must be a string")
    if not allow_empty and not v.strip():
        raise HttpError(400, "invalid_input", f"'{name}' must not be empty")
    if len(v) > max_len:
        raise HttpError(413, "too_large", f"'{name}' exceeds {max_len} characters")
    return v


class Bridge:
    def __init__(self, settings: Settings):
        self.s = settings
        self._load_repositories()
        self.s.data_dir.mkdir(parents=True, exist_ok=True)
        from facturas.extractors import make_extractor
        from facturas.pipeline import Processor
        from facturas.store import Store as InvoiceStore
        from soporte.classifier import make_classifier
        from soporte.clock import SystemClock
        from soporte.config import ROOT as SOPORTE_ROOT, load_policy
        from soporte.context import JsonDirectory
        from soporte.desk import Desk
        from soporte.drafter import make_drafter
        from soporte.pipeline import Pipeline
        from soporte.store import Store as TicketStore

        self.processor = Processor(make_extractor(settings.extractor),
                                   InvoiceStore(str(settings.data_dir / "invoices.db")), today=settings.today)
        self.clock = SystemClock()
        self.tickets = TicketStore(str(settings.data_dir / "tickets.db"))
        self.pipeline = Pipeline(JsonDirectory(SOPORTE_ROOT / "data" / "customers.json"), self.tickets,
                                 make_classifier(settings.classifier), make_drafter(settings.drafter),
                                 load_policy(), self.clock)
        self.desk = Desk(self.tickets, self.clock)
        self._invoice_db = self.processor.store.db
        self.idem = sqlite3.connect(str(settings.data_dir / "idempotency.db"))
        self.idem.execute("CREATE TABLE IF NOT EXISTS idem (key TEXT PRIMARY KEY, request_hash TEXT NOT NULL,"
                          " status INTEGER NOT NULL, response TEXT NOT NULL, created_at TEXT NOT NULL)")
        self.idem.commit()

    def close(self) -> None:
        for conn in (self._invoice_db, self.tickets.db, self.idem):
            conn.close()

    def _load_repositories(self) -> None:
        for p in (self.s.facturas_path, self.s.soporte_path):
            if not (p.is_dir()):
                raise ConfigError(f"repository not found: {p} (set FACTURAS_PATH / SOPORTE_PATH)")
            if str(p) not in sys.path:
                sys.path.insert(0, str(p))

    # -- routing -----------------------------------------------------------------------------
    def handle(self, method: str, path: str, headers: dict, body: bytes) -> tuple[int, dict]:
        headers = {k.lower(): v for k, v in headers.items()}
        try:
            path = path.split("?", 1)[0].rstrip("/") or "/"
            if method == "GET" and path == "/healthz":
                return 200, {"status": "ok"}  # the only unauthenticated route; reveals nothing
            self._authenticate(headers)
            if method == "POST" and path == "/invoices/process":
                return self._idempotent(headers, body, self._process_invoice)
            if method == "GET" and path == "/invoices/review-queue":
                return 200, {"items": self.processor.store.review_queue()}
            if method == "POST" and path == "/tickets/triage":
                return self._idempotent(headers, body, self._triage)
            if method == "GET" and path == "/tickets/pending":
                return 200, {"items": [self._ticket_view(t) for t in self.tickets.all()
                                       if t["state"] in ("PENDING_APPROVAL", "ESCALATED")]}
            m = re.fullmatch(r"/tickets/(\d{1,9})/decision", path)
            if method == "POST" and m:
                tid = int(m.group(1))
                return self._idempotent(headers, body, lambda data: self._decide(tid, data), scope=f"decision:{tid}")
            if method == "GET" and path == "/metrics":
                return 200, self._metrics()
            raise HttpError(404, "not_found", "no such route")
        except HttpError as e:
            return e.status, {"error": e.code, "message": e.message}
        except Exception as e:  # never leak internals; the type name is enough to debug with the logs
            print(f"bridge: unexpected {type(e).__name__}", file=sys.stderr)
            return 500, {"error": "internal_error", "message": "unexpected error"}

    def _authenticate(self, headers: dict) -> None:
        given = headers.get("x-api-key", "")
        if not hmac.compare_digest(given.encode(), self.s.api_key.encode()):
            raise HttpError(401, "unauthorized", "missing or invalid X-API-Key")

    # -- idempotency ---------------------------------------------------------------------------
    def _parse(self, body: bytes) -> dict:
        if len(body) > MAX_BODY_BYTES:
            raise HttpError(413, "too_large", "request body too large")
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise HttpError(400, "invalid_json", "body must be UTF-8 JSON")
        if not isinstance(data, dict):
            raise HttpError(400, "invalid_json", "body must be a JSON object")
        return data

    def _idempotent(self, headers: dict, body: bytes, fn, scope: str = "") -> tuple[int, dict]:
        data = self._parse(body)
        key = headers.get("idempotency-key")
        if key is None:
            return fn(data)
        if not IDEMPOTENCY_RE.match(key):
            raise HttpError(400, "invalid_idempotency_key", "Idempotency-Key must be 8-128 chars of [A-Za-z0-9._:-]")
        key = f"{scope}|{key}"
        req_hash = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        row = self.idem.execute("SELECT request_hash, status, response FROM idem WHERE key=?", (key,)).fetchone()
        if row:
            if row[0] != req_hash:
                raise HttpError(422, "idempotency_conflict", "this Idempotency-Key was used with a different request")
            return row[1], {**json.loads(row[2]), "idempotent_replay": True}
        status, resp = fn(data)
        if status < 500:  # failures of the server itself are retryable, so they are not remembered
            self.idem.execute("INSERT INTO idem VALUES (?,?,?,?,?)",
                              (key, req_hash, status, json.dumps(resp), datetime.now().isoformat(timespec="seconds")))
            self.idem.commit()
        return status, resp

    # -- operations ----------------------------------------------------------------------------
    def _process_invoice(self, data: dict) -> tuple[int, dict]:
        text = _require_str(data, "text", MAX_INVOICE_CHARS)
        source = _require_str(data, "source", 200) if "source" in data else "n8n"
        r = self.processor.process(text, source=source)
        return 200, {"decision": r.decision, "codes": r.codes, "source": r.source,
                     "invoice": r.invoice.to_dict(), "issues": [i.to_dict() for i in r.issues]}

    def _triage(self, data: dict) -> tuple[int, dict]:
        email = _require_str(data, "email", 320)
        if not EMAIL_RE.match(email):
            raise HttpError(400, "invalid_input", "'email' is not a valid address")
        subject = _require_str(data, "subject", 300, allow_empty=True) if "subject" in data else ""
        body = _require_str(data, "body", MAX_TICKET_CHARS)
        tid = self.pipeline.handle(email, subject, body)
        return 200, self._ticket_view(self.tickets.get(tid))

    def _decide(self, tid: int, data: dict) -> tuple[int, dict]:
        from soporte.desk import Reviewer
        from soporte.models import InvalidTransition
        action = data.get("action")
        if action not in ("approve", "reject"):
            raise HttpError(400, "invalid_input", "'action' must be 'approve' or 'reject'")
        name = _require_str(data, "reviewer_name", 80)
        try:
            reviewer = Reviewer(name, str(data.get("reviewer_role")))
            if action == "approve":
                edited = data.get("edited_text")
                if edited is not None:
                    edited = _require_str(data, "edited_text", MAX_TICKET_CHARS)
                self.desk.approve(tid, reviewer, edited_text=edited)
            else:
                self.desk.reject(tid, reviewer, _require_str(data, "reason", 500))
        except KeyError:
            raise HttpError(404, "not_found", f"ticket {tid} not found")
        except PermissionError as e:
            raise HttpError(403, "forbidden", str(e))
        except InvalidTransition as e:
            raise HttpError(409, "invalid_state", str(e))
        except ValueError as e:
            raise HttpError(400, "invalid_input", str(e))
        return 200, self._ticket_view(self.tickets.get(tid))

    def _metrics(self) -> dict:
        from soporte.metrics import compute
        m = compute(self.tickets, self.pipeline.policy, self.clock.now())
        m["invoices"] = self.processor.store.counts()
        m["invoice_review_queue"] = len(self.processor.store.review_queue())
        return m

    @staticmethod
    def _ticket_view(t: dict) -> dict:
        keys = ("id", "state", "intent", "urgency", "sentiment", "confidence", "route", "route_reasons",
                "required_role", "flags", "draft", "customer_email", "subject", "received_at")
        return {k: t.get(k) for k in keys}
