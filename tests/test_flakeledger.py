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
            q=json.load(fh)["quarantine"]; self.assertEqual([e["test"] for e in q], ["Suite::test_flaky"]); self.assertIn("expires_on", q[0])

    def test_quarantine_needs_five_runs(self):
        # Flaky and 25% fail rate, but only 4 runs: not quarantined.
        files = self.runs(["fail", "pass", "pass", "pass"])
        out = os.path.join(self.dir, "q.json")
        flakeledger.main([*files, "--quarantine", out])
        with open(out) as fh:
            self.assertEqual(json.load(fh)["quarantine"], [])




class TestPayloadPreview(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.file = write_run(self.dir, 0, [("Suite", "test_a", "pass", 1.5),
                                           ("Suite", "test_b", "fail", 2.0)])

    def test_payload_exactly_nine_fields(self):
        recs = flakeledger.build_payload([self.file], repo_id="o/r",
                                         run_id="42", commit_sha="abc",
                                         branch="main", timestamp="t")
        self.assertEqual(len(recs), 2)
        for r in recs:
            self.assertEqual(tuple(r), flakeledger.PAYLOAD_FIELDS)
            self.assertEqual(len(r), 9)
        self.assertEqual(recs[0]["test_id"], "Suite::test_a")
        self.assertEqual(recs[1]["status"], "fail")

    def test_preview_sends_nothing(self):
        import contextlib, io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = flakeledger.main([self.file, "--preview", "--payload-file", ""])
        self.assertEqual(rc, 0)
        self.assertIn("dry-run — nothing uploaded", out.getvalue())
        self.assertIn('"test_id": "Suite::test_a"', out.getvalue())

    def test_preview_caps_sample_but_file_has_all(self):
        import contextlib, io, json, os, tempfile
        cases = "".join(
            f'<testcase classname="S" name="t{i}" time="1"/>'
            for i in range(50))
        with tempfile.TemporaryDirectory() as d:
            xml = os.path.join(d, "junit.xml")
            payload = os.path.join(d, "payload.json")
            with open(xml, "w") as fh:
                fh.write(f'<testsuite name="S" tests="50">{cases}</testsuite>')
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = flakeledger.main([xml, "--preview",
                                       "--payload-file", payload])
            self.assertEqual(rc, 0)
            text = out.getvalue()
            self.assertIn("Showing 3 of 50 records", text)
            self.assertNotIn('"test_id": "S::t49"', text)
            with open(payload) as fh:
                self.assertEqual(len(json.load(fh)), 50)

    def test_no_preview_hides_payload_section(self):
        # preview: "false" must keep test ids out of the job summary.
        import contextlib, io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = flakeledger.main([self.file, "--no-preview",
                                   "--payload-file", ""])
        self.assertEqual(rc, 0)
        self.assertNotIn("Payload preview", out.getvalue())
        self.assertNotIn('"test_id"', out.getvalue())

    def test_json_stdout_is_pure_json(self):
        # --json consumers pipe stdout into a parser; the markdown
        # preview section used to corrupt it.
        import contextlib, io, json
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = flakeledger.main([self.file, "--json",
                                   "--payload-file", ""])
        self.assertEqual(rc, 0)
        rows = json.loads(out.getvalue())
        self.assertTrue(rows)

    def test_upload_without_url_warns_never_breaks_build(self):
        import contextlib, io
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), \
             contextlib.redirect_stderr(err):
            self.assertEqual(flakeledger.main(
                [self.file, "--upload", "--payload-file", ""]), 0)
        self.assertIn("nothing sent", err.getvalue())

    def test_mistyped_numeric_inputs_never_break_build_or_json(self):
        import contextlib, io, json
        for rate in ("nan", "inf", "-1"):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), \
                 contextlib.redirect_stderr(err):
                rc = flakeledger.main([self.file, "--json",
                                       "--minute-rate", rate,
                                       "--flake-threshold", "nan",
                                       "--quarantine-days", "-3",
                                       "--payload-file", ""])
            self.assertEqual(rc, 0)
            rows = json.loads(out.getvalue())  # strict JSON, no NaN
            self.assertTrue(all(r["wasted_usd_est"] >= 0 for r in rows))
            self.assertIn("minute-rate", err.getvalue())

    def test_upload_only_when_opted_in(self):
        sent = {}
        orig = flakeledger.upload_payload
        flakeledger.upload_payload = lambda recs, url, api_key="": sent.update(
            n=len(recs), url=url, api_key=api_key) or 201
        try:
            import contextlib, io
            with contextlib.redirect_stdout(io.StringIO()):
                flakeledger.main([self.file, "--preview", "--payload-file", ""])
            self.assertEqual(sent, {})  # preview never uploads
            with contextlib.redirect_stdout(io.StringIO()):
                rc = flakeledger.main([self.file, "--upload",
                                       "--upload-url", "https://example.invalid/ingest", "--api-key", "k1",
                                       "--payload-file", ""])
            self.assertEqual(rc, 0)
            self.assertEqual(sent["n"], 2); self.assertEqual(sent["api_key"], "k1")
        finally:
            flakeledger.upload_payload = orig


class TestHashMode(unittest.TestCase):
    def test_hash_stable_salted_and_opaque(self):
        h1 = flakeledger.hash_test_id("Suite::test_a", "salt1")
        self.assertEqual(h1, flakeledger.hash_test_id("Suite::test_a", "salt1"))
        self.assertNotEqual(h1, flakeledger.hash_test_id("Suite::test_a", "salt2"))
        self.assertNotEqual(h1, flakeledger.hash_test_id("Suite::test_b", "salt1"))
        self.assertTrue(h1.startswith("sha256:"))
        self.assertNotIn("test_a", h1)

    def test_hash_mode_payload_has_no_plain_names(self):
        d = tempfile.mkdtemp()
        f = write_run(d, 0, [("Secret", "test_customer_x", "pass", 1.0)])
        recs = flakeledger.build_payload([f], hash_names=True, hash_salt="s")
        self.assertNotIn("customer", json.dumps(recs))
        self.assertTrue(recs[0]["test_id"].startswith("sha256:"))

class TestGithubOutputs(unittest.TestCase):
    def test_outputs_are_numeric_and_correct(self):
        d = tempfile.mkdtemp()
        files = [write_run(d, i, [("Suite", "test_flaky", s, 60.0),
                                  ("Suite", "test_ok", "pass", 10.0)])
                 for i, s in enumerate(
                     ["pass", "fail", "pass", "fail", "pass", "fail"])]
        rows = flakeledger.analyse(files, minute_rate=0.01)
        out = flakeledger.summary_outputs(rows)
        self.assertEqual(out["flaky-count"], "1")
        self.assertEqual(out["quarantine-count"], "1")
        self.assertEqual(out["wasted-minutes-est"], "3.00")  # 3 fails x 60s
        self.assertEqual(out["wasted-usd-est"], "0.0300")
        self.assertNotIn("test_flaky", json.dumps(out))

    def test_headline_line_for_step_log(self):
        d = tempfile.mkdtemp()
        files = [write_run(d, i, [("Suite", "test_flaky", s, 60.0)])
                 for i, s in enumerate(
                     ["pass", "fail", "pass", "fail", "pass", "fail"])]
        rows = flakeledger.analyse(files, minute_rate=0.01)
        line = flakeledger.headline_line(rows, 6)
        self.assertIn("1 flaky test(s) across 6 run(s)", line)
        self.assertIn("1 quarantine candidate(s)", line)
        self.assertIn("job summary", line)
        self.assertNotIn("test_flaky", line)  # counts only, no names
        clean = flakeledger.headline_line([], 1)
        self.assertIn("no flaky tests detected across 1 run(s)", clean)

    def test_write_github_outputs_appends_and_noops(self):
        self.assertEqual(flakeledger.write_github_outputs([], ""), {})
        d = tempfile.mkdtemp()
        path = os.path.join(d, "out.txt")
        with open(path, "w") as fh:
            fh.write("existing=1\n")
        flakeledger.write_github_outputs([], path)
        with open(path) as fh:
            body = fh.read()
        self.assertIn("existing=1\n", body)
        self.assertIn("flaky-count=0\n", body)

    def test_action_yml_declares_outputs(self):
        path = os.path.join(os.path.dirname(__file__), "..", "action.yml")
        with open(path) as fh:
            yml = fh.read()
        for key in ("flaky-count", "quarantine-count",
                    "wasted-minutes-est", "wasted-usd-est"):
            self.assertIn(f"steps.flakeledger.outputs.{key}", yml)

    def test_action_yml_marketplace_description_fits(self):
        # GitHub Marketplace rejects action descriptions of 125+ chars;
        # ours was 156, which could have blocked the founder publish click.
        path = os.path.join(os.path.dirname(__file__), "..", "action.yml")
        with open(path) as fh:
            yml = fh.read()
        desc = next(l.split("description:", 1)[1].strip()
                    for l in yml.splitlines()
                    if l.startswith("description:"))
        self.assertLess(len(desc), 125)
        self.assertNotIn(": ", desc)  # unquoted colon breaks action.yml YAML
        for fmt in ("JUnit", "Jest", "Playwright", "pytest", "Mocha",
                    "RSpec", "Cucumber", "TAP", "TestNG", "Allure",
                    "Robot", "Newman", "TeamCity", "CTRF"):
            self.assertIn(fmt, desc)



class TestAllureFormat(unittest.TestCase):
    """Allure allure-results/*-result.json (one file per test)
    previously read as 'no results found'."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def write(self, name, body):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(body)
        return path

    def test_allure_statuses_params_duration_and_retry(self):
        base = {"historyId": "h1", "testCaseId": "t1",
                "fullName": "com.acme.LoginTest.logsIn",
                "name": "logsIn", "stage": "finished"}
        fail = self.write("allure-results/a-result.json", json.dumps(
            {**base, "uuid": "a", "status": "failed",
             "start": 1000, "stop": 2500,
             "parameters": [{"name": "user", "value": "alice"}]}))
        ok = self.write("allure-results/b-result.json", json.dumps(
            {**base, "uuid": "b", "status": "passed",
             "start": 3000, "stop": 4200,
             "parameters": [{"name": "user", "value": "alice"}]}))
        broken = self.write("allure-results/c-result.json", json.dumps(
            {**base, "uuid": "c", "status": "broken",
             "fullName": "com.acme.LoginTest.setUp",
             "start": "bad", "stop": None}))
        skipped = self.write("allure-results/d-result.json", json.dumps(
            {**base, "uuid": "d", "status": "skipped",
             "fullName": "com.acme.LoginTest.notReady",
             "start": 5000, "stop": 4000}))
        self.assertEqual(flakeledger.parse_run_list(fail),
                         [("com.acme.LoginTest.logsIn(alice)", "fail", 1.5)])
        self.assertEqual(flakeledger.parse_run_list(broken),
                         [("com.acme.LoginTest.setUp", "fail", 0.0)])
        self.assertEqual(flakeledger.parse_run_list(skipped),
                         [("com.acme.LoginTest.notReady", "skip", 0.0)])
        found = flakeledger.autodetect_junit_files(self.dir)
        self.assertEqual(sorted(found),
                         sorted([fail, ok, broken, skipped]))
        rows = flakeledger.analyse(found)
        self.assertTrue(any(r["flaky"] and "logsIn" in r["test"]
                            for r in rows))

    def test_non_allure_json_degrades_not_crashes(self):
        for name, body in (
                ("allure-results/x-result.json",
                 '{"name": "t", "status": "passed"}'),
                ("allure-results/y-result.json",
                 '{"fullName": "t", "status": "weird"}')):
            path = self.write(name, body)
            good, bad = flakeledger.parseable_files([path])
            self.assertEqual((good, bad), ([], [path]))

class TestRobotFormat(unittest.TestCase):
    """Robot Framework output.xml previously read as 'no results'."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def write(self, name, body):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(body)
        return path

    def test_robot_statuses_suite_path_and_steps_ignored(self):
        path = self.write("results/output.xml", """<?xml version="1.0"?>
<robot generator="Robot 7.2" schemaversion="4">
 <suite id="s1" name="Tests">
  <suite id="s1-s1" name="Login">
   <test id="s1-s1-t1" name="Valid Login">
    <kw name="Input Text" owner="Browser">
     <status status="PASS" start="2026-12-28T10:00:00" elapsed="0.4"/>
    </kw>
    <status status="FAIL" start="2026-12-28T10:00:00" elapsed="2.5"/>
   </test>
   <test id="s1-s1-t2" name="Valid Login">
    <status status="PASS" start="2026-12-28T10:00:03" elapsed="1.5"/>
   </test>
   <test id="s1-s1-t3" name="Not Ready">
    <status status="SKIP" start="2026-12-28T10:00:05" elapsed="0"/>
   </test>
   <status status="FAIL" start="2026-12-28T10:00:00" elapsed="4.0"/>
  </suite>
  <status status="FAIL" start="2026-12-28T10:00:00" elapsed="4.0"/>
 </suite>
 <statistics><total><stat pass="1" fail="1" skip="1">All Tests</stat>
 </total></statistics>
</robot>""")
        self.assertEqual(flakeledger.parse_run_list(path), [
            ("Tests::Login::Valid Login", "fail", 2.5),
            ("Tests::Login::Valid Login", "pass", 1.5),
            ("Tests::Login::Not Ready", "skip", 0.0)])
        found = flakeledger.autodetect_junit_files(self.dir)
        self.assertIn(path, found)
        rows = flakeledger.analyse(found)
        self.assertTrue(any(r["flaky"] and "Valid Login" in r["test"]
                            for r in rows))

    def test_robot_old_format_duration_and_bad_values_degrade(self):
        path = self.write("output.xml", """<robot>
 <suite name="Old">
  <test name="Legacy"><status status="PASS"
   starttime="20261228 10:00:00.000" endtime="20261228 10:00:03.250"/>
  </test>
  <test name="Broken"><status status="FAIL" elapsed="NaN"/></test>
  <test name="NoStatus"></test>
 </suite></robot>""")
        self.assertEqual(flakeledger.parse_run_list(path), [
            ("Old::Legacy", "pass", 3.25),
            ("Old::Broken", "fail", 0.0)])
        self.assertIn(path, flakeledger.autodetect_junit_files(self.dir))
        empty = self.write("results/output.xml",
                           "<robot><suite name='E'>"
                           "<status status='PASS'/></suite></robot>")
        good, bad = flakeledger.parseable_files([empty])
        self.assertEqual((good, bad), ([], [empty]))

class TestPytestJsonFormat(unittest.TestCase):
    """pytest --json-report (.report.json) previously read as no results."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def write(self, name, body):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(body)
        return path

    def test_pytest_outcomes_stage_durations_and_rerun(self):
        def stage(outcome, secs):
            return {"outcome": outcome, "duration": secs}
        report = {
            "created": 1.0, "duration": 9.0, "exitcode": 1,
            "summary": {"passed": 2, "failed": 1, "error": 1,
                        "skipped": 1, "xfailed": 1, "total": 7,
                        "collected": 7},
            "collectors": [{"nodeid": "tests/test_login.py",
                            "outcome": "passed", "result": []}],
            "tests": [
                {"nodeid": "tests/test_login.py::test_ok[alice]",
                 "outcome": "rerun", "setup": stage("passed", 0.1),
                 "call": stage("failed", 1.9)},
                {"nodeid": "tests/test_login.py::test_ok[alice]",
                 "outcome": "passed", "setup": stage("passed", 0.1),
                 "call": stage("passed", 1.4),
                 "teardown": stage("passed", 0.0)},
                {"nodeid": "tests/test_login.py::test_bad",
                 "outcome": "failed", "call": stage("failed", 0.5)},
                {"nodeid": "tests/test_login.py::test_fixture",
                 "outcome": "error", "setup": stage("failed", 0.2)},
                {"nodeid": "tests/test_login.py::test_skip",
                 "outcome": "skipped", "setup": stage("skipped", 0.0)},
                {"nodeid": "tests/test_login.py::test_known",
                 "outcome": "xfailed", "call": stage("skipped", 0.3)},
                {"nodeid": "tests/test_login.py::test_surprise",
                 "outcome": "xpassed", "call": stage("passed", "bad")},
            ]}
        path = self.write(".report.json", json.dumps(report))
        self.assertEqual(flakeledger.parse_run_list(path), [
            ("tests/test_login.py::test_ok[alice]", "fail", 2.0),
            ("tests/test_login.py::test_ok[alice]", "pass", 1.5),
            ("tests/test_login.py::test_bad", "fail", 0.5),
            ("tests/test_login.py::test_fixture", "fail", 0.2),
            ("tests/test_login.py::test_skip", "skip", 0.0),
            ("tests/test_login.py::test_known", "skip", 0.3),
            ("tests/test_login.py::test_surprise", "pass", 0.0)])
        self.assertIn(path, flakeledger.autodetect_junit_files(self.dir))
        rows = flakeledger.analyse([path])
        self.assertTrue(any(r["flaky"] and "test_ok" in r["test"]
                            for r in rows))

    def test_summary_only_and_non_pytest_json_degrade(self):
        for name, body in (
                (".report.json",
                 '{"summary": {"passed": 3, "total": 3}}'),
                ("pytest-report.json",
                 '{"tests": [{"name": "t", "status": "passed"}]}'),
                ("test-results/report.json",
                 '{"summary": {}, "tests": [{"nodeid": "t",'
                 ' "outcome": "weird"}]}')):
            path = self.write(name, body)
            good, bad = flakeledger.parseable_files([path])
            self.assertEqual((good, bad), ([], [path]), name)

class TestNewmanFormat(unittest.TestCase):
    """Newman/Postman JSON previously read as no results."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def write(self, name, body):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(body)
        return path

    def test_executions_assertions_errors_and_iterations(self):
        def execution(name, iteration, assertions, ms, error=None):
            e = {"cursor": {"iteration": iteration},
                 "item": {"name": name},
                 "assertions": assertions,
                 "response": {"code": 200, "responseTime": ms}}
            if error:
                e["requestError"] = error
            return e
        report = {
            "collection": {"info": {"name": "Checkout API"}},
            "run": {"stats": {"assertions": {"total": 5}},
                    "executions": [
                        execution("GET cart", 0,
                                  [{"assertion": "200 OK"}], 250),
                        execution("POST pay", 0,
                                  [{"assertion": "200 OK",
                                    "error": {"name": "AssertionError"}}],
                                  1500),
                        execution("GET cart", 1,
                                  [{"assertion": "200 OK"}], "bad"),
                        execution("POST pay", 1, [], 0,
                                  error={"code": "ECONNRESET"}),
                        execution("GET legacy", 1,
                                  [{"assertion": "old",
                                    "skipped": True}], 10),
                    ]}}
        path = self.write("test-results/newman.json", json.dumps(report))
        self.assertEqual(flakeledger.parse_run_list(path), [
            ("Checkout API::GET cart[0]", "pass", 0.25),
            ("Checkout API::POST pay[0]", "fail", 1.5),
            ("Checkout API::GET cart[1]", "pass", 0.0),
            ("Checkout API::POST pay[1]", "fail", 0.0),
            ("Checkout API::GET legacy[1]", "skip", 0.01)])
        self.assertIn(path, flakeledger.autodetect_junit_files(self.dir))

    def test_non_newman_json_degrades_and_junit_dirs_autodetect(self):
        for name, body in (
                ("test-results/newman.json",
                 '{"run": {"executions": []}, "collection": {}}'),
                ("test-results/report.json",
                 '{"run": {"executions": [{"item": {"name": "x"}}]}}')):
            path = self.write(name, body)
            good, bad = flakeledger.parseable_files([path])
            self.assertEqual((good, bad), ([], [path]), name)
        junit = ('<testsuite><testcase classname="A" name="t" '
                 'time="1"/></testsuite>')
        for name in ("bazel-testlogs/pkg/test.xml",
                     "target/test-reports/TEST-A.xml",
                     "tests_output/TEST-A.xml"):
            path = self.write(name, junit)
            self.assertIn(path,
                          flakeledger.autodetect_junit_files(self.dir),
                          name)

class TestTeamCityFormat(unittest.TestCase):
    """TeamCity service messages previously read as no results."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def write(self, name, body):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(body)
        return path

    def test_suites_flows_escapes_retry_and_crash(self):
        log = "\n".join([
            "PHPUnit 11 by Sebastian Bergmann",
            "##teamcity[testSuiteStarted name='Checkout' flowId='1']",
            "##teamcity[testStarted name='testPays' flowId='1']",
            "##teamcity[testFailed name='testPays' message='nope' flowId='1']",
            "##teamcity[testFinished name='testPays' duration='1500' flowId='1']",
            "##teamcity[testStarted name='testPays' flowId='1']",
            "##teamcity[testFinished name='testPays' duration='900' flowId='1']",
            "##teamcity[testSuiteStarted name='Other' flowId='2']",
            "##teamcity[testStarted name='it|'s |[fast|]' flowId='2']",
            "##teamcity[testIgnored name='it|'s |[fast|]' flowId='2']",
            "##teamcity[testFinished name='it|'s |[fast|]' duration='bad' flowId='2']",
            "##teamcity[testSuiteFinished name='Other' flowId='2']",
            "##teamcity[testStarted name='testCrashes' flowId='1']",
            "##teamcity[testFailed name='testCrashes' flowId='1']",
            "##teamcity[testSuiteFinished name='Checkout' flowId='1']",
        ])
        path = self.write("test-results/teamcity.txt", log)
        self.assertEqual(flakeledger.parse_run_list(path), [
            ("Checkout::testPays", "fail", 1.5),
            ("Checkout::testPays", "pass", 0.9),
            ("Other::it's [fast]", "skip", 0.0),
            ("Checkout::testCrashes", "fail", 0.0)])
        self.assertIn(path, flakeledger.autodetect_junit_files(self.dir))

    def test_plain_log_degrades(self):
        path = self.write("test-results/teamcity.log",
                          "all good\n##teamcity[buildStatisticValue "
                          "key='x' value='1']\n")
        good, bad = flakeledger.parseable_files([path])
        self.assertEqual((good, bad), ([], [path]))


class TestAnnotations(unittest.TestCase):
    def _rows(self, n_candidates=1):
        d = tempfile.mkdtemp()
        cases = [(f"Suite", f"test_flaky_{i}", None, 60.0)
                 for i in range(n_candidates)]
        files = []
        for run, status in enumerate(
                ["pass", "fail", "pass", "fail", "pass", "fail"]):
            files.append(write_run(
                d, run, [(c, n, status, secs) for c, n, _, secs in cases]))
        return flakeledger.analyse(files)

    def test_annotation_for_quarantine_candidate(self):
        lines = flakeledger.annotation_lines(self._rows())
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith(
            "::warning title=FlakeLedger flaky test::"))
        self.assertIn("test_flaky_0", lines[0])
        self.assertIn("3/6 runs", lines[0])

    def test_annotations_capped_with_overflow_line(self):
        lines = flakeledger.annotation_lines(self._rows(12), limit=10)
        self.assertEqual(len(lines), 11)
        self.assertIn("2 more quarantine candidates", lines[-1])

    def test_no_annotations_when_clean(self):
        d = tempfile.mkdtemp()
        files = [write_run(d, i, [("Suite", "test_ok", "pass", 1.0)])
                 for i in range(6)]
        self.assertEqual(
            flakeledger.annotation_lines(flakeledger.analyse(files)), [])

    def test_annotation_escapes_workflow_command_injection(self):
        rows = [{"test": "evil%0A::error::pwned\nnext", "flaky": True,
                 "fail_rate": 0.5, "runs": 6, "fails": 3,
                 "wasted_minutes_est": 1.0}]
        line = flakeledger.annotation_lines(rows)[0]
        self.assertNotIn("\n", line)
        self.assertIn("%250A", line)   # literal % escaped first
        self.assertIn("%0Anext", line)  # real newline escaped

    def test_action_yml_wires_annotations(self):
        path = os.path.join(os.path.dirname(__file__), "..", "action.yml")
        with open(path) as fh:
            yml = fh.read()
        self.assertIn("annotations:", yml)
        self.assertIn("flakeledger-annotations.txt", yml)


class TestZeroConfig(unittest.TestCase):
    """First install must never break a customer's build."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.cwd = os.getcwd()
        os.chdir(self.dir)

    def tearDown(self):
        os.chdir(self.cwd)

    def test_glob_pattern_expanded_internally(self):
        write_run(self.dir, 0, [("S", "t", "pass", 1.0)])
        write_run(self.dir, 1, [("S", "t", "fail", 1.0)])
        files, unmatched = flakeledger.resolve_junit_files(
            [os.path.join(self.dir, "run-*.xml")])
        self.assertEqual(len(files), 2)
        self.assertEqual(unmatched, [])

    def test_unmatched_glob_warns_and_exits_zero(self):
        self.assertEqual(flakeledger.main(["nope/*.xml"]), 0)

    def test_unmatched_glob_strict_exits_two(self):
        self.assertEqual(flakeledger.main(["--strict", "nope/*.xml"]), 2)

    def test_autodetect_finds_test_results(self):
        sub = os.path.join(self.dir, "test-results")
        os.makedirs(sub)
        write_run(sub, 0, [("S", "t", "pass", 1.0)])
        found = flakeledger.autodetect_junit_files(self.dir)
        self.assertEqual(len(found), 1)
        self.assertEqual(flakeledger.main([]), 0)

    def test_autodetect_skips_node_modules(self):
        sub = os.path.join(self.dir, "node_modules", "pkg")
        os.makedirs(sub)
        write_run(sub, 0, [("S", "t", "pass", 1.0)])
        # write_run names it run-00.xml; rename to a junit name to prove
        # the skip is by directory, not by filename.
        os.rename(os.path.join(sub, "run-00.xml"),
                  os.path.join(sub, "junit.xml"))
        self.assertEqual(flakeledger.autodetect_junit_files(self.dir), [])

    def test_corrupt_xml_skipped_not_fatal(self):
        good = write_run(self.dir, 0, [("S", "t", "pass", 1.0)])
        bad = os.path.join(self.dir, "run-99.xml")
        with open(bad, "w") as fh:
            fh.write("not xml at all")
        self.assertEqual(flakeledger.main([good, bad]), 0)

    def test_autodetect_finds_rspec_and_results_dirs(self):
        for sub in (os.path.join("spec", "reports"), "results"):
            path = os.path.join(self.dir, sub)
            os.makedirs(path)
            write_run(path, 0, [("S", "t", "pass", 1.0)])
        self.assertEqual(len(flakeledger.autodetect_junit_files(self.dir)), 2)

    def test_non_junit_xml_is_not_a_run(self):
        # Coverage/config XML in reports/ must not become an empty
        # "0 tests" report for a first installer.
        sub = os.path.join(self.dir, "reports")
        os.makedirs(sub)
        with open(os.path.join(sub, "coverage.xml"), "w") as fh:
            fh.write("<coverage><packages/></coverage>")
        good, bad = flakeledger.parseable_files(
            flakeledger.autodetect_junit_files(self.dir))
        self.assertEqual(good, [])
        self.assertEqual(len(bad), 1)
        self.assertEqual(flakeledger.main([]), 0)

    def test_action_yml_junit_glob_optional(self):
        path = os.path.join(os.path.dirname(__file__), "..", "action.yml")
        with open(path) as fh:
            yml = fh.read()
        self.assertIn("required: false", yml)
        self.assertIn('"$FL_JUNIT_GLOB"', yml)


class TestHistoryStore(unittest.TestCase):
    """Cross-run history: one JUnit file per CI run must still detect
    flakes from the second run on (the normal install)."""
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = os.path.join(self.dir, ".flakeledger", "history.json")

    def run_once(self, index, status, run_id):
        path = write_run(self.dir, index, [("Suite", "test_flaky", status, 60.0)])
        out = os.path.join(self.dir, f"payload-{index}.json")
        return flakeledger.main([path, "--history-store", self.store,
                                 "--run-id", run_id,
                                 "--payload-file", out])

    def test_second_run_detects_flake_from_history(self):
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(self.run_once(0, "pass", "run-1"), 0)
        self.assertIn("Building history: 1 run(s)", buf.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(self.run_once(1, "fail", "run-2"), 0)
        report = buf.getvalue()
        self.assertIn("Runs analysed: 2", report)
        self.assertIn("Flaky tests: 1", report)
        self.assertIn("Suite::test_flaky", report)

    def test_many_files_one_run_counts_as_one_run(self):
        # Maven/Gradle first install: dozens of per-class XML files in
        # a single run must report 1 run (building history), not dozens.
        import contextlib, io
        files = [write_run(self.dir, i, [(f"Suite{i}", "t", "pass", 1.0)])
                 for i in range(12)]
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            rc = flakeledger.main([*files, "--history-store", self.store,
                                   "--run-id", "run-1",
                                   "--payload-file",
                                   os.path.join(self.dir, "p.json")])
        self.assertEqual(rc, 0)
        self.assertIn("Building history: 1 run(s)", buf.getvalue())
        # Shards share one run_id in the store: per-file ids made one
        # 60-shard run evict every prior run from the 50-run cap.
        records = flakeledger.load_history_store(self.store)
        self.assertEqual({r["run_id"] for r in records}, {"run-1"})

    def test_sharded_run_does_not_evict_prior_history(self):
        files = [write_run(self.dir, i, [(f"Suite{i}", "t", "pass", 1.0)])
                 for i in range(60)]
        recs = flakeledger.build_payload(files, run_id="999",
                                         single_run=True)
        self.assertEqual({r["run_id"] for r in recs}, {"999"})
        prior = [{"run_id": str(i), "test_id": "S::t", "status": "pass",
                  "duration_seconds": 1.0} for i in range(10)]
        merged = flakeledger.update_history_store(self.store, prior, recs)
        self.assertEqual(
            len({r["run_id"] for r in merged if r["test_id"] == "S::t"}), 10)

    def test_legacy_shard_run_ids_collapse_on_load(self):
        os.makedirs(os.path.dirname(self.store))
        with open(self.store, "w") as fh:
            json.dump([{"run_id": f"999-{i}", "test_id": "S::t",
                        "status": "pass"} for i in range(5)], fh)
        records = flakeledger.load_history_store(self.store)
        self.assertEqual({r["run_id"] for r in records}, {"999"})

    def test_rerun_same_run_id_does_not_double_count(self):
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()):
            self.run_once(0, "pass", "run-1")
            self.run_once(0, "pass", "run-1")
        records = flakeledger.load_history_store(self.store)
        self.assertEqual(len(records), 1)

    def test_corrupt_store_is_empty_history_not_fatal(self):
        os.makedirs(os.path.dirname(self.store))
        with open(self.store, "w") as fh:
            fh.write("{not json")
        self.assertEqual(flakeledger.load_history_store(self.store), [])
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.run_once(0, "pass", "run-1"), 0)

    def test_store_caps_at_max_runs(self):
        prior = [{"run_id": f"r{i}", "test_id": "S::t", "status": "pass",
                  "duration_seconds": 1.0} for i in range(60)]
        current = [{"run_id": "r60", "test_id": "S::t", "status": "fail",
                    "duration_seconds": 1.0}]
        merged = flakeledger.update_history_store(self.store, prior, current)
        self.assertEqual(len({r["run_id"] for r in merged}),
                         flakeledger.MAX_HISTORY_RUNS)
        self.assertEqual(merged[-1]["run_id"], "r60")

    def test_no_results_report_gives_exact_runner_commands(self):
        # First-install failure mode: runner never emitted JUnit. The
        # job summary must hand over copy-paste lines, not a vague hint.
        text = flakeledger.no_results_report([], [])
        for needle in ("pytest --junitxml=test-results/junit.xml",
                       "--outputFile.junit=test-results/junit.xml",
                       "gotestsum --junitfile test-results/junit.xml",
                       "jest --json --outputFile=test-results/jest.json",
                       "junit-[hash].xml"):
            self.assertIn(needle, text)

    def test_unwritable_side_effects_never_break_build(self):
        # Read-only workspace: annotations/quarantine/payload/outputs
        # paths that cannot be written must warn, not crash (exit 0).
        directory = tempfile.mkdtemp()
        xml = write_run(directory, 0, [("Suite", "test_a", "pass", 1.0)])
        blocked = os.path.join(directory, "blocked")
        os.mkdir(blocked)  # a directory: open(..., "w") raises OSError
        old = os.environ.get("GITHUB_OUTPUT")
        os.environ["GITHUB_OUTPUT"] = blocked
        try:
            rc = flakeledger.main([
                xml, "--preview", "--payload-file", blocked,
                "--annotations", blocked, "--quarantine", blocked])
        finally:
            if old is None:
                os.environ.pop("GITHUB_OUTPUT", None)
            else:
                os.environ["GITHUB_OUTPUT"] = old
        self.assertEqual(rc, 0)

    def test_no_results_unwritable_side_effects_never_break_build(self):
        # First install with no JUnit yet + unwritable paths: the
        # no-results path must warn and exit 0, like the results path.
        directory = tempfile.mkdtemp()
        blocked = os.path.join(directory, "blocked")
        os.mkdir(blocked)
        old = os.environ.get("GITHUB_OUTPUT")
        os.environ["GITHUB_OUTPUT"] = blocked
        try:
            rc = flakeledger.main([
                os.path.join(directory, "nope", "*.xml"),
                "--payload-file", blocked,
                "--annotations", blocked, "--quarantine", blocked])
        finally:
            if old is None:
                os.environ.pop("GITHUB_OUTPUT", None)
            else:
                os.environ["GITHUB_OUTPUT"] = old
        self.assertEqual(rc, 0)

    def test_malformed_history_duration_never_crashes(self):
        # A hand-edited/corrupt history store with a non-numeric
        # duration must degrade to 0s, not crash the customer's build.
        rows = flakeledger.analyse([], history_records=[
            {"test_id": "S::t", "status": "pass",
             "duration_seconds": "abc"},
            {"test_id": "S::t", "status": "fail",
             "duration_seconds": None}])
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["flaky"])

    def test_action_yml_python_fallback_wired(self):
        path = os.path.join(os.path.dirname(__file__), "..", "action.yml")
        with open(path) as fh:
            yml = fh.read()
        self.assertIn("command -v python3 || command -v python", yml)
        self.assertIn("FlakeLedger skipped: no python3/python", yml)

    def test_action_yml_history_cache_wired(self):
        path = os.path.join(os.path.dirname(__file__), "..", "action.yml")
        with open(path) as fh:
            yml = fh.read()
        self.assertIn("actions/cache/restore@v4", yml)
        self.assertIn("actions/cache/save@v4", yml)
        self.assertIn("--history-store .flakeledger/history.json", yml)
        # Parallel/matrix jobs must not share one immutable cache key:
        # first save wins, other shards' history would silently vanish.
        key = ("flakeledger-history-${{ github.ref_name }}-"
               "${{ github.job }}-${{ strategy.job-index }}-"
               "${{ github.run_id }}")
        self.assertEqual(yml.count(key), 2)  # restore + save identical


if __name__ == "__main__":
    unittest.main()


class TestRealWorldJUnit(unittest.TestCase):
    """Shapes real pilots emit that must not silently lose flakes."""
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def write_raw(self, name, xml):
        path = os.path.join(self.dir, name)
        with open(path, "w") as fh:
            fh.write(xml)
        return path

    def test_retry_fail_then_pass_in_one_file_is_flaky(self):
        path = self.write_raw("retry.xml",
            '<testsuite>'
            '<testcase classname="S" name="t" time="60"><failure/></testcase>'
            '<testcase classname="S" name="t" time="60"/>'
            '</testsuite>')
        rows = flakeledger.analyse([path])
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["flaky"])
        self.assertEqual((rows[0]["runs"], rows[0]["fails"]), (2, 1))
        self.assertEqual(len(flakeledger.build_payload([path])), 2)

    def test_surefire_flaky_failure_rerun_is_flaky_not_clean_pass(self):
        # Surefire rerunFailingTestsCount: failed attempt(s) ride along
        # as <flakyFailure> children of a testcase that finally passes.
        path = self.write_raw("surefire.xml",
            '<testsuite>'
            '<testcase classname="S" name="t" time="60">'
            '<flakyFailure message="boom"/></testcase>'
            '<testcase classname="S" name="ok" time="5"/>'
            '</testsuite>')
        rows = {r["test"]: r for r in flakeledger.analyse([path])}
        self.assertTrue(rows["S::t"]["flaky"])
        self.assertEqual((rows["S::t"]["runs"], rows["S::t"]["fails"]), (2, 1))
        self.assertGreater(rows["S::t"]["wasted_minutes_est"], 0)
        self.assertFalse(rows["S::ok"]["flaky"])
        # Final status is still pass for parse_run / PR verdict.
        self.assertEqual(flakeledger.parse_run(path)["S::t"], ("pass", 60.0))
        self.assertEqual(len(flakeledger.build_payload([path])), 3)

    def test_surefire_rerun_failure_attempts_counted(self):
        path = self.write_raw("surefire-fail.xml",
            '<testsuite>'
            '<testcase classname="S" name="t" time="60">'
            '<rerunFailure message="a"/><rerunError message="b"/>'
            '<failure message="final"/></testcase>'
            '</testsuite>')
        rows = flakeledger.analyse([path])
        self.assertEqual((rows[0]["runs"], rows[0]["fails"]), (3, 3))
        self.assertFalse(rows[0]["flaky"])  # never passed: broken, not flaky
        self.assertEqual(flakeledger.parse_run(path)["S::t"], ("fail", 60.0))

    def test_namespaced_junit_is_found(self):
        path = self.write_raw("ns.xml",
            '<testsuite xmlns="urn:junit">'
            '<testcase classname="S" name="t" time="1"><failure/></testcase>'
            '</testsuite>')
        self.assertEqual(flakeledger.parse_run(path), {"S::t": ("fail", 1.0)})

    def test_malformed_time_does_not_sink_run(self):
        path = self.write_raw("bad.xml",
            '<testsuite><testcase classname="S" name="t" time="n/a"/></testsuite>')
        self.assertEqual(flakeledger.parse_run(path), {"S::t": ("pass", 0.0)})

    def test_nan_inf_negative_time_never_emits_invalid_json(self):
        # float() parses NaN/inf, so a runner emitting time="NaN" used
        # to poison averages, print NaN/Infinity (not JSON) and get
        # the payload rejected by hosted ingest; negatives priced
        # negative waste. All must degrade to 0 seconds.
        path = self.write_raw("nan.xml",
            '<testsuite>'
            '<testcase classname="S" name="t" time="NaN"/>'
            '<testcase classname="S" name="t" time="inf"><failure/></testcase>'
            '<testcase classname="S" name="u" time="-5"/>'
            '</testsuite>')
        rows = flakeledger.analyse([path], history_records=[
            {"test_id": "S::t", "status": "pass",
             "duration_seconds": float("nan")}])
        encoded = json.dumps(rows, allow_nan=False)  # raises if NaN/inf
        self.assertNotIn("NaN", encoded)
        self.assertTrue(all(r["avg_seconds"] >= 0 for r in rows))
        payload = flakeledger.build_payload([path])
        self.assertTrue(all(0 <= r["duration_seconds"] <= 86400
                            for r in payload))

    def test_pipe_and_backtick_in_name_do_not_break_table(self):
        rows = [{"test": "S::t|a`b", "runs": 10, "fails": 5, "passes": 5,
                 "flaky": True, "transitions": 9, "fail_rate": 0.5,
                 "avg_seconds": 60, "wasted_minutes_est": 5.0,
                 "wasted_usd_est": 0.03}]
        md = flakeledger.report_md(rows, 10)
        self.assertIn("S::t\\|a'b", md)

    def test_first_run_report_has_value_before_history(self):
        # Run 1 can detect no flakes; the report must still show the
        # slowest tests and latest failures or new installs get removed.
        path = self.write_raw("run1.xml",
            '<testsuite>'
            '<testcase classname="S" name="slow" time="120"/>'
            '<testcase classname="S" name="fast" time="10"/>'
            '<testcase classname="S" name="broken" time="30">'
            '<failure/></testcase>'
            '</testsuite>')
        rows = flakeledger.analyse([path])
        md = flakeledger.report_md(rows, 1)
        self.assertIn("No flaky tests detected", md)
        self.assertIn("Slowest tests (latest run)", md)
        self.assertIn("Total test time: 2.7 minutes across 3 tests", md)
        self.assertIn("1 failing in the latest run", md)
        self.assertIn("| `S::slow` | 120.0 | 75% |", md)

    def test_always_failing_named_broken_not_flaky(self):
        # Never-passed tests are not flaky, so they were invisible in the
        # default report: a real red read as "no flaky tests". They must
        # be named as broken (never quarantine), but a single first
        # failure is not enough evidence to call a test broken.
        def row(name, runs, fails):
            return {"test": name, "runs": runs, "fails": fails,
                    "passes": runs - fails, "flaky": 0 < fails < runs,
                    "transitions": 0, "fail_rate": fails / runs,
                    "avg_seconds": 10, "last_status":
                    "fail" if fails else "pass", "last_seconds": 10,
                    "wasted_minutes_est": 0, "wasted_usd_est": 0}
        md = flakeledger.report_md(
            [row("S::broken", 6, 6), row("S::new_fail", 1, 1),
             row("S::ok", 6, 0)], 6)
        self.assertIn("Always failing (broken, not flaky)", md)
        self.assertIn("`S::broken` — failed 6/6 runs", md)
        self.assertNotIn("S::new_fail` — failed", md)
        quarantine = [ln for ln in md.splitlines()
                      if ln.startswith("Quarantine candidates")][0]
        self.assertNotIn("S::broken", quarantine)

    def test_report_without_timing_data_omits_slowest(self):
        rows = [{"test": "S::t", "runs": 1, "fails": 0, "passes": 1,
                 "flaky": False, "transitions": 0, "fail_rate": 0,
                 "avg_seconds": 0, "wasted_minutes_est": 0,
                 "wasted_usd_est": 0}]
        md = flakeledger.report_md(rows, 1)
        self.assertNotIn("Slowest tests", md)


class TestDotNetFormats(unittest.TestCase):
    """dotnet test emits TRX by default; NUnit/xUnit XML via loggers.
    None contain <testcase>, so .NET installs read as 'no results'."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def write(self, name, body):
        path = os.path.join(self.dir, name)
        with open(path, "w") as fh:
            fh.write(body)
        return path

    def test_trx_namespaced(self):
        path = self.write("results.trx",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<TestRun xmlns="http://microsoft.com/schemas/VisualStudio/'
            'TeamTest/2010"><Results>'
            '<UnitTestResult testName="Ns.Class.Flaky" outcome="Failed" '
            'duration="00:00:02.5000000"/>'
            '<UnitTestResult testName="Ns.Class.Ok" outcome="Passed" '
            'duration="00:01:00"/>'
            '<UnitTestResult testName="Ns.Class.Off" '
            'outcome="NotExecuted" duration="00:00:00"/>'
            '</Results></TestRun>')
        self.assertEqual(flakeledger.parse_run_list(path), [
            ("Ns.Class.Flaky", "fail", 2.5),
            ("Ns.Class.Ok", "pass", 60.0),
            ("Ns.Class.Off", "skip", 0.0)])

    def test_trx_bad_duration_degrades(self):
        self.assertEqual(flakeledger._trx_seconds("garbage"), 0.0)
        self.assertEqual(flakeledger._trx_seconds("1.02:00:00"), 93600.0)
        self.assertEqual(flakeledger._trx_seconds(""), 0.0)

    def test_nunit3_leaf_only(self):
        path = self.write("nunit.xml",
            '<test-run><test-suite type="Assembly" result="Failed">'
            '<test-case fullname="Ns.Class.Flaky" result="Failed" '
            'duration="1.25"/>'
            '<test-case fullname="Ns.Class.Ok" result="Passed" '
            'duration="0.5"/>'
            '<test-case fullname="Ns.Class.Off" result="Skipped" '
            'duration="0"/>'
            '</test-suite></test-run>')
        self.assertEqual(flakeledger.parse_run_list(path), [
            ("Ns.Class.Flaky", "fail", 1.25),
            ("Ns.Class.Ok", "pass", 0.5),
            ("Ns.Class.Off", "skip", 0.0)])

    def test_xunit(self):
        path = self.write("xunit.xml",
            '<assemblies><assembly><collection>'
            '<test name="Ns.Class.Flaky" type="Ns.Class" method="Flaky" '
            'result="Fail" time="3.0"/>'
            '<test name="Ns.Class.Ok" type="Ns.Class" method="Ok" '
            'result="Pass" time="1.0"/>'
            '</collection></assembly></assemblies>')
        self.assertEqual(flakeledger.parse_run_list(path), [
            ("Ns.Class.Flaky", "fail", 3.0),
            ("Ns.Class.Ok", "pass", 1.0)])

    def test_dotnet_flake_across_runs_and_autodetect(self):
        os.makedirs(os.path.join(self.dir, "TestResults"))
        for i, outcome in enumerate(["Failed", "Passed"]):
            with open(os.path.join(
                    self.dir, "TestResults", f"r{i}.trx"), "w") as fh:
                fh.write('<TestRun><Results><UnitTestResult '
                         f'testName="Ns.Class.Flaky" outcome="{outcome}" '
                         'duration="00:00:10"/></Results></TestRun>')
        found = flakeledger.autodetect_junit_files(self.dir)
        self.assertEqual(len(found), 2)
        rows = flakeledger.analyse(found)
        self.assertTrue(rows[0]["flaky"])
        self.assertEqual(rows[0]["wasted_minutes_est"], 0.17)


class TestCtrfFormat(unittest.TestCase):
    """CTRF JSON (Playwright/Jest/Vitest/Cypress reporters) previously
    read as 'no results found'."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def write(self, name, body):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(body)
        return path

    def test_ctrf_basic_and_retry_flake(self):
        path = self.write("ctrf/ctrf-report.json", json.dumps({"results": {
            "tests": [
                {"name": "flaky one", "suite": ["auth", "login"],
                 "status": "passed", "duration": 2500, "retries": 2,
                 "flaky": True},
                {"name": "ok", "suite": "auth", "status": "passed",
                 "duration": 500},
                {"name": "broken", "status": "failed", "duration": 1000},
                {"name": "off", "status": "skipped", "duration": 0},
            ]}}))
        self.assertEqual(flakeledger.parse_run_list(path), [
            ("auth > login::flaky one", "fail", 2.5),
            ("auth > login::flaky one", "fail", 2.5),
            ("auth > login::flaky one", "pass", 2.5),
            ("auth::ok", "pass", 0.5),
            ("broken", "fail", 1.0),
            ("off", "skip", 0.0)])

    def test_ctrf_bad_values_degrade(self):
        path = self.write("ctrf-report.json", json.dumps({"results": {
            "tests": [
                {"name": "x", "status": "passed", "duration": "NaN",
                 "retries": "many"},
                {"name": "", "status": "passed", "duration": 1},
                {"name": "y", "status": "weird", "duration": 1},
                "junk",
            ]}}))
        self.assertEqual(flakeledger.parse_run_list(path),
                         [("x", "pass", 0.0)])

    def test_non_ctrf_json_is_not_a_run(self):
        path = self.write("ctrf/package.json", '{"name": "app"}')
        good, bad = flakeledger.parseable_files([path])
        self.assertEqual((good, bad), ([], [path]))

    def test_ctrf_autodetect_and_analyse(self):
        for i, status in enumerate(["failed", "passed"]):
            self.write(f"ctrf/run{i}/ctrf-report.json", json.dumps(
                {"results": {"tests": [
                    {"name": "flaky", "status": status,
                     "duration": 6000}]}}))
        found = flakeledger.autodetect_junit_files(self.dir)
        self.assertEqual(len(found), 2)
        rows = flakeledger.analyse(found)
        self.assertTrue(rows[0]["flaky"])

class TestGoJsonFormat(unittest.TestCase):
    """`go test -json` NDJSON previously read as 'no results found'."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def write(self, name, body):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(body)
        return path

    def test_go_json_events_and_package_rows_ignored(self):
        lines = [
            {"Action": "run", "Package": "example.com/auth", "Test": "TestLogin"},
            {"Action": "output", "Package": "example.com/auth",
             "Test": "TestLogin", "Output": "=== RUN\n"},
            {"Action": "fail", "Package": "example.com/auth",
             "Test": "TestLogin", "Elapsed": 1.5},
            {"Action": "pass", "Package": "example.com/auth",
             "Test": "TestLogin", "Elapsed": 1.2},
            {"Action": "skip", "Package": "example.com/auth",
             "Test": "TestOff", "Elapsed": 0},
            {"Action": "fail", "Package": "example.com/auth", "Elapsed": 3},
            "not json",
        ]
        path = self.write("test-results/go-test.json",
                          "\n".join(json.dumps(x) if isinstance(x, dict) else x
                                    for x in lines))
        self.assertEqual(flakeledger.parse_run_list(path), [
            ("example.com/auth::TestLogin", "fail", 1.5),
            ("example.com/auth::TestLogin", "pass", 1.2),
            ("example.com/auth::TestOff", "skip", 0.0)])
        found = flakeledger.autodetect_junit_files(self.dir)
        self.assertEqual(found, [path])
        self.assertTrue(flakeledger.analyse(found)[0]["flaky"])

    def test_non_go_json_is_not_a_run(self):
        path = self.write("test-results/data.json", '{"name": "app"}\n')
        good, bad = flakeledger.parseable_files([path])
        self.assertEqual((good, bad), ([], [path]))

class TestJsNativeJsonFormats(unittest.TestCase):
    """Jest/Vitest/Playwright native JSON previously read as
    'no results found' unless a JUnit reporter was configured."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def write(self, name, body):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(body)
        return path

    def test_jest_vitest_json_statuses_and_bad_values(self):
        path = self.write("test-results/jest.json", json.dumps({
            "numTotalTests": 4,
            "testResults": [{
                "name": "/home/runner/work/app/src/auth.test.ts",
                "assertionResults": [
                    {"fullName": "auth logs in", "status": "passed",
                     "duration": 1500},
                    {"fullName": "auth rejects", "status": "failed",
                     "duration": 500},
                    {"fullName": "auth later", "status": "pending",
                     "duration": None},
                    {"fullName": "auth odd", "status": "passed",
                     "duration": "NaN"},
                    {"fullName": "", "status": "passed", "duration": 1},
                    {"fullName": "auth weird", "status": "unknown",
                     "duration": 1},
                    "junk",
                ]}, "junk"]}))
        self.assertEqual(flakeledger.parse_run_list(path), [
            ("src/auth.test.ts::auth logs in", "pass", 1.5),
            ("src/auth.test.ts::auth rejects", "fail", 0.5),
            ("src/auth.test.ts::auth later", "skip", 0.0),
            ("src/auth.test.ts::auth odd", "pass", 0.0)])

    def test_playwright_json_retries_are_flake_signal(self):
        path = self.write("test-results/playwright-results.json",
                          json.dumps({"suites": [{
                              "title": "auth.spec.ts",
                              "suites": [{"title": "login", "specs": [{
                                  "title": "logs in",
                                  "file": "tests/auth.spec.ts",
                                  "tests": [{
                                      "projectName": "chromium",
                                      "status": "flaky",
                                      "results": [
                                          {"status": "failed",
                                           "duration": 2000, "retry": 0},
                                          {"status": "passed",
                                           "duration": 1000, "retry": 1},
                                      ]}, {
                                      "projectName": "firefox",
                                      "status": "skipped", "results": [],
                                  }]}]}]}]}))
        rows = flakeledger.parse_run_list(path)
        self.assertEqual(rows, [
            ("tests/auth.spec.ts::chromium::logs in", "fail", 2.0),
            ("tests/auth.spec.ts::chromium::logs in", "pass", 1.0),
            ("tests/auth.spec.ts::firefox::logs in", "skip", 0.0)])
        found = flakeledger.autodetect_junit_files(self.dir)
        self.assertEqual(found, [path])
        self.assertTrue(any(r["flaky"]
                            for r in flakeledger.analyse(found)))

    def test_js_shaped_non_results_are_not_runs(self):
        for name, body in [
                ("test-results/jest.json", '{"testResults": []}'),
                ("results.json", '{"suites": [{"title": "x"}]}'),
                ("test-results/data.json", '{"name": "app"}')]:
            path = self.write(name, body)
            good, bad = flakeledger.parseable_files([path])
            self.assertEqual((good, bad), ([], [path]), name)

class TestMochaJsonFormat(unittest.TestCase):
    """Mocha native JSON previously read as 'no results found' unless
    mocha-junit-reporter was installed and configured."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def write(self, name, body):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(body)
        return path

    def test_mocha_statuses_retries_and_bad_values(self):
        base = {"file": "/home/runner/work/app/test/auth.spec.js"}
        path = self.write("test-results/mocha.json", json.dumps({
            "stats": {"suites": 1, "tests": 4, "passes": 2,
                      "failures": 1, "pending": 1},
            "tests": [{}, {}, {}, {}],
            "passes": [
                {**base, "title": "logs in",
                 "fullTitle": "auth logs in", "duration": 1200,
                 "currentRetry": 2},
                {**base, "title": "odd", "fullTitle": "auth odd",
                 "duration": "NaN", "currentRetry": "junk"}],
            "failures": [
                {**base, "title": "rejects",
                 "fullTitle": "auth rejects", "duration": 300,
                 "currentRetry": 1}],
            "pending": [
                {**base, "title": "later", "fullTitle": "auth later"}]}))
        self.assertEqual(flakeledger.parse_run_list(path), [
            ("test/auth.spec.js::auth logs in", "fail", 1.2),
            ("test/auth.spec.js::auth logs in", "fail", 1.2),
            ("test/auth.spec.js::auth logs in", "pass", 1.2),
            ("test/auth.spec.js::auth odd", "pass", 0.0),
            ("test/auth.spec.js::auth rejects", "fail", 0.3),
            ("test/auth.spec.js::auth rejects", "fail", 0.3),
            ("test/auth.spec.js::auth later", "skip", 0.0)])
        self.assertEqual(flakeledger.autodetect_junit_files(self.dir),
                         [path])
        self.assertTrue(any(r["flaky"]
                            for r in flakeledger.analyse([path])))

    def test_mocha_shaped_non_results_are_not_runs(self):
        for name, body in [
                ("test-results/mocha.json",
                 '{"stats": {}, "tests": [{}], "passes": [],'
                 ' "failures": []}'),
                ("mocha.json", '{"stats": {"tests": 1}}')]:
            path = self.write(name, body)
            good, bad = flakeledger.parseable_files([path])
            self.assertEqual((good, bad), ([], [path]), name)

class TestMochawesomeJsonFormat(unittest.TestCase):
    """Mochawesome (Cypress's common JSON reporter) previously read as
    'no results found' — worse, its list-shaped `results` crashed the
    CTRF parser with AttributeError and sank the whole run."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def write(self, name, body):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(body)
        return path

    def test_mochawesome_statuses_retries_hooks_and_bad_values(self):
        path = self.write("cypress/reports/mochawesome.json", json.dumps({
            "stats": {"suites": 1, "tests": 4, "passes": 2,
                      "failures": 1, "pending": 1},
            "results": [{
                "fullFile": "/home/runner/work/app/cypress/e2e/auth.cy.js",
                "suites": [{
                    "title": "auth",
                    "suites": [{"title": "nested", "suites": [],
                                "tests": [
                        {"title": "later", "fullTitle": "auth later",
                         "state": "pending", "pending": True}]}],
                    "tests": [
                        {"title": "logs in",
                         "fullTitle": "auth logs in", "duration": 2400,
                         "state": "passed", "pass": True,
                         "attempts": [{"state": "failed"},
                                      {"state": "passed"}]},
                        {"title": "rejects",
                         "fullTitle": "auth rejects", "duration": 300,
                         "state": "failed", "fail": True},
                        {"title": "odd", "fullTitle": "auth odd",
                         "duration": "NaN", "pass": True},
                        {"title": "before each",
                         "fullTitle": "auth before each",
                         "state": "passed", "isHook": True}]}]}],
            "meta": {"mocha": {"version": "10.0.0"}}}))
        self.assertEqual(flakeledger.parse_run_list(path), [
            ("e2e/auth.cy.js::auth logs in", "fail", 2.4),
            ("e2e/auth.cy.js::auth logs in", "pass", 2.4),
            ("e2e/auth.cy.js::auth rejects", "fail", 0.3),
            ("e2e/auth.cy.js::auth odd", "pass", 0.0),
            ("e2e/auth.cy.js::auth later", "skip", 0.0)])
        self.assertEqual(flakeledger.autodetect_junit_files(self.dir),
                         [path])
        self.assertTrue(any(r["flaky"]
                            for r in flakeledger.analyse([path])))

    def test_list_results_json_degrades_not_crashes(self):
        for name, body in [
                ("cypress/reports/mochawesome.json",
                 '{"stats": {}, "results": [{"suites": []}]}'),
                ("test-results/data.json",
                 '{"results": [1, 2, 3]}'),
                ("results.json", '{"stats": {}, "results": "nope"}')]:
            path = self.write(name, body)
            good, bad = flakeledger.parseable_files([path])
            self.assertEqual((good, bad), ([], [path]), name)


class TestCucumberJsonFormat(unittest.TestCase):
    """Cucumber JSON (JVM/JS/Ruby BDD) previously read as
    'no results found' unless a JUnit formatter plugin was added."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def write(self, name, body):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(body)
        return path

    def test_cucumber_statuses_hooks_background_and_rerun(self):
        def step(status, ns=500_000_000):
            return {"keyword": "Given ", "name": "a step",
                    "result": {"status": status, "duration": ns}}
        path = self.write("reports/cucumber.json", json.dumps([{
            "uri": "features/auth/login.feature", "name": "Login",
            "elements": [
                {"name": "setup", "type": "background",
                 "steps": [step("passed")]},
                {"name": "logs in", "type": "scenario",
                 "steps": [step("passed"), step("passed")]},
                {"name": "rejects bad password", "type": "scenario",
                 "steps": [step("passed"), step("failed"),
                           step("skipped")]},
                {"name": "hook blows up", "type": "scenario",
                 "before": [step("failed")],
                 "steps": [step("skipped")]},
                {"name": "not implemented yet", "type": "scenario",
                 "steps": [step("passed"), step("undefined")]},
                {"name": "logs in", "type": "scenario",
                 "steps": [step("failed")]},
                {"name": "logs in", "type": "scenario",
                 "steps": [step("passed", "NaN")]}]}]))
        self.assertEqual(flakeledger.parse_run_list(path), [
            ("auth/login.feature::logs in", "pass", 1.0),
            ("auth/login.feature::rejects bad password", "fail", 1.5),
            ("auth/login.feature::hook blows up", "fail", 1.0),
            ("auth/login.feature::not implemented yet", "skip", 1.0),
            ("auth/login.feature::logs in", "fail", 0.5),
            ("auth/login.feature::logs in", "pass", 0.0)])
        self.assertEqual(flakeledger.autodetect_junit_files(self.dir),
                         [path])
        self.assertTrue(any(r["flaky"]
                            for r in flakeledger.analyse([path])))

    def test_non_cucumber_json_degrades_not_crashes(self):
        for name, body in [
                ("reports/cucumber.json", '[{"name": "no elements"}]'),
                ("test-results/data.json", '[1, 2, 3]'),
                ("results.json", '[{"elements": "nope"}]')]:
            path = self.write(name, body)
            good, bad = flakeledger.parseable_files([path])
            self.assertEqual((good, bad), ([], [path]), name)


class TestRSpecJsonFormat(unittest.TestCase):
    """RSpec native JSON previously read as 'no results found' unless
    rspec_junit_formatter was installed and configured."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def write(self, name, body):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(body)
        return path

    def test_rspec_statuses_retry_duplicate_and_bad_values(self):
        base = {"file_path": "./spec/models/user_spec.rb"}
        path = self.write("test-results/rspec.json", json.dumps({
            "version": "3.13.0",
            "summary": {"example_count": 4, "failure_count": 1,
                        "pending_count": 1},
            "examples": [
                {**base, "full_description": "User logs in",
                 "status": "failed", "run_time": 0.5},
                {**base, "full_description": "User logs in",
                 "status": "passed", "run_time": 0.4},
                {**base, "full_description": "User odd",
                 "status": "passed", "run_time": "NaN"},
                {**base, "full_description": "User later",
                 "status": "pending", "run_time": 0}]}))
        self.assertEqual(flakeledger.parse_run_list(path), [
            ("models/user_spec.rb::User logs in", "fail", 0.5),
            ("models/user_spec.rb::User logs in", "pass", 0.4),
            ("models/user_spec.rb::User odd", "pass", 0.0),
            ("models/user_spec.rb::User later", "skip", 0.0)])
        self.assertEqual(flakeledger.autodetect_junit_files(self.dir),
                         [path])
        self.assertTrue(any(r["flaky"]
                            for r in flakeledger.analyse([path])))

    def test_rspec_shaped_non_results_are_not_runs(self):
        for name, body in [
                ("test-results/rspec.json",
                 '{"summary": {}, "examples": [{}]}'),
                ("rspec.json", '{"examples": []}')]:
            path = self.write(name, body)
            good, bad = flakeledger.parseable_files([path])
            self.assertEqual((good, bad), ([], [path]), name)


class TestDartFlutterJsonFormat(unittest.TestCase):
    """Dart/Flutter native JSON (`--file-reporter json:...`) previously
    read as 'no results found' unless a JUnit converter was added."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def write(self, name, body):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(body)
        return path

    def test_statuses_hidden_skipped_retried_and_garbage(self):
        events = [
            {"type": "start", "time": 0},
            {"type": "suite", "time": 1, "suite": {
                "id": 0, "platform": "vm",
                "path": "/home/runner/app/test/login_test.dart"}},
            {"type": "testStart", "time": 10, "test": {
                "id": 1, "name": "loading login_test.dart",
                "suiteID": 0, "groupIDs": []}},
            {"type": "testDone", "time": 900, "testID": 1,
             "result": "success", "hidden": True, "skipped": False},
            {"type": "testStart", "time": 1000, "test": {
                "id": 2, "name": "login works", "suiteID": 0,
                "groupIDs": []}},
            {"type": "testDone", "time": 2500, "testID": 2,
             "result": "success", "hidden": False, "skipped": False,
             "retried": True},
            {"type": "testStart", "time": 2600, "test": {
                "id": 3, "name": "login rejects bad password",
                "suiteID": 0, "groupIDs": []}},
            {"type": "testDone", "time": 3000, "testID": 3,
             "result": "failure", "hidden": False, "skipped": False},
            {"type": "testStart", "time": 3100, "test": {
                "id": 4, "name": "later", "suiteID": 0, "groupIDs": []}},
            {"type": "testDone", "time": 3100, "testID": 4,
             "result": "success", "hidden": False, "skipped": True},
            {"type": "done", "time": 3200, "success": False},
        ]
        body = "print garbage\n" + "\n".join(
            json.dumps(e) for e in events) + "\n"
        path = self.write("test-results/flutter.json", body)
        self.assertEqual(flakeledger.parse_run_list(path), [
            ("test/login_test.dart::login works", "fail", 1.5),
            ("test/login_test.dart::login works", "pass", 1.5),
            ("test/login_test.dart::login rejects bad password",
             "fail", 0.4),
            ("test/login_test.dart::later", "skip", 0.0)])
        self.assertEqual(flakeledger.autodetect_junit_files(self.dir),
                         [path])
        self.assertTrue(any(r["flaky"]
                            for r in flakeledger.analyse([path])))

    def test_dart_shaped_non_results_are_not_runs(self):
        for name, body in [
                ("test-results/flutter.json",
                 '{"type": "done", "success": true}\n'),
                ("flutter.json", '{"type": "testDone", "testID": 9,'
                 ' "result": "success"}\n')]:
            path = self.write(name, body)
            good, bad = flakeledger.parseable_files([path])
            self.assertEqual((good, bad), ([], [path]), name)

class TestTapFormat(unittest.TestCase):
    """TAP (node:test/tape/AVA/Perl) previously read as 'no results
    found' unless a TAP-to-JUnit converter was added."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def write(self, name, body):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(body)
        return path

    def test_statuses_directives_duration_and_nesting(self):
        body = (
            "TAP version 13\n"
            "# Subtest: login\n"
            "    # Subtest: works\n"
            "    ok 1 - works\n"
            "    1..1\n"
            "ok 1 - login\n"
            "  ---\n  duration_ms: 1500\n  ...\n"
            "not ok 2 - rejects bad password # flaky on CI\n"
            "ok 2 - rejects bad password\n"
            "ok 3 - later # SKIP not ready\n"
            "not ok 4 - known bug # TODO fix upstream\n"
            "ok 5\n"
            "1..5\n")
        path = self.write("test-results/results.tap", body)
        self.assertEqual(flakeledger.parse_run_list(path), [
            ("login", "pass", 1.5),
            ("rejects bad password", "fail", 0.0),
            ("rejects bad password", "pass", 0.0),
            ("later", "skip", 0.0),
            ("known bug", "skip", 0.0),
            ("test 5", "pass", 0.0)])
        self.assertEqual(flakeledger.autodetect_junit_files(self.dir),
                         [path])
        self.assertTrue(any(r["flaky"]
                            for r in flakeledger.analyse([path])))

    def test_tap_shaped_non_results_are_not_runs(self):
        path = self.write("test-results/results.tap",
                          "TAP version 13\n1..0\n# no tests\n")
        good, bad = flakeledger.parseable_files([path])
        self.assertEqual((good, bad), ([], [path]))


class TestTestNGFormat(unittest.TestCase):
    """TestNG testng-results.xml has no <testcase>; a TestNG install
    previously read its own results as 'no results found'."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def write(self, name, body):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(body)
        return path

    def test_testng_statuses_config_retry_and_params(self):
        path = self.write("test-output/testng-results.xml", """<?xml version="1.0"?>
<testng-results total="6" passed="2" failed="1" skipped="3">
 <suite name="Suite"><test name="Test">
  <class name="com.acme.LoginTest">
   <test-method name="setUp" status="PASS" duration-ms="40" is-config="true"/>
   <test-method name="logsIn" status="SKIP" duration-ms="900" retried="true"/>
   <test-method name="logsIn" status="PASS" duration-ms="1200"/>
   <test-method name="rejectsBad" status="FAIL" duration-ms="300"/>
   <test-method name="notReady" status="SKIP" duration-ms="0"/>
   <test-method name="parameterised" status="PASS" duration-ms="NaN">
     <params><param index="0"><value>alice</value></param></params>
   </test-method>
  </class>
 </test></suite>
</testng-results>""")
        self.assertEqual(flakeledger.parse_run_list(path), [
            ("com.acme.LoginTest::logsIn", "fail", 0.9),
            ("com.acme.LoginTest::logsIn", "pass", 1.2),
            ("com.acme.LoginTest::rejectsBad", "fail", 0.3),
            ("com.acme.LoginTest::notReady", "skip", 0.0),
            ("com.acme.LoginTest::parameterised(alice)", "pass", 0.0)])
        self.assertEqual(flakeledger.autodetect_junit_files(self.dir),
                         [path])
        self.assertTrue(any(r["flaky"]
                            for r in flakeledger.analyse([path])))

    def test_testng_suite_definition_is_not_a_run(self):
        path = self.write("test-output/testng-failed.xml",
                          '<suite name="Failed"><test name="t"/></suite>')
        good, bad = flakeledger.parseable_files([path])
        self.assertEqual((good, bad), ([], [path]))
