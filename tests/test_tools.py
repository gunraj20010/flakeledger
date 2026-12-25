import pathlib, sys, unittest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools"))
import make_badge, waste_report_page, weekly_digest

ROWS = [
    {"test": "a::flaky<one>", "runs": 10, "fails": 3, "passes": 7, "flaky": True,
     "transitions": 4, "fail_rate": 0.3, "avg_seconds": 60.0,
     "wasted_minutes_est": 3.0, "wasted_usd_est": 0.018},
    {"test": "b::stable", "runs": 10, "fails": 0, "passes": 10, "flaky": False,
     "transitions": 0, "fail_rate": 0.0, "avg_seconds": 5.0,
     "wasted_minutes_est": 0.0, "wasted_usd_est": 0.0},
]
METRICS = {"updated": "2026-12-25", "stars": 0, "forks": 0,
           "installs_known": 0, "paid_teams": 0, "revenue_usd": 0}

class Badge(unittest.TestCase):
    def test_honest_zeros(self):
        svg = make_badge.badge_svg(METRICS)
        self.assertIn("0 stars", svg)
        self.assertIn("0 paid teams", svg)
        self.assertIn("$0 revenue", svg)

class WasteReport(unittest.TestCase):
    def test_escapes_and_labels_synthetic(self):
        page = waste_report_page.render(ROWS, "owner/repo", 10, synthetic=True)
        self.assertIn("synthetic demo data", page)
        self.assertIn("a::flaky&lt;one&gt;", page)
        self.assertNotIn("b::stable", page)  # only flakes listed
        self.assertIn("3.0 minutes", page)

    def test_no_flakes(self):
        page = waste_report_page.render([ROWS[1]], "o/r", 10)
        self.assertIn("No flaky tests detected", page)

class Digest(unittest.TestCase):
    def test_digest(self):
        d = weekly_digest.digest(ROWS, "owner/repo", 10, "2026-12-28", METRICS)
        self.assertIn("Top flakes", d)
        self.assertIn("Stars 0", d)
        self.assertIn("Revenue $0", d)

    def test_clean_week(self):
        d = weekly_digest.digest([ROWS[1]], "o/r", 10, "2026-12-28")
        self.assertIn("No flaky tests detected", d)

if __name__ == "__main__":
    unittest.main()
