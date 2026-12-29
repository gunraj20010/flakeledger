#!/usr/bin/env python3
"""Tests for server.py using SYNTHETIC data only (labelled; not real users)."""
import base64, json, os, sys, tempfile, threading, unittest, urllib.request, urllib.error
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server
from http.server import ThreadingHTTPServer

BASE = None

def req(method, path, body=None, ctype="application/json", headers=None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": ctype} if data else {}
    h.update(headers or {})
    r = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(r) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()

def synthetic_run(run_id, flaky_fails):
    # SYNTHETIC fixture: one flaky test, one stable pass, one stable fail.
    return {"repo": "synthetic/demo", "run_id": str(run_id), "branch": "main", "tests": [
        {"id": "auth.Login::test_refresh", "status": "fail" if flaky_fails else "pass", "seconds": 60},
        {"id": "api.User::test_create", "status": "pass", "seconds": 3},
        {"id": "broken.Always::test_x", "status": "fail", "seconds": 5},
    ]}

class TestServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global BASE
        fd, path = tempfile.mkstemp(suffix=".db"); os.close(fd)
        server.DB_PATH = path
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        BASE = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def test_01_health(self):
        code, body = req("GET", "/health")
        self.assertEqual(code, 200); self.assertEqual(json.loads(body)["status"], "ok")

    def test_02_ingest_and_ranked_report(self):
        for i in range(1, 11):  # synthetic: flaky test fails 4/10
            code, body = req("POST", "/ingest", synthetic_run(i, flaky_fails=i <= 4))
            self.assertEqual(code, 201, body)
        code, body = req("GET", "/report/synthetic/demo?format=json")
        d = json.loads(body)
        self.assertEqual((d["runs_analysed"], d["flaky_tests"]), (10, 1))
        top = d["tests"][0]
        self.assertEqual(top["test"], "auth.Login::test_refresh")
        self.assertEqual((top["fails"], top["wasted_minutes_est"], top["quarantine"]), (4, 4.0, True))
        code, body = req("GET", "/report/synthetic/demo")
        self.assertEqual(code, 200); self.assertIn("CI waste report: synthetic/demo", body)
        self.assertIn("auth.Login::test_refresh", body)

    def test_03_idempotent_duplicate_run(self):
        code, body = req("POST", "/ingest", synthetic_run(1, flaky_fails=True))
        self.assertEqual(code, 200); self.assertTrue(json.loads(body)["duplicate"])
        _, body = req("GET", "/report/synthetic/demo?format=json")
        self.assertEqual(json.loads(body)["runs_analysed"], 10)

    def test_04_rejects_source_code_and_unknown_fields(self):
        bad = synthetic_run(99, False); bad["source_code"] = "print('secret')"
        code, _ = req("POST", "/ingest", bad); self.assertEqual(code, 400)
        bad2 = synthetic_run(98, False); bad2["tests"][0]["log"] = "stack trace"
        code, _ = req("POST", "/ingest", bad2); self.assertEqual(code, 400)

    def test_06_root_landing(self):
        code, body = req("GET", "/")
        self.assertEqual(code, 200)
        self.assertIn("gunraj20010/flakeledger@v1", body)
        self.assertIn("/report/", body)
        # Hosted root is a conversion surface linked from landing/README:
        # it must not lead with $19 as if the Action were paywalled, nor
        # dead-end without example/metrics/help links or a favicon.
        for needle in ("$0 for public", "waste-report-example.html",
                       "metrics.html", "template=install-help.yml",
                       "discussions", 'rel="icon"',
                       'property="og:title"', 'property="og:description"',
                       'property="og:url"', 'name="twitter:card"',
                       'rel="canonical"'):
            self.assertIn(needle, body, f"hosted root missing {needle}")
        self.assertLess(body.index("$0"), body.index("$19"))

    def test_07_action_record_list_ingest(self):
        # SYNTHETIC: the Action's exact 9-field payload, 2 runs grouped.
        def rec(run, status):
            return {"schema_version": 1, "repo_id": "synthetic/action",
                    "run_id": str(run), "commit_sha": "abc", "branch": "main",
                    "test_id": "Suite::test_flaky", "status": status,
                    "duration_seconds": 30, "timestamp": "2026-12-26T00:00:00Z"}
        code, body = req("POST", "/ingest", [rec(1, "fail"), rec(2, "pass")])
        self.assertEqual(code, 201, body)
        d = json.loads(body)
        self.assertEqual((d["runs"], d["stored"], d["report"]),
                         (2, 2, "/report/synthetic/action"))
        code, body = req("GET", "/report/synthetic/action?format=json")
        d = json.loads(body)
        self.assertEqual((d["runs_analysed"], d["flaky_tests"]), (2, 1))
        # duplicate re-upload stores nothing new
        code, body = req("POST", "/ingest", [rec(1, "fail"), rec(2, "pass")])
        self.assertEqual(json.loads(body)["stored"], 0)
        # unknown field in a record is rejected (no smuggled logs/source)
        bad = rec(3, "pass"); bad["log"] = "stack trace"
        self.assertEqual(req("POST", "/ingest", [bad])[0], 400)
        self.assertEqual(req("POST", "/ingest", [])[0], 400)

    def test_08_matrix_shards_same_run_id_merge(self):
        # SYNTHETIC: matrix jobs share one GITHUB_RUN_ID but upload disjoint
        # test sets; later shards must merge, not drop as duplicates.
        def shard(tests):
            return {"repo": "synthetic/matrix", "run_id": "555",
                    "branch": "main", "tests": tests}
        code, body = req("POST", "/ingest", shard([
            {"id": "A::test_one", "status": "fail", "seconds": 10},
            {"id": "A::test_one", "status": "pass", "seconds": 10}]))
        self.assertEqual((code, json.loads(body)["stored"]), (201, 2), body)
        code, body = req("POST", "/ingest", shard([
            {"id": "B::test_two", "status": "pass", "seconds": 4}]))
        d = json.loads(body)
        self.assertEqual((code, d["stored"], d["duplicate"]), (201, 1, False), body)
        # Exact re-upload of either shard still stores nothing new.
        code, body = req("POST", "/ingest", shard([
            {"id": "B::test_two", "status": "pass", "seconds": 4}]))
        d = json.loads(body)
        self.assertEqual((code, d["stored"], d["duplicate"]), (200, 0, True), body)
        code, body = req("GET", "/report/synthetic/matrix?format=json")
        d = json.loads(body)
        self.assertEqual((d["runs_analysed"], d["tests_seen"], d["flaky_tests"]),
                         (1, 2, 1))

    def test_05_validation_and_limits(self):
        self.assertEqual(req("POST", "/ingest", {"repo": "nope", "run_id": "1", "tests": []})[0], 400)
        bad = synthetic_run(97, False); bad["tests"][0]["status"] = "exploded"
        self.assertEqual(req("POST", "/ingest", bad)[0], 400)
        self.assertEqual(req("GET", "/report/not-a-repo")[0], 400)
        self.assertEqual(req("GET", "/nope")[0], 404)
        code, body = req("GET", "/report/unknown/repo?format=json")
        self.assertEqual(json.loads(body)["runs_analysed"], 0)

class TestHardening(unittest.TestCase):
    """API-key auth + per-IP rate limit. Restores globals after each test."""
    @classmethod
    def setUpClass(cls):
        # Reuse TestServer's httpd if it ran; otherwise start our own.
        if BASE is None:
            TestServer.setUpClass()

    def setUp(self):
        self.saved = (server.API_KEY, server.INGEST_TOKEN,
                      server.RATE_LIMIT, server.RATE_WINDOW_SECS,
                      dict(server.REPO_KEYS))
        server.reset_rate_limits()

    def tearDown(self):
        (server.API_KEY, server.INGEST_TOKEN,
         server.RATE_LIMIT, server.RATE_WINDOW_SECS, server.REPO_KEYS) = self.saved
        server.reset_rate_limits()

    def test_api_key_required_when_configured(self):
        server.API_KEY = "test-key-123"
        self.assertEqual(req("POST", "/ingest", synthetic_run(500, False))[0], 401)
        self.assertEqual(req("GET", "/report/synthetic/demo")[0], 401)
        self.assertEqual(req("GET", "/health")[0], 200)  # health stays public
        ok = {"X-FlakeLedger-Api-Key": "test-key-123"}
        self.assertEqual(req("POST", "/ingest", synthetic_run(500, False),
                             headers=ok)[0], 201)
        bearer = {"Authorization": "Bearer test-key-123"}
        self.assertEqual(req("GET", "/report/synthetic/demo?format=json",
                             headers=bearer)[0], 200)
        bad = {"X-FlakeLedger-Api-Key": "wrong"}
        self.assertEqual(req("GET", "/report/synthetic/demo", headers=bad)[0], 401)

    def test_browser_basic_auth_report(self):
        # A pilot opening /report/... in a browser cannot set the API-key
        # header: the 401 must challenge (browser prompt, key as password,
        # never in the URL) and Basic credentials must open the report.
        server.API_KEY = "browser-key-123"
        r = urllib.request.Request(BASE + "/report/synthetic/demo")
        try:
            urllib.request.urlopen(r); self.fail("expected 401")
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 401)
            self.assertIn("Basic", e.headers.get("WWW-Authenticate") or "")
            self.assertIn("password is your API key",
                          e.headers.get("WWW-Authenticate") or "")
        def basic(user, password):
            token = base64.b64encode(f"{user}:{password}".encode()).decode()
            return {"Authorization": f"Basic {token}"}
        code, body = req("GET", "/report/synthetic/demo",
                         headers=basic("anything", "browser-key-123"))
        self.assertEqual(code, 200); self.assertIn("CI waste report", body)
        self.assertEqual(req("GET", "/report/synthetic/demo?format=json",
                             headers=basic("x", "browser-key-123"))[0], 200)
        self.assertEqual(req("GET", "/report/synthetic/demo",
                             headers=basic("x", "wrong"))[0], 401)
        self.assertEqual(req("GET", "/report/synthetic/demo",
                             headers={"Authorization": "Basic !!!"})[0], 401)
        # Per-repo keys keep their scope over Basic too.
        server.API_KEY = ""
        server.REPO_KEYS = server.parse_repo_keys(
            "synthetic/demo:demo-key, other/repo:other-key")
        self.assertEqual(req("GET", "/report/synthetic/demo",
                             headers=basic("x", "demo-key"))[0], 200)
        self.assertEqual(req("GET", "/report/synthetic/demo",
                             headers=basic("x", "other-key"))[0], 401)

    def test_legacy_ingest_token_still_works(self):
        server.INGEST_TOKEN = "legacy-token"
        self.assertEqual(req("POST", "/ingest", synthetic_run(501, False))[0], 401)
        ok = {"X-FlakeLedger-Token": "legacy-token"}
        self.assertEqual(req("POST", "/ingest", synthetic_run(501, False),
                             headers=ok)[0], 201)

    def test_rate_limit_429_with_retry_after(self):
        server.RATE_LIMIT = 3
        server.reset_rate_limits()
        codes = [req("GET", "/report/synthetic/demo?format=json")[0]
                 for _ in range(4)]
        self.assertEqual(codes, [200, 200, 200, 429])
        # health is not rate limited
        self.assertEqual(req("GET", "/health")[0], 200)

    def test_rate_limit_window_unit(self):
        server.RATE_LIMIT = 2; server.RATE_WINDOW_SECS = 60
        server.reset_rate_limits()
        self.assertFalse(server.rate_limited("1.2.3.4", now=1000.0)[0])
        self.assertFalse(server.rate_limited("1.2.3.4", now=1001.0)[0])
        limited, retry = server.rate_limited("1.2.3.4", now=1002.0)
        self.assertTrue(limited); self.assertGreaterEqual(retry, 1)
        self.assertFalse(server.rate_limited("5.6.7.8", now=1002.0)[0])  # per-IP
        self.assertFalse(server.rate_limited("1.2.3.4", now=1061.0)[0])  # window slid

    def test_per_repo_api_keys(self):
        server.REPO_KEYS = server.parse_repo_keys(
            "synthetic/demo:demo-key, other/repo:other-key, junk")
        self.assertEqual(set(server.REPO_KEYS), {"synthetic/demo", "other/repo"})
        demo = {"X-FlakeLedger-Api-Key": "demo-key"}
        other = {"X-FlakeLedger-Api-Key": "other-key"}
        # own key works for ingest + report
        self.assertEqual(req("POST", "/ingest", synthetic_run(600, False),
                             headers=demo)[0], 201)
        self.assertEqual(req("GET", "/report/synthetic/demo?format=json",
                             headers=demo)[0], 200)
        # another repo's key never authorises this repo
        self.assertEqual(req("GET", "/report/synthetic/demo",
                             headers=other)[0], 401)
        self.assertEqual(req("POST", "/ingest", synthetic_run(601, False),
                             headers=other)[0], 401)
        self.assertEqual(req("GET", "/report/synthetic/demo")[0], 401)
        # global admin key still works everywhere
        server.API_KEY = "admin-key"
        admin = {"X-FlakeLedger-Api-Key": "admin-key"}
        self.assertEqual(req("GET", "/report/synthetic/demo?format=json",
                             headers=admin)[0], 200)

    def test_report_polish_quarantine_expiry(self):
        for i in range(1, 11):  # synthetic, own repo: order-independent
            run = synthetic_run(700 + i, flaky_fails=i <= 4)
            run["repo"] = "synthetic/polish"
            self.assertIn(req("POST", "/ingest", run)[0], (200, 201))
        code, body = req("GET", "/report/synthetic/polish?format=json")
        d = json.loads(body)
        self.assertEqual(d["quarantine_days"], 14)
        q = [x for x in d["quarantine_tests"]
             if x["test"] == "auth.Login::test_refresh"]
        self.assertEqual(len(q), 1)
        self.assertRegex(q[0]["expires_on"], r"^\d{4}-\d{2}-\d{2}$")
        code, body = req("GET", "/report/synthetic/polish")
        self.assertIn("ranked by wasted minutes", body)
        self.assertIn("Quarantine candidates", body)
        self.assertIn("Estimated rerun waste", body)
        self.assertIn(q[0]["expires_on"], body)

if __name__ == "__main__":
    unittest.main(verbosity=2)
