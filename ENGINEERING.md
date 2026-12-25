# FlakeLedger engineering — hosted MVP

## Architecture (built, local)
- `flakeledger.py` + `action.yml`: open-source client in customer CI.
  Parses JUnit XML, ranks flaky tests, emits quarantine JSON. No network
  required for the free local report.
- `server.py`: dependency-free Python stdlib `ThreadingHTTPServer` +
  SQLite. No packages to install, no external calls.
  - `GET /health` → `{"status":"ok"}`
  - `POST /ingest` → strict-schema JSON test-run results; idempotent on
    `(repo, run_id)` so CI retries never double-count.
  - `GET /report/<owner>/<name>` → HTML ranked flaky tests + waste
    estimate; `?format=json` for machines/PR comments.
- Waste model (labelled estimate everywhere): 1 rerun per flaky failure,
  test time only, $0.006/min default. Excludes queue/setup; real job
  duration ingestion is a next step.
- Run: `PORT=8765 python3 server.py` (env: `HOST`, `PORT`,
  `FLAKELEDGER_DB`, optional `FLAKELEDGER_INGEST_TOKEN`).

## Security / trust
- Strict allow-list schema: unknown fields rejected, so source code, logs
  or stack traces cannot be stored even if a client sends them.
- Payload limits: 1 MB body, 10,000 tests/run, 512-char test ids,
  status enum, seconds bounded; JSON content-type required.
- Optional shared ingest token (`X-FlakeLedger-Token`); per-repo tokens
  + GitHub OIDC verification are the production replacement.
- HTML output escaped; `nosniff`; server logs never include payloads.
- Binds localhost by default. Production needs TLS reverse proxy, rate
  limiting, backups, and a privacy page before any real customer data.

## Tests (proof)
`python3 -m unittest discover -s tests -v` → 5 tests OK (synthetic data
only): health, ingest + ranked report (flaky 4/10, 4.0 wasted min,
quarantine flagged), idempotent duplicate, source-code field rejection,
validation/404s. CLI regression on synthetic examples still passes.

## Next steps
1. Action posts to `/ingest` (opt-in, payload preview first); PR comment
   from report JSON.
2. Per-repo auth via GitHub OIDC; public waste-report pages for public
   repos (SEO surface); private repos behind login.
3. Job-level duration + rerun detection from run metadata for a tighter
   waste estimate; quarantine expiry/owner fields.
4. Deploy: single small VM/container + TLS + SQLite backups is enough
   until ~1k teams; then Postgres. Checkout needs founder payout/KYC.
