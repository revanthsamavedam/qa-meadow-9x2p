# Preclearance Stub Backend

Runnable stub for the Personal Trading Preclearance take-home. Python 3 stdlib
only — no pip installs, no build step.

## Run

```bash
python3 stub.py --port 8080
```

Creates `preclearance.db` (SQLite) next to `stub.py` on first start and seeds
it if empty. Delete the file to start completely fresh, or use the reset
endpoint below.

## Auth

Every `/preclearance` request needs both headers:

```
X-User-Id: emp-1
X-Role: employee        # employee | compliance | admin
```

Missing or invalid headers → `401`.

## Endpoints

| Endpoint | Notes |
|---|---|
| `POST /preclearance` | Create (201, `PENDING`). Body: `ticker` (1–5 uppercase), `side` (`BUY`/`SELL`), `quantity` (int > 0), `account_type` (`BROKERAGE`/`RETIREMENT`/`SPOUSE`). Invalid → `422` with per-field `errors`. `Idempotency-Key` header: replaying the same key (same user) returns the original request, no duplicate. |
| `GET /preclearance/{id}` | `404` if missing. Employees see only their own (`403` otherwise); compliance/admin see all. |
| `GET /preclearance?status=&ticker=&page=&size=` | Paginated: `{total, page, size, items}`. Defaults `page=1`, `size=20` (max 100). Employees list only their own. |
| `POST /preclearance/{id}/approve` | Compliance/admin only (`403` for employees). No self-approval (`403`, even admin). Restricted tickers `ACME`, `XYZQ` → `422`, can never be approved. Sets `expires_at` to 23:59:59 UTC on the next business day. Non-`PENDING` → `409`. |
| `POST /preclearance/{id}/deny` | Compliance/admin only, no self-denial. Body `reason` required (`422` without). Non-`PENDING` → `409`. |
| `POST /preclearance/{id}/execute` | Owner only (`403` otherwise). `APPROVED → EXECUTED`. Executing `PENDING`/`DENIED`/etc → `409`. Executing after `expires_at` → `409` and status becomes `EXPIRED`. |
| `GET /preclearance/{id}/history` | `{request_id, items}` — every transition in order, with `actor_id`, `actor_role`, `action`, `from_status`, `to_status`, `timestamp`. |

Request/response bodies are JSON. IDs are integers. Timestamps are ISO-8601 UTC
(`2026-12-29T15:00:00Z`).

## Test utilities (not part of the spec)

- `GET /health` → `{"status": "ok"}` — no auth.
- `POST /__reset__` → clears all data and reseeds. No auth. Use it in test
  setup for isolation.
- `X-Test-Now: 2027-01-15T10:00:00Z` header on any request overrides "now"
  for expiry logic, so expiry tests are deterministic — no sleeping, no
  rotting hardcoded dates. Example: approve with `X-Test-Now` on a Friday,
  then execute with `X-Test-Now` the following Wednesday and expect `409` /
  `EXPIRED`.

## Seeded data

Seeded on first start and on every `/__reset__`. Dates are relative to seed
time, so "last 90 days" SQL queries give stable answers whenever you run it.
Seeded requests use ids 1001–1012, executions 2001–2006 — your API-created
requests continue after those. Account for the seed in list/pagination
assertions (or filter by a ticker/user your test created).

Seed highlights, designed for the SQL section:

- `emp-a`: 2 denials within 90 days. `emp-b`: 1 denial within 90 days, 1 at
  95 days (boundary). `emp-e`: 1 denial.
- Request 1005 (`emp-c`, TSLA): executed **after** its `expires_at`.
  Execution 2001 matches it.
- Executions 2004 (no request), 2005 (request 999999, does not exist) and
  2006 (request 1008 still `PENDING`) are orphans — executions with no
  matching approved preclearance.
- Mixed `account_type` values with approved/executed/denied/pending mix for
  approval-rate-by-account-type.

## Schema

The API and SQL sections share one database, `preclearance.db`:

```sql
preclearance_requests(
  id INTEGER PK, owner_id TEXT, ticker TEXT, side TEXT, quantity INTEGER,
  account_type TEXT, status TEXT,          -- PENDING|APPROVED|DENIED|EXECUTED|EXPIRED
  created_at TEXT, updated_at TEXT, expires_at TEXT, executed_at TEXT,
  decided_by TEXT, deny_reason TEXT, idempotency_key TEXT)

executions(
  id INTEGER PK, request_id INTEGER,       -- may be NULL / dangling for orphans
  employee_id TEXT, ticker TEXT, side TEXT, quantity INTEGER, executed_at TEXT)

history(
  id INTEGER PK, request_id INTEGER, actor_id TEXT, actor_role TEXT,
  action TEXT, from_status TEXT, to_status TEXT, detail TEXT, created_at TEXT)
```

Executing via the API also inserts a row into `executions`. Query the file
directly with any SQLite tool, e.g. `sqlite3 preclearance.db "SELECT ..."`,
or from your test code via JDBC (sqlite-jdbc) / H2 in SQLite compatibility —
the file is a plain SQLite database.
