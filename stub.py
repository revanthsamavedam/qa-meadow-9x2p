#!/usr/bin/env python3
"""
Personal Trading Preclearance stub backend.

Stdlib only (http.server + sqlite3 + json). No pip dependencies.

Run:
    python3 stub.py --port 8080

Test utilities (not part of the assignment spec):
    GET  /health     -> {"status": "ok"}
    POST /__reset__  -> clears all data and reseeds the deterministic dataset
    Header X-Test-Now: <ISO-8601 timestamp> overrides "now" for expiry logic,
    e.g. X-Test-Now: 2027-01-15T10:00:00Z
"""
import argparse
import json
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

DB_PATH = Path(__file__).resolve().parent / "preclearance.db"
ROLES = {"employee", "compliance", "admin"}
RESTRICTED = {"ACME", "XYZQ"}
SIDES = {"BUY", "SELL"}
ACCOUNT_TYPES = {"BROKERAGE", "RETIREMENT", "SPOUSE"}
STATUSES = {"PENDING", "APPROVED", "DENIED", "EXECUTED", "EXPIRED"}
WRITE_LOCK = threading.Lock()


def iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def end_of_next_business_day(now):
    """23:59:59 UTC on the next Mon-Fri day after `now`'s date."""
    d = now.date() + timedelta(days=1)
    while d.weekday() >= 5:  # Sat/Sun
        d += timedelta(days=1)
    return datetime(d.year, d.month, d.day, 23, 59, 59, tzinfo=timezone.utc)


def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS preclearance_requests (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id        TEXT NOT NULL,
    ticker          TEXT NOT NULL,
    side            TEXT NOT NULL,
    quantity        INTEGER NOT NULL,
    account_type    TEXT NOT NULL,
    status          TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    expires_at      TEXT,
    executed_at     TEXT,
    decided_by      TEXT,
    deny_reason     TEXT,
    idempotency_key TEXT,
    UNIQUE(owner_id, idempotency_key)
);
CREATE TABLE IF NOT EXISTS history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id  INTEGER NOT NULL,
    actor_id    TEXT NOT NULL,
    actor_role  TEXT NOT NULL,
    action      TEXT NOT NULL,
    from_status TEXT,
    to_status   TEXT NOT NULL,
    detail      TEXT,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS executions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id  INTEGER,
    employee_id TEXT NOT NULL,
    ticker      TEXT NOT NULL,
    side        TEXT NOT NULL,
    quantity    INTEGER NOT NULL,
    executed_at TEXT NOT NULL
);
"""


def seed(conn, now=None):
    """Deterministic seed, dates relative to seed time so the SQL-section
    queries (e.g. 'denied in last 90 days') have stable answers whenever run.
    Only called when preclearance_requests is empty, or after /__reset__."""
    now = now or datetime.now(timezone.utc)
    def days(n):
        return iso(now - timedelta(days=n))
    def in_days(n):
        return iso(now + timedelta(days=n))

    # id, owner, ticker, side, qty, account, status, created_days_ago,
    # expires (iso or None), executed_days_ago or None, decided_by, deny_reason
    requests = [
        (1001, "emp-a", "MSFT", "BUY", 10, "BROKERAGE", "DENIED", 10, None, None, "comp-1", "Restricted window"),
        (1002, "emp-a", "AAPL", "BUY", 5, "BROKERAGE", "DENIED", 20, None, None, "comp-1", "Earnings blackout"),
        (1003, "emp-b", "GOOG", "SELL", 3, "RETIREMENT", "DENIED", 5, None, None, "comp-1", "Insufficient notice"),
        (1004, "emp-b", "AMZN", "BUY", 2, "RETIREMENT", "DENIED", 95, None, None, "comp-1", "Old denial, outside 90 days"),
        (1005, "emp-c", "TSLA", "BUY", 4, "BROKERAGE", "EXECUTED", 4, days(2), 1, "comp-1", None),   # executed AFTER expiry
        (1006, "emp-c", "MSFT", "BUY", 6, "BROKERAGE", "EXECUTED", 3, in_days(1), 2, "comp-1", None),  # executed in time
        (1007, "emp-d", "AAPL", "BUY", 8, "BROKERAGE", "APPROVED", 1, in_days(1), None, "comp-1", None),
        (1008, "emp-d", "GOOG", "BUY", 1, "RETIREMENT", "PENDING", 0, None, None, None, None),
        (1009, "emp-e", "AMZN", "SELL", 7, "SPOUSE", "DENIED", 7, None, None, "comp-1", "Spouse account not disclosed"),
        (1010, "emp-e", "NVDA", "BUY", 12, "SPOUSE", "APPROVED", 1, in_days(1), None, "comp-1", None),
        (1011, "emp-f", "META", "BUY", 9, "RETIREMENT", "EXECUTED", 6, days(3), 4, "comp-1", None),
        (1012, "emp-f", "NFLX", "BUY", 2, "RETIREMENT", "PENDING", 0, None, None, None, None),
    ]
    for (rid, owner, ticker, side, qty, acct, status, created_ago,
         expires, executed_ago, decided_by, deny_reason) in requests:
        conn.execute(
            "INSERT INTO preclearance_requests"
            " (id, owner_id, ticker, side, quantity, account_type, status,"
            "  created_at, updated_at, expires_at, executed_at, decided_by, deny_reason)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, owner, ticker, side, qty, acct, status, days(created_ago),
             days(created_ago), expires,
             days(executed_ago) if executed_ago is not None else None,
             decided_by, deny_reason))
        conn.execute(
            "INSERT INTO history (request_id, actor_id, actor_role, action,"
            " from_status, to_status, detail, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (rid, owner, "employee", "CREATED", None, "PENDING", "seed", days(created_ago)))
        if status != "PENDING":
            conn.execute(
                "INSERT INTO history (request_id, actor_id, actor_role, action,"
                " from_status, to_status, detail, created_at) VALUES (?,?,?,?,?,?,?,?)",
                (rid, decided_by or "comp-1", "compliance",
                 {"DENIED": "DENIED", "APPROVED": "APPROVED", "EXECUTED": "EXECUTED"}[status],
                 "PENDING", status, deny_reason or "seed", days(created_ago)))

    # id, request_id, employee, ticker, side, qty, executed_days_ago
    executions = [
        (2001, 1005, "emp-c", "TSLA", "BUY", 4, 1),   # after expiry of 1005
        (2002, 1006, "emp-c", "MSFT", "BUY", 6, 2),   # in time
        (2003, 1011, "emp-f", "META", "BUY", 9, 4),   # in time
        (2004, None, "emp-x", "ACME", "BUY", 100, 2), # orphan: no preclearance at all
        (2005, 999999, "emp-y", "XYZQ", "SELL", 50, 3),  # orphan: request does not exist
        (2006, 1008, "emp-d", "GOOG", "BUY", 1, 0),   # request still PENDING, never approved
    ]
    for eid, rid, emp, ticker, side, qty, ago in executions:
        conn.execute(
            "INSERT INTO executions (id, request_id, employee_id, ticker, side,"
            " quantity, executed_at) VALUES (?,?,?,?,?,?,?)",
            (eid, rid, emp, ticker, side, qty, days(ago)))
    conn.commit()


def init_db():
    conn = connect()
    conn.executescript(SCHEMA)
    count = conn.execute("SELECT COUNT(*) FROM preclearance_requests").fetchone()[0]
    if count == 0:
        seed(conn)
    conn.commit()
    conn.close()


def request_to_dict(row):
    return {
        "id": row["id"],
        "owner_id": row["owner_id"],
        "employee_id": row["owner_id"],
        "ticker": row["ticker"],
        "side": row["side"],
        "quantity": row["quantity"],
        "account_type": row["account_type"],
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "expires_at": row["expires_at"],
        "executed_at": row["executed_at"],
        "decided_by": row["decided_by"],
        "deny_reason": row["deny_reason"],
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass  # keep test output clean

    # ---------- helpers ----------
    def send_json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            return None  # malformed JSON

    def now(self):
        override = parse_iso(self.headers.get("X-Test-Now"))
        return override or datetime.now(timezone.utc)

    def auth(self):
        """Returns (user_id, role) or sends 401 and returns None."""
        user = self.headers.get("X-User-Id")
        role = self.headers.get("X-Role")
        if not user or not role or role not in ROLES:
            self.send_json(401, {"error": "Missing or invalid X-User-Id / X-Role headers"})
            return None
        return user, role

    def add_history(self, conn, rid, actor, role, action, frm, to, detail=None):
        conn.execute(
            "INSERT INTO history (request_id, actor_id, actor_role, action,"
            " from_status, to_status, detail, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (rid, actor, role, action, frm, to, detail, iso(self.now())))

    def get_request(self, conn, rid):
        return conn.execute(
            "SELECT * FROM preclearance_requests WHERE id = ?", (rid,)).fetchone()

    def visible_or_error(self, row, user, role):
        """404 handled by caller; here employee isolation -> 403."""
        if row is None:
            self.send_json(404, {"error": "Request not found"})
            return False
        if role == "employee" and row["owner_id"] != user:
            self.send_json(403, {"error": "Employees can only access their own requests"})
            return False
        return True

    # ---------- routing ----------
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if path == "/health":
            return self.send_json(200, {"status": "ok"})
        auth = self.auth()
        if not auth:
            return
        user, role = auth
        conn = connect()
        try:
            if path == "/preclearance":
                return self.list_requests(conn, user, role, parse_qs(parsed.query))
            m = re.fullmatch(r"/preclearance/(\d+)", path)
            if m:
                row = self.get_request(conn, int(m.group(1)))
                if self.visible_or_error(row, user, role):
                    return self.send_json(200, request_to_dict(row))
                return
            m = re.fullmatch(r"/preclearance/(\d+)/history", path)
            if m:
                rid = int(m.group(1))
                row = self.get_request(conn, rid)
                if not self.visible_or_error(row, user, role):
                    return
                rows = conn.execute(
                    "SELECT * FROM history WHERE request_id = ? ORDER BY id ASC",
                    (rid,)).fetchall()
                items = [{
                    "id": r["id"], "request_id": r["request_id"],
                    "actor_id": r["actor_id"], "actor_role": r["actor_role"],
                    "action": r["action"], "from_status": r["from_status"],
                    "to_status": r["to_status"], "detail": r["detail"],
                    "timestamp": r["created_at"], "created_at": r["created_at"],
                } for r in rows]
                return self.send_json(200, {"request_id": rid, "items": items})
            return self.send_json(404, {"error": "Not found"})
        finally:
            conn.close()

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if path == "/__reset__":
            self.read_body()
            with WRITE_LOCK:
                conn = connect()
                try:
                    conn.executescript(
                        "DELETE FROM executions; DELETE FROM history;"
                        "DELETE FROM preclearance_requests;"
                        "DELETE FROM sqlite_sequence WHERE name IN"
                        " ('preclearance_requests','history','executions');")
                    seed(conn)
                    conn.commit()
                finally:
                    conn.close()
            return self.send_json(200, {"status": "reset"})
        auth = self.auth()
        if not auth:
            return
        user, role = auth
        body = self.read_body()
        if body is None:
            return self.send_json(422, {"errors": {"body": "Malformed JSON"}})
        conn = connect()
        try:
            with WRITE_LOCK:
                if path == "/preclearance":
                    return self.create_request(conn, user, role, body)
                m = re.fullmatch(r"/preclearance/(\d+)/(approve|deny|execute)", path)
                if m:
                    rid, action = int(m.group(1)), m.group(2)
                    if action == "approve":
                        return self.approve(conn, user, role, rid)
                    if action == "deny":
                        return self.deny(conn, user, role, rid, body)
                    return self.execute(conn, user, role, rid)
            return self.send_json(404, {"error": "Not found"})
        finally:
            conn.close()

    # ---------- endpoints ----------
    def list_requests(self, conn, user, role, query):
        errors = {}
        status = query.get("status", [None])[0]
        ticker = query.get("ticker", [None])[0]
        try:
            page = int(query.get("page", ["1"])[0])
            size = int(query.get("size", ["20"])[0])
            if page < 1:
                errors["page"] = "page must be >= 1"
            if size < 1:
                errors["size"] = "size must be >= 1"
        except ValueError:
            errors["page"] = "page and size must be integers"
            page, size = 1, 20
        if status and status not in STATUSES:
            errors["status"] = f"status must be one of {sorted(STATUSES)}"
        if errors:
            return self.send_json(422, {"errors": errors})
        size = min(size, 100)

        where, params = [], []
        if role == "employee":
            where.append("owner_id = ?"); params.append(user)
        if status:
            where.append("status = ?"); params.append(status)
        if ticker:
            where.append("ticker = ?"); params.append(ticker)
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        total = conn.execute(
            f"SELECT COUNT(*) FROM preclearance_requests{clause}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM preclearance_requests{clause} ORDER BY id ASC LIMIT ? OFFSET ?",
            params + [size, (page - 1) * size]).fetchall()
        return self.send_json(200, {
            "total": total, "page": page, "size": size,
            "items": [request_to_dict(r) for r in rows],
        })

    def create_request(self, conn, user, role, body):
        idem = self.headers.get("Idempotency-Key")
        if idem:
            existing = conn.execute(
                "SELECT * FROM preclearance_requests"
                " WHERE owner_id = ? AND idempotency_key = ?", (user, idem)).fetchone()
            if existing:
                return self.send_json(201, request_to_dict(existing))

        errors = {}
        ticker = body.get("ticker")
        if not isinstance(ticker, str) or not re.fullmatch(r"[A-Z]{1,5}", ticker or ""):
            errors["ticker"] = "ticker is required, 1-5 uppercase letters"
        side = body.get("side")
        if side not in SIDES:
            errors["side"] = "side must be one of BUY, SELL"
        quantity = body.get("quantity")
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            errors["quantity"] = "quantity is required, integer > 0"
        account_type = body.get("account_type")
        if account_type not in ACCOUNT_TYPES:
            errors["account_type"] = "account_type must be one of BROKERAGE, RETIREMENT, SPOUSE"
        if errors:
            return self.send_json(422, {"errors": errors})

        now = iso(self.now())
        cur = conn.execute(
            "INSERT INTO preclearance_requests"
            " (owner_id, ticker, side, quantity, account_type, status,"
            "  created_at, updated_at, idempotency_key) VALUES (?,?,?,?,?,?,?,?,?)",
            (user, ticker, side, quantity, account_type, "PENDING", now, now, idem))
        rid = cur.lastrowid
        self.add_history(conn, rid, user, role, "CREATED", None, "PENDING")
        conn.commit()
        return self.send_json(201, request_to_dict(self.get_request(conn, rid)))

    def _decide_common(self, conn, user, role, rid):
        """Role + existence + self-decision checks. Returns row or None (error sent)."""
        if role == "employee":
            self.send_json(403, {"error": "Only compliance or admin can approve/deny"})
            return None
        row = self.get_request(conn, rid)
        if row is None:
            self.send_json(404, {"error": "Request not found"})
            return None
        if row["owner_id"] == user:
            self.send_json(403, {"error": "No self-approval or self-denial"})
            return None
        return row

    def approve(self, conn, user, role, rid):
        row = self._decide_common(conn, user, role, rid)
        if row is None:
            return
        if row["status"] != "PENDING":
            return self.send_json(409, {"error": f"Cannot approve a {row['status']} request"})
        if row["ticker"] in RESTRICTED:
            return self.send_json(422, {"errors": {
                "ticker": f"{row['ticker']} is on the restricted list and can never be approved"}})
        expires = iso(end_of_next_business_day(self.now()))
        conn.execute(
            "UPDATE preclearance_requests SET status='APPROVED', expires_at=?,"
            " decided_by=?, updated_at=? WHERE id=?",
            (expires, user, iso(self.now()), rid))
        self.add_history(conn, rid, user, role, "APPROVED", "PENDING", "APPROVED")
        conn.commit()
        return self.send_json(200, request_to_dict(self.get_request(conn, rid)))

    def deny(self, conn, user, role, rid, body):
        row = self._decide_common(conn, user, role, rid)
        if row is None:
            return
        if row["status"] != "PENDING":
            return self.send_json(409, {"error": f"Cannot deny a {row['status']} request"})
        reason = body.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            return self.send_json(422, {"errors": {"reason": "reason is required"}})
        conn.execute(
            "UPDATE preclearance_requests SET status='DENIED', deny_reason=?,"
            " decided_by=?, updated_at=? WHERE id=?",
            (reason, user, iso(self.now()), rid))
        self.add_history(conn, rid, user, role, "DENIED", "PENDING", "DENIED", reason)
        conn.commit()
        return self.send_json(200, request_to_dict(self.get_request(conn, rid)))

    def execute(self, conn, user, role, rid):
        row = self.get_request(conn, rid)
        if row is None:
            return self.send_json(404, {"error": "Request not found"})
        if row["owner_id"] != user:
            return self.send_json(403, {"error": "Only the owner can execute"})
        if row["status"] != "APPROVED":
            return self.send_json(409, {"error": f"Cannot execute a {row['status']} request"})
        now = self.now()
        if row["expires_at"] and now > parse_iso(row["expires_at"]):
            conn.execute(
                "UPDATE preclearance_requests SET status='EXPIRED', updated_at=? WHERE id=?",
                (iso(now), rid))
            self.add_history(conn, rid, user, role, "EXPIRED", "APPROVED", "EXPIRED",
                             "Execution attempted after expires_at")
            conn.commit()
            return self.send_json(409, {"error": "Approval has expired",
                                        "status": "EXPIRED"})
        conn.execute(
            "UPDATE preclearance_requests SET status='EXECUTED', executed_at=?,"
            " updated_at=? WHERE id=?", (iso(now), iso(now), rid))
        conn.execute(
            "INSERT INTO executions (request_id, employee_id, ticker, side, quantity,"
            " executed_at) VALUES (?,?,?,?,?,?)",
            (rid, user, row["ticker"], row["side"], row["quantity"], iso(now)))
        self.add_history(conn, rid, user, role, "EXECUTED", "APPROVED", "EXECUTED")
        conn.commit()
        return self.send_json(200, request_to_dict(self.get_request(conn, rid)))


def main():
    parser = argparse.ArgumentParser(description="Preclearance stub backend")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    init_db()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Preclearance stub on http://{args.host}:{args.port}  db={DB_PATH}")
    print("Health: GET /health   Reset+reseed: POST /__reset__")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
