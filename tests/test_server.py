#!/usr/bin/env python3
"""Tests for server.py using SYNTHETIC data only (labelled; not real users)."""
import json, os, sys, tempfile, threading, unittest, urllib.request, urllib.error
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server
from http.server import ThreadingHTTPServer

BASE = None

def req(method, path, body=None, ctype="application/json"):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method,
                               headers={"Content-Type": ctype} if data else {})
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

    def test_05_validation_and_limits(self):
        self.assertEqual(req("POST", "/ingest", {"repo": "nope", "run_id": "1", "tests": []})[0], 400)
        bad = synthetic_run(97, False); bad["tests"][0]["status"] = "exploded"
        self.assertEqual(req("POST", "/ingest", bad)[0], 400)
        self.assertEqual(req("GET", "/report/not-a-repo")[0], 400)
        self.assertEqual(req("GET", "/nope")[0], 404)
        code, body = req("GET", "/report/unknown/repo?format=json")
        self.assertEqual(json.loads(body)["runs_analysed"], 0)

if __name__ == "__main__":
    unittest.main(verbosity=2)
