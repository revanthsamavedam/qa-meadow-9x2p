# Take-Home: Senior QA Automation Engineer — Kundan

**Timebox:** 5 hours max. Stop at 5 hours and note what you would do next — judgment over completeness.
**Due:** 3 days from receipt.
**Stack:** Java + JUnit 5 (or TestNG) + Selenium WebDriver **or Playwright for Java** — your choice of UI tool, justify it in the README. Maven or Gradle build.
**AI tools:** Allowed. Disclose what you used and what you verified yourself.
**Deliverable:** GitHub repo (or zip) with README. `mvn test` (or `./gradlew test`) runs everything; setup under 5 minutes on a clean machine with only JDK 17+ installed.

---

## The system: Personal Trading Preclearance

You are the first automation engineer for an employee personal-trading preclearance system at an asset manager. Employees must get approval before trading securities for their own accounts. A stub backend implementing the spec below is **provided with this assignment** (`stub.py`, Python standard library + SQLite, no installs needed). Run it with `python3 stub.py --port 8080` and point your tests at `http://localhost:8080`. Do not modify the stub — write your suite **against the spec below**. In the follow-up interview we may run your suite against a mutated backend; your tests should catch spec violations. The stub README documents test helpers (`POST /__reset__` for isolation, and where relevant an `X-Test-Now` header for deterministic time).

Auth via headers on every request: `X-User-Id: <id>` and `X-Role: employee | compliance | admin`. Missing headers → `401`.

A small restricted list is seeded in the stub: tickers `ACME`, `XYZQ` are restricted and can never be approved.

| Endpoint | Rule |
|---|---|
| `POST /preclearance` | Employee/compliance/admin. Body: `ticker` (required, 1–5 uppercase letters), `side` (one of `BUY`, `SELL`), `quantity` (required, integer > 0), `account_type` (one of `BROKERAGE`, `RETIREMENT`, `SPOUSE`). Invalid → `422` with per-field errors. Creates request in `PENDING`. Supports `Idempotency-Key`: replay returns the original request, no duplicate. |
| `GET /preclearance/{id}` | `404` if not found. Response includes `status`, `expires_at` when approved. |
| `GET /preclearance?status=&ticker=&page=&size=` | Filter by status and/or ticker; paginated with `total`, `page`, `size`, `items`. Employees see only their own requests; compliance/admin see all. |
| `POST /preclearance/{id}/approve` | Compliance/admin only. **No self-approval** (`403`), even for admins. Approving a restricted ticker (`ACME`, `XYZQ`) → `422`. `PENDING → APPROVED`, sets `expires_at` to end of the next business day. |
| `POST /preclearance/{id}/deny` | Compliance/admin only, no self-denial. Body `reason` required (`422` without it). `PENDING → DENIED`. |
| `POST /preclearance/{id}/execute` | Owner only. `APPROVED → EXECUTED`, only before `expires_at`; executing after expiry → `409` and status becomes `EXPIRED`. Executing a `PENDING` or `DENIED` request → `409`. |
| `GET /preclearance/{id}/history` | Audit trail of every transition, in order, with actor and timestamp. |

Wrong role → `403`. Any invalid state transition → `409`.

### Role matrix

| Action | employee | compliance | admin | No headers |
|---|---|---|---|---|
| Create preclearance request | Yes | Yes | Yes | 401 |
| View own request / history | Yes | Yes | Yes | 401 |
| View another employee's request | No (403 or not listed) | Yes | Yes | 401 |
| List requests | Own only | All | All | 401 |
| Approve | No (403) | Yes, unless own | Yes, unless own | 401 |
| Approve own request | No (403) | No (403) | No (403) | 401 |
| Approve restricted ticker | No (403) | No (422) | No (422) | 401 |
| Deny | No (403) | Yes, unless own | Yes, unless own | 401 |
| Execute | Owner only | Owner only | Owner only | 401 |

Segregation of duties: nobody approves or denies their own request, regardless of role. Every cell of this matrix should be covered by at least one test.

### What to build

**1. API test suite (core — most of your time)**
Happy paths (request → approve → execute; request → deny), plus the risks: role matrix, self-approval, restricted-list blocking, expiry behavior, employee visibility isolation (employee A cannot see employee B's requests), validation, idempotency replay, pagination/filtering, audit-history correctness. Assert on bodies and resulting state, not just status codes. Expiry tests must be deterministic — explain in the README how you control time instead of sleeping or hardcoding dates that rot.

**2. UI tests — Selenium or Playwright (exactly 3)**
Against https://www.saucedemo.com: (a) login + add to cart + checkout happy path, (b) locked-out user error, (c) one of your choice showing good judgment.
- Page Object Model; no raw locators in tests.
- No hard sleeps. Selenium: explicit waits only (`WebDriverWait` + expected conditions), no mixing implicit and explicit waits. Playwright: rely on auto-waiting, no `wait_for_timeout` as a synchronization strategy. Explain your wait strategy in the README.
- Fresh browser/driver per test via setup/teardown (`@BeforeEach`/`@AfterEach` or TestNG equivalent), guaranteed teardown, headless by default. Playwright: fresh browser context per test.
- No hardcoded driver/browser paths (Selenium Manager, Playwright browser install, or equivalent).
- Screenshot on failure attached to the report. Playwright: trace on failure as well.
- Stable locators (`id`/`data-test`) over brittle XPath; justify any XPath.

**3. Framework quality**
- Parallel-safe (JUnit 5 parallel execution or TestNG parallel), any order, passes 3 runs in a row.
- Builders/factories for test data; no shared mutable state.
- Config from environment, not hardcoded.
- HTML report (Allure or ExtentReports) plus JUnit XML; request/response logging on API failure (RestAssured or equivalent).
- GitHub Actions: JDK setup, headless run, artifacts (screenshots, reports) on failure.
- No blind retries; document any retry and how real failures still surface.

**4. SQL + data structures (small, in-repo)**
- SQL: use the stub's SQLite database (seeded for you; schema in the stub README) — or seed your own local H2/SQLite copy of the `preclearance_requests` + `executions` table (schema and seed data in your repo, created by the test run). Write queries, each verified by an automated test asserting the result set: (a) employees with 2+ denied requests in 90 days, (b) approved requests executed after expiry, (c) executions with no matching approved preclearance (orphans — the compliance nightmare), (d) approval rate by account_type. No `SELECT *` in final queries; explain any join choice in a comment.
- Data structures: implement `RestrictedListChecker` — given a restricted ticker set and a stream of requests, flag every request on the restricted list, O(1) lookup per request. Unit tests must cover empty restricted list, duplicate tickers in input, and case sensitivity. State the time/space complexity in the README.

**5. Written section (README, max 1 page)**
- Test strategy by layer, and what you deliberately did **not** automate.
- Top 5 risks in a preclearance system and how your suite covers each.
- Selenium vs Playwright: where each wins, what would make you migrate.
- Scaling to 1,000 tests / 10 teams: flakes, ownership, run time, Grid strategy.
- Complexity of your data-structure implementation, and where that pattern shows up in a real test framework.
- 5 more hours: what next. AI tools used and how you verified output.

## How we evaluate
Test design and risk coverage, assertion strength, framework architecture, reliability (multiple parallel runs), API depth, UI craft (waits, locators, browser/driver management), CI/reporting, written trade-offs. Smaller and strong beats large and shallow.
