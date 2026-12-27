"""PR verdict + mocked GitHub HTTP tests. Synthetic data only."""
import io, json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import flakeledger
from test_flakeledger import write_run

HIST = {
    "Suite::flaky": {"runs": 10, "fails": 4, "passes": 6},
    "Suite::broken": {"runs": 10, "fails": 10, "passes": 0},
    "Suite::stable": {"runs": 10, "fails": 0, "passes": 10},
    "Suite::rare": {"runs": 100, "fails": 1, "passes": 99},
    "Suite::new": {"runs": 2, "fails": 1, "passes": 1},
}

class TestVerdict(unittest.TestCase):
    def test_probability(self):
        self.assertEqual(flakeledger.flake_probability(HIST["Suite::flaky"]), 0.8)
        self.assertEqual(flakeledger.flake_probability(HIST["Suite::broken"]), 0.0)
        self.assertIsNone(flakeledger.flake_probability(HIST["Suite::new"]))
        self.assertIsNone(flakeledger.flake_probability(None))

    def test_likely_flake(self):
        overall, rows = flakeledger.verdict_for(["Suite::flaky"], HIST)
        self.assertEqual(overall, "likely-flake")
        self.assertEqual(rows[0]["verdict"], "likely-flake")

    def test_likely_real_cases(self):
        for tid in ("Suite::broken", "Suite::stable", "Suite::rare"):
            overall, rows = flakeledger.verdict_for([tid], HIST)
            self.assertEqual((overall, rows[0]["verdict"]),
                             ("likely-real", "likely-real"), tid)

    def test_mixed_real_wins_and_unknown(self):
        self.assertEqual(flakeledger.verdict_for(
            ["Suite::flaky", "Suite::stable"], HIST)[0], "likely-real")
        self.assertEqual(flakeledger.verdict_for(["Suite::new"], HIST)[0], "unknown")
        self.assertEqual(flakeledger.verdict_for([], HIST)[0], "green")

    def test_threshold_configurable(self):
        overall, _ = flakeledger.verdict_for(["Suite::flaky"], HIST, threshold=0.9)
        self.assertEqual(overall, "likely-real")

    def test_comment_md_marker_and_table(self):
        overall, rows = flakeledger.verdict_for(["Suite::flaky"], HIST)
        md = flakeledger.pr_comment_md(overall, rows)
        self.assertIn(flakeledger.PR_COMMENT_MARKER, md)
        self.assertIn("Is this red real? Probably not", md)
        self.assertIn("80%", md)

    def test_attribution_footer_and_opt_out(self):
        overall, rows = flakeledger.verdict_for(["Suite::flaky"], HIST)
        self.assertIn("gunraj20010/flakeledger@v1",
                      flakeledger.pr_comment_md(overall, rows))
        self.assertNotIn("gunraj20010/flakeledger@v1",
                         flakeledger.pr_comment_md(overall, rows, attribution=False))
        report_rows = [{"test": "A::x", "runs": 10, "fails": 3, "flaky": True,
                        "fail_rate": 0.3, "avg_seconds": 1.0,
                        "wasted_minutes_est": 0.05, "wasted_usd_est": 0.0003}]
        self.assertIn("gunraj20010/flakeledger@v1",
                      flakeledger.report_md(report_rows, 10))
        self.assertNotIn("gunraj20010/flakeledger@v1",
                         flakeledger.report_md(report_rows, 10, attribution=False))

    def test_load_history_formats(self):
        d = tempfile.mkdtemp()
        p1 = os.path.join(d, "rows.json")
        json.dump([{"test": "A::x", "runs": 10, "fails": 3, "passes": 7}], open(p1, "w"))
        self.assertEqual(flakeledger.load_history(p1)["A::x"]["fails"], 3)
        p2 = os.path.join(d, "payload.json")
        json.dump([{"test_id": "A::x", "status": s}
                   for s in ("pass", "fail", "skip")], open(p2, "w"))
        h = flakeledger.load_history(p2)["A::x"]
        self.assertEqual((h["runs"], h["fails"], h["passes"]), (2, 1, 1))

class FakeResp:
    def __init__(self, payload, status=200):
        self._b = json.dumps(payload).encode(); self.status = status
    def read(self): return self._b
    def __enter__(self): return self
    def __exit__(self, *a): return False

class TestMockedGitHub(unittest.TestCase):
    def opener_factory(self, existing):
        calls = []
        def opener(req, timeout=None):
            body = json.loads(req.data) if req.data else None
            calls.append((req.get_method(), req.full_url, body,
                          req.headers.get("Authorization")))
            if req.get_method() == "GET":
                return FakeResp(existing)
            return FakeResp({"html_url": "https://github.com/o/r/pull/7#issuecomment-1"},
                            201 if req.get_method() == "POST" else 200)
        return opener, calls

    def test_creates_comment(self):
        opener, calls = self.opener_factory(
            [{"id": 1, "body": "human comment"}])
        action, url = flakeledger.post_or_update_pr_comment(
            "o/r", 7, flakeledger.PR_COMMENT_MARKER + "\nverdict", "tok",
            opener=opener)
        self.assertEqual(action, "created")
        self.assertEqual([c[0] for c in calls], ["GET", "POST"])
        self.assertIn("/repos/o/r/issues/7/comments", calls[1][1])
        self.assertEqual(calls[1][3], "Bearer tok")

    def test_updates_existing_marked_comment(self):
        opener, calls = self.opener_factory(
            [{"id": 99, "body": flakeledger.PR_COMMENT_MARKER + " old"}])
        action, _ = flakeledger.post_or_update_pr_comment(
            "o/r", 7, "new body", "tok", opener=opener)
        self.assertEqual(action, "updated")
        self.assertEqual([c[0] for c in calls], ["GET", "PATCH"])
        self.assertIn("/issues/comments/99", calls[1][1])
        self.assertEqual(calls[1][2], {"body": "new body"})

    def test_run_pr_comment_end_to_end(self):
        d = tempfile.mkdtemp()
        hist = write_run(d, 0, [("Suite", "flaky", "pass", 1)])
        files = [write_run(d, i, [("Suite", "flaky",
                                   "fail" if i % 2 else "pass", 1)])
                 for i in range(1, 9)]
        current = write_run(d, 9, [("Suite", "flaky", "fail", 1)])
        opener, calls = self.opener_factory([])
        overall, action, _ = flakeledger.run_pr_comment(
            [*files, current], repo="o/r", pr_number=7, token="tok",
            opener=opener)
        self.assertEqual((overall, action), ("likely-flake", "created"))
        self.assertIn("Probably not", calls[1][2]["body"])

    def test_sharded_current_run_reads_every_file(self):
        # Maven/Gradle/sharded suites: many XML files, ONE run. The
        # failing flake sits in the first shard, not the last file —
        # reading only the last file would call this PR green.
        d = tempfile.mkdtemp()
        shard1 = write_run(d, 1, [("Suite", "flaky", "fail", 1)])
        shard2 = write_run(d, 2, [("Suite", "stable", "pass", 1)])
        records = [{"test_id": "Suite::flaky",
                    "status": "fail" if i % 2 else "pass"}
                   for i in range(10)]
        opener, calls = self.opener_factory([])
        overall, action, _ = flakeledger.run_pr_comment(
            [shard1, shard2], repo="o/r", pr_number=7, token="tok",
            opener=opener, history_records=records)
        self.assertEqual((overall, action), ("likely-flake", "created"))
        self.assertIn("Suite::flaky", calls[1][2]["body"])

    def test_pr_number_from_event(self):
        d = tempfile.mkdtemp(); p = os.path.join(d, "event.json")
        json.dump({"pull_request": {"number": 42}}, open(p, "w"))
        self.assertEqual(flakeledger.pr_number_from_event(p), 42)
        self.assertIsNone(flakeledger.pr_number_from_event("/nonexistent"))

if __name__ == "__main__":
    unittest.main()
