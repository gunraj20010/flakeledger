#!/usr/bin/env python3
"""FlakeLedger hosted ingest + dashboard MVP.

Dependency-free Python stdlib only. Accepts test-run results (never source
code, logs or secrets), stores them in SQLite, renders a ranked flaky-test
waste report per repo.

Endpoints:
  GET  /health                 -> {"status":"ok",...}
  POST /ingest                 -> store one CI run's test results (JSON)
  GET  /report/<owner>/<name>  -> HTML report (?format=json for JSON)

Ingest payload (strict schema; unknown fields are rejected so source code
or logs cannot be smuggled in by accident):
  {"repo":"owner/name","run_id":"123","commit":"abc","branch":"main",
   "tests":[{"id":"pkg.Class::test_x","status":"pass|fail|skip","seconds":1.2}]}
"""
import hmac
import html
import json
import os
import re
import sqlite3
import threading
import time
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

MAX_BODY_BYTES = 1_000_000          # 1 MB hard cap
MAX_TESTS_PER_RUN = 10_000
MAX_ID_LEN = 512
MINUTE_RATE_USD = 0.006             # approx GitHub Linux minute; estimate only
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
STATUSES = {"pass", "fail", "skip"}
TOP_FIELDS = {"repo", "run_id", "commit", "branch", "tests"}
TEST_FIELDS = {"id", "status", "seconds"}

DB_PATH = os.environ.get("FLAKELEDGER_DB", os.path.join(os.path.dirname(__file__), "flakeledger.db"))
INGEST_TOKEN = os.environ.get("FLAKELEDGER_INGEST_TOKEN", "")
API_KEY = os.environ.get("FLAKELEDGER_API_KEY", "")
RATE_LIMIT = int(os.environ.get("FLAKELEDGER_RATE_LIMIT", "120"))  # req/window/IP
RATE_WINDOW_SECS = float(os.environ.get("FLAKELEDGER_RATE_WINDOW_SECS", "60"))
_lock = threading.Lock()
_rate_lock = threading.Lock()
_rate_hits = {}  # ip -> [timestamps]


def rate_limited(ip, now=None):
    """Sliding-window per-IP limit. Returns (limited, retry_after_secs)."""
    now = time.monotonic() if now is None else now
    with _rate_lock:
        hits = [t for t in _rate_hits.get(ip, []) if now - t < RATE_WINDOW_SECS]
        if len(hits) >= RATE_LIMIT:
            _rate_hits[ip] = hits
            return True, max(1, int(RATE_WINDOW_SECS - (now - hits[0])) + 1)
        hits.append(now)
        _rate_hits[ip] = hits
        return False, 0


def reset_rate_limits():
    with _rate_lock:
        _rate_hits.clear()


def authorised(headers):
    """True if no key configured, or the request carries the API key
    (X-FlakeLedger-Api-Key or Authorization: Bearer) or the legacy
    ingest token. Constant-time comparison."""
    if not API_KEY and not INGEST_TOKEN:
        return True
    candidates = [headers.get("X-FlakeLedger-Api-Key") or "",
                  headers.get("X-FlakeLedger-Token") or ""]
    auth = headers.get("Authorization") or ""
    if auth.lower().startswith("bearer "):
        candidates.append(auth[7:].strip())
    return any(c and hmac.compare_digest(c, secret)
               for c in candidates for secret in (API_KEY, INGEST_TOKEN) if secret)


def db():
    parent = os.path.dirname(os.path.abspath(DB_PATH))
    os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS runs(
          repo TEXT NOT NULL, run_id TEXT NOT NULL,
          commit_sha TEXT, branch TEXT, received_at TEXT DEFAULT CURRENT_TIMESTAMP,
          PRIMARY KEY(repo, run_id));
        CREATE TABLE IF NOT EXISTS results(
          repo TEXT NOT NULL, run_id TEXT NOT NULL, test_id TEXT NOT NULL,
          status TEXT NOT NULL, seconds REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_results_repo ON results(repo, test_id);
        """
    )
    return conn


def validate(payload):
    """Return error string or None. Strict allow-list schema."""
    if not isinstance(payload, dict):
        return "payload must be a JSON object"
    extra = set(payload) - TOP_FIELDS
    if extra:
        return f"unknown fields rejected: {sorted(extra)}"
    repo, run_id, tests = payload.get("repo"), payload.get("run_id"), payload.get("tests")
    if not isinstance(repo, str) or not REPO_RE.match(repo):
        return "repo must look like owner/name"
    if not isinstance(run_id, (str, int)) or not str(run_id) or len(str(run_id)) > 128:
        return "run_id required (<=128 chars)"
    for opt in ("commit", "branch"):
        if opt in payload and (not isinstance(payload[opt], str) or len(payload[opt]) > 200):
            return f"{opt} must be a short string"
    if not isinstance(tests, list) or not tests:
        return "tests must be a non-empty list"
    if len(tests) > MAX_TESTS_PER_RUN:
        return f"too many tests (max {MAX_TESTS_PER_RUN})"
    for t in tests:
        if not isinstance(t, dict) or set(t) - TEST_FIELDS:
            return "each test may only have id, status, seconds"
        if not isinstance(t.get("id"), str) or not t["id"] or len(t["id"]) > MAX_ID_LEN:
            return "test id required (<=512 chars)"
        if t.get("status") not in STATUSES:
            return "status must be pass, fail or skip"
        s = t.get("seconds", 0)
        if not isinstance(s, (int, float)) or isinstance(s, bool) or not (0 <= s <= 86400):
            return "seconds must be a number in [0, 86400]"
    return None


def ingest(payload):
    """Store a run. Idempotent on (repo, run_id). Returns (status, dict)."""
    err = validate(payload)
    if err:
        return 400, {"error": err}
    repo, run_id = payload["repo"], str(payload["run_id"])
    with _lock, db() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO runs(repo,run_id,commit_sha,branch) VALUES(?,?,?,?)",
            (repo, run_id, payload.get("commit"), payload.get("branch")),
        )
        if cur.rowcount == 0:
            return 200, {"repo": repo, "run_id": run_id, "duplicate": True, "stored": 0}
        conn.executemany(
            "INSERT INTO results(repo,run_id,test_id,status,seconds) VALUES(?,?,?,?,?)",
            [(repo, run_id, t["id"], t["status"], float(t.get("seconds", 0))) for t in payload["tests"]],
        )
    return 201, {"repo": repo, "run_id": run_id, "duplicate": False, "stored": len(payload["tests"])}


def report_data(repo):
    with _lock, db() as conn:
        n_runs = conn.execute("SELECT COUNT(*) FROM runs WHERE repo=?", (repo,)).fetchone()[0]
        rows = conn.execute(
            "SELECT test_id,status,seconds FROM results WHERE repo=? ORDER BY rowid", (repo,)
        ).fetchall()
    history, durations = defaultdict(list), defaultdict(list)
    for tid, status, secs in rows:
        if status != "skip":
            history[tid].append(status)
            durations[tid].append(secs)
    out = []
    for tid, statuses in history.items():
        runs, fails = len(statuses), statuses.count("fail")
        flaky = 0 < fails < runs
        avg = sum(durations[tid]) / max(len(durations[tid]), 1)
        wasted_min = fails * avg / 60.0 if flaky else 0.0  # estimate: 1 rerun/flaky fail
        out.append({
            "test": tid, "runs": runs, "fails": fails, "passes": runs - fails,
            "flaky": flaky, "fail_rate": round(fails / runs, 3) if runs else 0,
            "avg_seconds": round(avg, 2),
            "wasted_minutes_est": round(wasted_min, 2),
            "wasted_usd_est": round(wasted_min * MINUTE_RATE_USD, 4),
            "quarantine": bool(flaky and runs >= 5 and fails / runs >= 0.10),
        })
    out.sort(key=lambda r: (-r["flaky"], -r["wasted_minutes_est"], -r["fails"]))
    flaky = [r for r in out if r["flaky"]]
    return {
        "repo": repo, "runs_analysed": n_runs, "tests_seen": len(out),
        "flaky_tests": len(flaky),
        "wasted_minutes_est": round(sum(r["wasted_minutes_est"] for r in flaky), 2),
        "wasted_usd_est": round(sum(r["wasted_usd_est"] for r in flaky), 4),
        "estimate_note": "Estimate: one rerun per flaky failure, test time only, excludes queue/setup.",
        "tests": out,
    }


def report_html(d):
    esc = html.escape
    rows = "".join(
        f"<tr><td><code>{esc(r['test'])}</code></td><td>{r['runs']}</td><td>{r['fails']}</td>"
        f"<td>{r['fail_rate']:.0%}</td><td>{r['avg_seconds']}</td><td>{r['wasted_minutes_est']}</td>"
        f"<td>{'quarantine' if r['quarantine'] else ''}</td></tr>"
        for r in d["tests"] if r["flaky"]
    ) or '<tr><td colspan="7">No flaky tests detected yet.</td></tr>'
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>FlakeLedger report — {esc(d['repo'])}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:860px;margin:40px auto;padding:0 20px}}
table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid #ddd;padding:6px;text-align:left}}</style>
</head><body><h1>CI waste report: {esc(d['repo'])}</h1>
<p>Runs analysed: {d['runs_analysed']} · Tests seen: {d['tests_seen']} · Flaky: {d['flaky_tests']}<br>
Estimated rerun waste: <strong>{d['wasted_minutes_est']} minutes (${d['wasted_usd_est']})</strong>.
{esc(d['estimate_note'])}</p>
<table><tr><th>Test</th><th>Runs</th><th>Fails</th><th>Fail rate</th><th>Avg s</th><th>Wasted min (est)</th><th></th></tr>
{rows}</table>
<p>FlakeLedger reads test results only — no source code, logs or secrets.</p>
</body></html>"""


class Handler(BaseHTTPRequestHandler):
    server_version = "FlakeLedger/0.1"

    def _send(self, code, body, ctype="application/json", extra_headers=None):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, str(v))
        self.end_headers()
        self.wfile.write(data)

    def _guard(self):
        """Rate limit + API-key auth for data endpoints. True if allowed."""
        limited, retry = rate_limited(self.client_address[0])
        if limited:
            self._send(429, json.dumps({"error": "rate limit exceeded"}),
                       extra_headers={"Retry-After": retry})
            return False
        if not authorised(self.headers):
            self._send(401, json.dumps(
                {"error": "bad or missing API key (X-FlakeLedger-Api-Key)"}))
            return False
        return True

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/health":
            return self._send(200, json.dumps({"status": "ok", "service": "flakeledger"}))
        if u.path.startswith("/report/"):
            if not self._guard():
                return
            repo = unquote(u.path[len("/report/"):]).strip("/")
            if not REPO_RE.match(repo):
                return self._send(400, json.dumps({"error": "repo must look like owner/name"}))
            d = report_data(repo)
            if parse_qs(u.query).get("format") == ["json"]:
                return self._send(200, json.dumps(d))
            return self._send(200, report_html(d), "text/html; charset=utf-8")
        return self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        if urlparse(self.path).path != "/ingest":
            return self._send(404, json.dumps({"error": "not found"}))
        if not self._guard():
            return
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            return self._send(415, json.dumps({"error": "Content-Type must be application/json"}))
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY_BYTES:
            return self._send(413, json.dumps({"error": f"body must be 1..{MAX_BODY_BYTES} bytes"}))
        try:
            payload = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeDecodeError):
            return self._send(400, json.dumps({"error": "invalid JSON"}))
        code, out = ingest(payload)
        return self._send(code, json.dumps(out))

    def log_message(self, *args):  # keep logs free of payloads
        pass


def main():
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8765"))
    db().close()
    print(f"FlakeLedger listening on http://{host}:{port} (db={DB_PATH})")
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
