#!/usr/bin/env python3
"""FlakeLedger hosted ingest + dashboard MVP.

Dependency-free Python stdlib only. Accepts test-run results (never source
code, logs or secrets), stores them in SQLite, renders a ranked flaky-test
waste report per repo.

Endpoints:
  GET  /                       -> landing page (install + links)
  GET  /health                 -> {"status":"ok",...}
  POST /ingest                 -> store CI run test results (JSON). Accepts
                                  the Action's exact 9-field record list
                                  (PRIVACY.md) or the {repo,tests} object.
  GET  /report/<owner>/<name>  -> HTML report (?format=json for JSON)

Ingest payload (strict schema; unknown fields are rejected so source code
or logs cannot be smuggled in by accident):
  {"repo":"owner/name","run_id":"123","commit":"abc","branch":"main",
   "tests":[{"id":"pkg.Class::test_x","status":"pass|fail|skip","seconds":1.2}]}
"""
import base64
import binascii
import datetime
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
# The Action's upload payload: one record per test result, exactly these
# 9 fields (PRIVACY.md). The preview a user sees is byte-for-byte what
# /ingest accepts here -- no second, undocumented wire format.
RECORD_FIELDS = {"schema_version", "repo_id", "run_id", "commit_sha",
                 "branch", "test_id", "status", "duration_seconds",
                 "timestamp"}

DB_PATH = os.environ.get("FLAKELEDGER_DB", os.path.join(os.path.dirname(__file__), "flakeledger.db"))
INGEST_TOKEN = os.environ.get("FLAKELEDGER_INGEST_TOKEN", "")
API_KEY = os.environ.get("FLAKELEDGER_API_KEY", "")
QUARANTINE_DAYS = int(os.environ.get("FLAKELEDGER_QUARANTINE_DAYS", "14"))


def parse_repo_keys(raw):
    """FLAKELEDGER_REPO_KEYS="owner/name:key,owner2/name2:key2" -> dict.
    Per-repo keys: a key only authorises its own repo. The global
    FLAKELEDGER_API_KEY (if set) remains an admin key for every repo."""
    out = {}
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        repo, sep, key = part.partition(":")
        if sep and REPO_RE.match(repo.strip()) and key.strip():
            out[repo.strip()] = key.strip()
    return out


REPO_KEYS = parse_repo_keys(os.environ.get("FLAKELEDGER_REPO_KEYS", ""))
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


def _presented_keys(headers):
    candidates = [headers.get("X-FlakeLedger-Api-Key") or "",
                  headers.get("X-FlakeLedger-Token") or ""]
    auth = headers.get("Authorization") or ""
    if auth.lower().startswith("bearer "):
        candidates.append(auth[7:].strip())
    elif auth.lower().startswith("basic "):
        # Browser path for /report/...: a pilot opening the report URL
        # cannot set X-FlakeLedger-Api-Key, so the 401 challenges with
        # WWW-Authenticate and the browser prompts -- username anything,
        # password is the API key. Key stays out of the URL/history.
        try:
            decoded = base64.b64decode(auth[6:].strip(), validate=True).decode()
        except (binascii.Error, UnicodeDecodeError, ValueError):
            decoded = ""
        candidates.append(decoded.partition(":")[2] or decoded)
    return [c for c in candidates if c]


def authorised(headers, repo=None):
    """True if no key configured, or the request carries a valid key:
    the per-repo key for `repo` (FLAKELEDGER_REPO_KEYS), the global admin
    FLAKELEDGER_API_KEY, or the legacy ingest token. A per-repo key never
    authorises a different repo. Constant-time comparison."""
    if not API_KEY and not INGEST_TOKEN and not REPO_KEYS:
        return True
    secrets = [s for s in (API_KEY, INGEST_TOKEN) if s]
    if repo and repo in REPO_KEYS:
        secrets.append(REPO_KEYS[repo])
    elif REPO_KEYS and not secrets:
        return False  # repo keys configured but none for this repo, no admin key
    return any(hmac.compare_digest(c, secret)
               for c in _presented_keys(headers) for secret in secrets)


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


def normalise(payload):
    """Return (runs, error). Accepts the Action's 9-field record list
    (grouped by repo_id/run_id) or a single {repo, run_id, tests} object.
    Strict allow-list either way: unknown fields are rejected."""
    if isinstance(payload, dict):
        return [payload], None
    if not isinstance(payload, list) or not payload:
        return None, "payload must be a record list or a run object"
    if len(payload) > MAX_TESTS_PER_RUN:
        return None, f"too many records (max {MAX_TESTS_PER_RUN})"
    runs, order = {}, []
    for r in payload:
        if not isinstance(r, dict) or set(r) != RECORD_FIELDS:
            return None, f"each record must have exactly {sorted(RECORD_FIELDS)}"
        if r.get("schema_version") != 1:
            return None, "schema_version must be 1"
        for f in ("repo_id", "run_id", "commit_sha", "branch", "test_id",
                  "timestamp"):
            if not isinstance(r[f], str) or len(r[f]) > MAX_ID_LEN:
                return None, f"{f} must be a short string"
        if r.get("status") not in STATUSES:
            return None, "status must be pass, fail or skip"
        secs = r.get("duration_seconds")
        if not isinstance(secs, (int, float)) or isinstance(secs, bool) \
                or not (0 <= secs <= 86400):
            return None, "duration_seconds must be a number in [0, 86400]"
        key = (r["repo_id"], r["run_id"])
        if key not in runs:
            runs[key] = {"repo": r["repo_id"], "run_id": r["run_id"],
                         "commit": r["commit_sha"][:200],
                         "branch": r["branch"][:200], "tests": []}
            order.append(key)
        runs[key]["tests"].append({"id": r["test_id"], "status": r["status"],
                                   "seconds": float(secs)})
    return [runs[k] for k in order], None


def payload_repos(payload):
    """Repos a payload claims, for per-repo auth before storing anything."""
    if isinstance(payload, dict):
        return [payload["repo"]] if isinstance(payload.get("repo"), str) else []
    if isinstance(payload, list):
        return sorted({r["repo_id"] for r in payload
                       if isinstance(r, dict) and isinstance(r.get("repo_id"), str)})
    return []


def ingest(payload):
    """Store run(s). Idempotent on (repo, run_id) for an exact re-upload,
    but matrix/sharded jobs all upload under the same GITHUB_RUN_ID with
    disjoint test sets: merge those instead of dropping every shard after
    the first. Returns (status, dict)."""
    runs, err = normalise(payload)
    if err:
        return 400, {"error": err}
    for run in runs:
        err = validate(run)
        if err:
            return 400, {"error": err}
    stored = duplicates = 0
    with _lock, db() as conn:
        for run in runs:
            repo, run_id = run["repo"], str(run["run_id"])
            conn.execute(
                "INSERT OR IGNORE INTO runs(repo,run_id,commit_sha,branch) VALUES(?,?,?,?)",
                (repo, run_id, run.get("commit"), run.get("branch")),
            )
            # Multiplicity-aware diff: a retry legitimately stores the
            # same (test, status, seconds) twice, so only rows beyond the
            # count already stored are new. Exact re-upload inserts none.
            existing = {}
            for tid, status, secs in conn.execute(
                    "SELECT test_id,status,seconds FROM results "
                    "WHERE repo=? AND run_id=?", (repo, run_id)):
                key = (tid, status, secs)
                existing[key] = existing.get(key, 0) + 1
            fresh = []
            for t in run["tests"]:
                key = (t["id"], t["status"], float(t.get("seconds", 0)))
                if existing.get(key, 0) > 0:
                    existing[key] -= 1
                else:
                    fresh.append((repo, run_id) + key)
            if not fresh:
                duplicates += 1
                continue
            conn.executemany(
                "INSERT INTO results(repo,run_id,test_id,status,seconds) VALUES(?,?,?,?,?)",
                fresh,
            )
            stored += len(fresh)
    first = runs[0]
    return (201 if stored else 200), {
        "repo": first["repo"], "run_id": str(first["run_id"]),
        "runs": len(runs), "duplicate": duplicates == len(runs),
        "duplicates": duplicates, "stored": stored,
        "report": f"/report/{first['repo']}"}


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
    expires = (datetime.date.today()
               + datetime.timedelta(days=QUARANTINE_DAYS)).isoformat()
    quarantine = [{"test": r["test"], "owner": "", "expires_on": expires,
                   "fail_rate": r["fail_rate"], "runs": r["runs"],
                   "wasted_minutes_est": r["wasted_minutes_est"]}
                  for r in out if r["quarantine"]]
    return {
        "quarantine_tests": quarantine,
        "quarantine_days": QUARANTINE_DAYS,
        "repo": repo, "runs_analysed": n_runs, "tests_seen": len(out),
        "flaky_tests": len(flaky),
        "wasted_minutes_est": round(sum(r["wasted_minutes_est"] for r in flaky), 2),
        "wasted_usd_est": round(sum(r["wasted_usd_est"] for r in flaky), 4),
        "estimate_note": "Estimate: one rerun per flaky failure, test time only, excludes queue/setup.",
        "tests": out,
    }


def report_html(d):
    esc = html.escape
    flaky = [r for r in d["tests"] if r["flaky"]]
    rows = "".join(
        f"<tr><td>{i}</td><td><code>{esc(r['test'])}</code></td><td>{r['runs']}</td>"
        f"<td>{r['fails']}</td><td>{r['fail_rate']:.0%}</td><td>{r['avg_seconds']}</td>"
        f"<td><strong>{r['wasted_minutes_est']}</strong></td><td>${r['wasted_usd_est']}</td>"
        f"<td>{'quarantine' if r['quarantine'] else ''}</td></tr>"
        for i, r in enumerate(flaky, 1)
    ) or '<tr><td colspan="9">No flaky tests detected yet. Ingest more runs.</td></tr>'
    q = d.get("quarantine_tests", [])
    q_rows = "".join(
        f"<tr><td><code>{esc(x['test'])}</code></td><td>{esc(x['owner']) or 'unassigned'}</td>"
        f"<td>{x['expires_on']}</td><td>{x['fail_rate']:.0%}</td>"
        f"<td>{x['wasted_minutes_est']} min</td></tr>" for x in q
    ) or '<tr><td colspan="5">No quarantine candidates (needs flaky, \u22655 runs, \u226510% fail rate).</td></tr>'
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>FlakeLedger report \u2014 {esc(d['repo'])}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:900px;margin:40px auto;padding:0 20px;color:#111}}
table{{border-collapse:collapse;width:100%;margin:12px 0 28px}}td,th{{border-bottom:1px solid #ddd;padding:6px;text-align:left}}
code{{font-size:.9em;word-break:break-all}}.total{{background:#fff7e6;border:1px solid #f0d9a0;
border-radius:8px;padding:14px 18px;font-size:1.05em}}.muted{{color:#555}}</style>
</head><body><h1>CI waste report: {esc(d['repo'])}</h1>
<p class="total">Estimated rerun waste: <strong>{d['wasted_minutes_est']} minutes
(${d['wasted_usd_est']})</strong> across {d['flaky_tests']} flaky test(s),
{d['runs_analysed']} runs analysed, {d['tests_seen']} tests seen.<br>
<span class="muted">{esc(d['estimate_note'])}</span></p>
<h2>Flaky tests, ranked by wasted minutes</h2>
<table><tr><th>#</th><th>Test</th><th>Runs</th><th>Fails</th><th>Fail rate</th>
<th>Avg s</th><th>Wasted min (est)</th><th>Wasted $ (est)</th><th></th></tr>
{rows}</table>
<h2>Quarantine candidates</h2>
<p class="muted">Quarantine is debt with a deadline: each entry expires
{d.get('quarantine_days', 14)} days from this report unless fixed or renewed
with an owner.</p>
<table><tr><th>Test</th><th>Owner</th><th>Expires</th><th>Fail rate</th><th>Waste</th></tr>
{q_rows}</table>
<p class="muted">FlakeLedger reads test results only \u2014 no source code, logs or
secrets. <a href="?format=json">JSON</a></p>
</body></html>"""


ROOT_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>FlakeLedger — the reliability ledger for agent-written code</title>
<meta name="description" content="$0 for public repos: free open-source GitHub Action that ranks flaky tests by reruns and CI minutes burned. Hosted history flat, never per committer.">
<meta property="og:title" content="FlakeLedger — price every flaky test in reruns and CI minutes">
<meta property="og:description" content="$0 for public repos: free open-source GitHub Action that ranks flaky tests by reruns and CI minutes burned. Hosted history flat, never per committer.">
<meta property="og:type" content="website"><meta property="og:url" content="https://flakeledger-production.up.railway.app/">
<link rel="canonical" href="https://flakeledger-production.up.railway.app/"><meta property="og:image" content="https://gunraj20010.github.io/flakeledger/assets/ph-1-waste-report.png"><meta name="twitter:card" content="summary_large_image">
<link rel="icon" href="https://gunraj20010.github.io/flakeledger/assets/logo.svg" type="image/svg+xml">
<style>body{font-family:system-ui,sans-serif;max-width:760px;margin:48px auto;
padding:0 20px;color:#111;line-height:1.55}code,pre{background:#f4f4f4;
border-radius:6px}pre{padding:14px;overflow-x:auto}.muted{color:#555}</style>
</head><body>
<h1>FlakeLedger</h1>
<p>Flaky tests make your CI gate lie: red builds nobody believes, reruns
that burn minutes. FlakeLedger ranks which tests are flaky, prices the
reruns, and quarantines them before they block the next merge.</p>
<p><strong>Install (free, open source, runs in your CI):</strong></p>
<pre>- uses: gunraj20010/flakeledger@v1
  if: always()</pre>
<p>That is the whole install. It reads test results only (JUnit XML or
native Jest/Vitest/Playwright/pytest/Mocha/Mochawesome/RSpec/Cucumber/Flutter/TAP/TestNG/Allure/Robot/Newman/TeamCity/Go/.NET/CTRF reports, auto-detected)
— no source code, logs or secrets leave your repo. History builds itself across runs;
flakes surface from run 2.</p>
<p><strong>Hosted dashboard:</strong> opt in with
<code>upload: "true"</code> and an API key to send the exact 9-field payload
previewed in your job summary here, then read your ranked waste report at
<code>/report/&lt;owner&gt;/&lt;repo&gt;</code> (your browser will prompt:
username anything, password is your API key). The Action itself —
waste report, PR verdict comment, quarantine list — is $0 for public
repos, forever; paid plans buy hosted history only, flat $19 / $49 /
$99 per month by test results, never per committer.
<a href="https://github.com/gunraj20010/flakeledger/issues/new?template=hosted-pilot.yml">Request a free pilot API key</a>
(no card; issued privately per repo).</p>
<p><a href="https://gunraj20010.github.io/flakeledger/">Landing + pricing</a>
· <a href="https://gunraj20010.github.io/flakeledger/waste-report-example.html">Example waste report</a>
· <a href="https://gunraj20010.github.io/flakeledger/metrics.html">Public metrics</a>
· <a href="https://github.com/gunraj20010/flakeledger">GitHub</a>
· <a href="https://github.com/gunraj20010/flakeledger/issues/new?template=install-help.yml">Install help</a>
· <a href="https://github.com/gunraj20010/flakeledger/discussions">Discussions</a>
· <a href="/health">Health</a></p>
<p class="muted">Built in public. Metrics, pricing and roadmap are public —
if the numbers are bad, you will see that too.</p>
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

    def _guard(self, repo=None, challenge=False):
        """Rate limit + API-key auth (per-repo when repo known). True if allowed.
        challenge=True (browser report GET) adds a Basic-auth prompt so a
        pilot can type their API key as the password instead of hitting a
        bare 401 JSON dead end."""
        limited, retry = rate_limited(self.client_address[0])
        if limited:
            self._send(429, json.dumps({"error": "rate limit exceeded"}),
                       extra_headers={"Retry-After": retry})
            return False
        if repo is not None and not authorised(self.headers, repo):
            extra = ({"WWW-Authenticate":
                      'Basic realm="FlakeLedger report: username anything, '
                      'password is your API key", charset="UTF-8"'}
                     if challenge else None)
            self._send(401, json.dumps(
                {"error": "bad or missing API key for this repo "
                          "(X-FlakeLedger-Api-Key header, or browser "
                          "prompt: username anything, password = API key)"}),
                extra_headers=extra)
            return False
        return True

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            return self._send(200, ROOT_HTML, "text/html; charset=utf-8")
        if u.path == "/health":
            return self._send(200, json.dumps({"status": "ok", "service": "flakeledger"}))
        if u.path.startswith("/report/"):
            repo = unquote(u.path[len("/report/"):]).strip("/")
            if not REPO_RE.match(repo):
                return self._send(400, json.dumps({"error": "repo must look like owner/name"}))
            if not self._guard(repo, challenge=True):
                return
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
        repos = payload_repos(payload)
        if repos and not all(authorised(self.headers, r) for r in repos):
            return self._send(401, json.dumps(
                {"error": "bad or missing API key for this repo "
                          "(X-FlakeLedger-Api-Key)"}))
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
