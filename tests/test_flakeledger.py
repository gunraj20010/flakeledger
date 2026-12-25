"""Core tests for flakeledger.analyse and the quarantine threshold.

Synthetic JUnit files only; no network, no customer data.
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import flakeledger


def write_run(directory, index, cases):
    """cases: list of (classname, name, status, seconds)."""
    parts = ['<?xml version="1.0"?><testsuite>']
    for classname, name, status, secs in cases:
        inner = {"fail": "<failure/>", "skip": "<skipped/>", "pass": ""}[status]
        parts.append(
            f'<testcase classname="{classname}" name="{name}" time="{secs}">'
            f"{inner}</testcase>"
        )
    parts.append("</testsuite>")
    path = os.path.join(directory, f"run-{index:02d}.xml")
    with open(path, "w") as fh:
        fh.write("".join(parts))
    return path


class TestAnalyse(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def runs(self, statuses, secs=60.0, name="test_flaky"):
        return [
            write_run(self.dir, i, [("Suite", name, s, secs)])
            for i, s in enumerate(statuses)
        ]

    def test_flaky_requires_both_outcomes(self):
        rows = flakeledger.analyse(self.runs(["pass", "fail", "pass"]))
        self.assertTrue(rows[0]["flaky"])
        self.assertEqual(rows[0]["transitions"], 2)

    def test_always_failing_is_broken_not_flaky(self):
        rows = flakeledger.analyse(self.runs(["fail"] * 6))
        self.assertFalse(rows[0]["flaky"])
        self.assertEqual(rows[0]["wasted_minutes_est"], 0.0)

    def test_skips_are_ignored(self):
        rows = flakeledger.analyse(self.runs(["pass", "skip", "skip"]))
        self.assertEqual(rows[0]["runs"], 1)
        self.assertFalse(rows[0]["flaky"])

    def test_waste_is_fails_times_avg_seconds(self):
        rows = flakeledger.analyse(self.runs(["fail", "pass", "fail", "pass"]))
        self.assertEqual(rows[0]["wasted_minutes_est"], 2.0)  # 2 fails x 60s

    def test_quarantine_threshold(self):
        # 10 runs, 1 fail = 10% fail rate: quarantined.
        files = self.runs(["fail"] + ["pass"] * 9)
        out = os.path.join(self.dir, "q.json")
        flakeledger.main([*files, "--quarantine", out])
        with open(out) as fh:
            self.assertEqual(json.load(fh)["quarantine"], ["Suite::test_flaky"])

    def test_quarantine_needs_five_runs(self):
        # Flaky and 25% fail rate, but only 4 runs: not quarantined.
        files = self.runs(["fail", "pass", "pass", "pass"])
        out = os.path.join(self.dir, "q.json")
        flakeledger.main([*files, "--quarantine", out])
        with open(out) as fh:
            self.assertEqual(json.load(fh)["quarantine"], [])


if __name__ == "__main__":
    unittest.main()
