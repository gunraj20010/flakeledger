#!/usr/bin/env python3
"""FlakeLedger: rank flaky tests and wasted CI minutes from JUnit XML runs.
Runs inside customer CI. No source code, logs or secrets are read or sent.
Deterministic statistics only; no AI."""
import argparse, glob as globmod, hashlib, json, math, os, re, sys, urllib.error, urllib.request
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime

def _local(tag):
    """Tag name without any XML namespace ({ns}testcase -> testcase).
    Some JUnit producers namespace the document; matching the raw tag
    would silently find zero tests and report 'no results'."""
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""

def _clean_seconds(value):
    """Duration in seconds, or 0.0 when unusable. float() happily parses
    'NaN'/'inf' from a testcase time attribute (some runners emit them
    for skipped/parameterised cases), which then poisons averages,
    emits invalid JSON (NaN/Infinity) and gets the whole payload
    rejected by the hosted ingest's [0, 86400] check; negatives would
    price negative waste. A bad duration must not sink the run."""
    try:
        secs = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    return secs if math.isfinite(secs) and secs > 0 else 0.0

def _trx_seconds(value):
    """TRX duration is a .NET TimeSpan ('00:00:01.2345678', optionally
    'd.hh:mm:ss'); unusable values degrade to 0 like _clean_seconds."""
    try:
        days, _, rest = str(value or "").partition(".")
        if ":" not in rest:  # no day part; the dot was fractional secs
            days, rest = "0", str(value or "")
        parts = rest.split(":")
        if len(parts) != 3:
            return 0.0
        secs = (int(days) * 86400 + int(parts[0]) * 3600
                + int(parts[1]) * 60 + float(parts[2]))
    except (TypeError, ValueError):
        return 0.0
    return secs if math.isfinite(secs) and secs > 0 else 0.0

# .NET result formats: `dotnet test` emits TRX by default and NUnit /
# xUnit.net XML via loggers — none of them contain <testcase>, so a
# .NET install previously read its own results as "no results found".
_DOTNET_STATUS = {
    # NUnit3 result= / NUnit2 result=
    "Passed": "pass", "Success": "pass",
    "Failed": "fail", "Failure": "fail", "Error": "fail",
    "Skipped": "skip", "Ignored": "skip", "Inconclusive": "skip",
    "Warning": "skip", "NotRunnable": "skip",
    # xUnit.net result=
    "Pass": "pass", "Fail": "fail", "Skip": "skip",
    # TRX outcome=
    "NotExecuted": "skip", "Timeout": "fail", "Aborted": "fail",
}

def _dotnet_case(case):
    """(test_id, status, seconds) for an NUnit/xUnit/TRX element, else
    None. Only leaf result elements match, never suite/assembly rows
    (which also carry result= and would double-count every test)."""
    tag = _local(case.tag)
    if tag == "test-case":  # NUnit
        status = _DOTNET_STATUS.get(case.get("result") or "")
        tid = case.get("fullname") or case.get("name") or ""
        secs = _clean_seconds(case.get("duration") or case.get("time"))
    elif tag == "test" and case.get("result") in ("Pass", "Fail", "Skip"):
        status = _DOTNET_STATUS[case.get("result")]  # xUnit.net
        tid = case.get("name") or ""
        secs = _clean_seconds(case.get("time"))
    elif tag == "UnitTestResult":  # TRX (dotnet test default)
        status = _DOTNET_STATUS.get(case.get("outcome") or "")
        tid = case.get("testName") or ""
        secs = _trx_seconds(case.get("duration"))
    else:
        return None
    return (tid, status, secs) if status and tid else None

_TESTNG_STATUS = {"PASS": "pass", "FAIL": "fail", "SKIP": "skip"}

def _testng_cases(root):
    """[(test_id, status, seconds)] for TestNG's testng-results.xml.

    TestNG (the default Java QA runner) writes its own schema, no
    <testcase> anywhere, so a TestNG install read its results as
    "no results found". Config methods (is-config) are setup/teardown,
    not tests. A retried attempt is recorded as SKIP retried="true"
    before the final attempt — that is a failed attempt, exactly the
    flake signal, so it is emitted as a fail, not a skip."""
    out = []
    for cls in root.iter():
        if _local(cls.tag) != "class":
            continue
        cname = cls.get("name") or ""
        for m in cls:
            if _local(m.tag) != "test-method" or m.get("is-config") == "true":
                continue
            status = _TESTNG_STATUS.get((m.get("status") or "").upper())
            name = m.get("name") or ""
            if not status or not name:
                continue
            if m.get("retried") == "true":
                status = "fail"
            params = []
            for node in m.iter():
                if _local(node.tag) == "value" and node.text:
                    params.append(node.text.strip())
            tid = f"{cname}::{name}"
            if params:
                tid += "(" + ", ".join(params)[:120] + ")"
            secs = _clean_seconds(m.get("duration-ms")) / 1000.0
            out.append((tid, status, secs))
    return out

_ROBOT_STATUS = {"PASS": "pass", "FAIL": "fail", "SKIP": "skip",
                 "NOT RUN": "skip", "NOT_RUN": "skip"}

def _robot_cases(root):
    """[(test_id, status, seconds)] for Robot Framework output.xml.

    Robot (widely used for flaky UI/acceptance suites) writes its own
    schema: nested <suite> elements holding <test> elements whose
    direct <status> child carries PASS/FAIL/SKIP and elapsed seconds
    (older versions: starttime/endtime). Keyword <kw> statuses inside
    a test are steps, not tests, and suite statuses would double-count
    — only the test's own status counts. The suite path identifies the
    case, so same-named tests in different suites stay distinct, and
    merged rerun output (rebot --merge) keeps duplicate attempts as
    flake signal."""
    out = []

    def walk(suite, path):
        name = suite.get("name") or ""
        here = path + [name] if name else path
        for child in suite:
            tag = _local(child.tag)
            if tag == "suite":
                walk(child, here)
            elif tag == "test":
                tname = child.get("name") or ""
                status_el = next((c for c in child
                                  if _local(c.tag) == "status"), None)
                if not tname or status_el is None:
                    continue
                status = _ROBOT_STATUS.get(
                    (status_el.get("status") or "").upper())
                if not status:
                    continue
                secs = _clean_seconds(status_el.get("elapsed"))
                if not secs:
                    try:
                        fmt = "%Y%m%d %H:%M:%S.%f"
                        secs = _clean_seconds(
                            (datetime.strptime(status_el.get("endtime"), fmt)
                             - datetime.strptime(status_el.get("starttime"),
                                                 fmt)).total_seconds())
                    except (TypeError, ValueError):
                        secs = 0.0
                out.append(("::".join(here + [tname]), status, secs))

    for child in root:
        if _local(child.tag) == "suite":
            walk(child, [])
    return out

_CTRF_STATUS = {"passed": "pass", "failed": "fail", "skipped": "skip",
                "pending": "skip", "other": "skip"}

def _parse_ctrf(path):
    """CTRF (Common Test Report Format) JSON: Playwright/Jest/Vitest/
    Cypress/pytest reporters emit ctrf-report.json with
    results.tests[{name, suite, status, duration(ms), retries, flaky}].
    Teams already producing it previously read as 'no results found'.
    Raises ValueError for JSON that is not CTRF, so parseable_files
    treats it as a non-result file rather than an empty run."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    results = data.get("results") if isinstance(data, dict) else None
    tests = results.get("tests") if isinstance(results, dict) else None
    if not isinstance(tests, list):
        raise ValueError("not a CTRF report")
    out = []
    for t in tests:
        if not isinstance(t, dict):
            continue
        status = _CTRF_STATUS.get(str(t.get("status") or "").lower())
        name = t.get("name") or ""
        if not status or not name:
            continue
        suite = t.get("suite") or ""
        if isinstance(suite, list):
            suite = " > ".join(str(s) for s in suite if s)
        tid = f"{suite}::{name}" if suite else str(name)
        secs = _clean_seconds(t.get("duration")) / 1000.0
        # A passed-after-retry test is the flake signal: emit each
        # failed attempt before the final result, like Surefire reruns.
        try:
            retries = max(0, min(int(t.get("retries") or 0), 20))
        except (TypeError, ValueError):
            retries = 0
        if status == "pass" and (retries or t.get("flaky")):
            for _ in range(retries or 1):
                out.append((tid, "fail", secs))
        out.append((tid, status, secs))
    return out

_GO_STATUS = {"pass": "pass", "fail": "fail", "skip": "skip"}

def _parse_go_json(path):
    """`go test -json` NDJSON: one event per line, terminal events carry
    Action pass/fail/skip + Test + Package + Elapsed (seconds). Go teams
    without gotestsum previously read as 'no results found'. Package-level
    terminal events (no Test) are ignored — they would double-count.
    Repeated runs (-count=2, retries) keep every attempt in order.
    Raises ValueError when no test events are present."""
    out = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            status = _GO_STATUS.get(ev.get("Action") or "")
            test = ev.get("Test") or ""
            if not status or not test:
                continue
            pkg = ev.get("Package") or ""
            tid = f"{pkg}::{test}" if pkg else str(test)
            out.append((tid, status, _clean_seconds(ev.get("Elapsed"))))
    if not out:
        raise ValueError("not a go test -json report")
    return out

_JS_STATUS = {"passed": "pass", "failed": "fail", "pending": "skip",
              "skipped": "skip", "todo": "skip", "disabled": "skip",
              "timedout": "fail", "interrupted": "fail"}

def _path_tail(name):
    """Last two path components: distinguishes same-named test files in
    different folders without putting an absolute CI path in the id."""
    parts = [p for p in str(name or "").replace("\\", "/").split("/") if p]
    return "/".join(parts[-2:])

def _parse_jest_vitest(path):
    """Jest/Vitest native JSON (`jest --json --outputFile=...`,
    `vitest --reporter=json`): testResults[{name(file),
    assertionResults[{fullName, status, duration(ms)}]}]. Read as-is so
    JS teams need no jest-junit dependency or JUnit reporter config.
    Raises ValueError for JSON without that shape."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    suites = data.get("testResults") if isinstance(data, dict) else None
    if not isinstance(suites, list) or not any(
            isinstance(s, dict) and isinstance(s.get("assertionResults"), list)
            for s in suites):
        raise ValueError("not a Jest/Vitest JSON report")
    out = []
    for suite in suites:
        if not isinstance(suite, dict):
            continue
        file_tail = _path_tail(suite.get("name"))
        for t in suite.get("assertionResults") or []:
            if not isinstance(t, dict):
                continue
            status = _JS_STATUS.get(str(t.get("status") or "").lower())
            name = t.get("fullName") or t.get("title") or ""
            if not status or not name:
                continue
            tid = f"{file_tail}::{name}" if file_tail else str(name)
            out.append((tid, status,
                        _clean_seconds(t.get("duration")) / 1000.0))
    return out

def _parse_playwright(path):
    """Playwright native JSON reporter: suites[].specs[].tests[]
    .results[{status, duration(ms), retry}] — one entry per attempt, so
    a retry-then-pass is kept as the flake signal it is. Read as-is so
    Playwright teams need no JUnit reporter config. Raises ValueError
    for JSON without that shape."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    suites = data.get("suites") if isinstance(data, dict) else None
    if not isinstance(suites, list):
        raise ValueError("not a Playwright JSON report")
    out, saw_spec = [], False
    stack = list(suites)
    while stack:
        suite = stack.pop()
        if not isinstance(suite, dict):
            continue
        stack.extend(suite.get("suites") or [])
        for spec in suite.get("specs") or []:
            if not isinstance(spec, dict) or not isinstance(
                    spec.get("tests"), list):
                continue
            saw_spec = True
            file_tail = _path_tail(spec.get("file"))
            title = spec.get("title") or ""
            for test in spec["tests"]:
                if not isinstance(test, dict):
                    continue
                project = test.get("projectName") or ""
                tid = "::".join(p for p in (file_tail, project, title) if p)
                if not tid:
                    continue
                results = [r for r in (test.get("results") or [])
                           if isinstance(r, dict)]
                if not results:
                    if str(test.get("status") or "").lower() == "skipped":
                        out.append((tid, "skip", 0.0))
                    continue
                for r in results:
                    status = _JS_STATUS.get(
                        str(r.get("status") or "").lower())
                    if status:
                        out.append((tid, status,
                                    _clean_seconds(r.get("duration"))
                                    / 1000.0))
    if not saw_spec:
        raise ValueError("not a Playwright JSON report")
    return out

def _parse_mocha(path):
    """Mocha native JSON reporter (`mocha --reporter json`, also what
    Cypress's mocha layer emits): {stats, tests, pending, failures,
    passes} where passes/failures/pending hold the final state and
    currentRetry counts the failed attempts before it. Read as-is so
    Mocha/Cypress teams need no mocha-junit-reporter dependency.
    Raises ValueError for JSON without that shape."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or not isinstance(
            data.get("stats"), dict) or not all(
            isinstance(data.get(k), list)
            for k in ("tests", "passes", "failures")):
        raise ValueError("not a Mocha JSON report")
    out = []
    for key, status in (("passes", "pass"), ("failures", "fail"),
                        ("pending", "skip")):
        for t in data.get(key) or []:
            if not isinstance(t, dict):
                continue
            name = t.get("fullTitle") or t.get("title") or ""
            if not name:
                continue
            file_tail = _path_tail(t.get("file"))
            tid = f"{file_tail}::{name}" if file_tail else str(name)
            secs = _clean_seconds(t.get("duration")) / 1000.0
            # currentRetry = failed attempts before the final result:
            # a pass after retries is the flake signal, a failure after
            # retries burned every attempt. Emit each before the final.
            try:
                retries = max(0, min(int(t.get("currentRetry") or 0), 20))
            except (TypeError, ValueError):
                retries = 0
            if status != "skip":
                for _ in range(retries):
                    out.append((tid, "fail", secs))
            out.append((tid, status, secs))
    if not out and data["tests"]:
        raise ValueError("not a Mocha JSON report")
    return out

_MOCHAWESOME_STATUS = {"passed": "pass", "failed": "fail",
                       "pending": "skip", "skipped": "skip"}

def _parse_mochawesome(path):
    """Mochawesome JSON (cypress-mochawesome-reporter / mocha
    --reporter mochawesome): {stats, results[{fullFile, suites[{tests[
    {fullTitle, duration(ms), state passed/failed/pending, attempts}],
    suites[]}]}]}. Cypress's most common JSON reporter previously not
    only read as 'no results found' — its list-shaped `results` crashed
    the CTRF parser with AttributeError. Read as-is so Cypress teams
    need no junit reporter swap. Cypress retry attempts are emitted
    before the final result, so retry-pass stays the flake signal.
    Raises ValueError for JSON without that shape."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    results = data.get("results") if isinstance(data, dict) else None
    if not isinstance(results, list) or not isinstance(
            data.get("stats"), dict):
        raise ValueError("not a Mochawesome JSON report")
    out, saw_suite = [], False

    def emit(t, file_tail):
        if not isinstance(t, dict) or t.get("isHook"):
            return
        status = _MOCHAWESOME_STATUS.get(
            str(t.get("state") or "").lower())
        if not status:
            status = ("pass" if t.get("pass") else
                      "fail" if t.get("fail") else
                      "skip" if t.get("pending") or t.get("skipped")
                      else None)
        name = t.get("fullTitle") or t.get("title") or ""
        if not status or not name:
            return
        tid = f"{file_tail}::{name}" if file_tail else str(name)
        secs = _clean_seconds(t.get("duration")) / 1000.0
        attempts = t.get("attempts")
        if status != "skip" and isinstance(attempts, list) \
                and len(attempts) > 1:
            for a in attempts[:-1][:20]:
                a_status = _MOCHAWESOME_STATUS.get(
                    str(a.get("state") or "").lower()) \
                    if isinstance(a, dict) else None
                out.append((tid, a_status or "fail", secs))
        out.append((tid, status, secs))

    def walk(suite, file_tail):
        nonlocal saw_suite
        if not isinstance(suite, dict):
            return
        if isinstance(suite.get("tests"), list):
            saw_suite = True
            for t in suite["tests"]:
                emit(t, file_tail)
        for child in suite.get("suites") or []:
            walk(child, file_tail)

    for result in results:
        if not isinstance(result, dict):
            continue
        file_tail = _path_tail(result.get("fullFile")
                               or result.get("file"))
        for t in result.get("tests") or []:
            saw_suite = True
            emit(t, file_tail)
        for suite in result.get("suites") or []:
            walk(suite, file_tail)
    if not saw_suite:
        raise ValueError("not a Mochawesome JSON report")
    return out

_RSPEC_STATUS = {"passed": "pass", "failed": "fail", "pending": "skip"}

def _parse_rspec(path):
    """RSpec native JSON (`rspec --format json --out test-results/rspec.json`):
    {examples[{full_description, status passed/failed/pending, file_path,
    run_time(seconds)}], summary}. Read as-is so Ruby/Rails teams need no
    rspec_junit_formatter gem. Duplicate examples (retry gems re-emit the
    example) are kept in order, so fail-then-pass stays flake signal.
    Raises ValueError for JSON without that shape."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    examples = data.get("examples") if isinstance(data, dict) else None
    if not isinstance(examples, list) or not isinstance(
            data.get("summary"), dict):
        raise ValueError("not an RSpec JSON report")
    out = []
    for t in examples:
        if not isinstance(t, dict):
            continue
        status = _RSPEC_STATUS.get(str(t.get("status") or "").lower())
        name = t.get("full_description") or t.get("description") or ""
        if not status or not name:
            continue
        file_tail = _path_tail(t.get("file_path"))
        tid = f"{file_tail}::{name}" if file_tail else str(name)
        out.append((tid, status, _clean_seconds(t.get("run_time"))))
    if not out and examples:
        raise ValueError("not an RSpec JSON report")
    return out

_DART_STATUS = {"success": "pass", "failure": "fail", "error": "fail"}

def _parse_dart_json(path):
    """Dart/Flutter native JSON reporter (`flutter test --file-reporter
    json:test-results/flutter.json`, `dart test --file-reporter
    json:...`): NDJSON events — suite{id,path}, testStart{test{id,name,
    suiteID}}, testDone{testID,result success/failure/error,hidden,
    skipped,retried}, each stamped with elapsed `time` ms. Read as-is
    so Flutter teams need no JUnit converter package. Hidden loading
    tests are dropped; a pass with retried=true but no earlier failed
    attempt in the stream gets one emitted before it, so retry-pass
    stays the flake signal. Print garbage before a line's first '{'
    is skipped. Raises ValueError when no test events are present."""
    suites, tests, out, failed = {}, {}, [], set()
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            brace = line.find("{")
            if brace < 0:
                continue
            try:
                ev = json.loads(line[brace:])
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            kind = ev.get("type")
            if kind == "suite" and isinstance(ev.get("suite"), dict):
                suites[ev["suite"].get("id")] = _path_tail(
                    ev["suite"].get("path"))
            elif kind == "testStart" and isinstance(ev.get("test"), dict):
                t = ev["test"]
                tests[t.get("id")] = (t.get("name") or "",
                                      suites.get(t.get("suiteID"), ""),
                                      ev.get("time"))
            elif kind == "testDone":
                name, suite, started = tests.get(ev.get("testID"),
                                                 ("", "", None))
                if not name or ev.get("hidden"):
                    continue
                status = "skip" if ev.get("skipped") else _DART_STATUS.get(
                    str(ev.get("result") or "").lower())
                if not status:
                    continue
                tid = f"{suite}::{name}" if suite else str(name)
                try:
                    secs = _clean_seconds(
                        (float(ev.get("time")) - float(started)) / 1000.0)
                except (TypeError, ValueError):
                    secs = 0.0
                if status != "skip" and ev.get("retried") \
                        and tid not in failed:
                    out.append((tid, "fail", secs))
                if status == "fail":
                    failed.add(tid)
                out.append((tid, status, secs))
    if not out:
        raise ValueError("not a Dart/Flutter JSON report")
    return out

_TAP_RESULT = re.compile(
    r"^(?P<indent>[ \t]*)(?P<ok>not ok|ok)\b[ \t]*(?P<num>\d+)?"
    r"[ \t]*-?[ \t]*(?P<rest>.*?)[ \t]*$")
_TAP_DURATION = re.compile(r"duration_ms:\s*([0-9.eE+-]+)")

def _parse_tap(path):
    """TAP (Test Anything Protocol): node:test `--test-reporter=tap`,
    tape, AVA `--tap` and Perl `prove` all emit `ok`/`not ok` lines
    with `# SKIP`/`# TODO` directives; node:test adds a YAML block
    with duration_ms. Read as-is so those teams need no TAP-to-JUnit
    converter. Nested subtests are indented and their parent result
    repeats them, so only the shallowest indent level is counted —
    counting both would double every nested test. Duplicate lines
    (a retry re-emitted) are kept, so fail-then-pass stays flake
    signal. Raises ValueError when no result lines are present."""
    rows = []  # [indent, test_id, status, seconds]
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.rstrip("\r\n")
            dur = _TAP_DURATION.search(line)
            if dur and rows and line.lstrip().startswith("duration_ms"):
                rows[-1][3] = _clean_seconds(dur.group(1)) / 1000.0
                continue
            m = _TAP_RESULT.match(line)
            if not m:
                continue
            rest = m.group("rest") or ""
            directive = ""
            if "#" in rest:
                rest, _, directive = rest.partition("#")
                directive = directive.strip().upper()
            name = rest.strip() or f"test {m.group('num') or len(rows) + 1}"
            if directive.startswith(("SKIP", "TODO")):
                status = "skip"
            else:
                status = "pass" if m.group("ok") == "ok" else "fail"
            rows.append([len(m.group("indent").expandtabs(4)),
                         name, status, 0.0])
    if not rows:
        raise ValueError("not a TAP report")
    shallowest = min(r[0] for r in rows)
    return [(name, status, secs) for indent, name, status, secs in rows
            if indent == shallowest]

_CUCUMBER_STEP = {"passed": "pass", "failed": "fail", "skipped": "skip",
                  "undefined": "skip", "pending": "skip",
                  "ambiguous": "fail"}

def _parse_cucumber(path):
    """Cucumber JSON formatter (cucumber-jvm/-js/-ruby, --format
    json:reports/cucumber.json): a list of features, each with
    elements (scenarios) whose steps carry result{status,
    duration(nanoseconds)}; before/after hooks carry results too.
    Read as-is so BDD teams need no JUnit formatter plugin. A failed
    hook fails the scenario even when every step was skipped;
    undefined/pending steps make it a skip, never a clean pass;
    background elements are not scenarios and are dropped.
    Duplicate scenarios (rerun output) are kept in order, so
    fail-then-pass stays flake signal. Raises ValueError for JSON
    without that shape."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, list) or not any(
            isinstance(f, dict) and isinstance(f.get("elements"), list)
            for f in data):
        raise ValueError("not a Cucumber JSON report")
    out, saw_scenario = [], False
    for feature in data:
        if not isinstance(feature, dict):
            continue
        uri_tail = _path_tail(feature.get("uri"))
        for el in feature.get("elements") or []:
            if not isinstance(el, dict):
                continue
            if str(el.get("type") or "scenario").lower() == "background":
                continue
            name = el.get("name") or ""
            if not name:
                continue
            saw_scenario = True
            statuses, nanos = [], 0.0
            for key in ("before", "steps", "after"):
                for step in el.get(key) or []:
                    result = step.get("result") if isinstance(
                        step, dict) else None
                    if not isinstance(result, dict):
                        continue
                    status = _CUCUMBER_STEP.get(
                        str(result.get("status") or "").lower())
                    if status:
                        statuses.append(status)
                    nanos += _clean_seconds(result.get("duration"))
            if "fail" in statuses:
                status = "fail"
            elif statuses and all(st == "pass" for st in statuses):
                status = "pass"
            else:
                status = "skip"
            tid = f"{uri_tail}::{name}" if uri_tail else str(name)
            out.append((tid, status, nanos / 1e9))
    if not saw_scenario:
        raise ValueError("not a Cucumber JSON report")
    return out

_ALLURE_STATUS = {"passed": "pass", "failed": "fail", "broken": "fail",
                  "skipped": "skip", "unknown": "skip"}

def _parse_allure(path):
    """Allure results (allure-results/<uuid>-result.json, one file per
    test; Java/Python/JS QA suites): status passed/failed/broken/
    skipped, start/stop epoch ms, fullName + parameters identify the
    case. Read as-is so Allure teams need no JUnit side-output.
    'broken' is a fail (error in test/fixture, not an assertion) and
    'unknown' is never a clean pass. Retries are separate result
    files with the same identity, so fail-then-pass across files in
    one run stays flake signal. Raises ValueError for JSON without
    the Allure shape (a bare {name,status} object is not enough)."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError("not an Allure result")
    status = _ALLURE_STATUS.get(str(data.get("status") or "").lower())
    name = data.get("fullName") or data.get("name") or ""
    markers = ("historyId", "testCaseId", "fullName")
    if not status or not name or not any(data.get(k) for k in markers):
        raise ValueError("not an Allure result")
    params = []
    for param in data.get("parameters") or []:
        if isinstance(param, dict) and param.get("value") is not None:
            params.append(str(param["value"]))
    tid = str(name)
    if params:
        tid += "(" + ", ".join(params)[:120] + ")"
    try:
        secs = (float(data["stop"]) - float(data["start"])) / 1000.0
    except (KeyError, TypeError, ValueError):
        secs = 0.0
    return [(tid, status, _clean_seconds(secs))]

_PYTEST_STATUS = {"passed": "pass", "failed": "fail", "error": "fail",
                  "skipped": "skip", "xfailed": "skip", "xpassed": "pass",
                  "rerun": "fail"}

def _parse_pytest_json(path):
    """pytest-json-report (`pytest --json-report`, default .report.json):
    tests[{nodeid, outcome, setup/call/teardown{duration, outcome}}].
    Python teams already emitting it for other tooling previously read
    as 'no results found'. nodeid identifies the case (parameterisation
    included); duration is the sum of stage durations in seconds.
    'error' (fixture/setup/teardown) is a fail, 'xfailed' is a skip
    (expected failure is not flake signal), 'xpassed' is a pass, and a
    'rerun' entry (pytest-rerunfailures) is a failed attempt kept in
    order before the final result. Collectors are not tests and are
    ignored. Raises ValueError for JSON without that shape, so a
    summary-only report (--json-report-summary, no tests) degrades to
    the no-results guidance instead of an empty run."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    tests = data.get("tests") if isinstance(data, dict) else None
    if not isinstance(tests, list) or not isinstance(
            data.get("summary"), dict):
        raise ValueError("not a pytest-json-report report")
    out = []
    for t in tests:
        if not isinstance(t, dict):
            continue
        status = _PYTEST_STATUS.get(str(t.get("outcome") or "").lower())
        nodeid = t.get("nodeid") or ""
        if not status or not nodeid:
            continue
        secs = sum(_clean_seconds((t.get(stage) or {}).get("duration"))
                   for stage in ("setup", "call", "teardown")
                   if isinstance(t.get(stage), dict))
        out.append((str(nodeid), status, _clean_seconds(secs)))
    if not out:
        raise ValueError("not a pytest-json-report report")
    return out


def _parse_newman(path):
    """Newman/Postman JSON reporter (newman run --reporters json):
    run.executions[{item{name}, assertions[{assertion, error, skipped}],
    response{responseTime ms}, requestError, cursor{iteration}}].
    API suites are a classic flake source (timing/network), and teams
    already emitting this for other tooling previously read as 'no
    results found'. The request is the rerun unit, so one entry per
    execution: fail when the request errored or any assertion errored,
    skip when every assertion was skipped, else pass. Data-driven
    iterations are distinct cases, so when a run iterates, the
    iteration index distinguishes them instead of manufacturing a
    pass+fail flake out of different data rows. Raises ValueError for
    JSON without that shape."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    run = data.get("run") if isinstance(data, dict) else None
    executions = run.get("executions") if isinstance(run, dict) else None
    if not isinstance(executions, list) or not executions or not (
            isinstance(data.get("collection"), dict)
            or isinstance(run.get("stats"), dict)):
        raise ValueError("not a Newman JSON report")
    collection = ((data.get("collection") or {}).get("info") or {}).get("name")
    iterations = [e["cursor"]["iteration"] for e in executions
                  if isinstance(e, dict)
                  and isinstance(e.get("cursor"), dict)
                  and isinstance(e["cursor"].get("iteration"), int)]
    multi = bool(iterations) and max(iterations) > 0
    out = []
    for e in executions:
        if not isinstance(e, dict):
            continue
        name = (e.get("item") or {}).get("name") if isinstance(
            e.get("item"), dict) else None
        if not name:
            continue
        assertions = [a for a in e.get("assertions") or []
                      if isinstance(a, dict)]
        if e.get("requestError") or any(a.get("error") for a in assertions):
            status = "fail"
        elif assertions and all(a.get("skipped") for a in assertions):
            status = "skip"
        else:
            status = "pass"
        response = e.get("response") if isinstance(
            e.get("response"), dict) else {}
        secs = _clean_seconds(response.get("responseTime")) / 1000.0
        tid = f"{collection}::{name}" if collection else str(name)
        if multi and isinstance(e.get("cursor"), dict) and isinstance(
                e["cursor"].get("iteration"), int):
            tid += f"[{e['cursor']['iteration']}]"
        out.append((tid, status, _clean_seconds(secs)))
    if not out:
        raise ValueError("not a Newman JSON report")
    return out


_TC_ESCAPES = {"|": "|", "'": "'", "n": "\n", "r": "\r",
               "[": "[", "]": "]", "x": None}

def _tc_unescape(value):
    out, i = [], 0
    while i < len(value):
        if value[i] == "|" and i + 1 < len(value):
            nxt = value[i + 1]
            if nxt == "x" and i + 5 < len(value) + 1 and len(value) >= i + 6:
                try:
                    out.append(chr(int(value[i + 2:i + 6], 16)))
                    i += 6
                    continue
                except ValueError:
                    pass
            out.append(_TC_ESCAPES.get(nxt, nxt))
            i += 2
        else:
            out.append(value[i]); i += 1
    return "".join(out)

_TC_MSG = re.compile(
    r"##teamcity\[(\w+)((?:\s+\w+='(?:[^'|]|\|.)*')*)\s*\]")
_TC_ATTR = re.compile(r"(\w+)='((?:[^'|]|\|.)*)'")

def _parse_teamcity(path):
    """TeamCity service messages (##teamcity[testStarted ...]): the
    native output of PHPUnit --teamcity, Jest/IntelliJ TeamCity
    reporters and many JVM/JS runners on TeamCity or saved from CI
    logs. No JUnit file exists, so those installs read as 'no results
    found'. Suite stack is per flowId (parallel flows interleave);
    testFailed/testIgnored mark the open test, testFinished carries
    duration in ms and emits it. A failed/ignored test with no finish
    (crashed runner) is still emitted at EOF. Retried tests repeat
    the whole sequence and are kept as flake signal. Raises
    ValueError when no test messages are present, so a plain log
    file degrades instead of reading as an empty run."""
    suites, open_tests, out = {}, {}, []
    with open(path, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    for msg, attr_text in _TC_MSG.findall(text):
        attrs = {k: _tc_unescape(v)
                 for k, v in _TC_ATTR.findall(attr_text)}
        name = attrs.get("name") or ""
        flow = attrs.get("flowId") or ""
        if msg == "testSuiteStarted" and name:
            suites.setdefault(flow, []).append(name)
        elif msg == "testSuiteFinished" and suites.get(flow):
            if name in suites[flow]:
                while suites[flow] and suites[flow].pop() != name:
                    pass
            else:
                suites[flow].pop()
        elif msg == "testStarted" and name:
            tid = "::".join(suites.get(flow, []) + [name])
            open_tests[(flow, name)] = [tid, "pass"]
        elif msg in ("testFailed", "testIgnored") and name:
            status = "fail" if msg == "testFailed" else "skip"
            entry = open_tests.get((flow, name))
            if entry is None:
                tid = "::".join(suites.get(flow, []) + [name])
                entry = open_tests[(flow, name)] = [tid, status]
            elif status == "fail" or entry[1] == "pass":
                entry[1] = status
        elif msg == "testFinished" and name:
            entry = open_tests.pop((flow, name), None)
            tid = entry[0] if entry else "::".join(
                suites.get(flow, []) + [name])
            status = entry[1] if entry else "pass"
            secs = _clean_seconds(attrs.get("duration")) / 1000.0
            out.append((tid, status, _clean_seconds(secs)))
    for tid, status in open_tests.values():
        if status != "pass":
            out.append((tid, status, 0.0))
    if not out:
        raise ValueError("not a TeamCity service-message report")
    return out


def _parse_json_file(path):
    for parser in (_parse_newman, _parse_pytest_json, _parse_ctrf, _parse_jest_vitest, _parse_playwright,
                   _parse_mocha, _parse_mochawesome, _parse_rspec,
                   _parse_cucumber, _parse_allure,
                   _parse_dart_json,
                   _parse_go_json):
        try:
            return parser(path)
        except ValueError:
            continue
    raise ValueError("not a recognised test-results JSON report")

def parse_run_list(path):
    """Return [(test_id, status, seconds), ...] in document order.

    Duplicates are kept: the same test appearing twice in one file is
    usually a retry (fail then pass) or a sharded/parameterised rerun —
    exactly the flake signal this tool exists to price. Collapsing to
    last-wins would erase it."""
    if str(path).lower().endswith((".json", ".ndjson", ".jsonl")):
        return _parse_json_file(path)
    if str(path).lower().endswith(".tap"):
        return _parse_tap(path)
    if str(path).lower().endswith((".txt", ".log", ".teamcity")):
        return _parse_teamcity(path)
    out = []
    root = ET.parse(path).getroot()
    if _local(root.tag) == "testng-results":
        return _testng_cases(root)
    if _local(root.tag) == "robot":
        return _robot_cases(root)
    for case in root.iter():
        dotnet = _dotnet_case(case)
        if dotnet:
            out.append(dotnet)
            continue
        if _local(case.tag) != "testcase":
            continue
        tid = f"{case.get('classname','')}::{case.get('name','')}"
        secs = _clean_seconds(case.get("time"))
        child_tags = [_local(c.tag) for c in case]
        if set(child_tags) & {"failure", "error"}:
            status = "fail"
        elif "skipped" in child_tags:
            status = "skip"
        else:
            status = "pass"
        # Maven Surefire/Failsafe reruns (rerunFailingTestsCount): a test
        # that failed then passed on rerun is ONE testcase whose final
        # status is pass, with a <flakyFailure>/<flakyError> child per
        # failed attempt (<rerunFailure>/<rerunError> when it ultimately
        # fails). Reading only failure/error calls that a clean pass and
        # erases exactly the flake signal — emit each failed attempt
        # before the final result so analyse/payload/history see it.
        # Final status stays last, so parse_run/PR verdict are unchanged.
        attempts = sum(1 for t in child_tags if t in
                       ("flakyFailure", "flakyError",
                        "rerunFailure", "rerunError"))
        for _ in range(attempts):
            out.append((tid, "fail", secs))
        out.append((tid, status, secs))
    return out

def parse_run(path):
    """Return {test_id: (status, seconds)} for one JUnit XML file
    (last occurrence wins; see parse_run_list for all occurrences)."""
    return {tid: (status, secs) for tid, status, secs in parse_run_list(path)}

def _md_cell(text):
    """Make a test id safe inside a markdown table cell / code span:
    parameterised names routinely contain |, backticks and newlines,
    which otherwise break the whole report table."""
    return (str(text).replace("\\", "\\\\").replace("|", "\\|")
            .replace("`", "'").replace("\r", " ").replace("\n", " "))

# Common JUnit locations across pytest/Jest/Vitest/Playwright/Cypress/
# (test-results, reports), Maven/Gradle (surefire, build/test-results) and
# Go gotestsum / generic junit.xml. Used only when no files are given, so
# the zero-config install is a single `uses:` line.
AUTODETECT_PATTERNS = (
    "test-results/**/*.xml", "test-reports/**/*.xml", "reports/**/*.xml",
    "junit*.xml", "**/junit*.xml", "**/TEST-*.xml",
    "target/surefire-reports/*.xml", "target/failsafe-reports/*.xml",
    "build/test-results/**/*.xml", "build/reports/**/*.xml",
    # RSpec (spec/reports, tmp/rspec), PHPUnit/Playwright/Cypress results
    # dirs, and generic CI artifact drops.
    "spec/reports/**/*.xml", "tmp/rspec/**/*.xml", "results/**/*.xml",
    # TestNG default output dir + its results file anywhere.
    "test-output/**/testng-results.xml", "**/testng-results.xml",
    # Robot Framework: output.xml in the working dir or --outputdir.
    "output.xml", "output/output.xml", "robot-results/output.xml",
    "**/robot-results/output.xml",
    "artifacts/**/*.xml", "cypress/results/**/*.xml",
    "**/test-results/**/*.xml",
    # .NET: dotnet test writes TRX (and NUnit/xUnit XML via loggers)
    # under TestResults/ by default.
    "TestResults/**/*.trx", "TestResults/**/*.xml", "**/*.trx",
    # CTRF JSON reporters default to ctrf/ctrf-report.json.
    "ctrf/**/*.json", "**/ctrf-report.json", "**/ctrf/*.json",
    # Go: `go test -json > test-results/go-test.json` (NDJSON events).
    "test-results/**/*.json", "**/go-test*.json", "**/gotest*.json",
    "**/*.ndjson",
    # Jest/Vitest/Playwright native JSON reporters, read as-is.
    "**/jest*.json", "**/vitest*.json", "**/playwright-results.json",
    "**/mocha*.json", "**/rspec*.json",
    # Mochawesome: cypress-mochawesome-reporter writes cypress/reports/.
    "**/mochawesome*.json", "cypress/reports/**/*.json",
    "mochawesome-report/**/*.json",
    # Dart/Flutter: --file-reporter json:test-results/flutter.json.
    "**/flutter*.json", "**/dart-test*.json",
    # Cucumber: --format json:reports/cucumber.json (JVM/JS/Ruby).
    "**/cucumber*.json", "target/cucumber-reports/**/*.json",
    "spec/reports/**/*.json",
    # Allure: one *-result.json per test in allure-results/.
    "**/allure-results/*-result.json",
    # pytest-json-report: --json-report writes .report.json by default.
    ".report.json", "**/.report.json", "**/pytest-report.json",
    # TAP: node:test/tape/AVA/Perl, e.g. test-results/results.tap.
    "test-results/**/*.tap", "**/*.tap",
    # Newman/Postman JSON reporter output.
    "**/newman*.json", "newman/**/*.json",
    # TeamCity service messages saved from CI logs.
    "**/teamcity*.txt", "**/teamcity*.log",
    "test-results/**/*.teamcity",
    # Bazel (bazel-testlogs/<target>/test.xml), sbt/Scala
    # (target/test-reports) and Nightwatch (tests_output) JUnit XML.
    "bazel-testlogs/**/test.xml", "**/test-reports/*.xml",
    "tests_output/**/*.xml",
    "results.json",
)
_SKIP_DIRS = {".git", "node_modules", "vendor", ".venv", "__pycache__"}

def _usable(path):
    return os.path.isfile(path) and not (_SKIP_DIRS & set(path.split(os.sep)))

def autodetect_junit_files(root=".", limit=5000):
    """Find JUnit XML in common locations, oldest first (by mtime).
    Bounded: at most `limit` newest files; vendored/.git trees skipped."""
    found = set()
    for pattern in AUTODETECT_PATTERNS:
        for path in globmod.glob(os.path.join(root, pattern), recursive=True):
            if _usable(path):
                found.add(path)
    ordered = sorted(found, key=lambda p: (os.path.getmtime(p), p))
    return ordered[-limit:]

def resolve_junit_files(args):
    """Expand file paths and glob patterns. Returns (files, unmatched).
    Patterns are expanded here, not by the shell, so a quoted glob in a
    workflow (or a glob with no matches) can never crash the customer's
    build with a literal '*.xml' filename."""
    files, unmatched = [], []
    for arg in args:
        if any(ch in arg for ch in "*?["):
            matches = sorted(p for p in globmod.glob(arg, recursive=True)
                             if _usable(p))
            if matches:
                files.extend(matches)
            else:
                unmatched.append(arg)
        elif os.path.isfile(arg):
            files.append(arg)
        else:
            unmatched.append(arg)
    seen, deduped = set(), []
    for f in files:
        if f not in seen:
            seen.add(f)
            deduped.append(f)
    return deduped, unmatched

def parseable_files(files):
    """Split into (good, bad) so one corrupt XML file cannot sink the run."""
    good, bad = [], []
    for f in files:
        try:
            # XML with no <testcase> (coverage/config reports sitting in
            # reports/ or artifacts/) is not JUnit: treating it as a run
            # would show a new installer an empty "0 tests" report instead
            # of the how-to-point-at-results guidance.
            if parse_run(f):
                good.append(f)
            else:
                bad.append(f)
        except (ET.ParseError, OSError, ValueError):
            bad.append(f)
    return good, bad

def no_results_report(unmatched, bad, attribution=True):
    lines = [
        "# FlakeLedger CI waste report", "",
        "No test results found, so there is nothing to analyse yet. "
        "Your build is **not** failed by this.",
        "",
        "FlakeLedger looked in the usual places (`test-results/`, "
        "`reports/`, `junit*.xml`, Maven/Gradle report dirs). "
        "If your runner writes JUnit XML elsewhere, point at it:",
        "", "```yaml", "- uses: gunraj20010/flakeledger@v1", "  with:",
        '    junit-glob: "path/to/*.xml"', "```", "",
        "Most runners do not emit results until you ask. Copy the line "
        "for yours into the test step, then re-run — FlakeLedger "
        "auto-detects `test-results/`:", "",
        "- pytest: `pytest --junitxml=test-results/junit.xml` "
        "(or an existing `--json-report` `.report.json` — read as-is)",
        "- Vitest: `vitest run --reporter=default --reporter=junit "
        "--outputFile.junit=test-results/junit.xml` (or native JSON "
        "reporter to `test-results/vitest.json` — read as-is)",
        "- Playwright: `reporter: [['list'], ['junit', "
        "{ outputFile: 'test-results/junit.xml' }]]` in the config "
        "(or native JSON reporter to "
        "`test-results/playwright-results.json` — read as-is)",
        "- Jest: `jest --json --outputFile=test-results/jest.json` "
        "— read as-is, no extra dependency",
        "- Go: `gotestsum --junitfile test-results/junit.xml -- "
        "-count=1 ./...` (or `go test -json ./... > "
        "test-results/go-test.json` — read as-is)",
        "- CTRF: an existing `ctrf/ctrf-report.json` is read as-is",
        "- Cypress: `reporter: 'junit'` with "
        "`reporterOptions.mochaFile: 'results/junit-[hash].xml'` "
        "(or an existing Mochawesome JSON report in `cypress/reports/` "
        "— read as-is, retries kept as flake signal)",
        "- Mocha: `mocha --reporter json > test-results/mocha.json` "
        "— read as-is, retries kept as flake signal",
        "- RSpec: `rspec --format json --out test-results/rspec.json` "
        "— read as-is, no rspec_junit_formatter gem needed",
        "- Flutter/Dart: `flutter test --file-reporter "
        "json:test-results/flutter.json` — read as-is, retries kept "
        "as flake signal",
        "- TAP (node:test/tape/AVA/Perl): `node --test "
        "--test-reporter=tap > test-results/results.tap` — read "
        "as-is",
        "- Cucumber: `--format json:reports/cucumber.json` — read "
        "as-is, failed hooks fail the scenario",
        "- Robot Framework: nothing to change — `output.xml` (or "
        "`results/output.xml` with `--outputdir results`) is read "
        "as-is, keyword steps are not counted as tests",
        "- Newman/Postman: `newman run collection.json --reporters "
        "json --reporter-json-export test-results/newman.json` — "
        "read as-is, request errors and failed assertions are fails",
        "- TeamCity: save the service-message log as "
        "`test-results/teamcity.txt` (e.g. PHPUnit `--teamcity`) — "
        "read as-is, retries kept as flake signal",
        "- Maven/Gradle: Surefire/Gradle test reports are JUnit already "
        "and auto-detected.",
        "- .NET: `dotnet test --logger:\"trx;LogFileName=results.trx\"` "
        "(TRX, NUnit and xUnit.net XML are read too, auto-detected "
        "under `TestResults/`).", "",
        "Per-runner guides: "
        "https://gunraj20010.github.io/flakeledger/",
    ]
    if unmatched:
        lines += ["", "Patterns that matched nothing: "
                  + ", ".join(f"`{u}`" for u in unmatched)]
    if bad:
        lines += ["", "Files skipped as unreadable XML: "
                  + ", ".join(f"`{b}`" for b in bad)]
    if attribution:
        lines += ["", ATTRIBUTION]
    return "\n".join(lines) + "\n"

def analyse(run_files, minute_rate=0.006, rerun_factor=1.0,
            history_records=()):
    """Rank tests over run_files plus optional prior-run payload records.

    history_records is what makes a normal install work: most CI runs
    produce ONE JUnit file, so flakiness (pass AND fail across runs) is
    invisible without remembering earlier runs. The Action keeps those
    records in the customer's own Actions cache; nothing leaves the repo.
    """
    history = defaultdict(list)   # tid -> [status,...]
    durations = defaultdict(list)
    for r in history_records:
        if r.get("status") in ("pass", "fail") and r.get("test_id"):
            history[r["test_id"]].append(r["status"])
            # hand-edited/corrupt store (incl. NaN) must not crash
            durations[r["test_id"]].append(
                _clean_seconds(r.get("duration_seconds")))
    for f in run_files:
        for tid, status, secs in parse_run_list(f):
            if status != "skip":
                history[tid].append(status)
                durations[tid].append(secs)
    rows = []
    for tid, statuses in history.items():
        runs = len(statuses)
        fails = statuses.count("fail")
        passes = runs - fails
        flaky = fails > 0 and passes > 0
        transitions = sum(1 for a, b in zip(statuses, statuses[1:]) if a != b)
        avg_secs = sum(durations[tid]) / max(len(durations[tid]), 1)
        # Each flaky failure is assumed to trigger one rerun of that test's
        # share; waste is an estimate and labelled as such in the report.
        wasted_min = fails * avg_secs / 60.0 * rerun_factor if flaky else 0.0
        rows.append({
            "test": tid, "runs": runs, "fails": fails, "passes": passes,
            "flaky": flaky, "transitions": transitions,
            "fail_rate": round(fails / runs, 3) if runs else 0,
            "avg_seconds": round(avg_secs, 2),
            "last_status": statuses[-1],
            "last_seconds": round(durations[tid][-1], 2) if durations[tid] else 0.0,
            "wasted_minutes_est": round(wasted_min, 2),
            "wasted_usd_est": round(wasted_min * minute_rate, 4),
        })
    rows.sort(key=lambda r: (-r["flaky"], -r["wasted_minutes_est"], -r["fails"]))
    return rows

MAX_HISTORY_RUNS = 50

def load_history_store(path):
    """Prior-run payload records from the local history store (the Action
    restores it from the customer's Actions cache). Missing or corrupt
    store = empty history, never a failed build."""
    try:
        with open(path) as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    records = [r for r in data if isinstance(r, dict)
               and r.get("test_id") and r.get("status") in ("pass", "fail")]
    # Migration: stores written before the single-run payload fix carry
    # per-shard run ids ("<numeric GITHUB_RUN_ID>-<file index>"), so one
    # Maven/Gradle run counted as dozens of runs and evicted real history
    # from the 50-run cap. Collapse those back to the one CI run.
    for r in records:
        rid = str(r.get("run_id") or "")
        base, sep, suffix = rid.rpartition("-")
        if sep and base.isdigit() and suffix.isdigit():
            r["run_id"] = base
    return records

def update_history_store(path, prior, current, max_runs=MAX_HISTORY_RUNS):
    """Append this run's records to the store, replacing any records with
    the same run_id (a re-run must not double-count), keeping only the
    most recent `max_runs` distinct runs. Returns the stored records."""
    current_ids = {r.get("run_id") for r in current}
    merged = [r for r in prior if r.get("run_id") not in current_ids]
    merged += current
    run_order = []
    for r in merged:
        if r.get("run_id") not in run_order:
            run_order.append(r.get("run_id"))
    keep = set(run_order[-max_runs:])
    merged = [r for r in merged if r.get("run_id") in keep]
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w") as fh:
        json.dump(merged, fh)
    return merged

def summary_outputs(rows):
    """Machine-readable headline numbers for $GITHUB_OUTPUT, so later
    workflow steps can gate or notify (e.g. fail if waste > budget).
    Values are numeric strings only; no test names, so nothing sensitive
    can leak into outputs."""
    flaky = [r for r in rows if r["flaky"]]
    quarantine = [r for r in flaky
                  if r["fail_rate"] >= 0.10 and r["runs"] >= 5]
    return {
        "flaky-count": str(len(flaky)),
        "quarantine-count": str(len(quarantine)),
        "wasted-minutes-est": f"{sum(r['wasted_minutes_est'] for r in flaky):.2f}",
        "wasted-usd-est": f"{sum(r['wasted_usd_est'] for r in flaky):.4f}",
    }

def headline_line(rows, n_runs):
    """One-line result for the step log. The full report goes to the job
    summary, which many first-time installers never open; without this
    line the step looks like it did nothing and gets removed. Counts
    only, no test names."""
    out = summary_outputs(rows)
    flaky = int(out["flaky-count"])
    quarantine = int(out["quarantine-count"])
    if flaky:
        return (f"FlakeLedger: {flaky} flaky test(s) across {n_runs} run(s), "
                f"{quarantine} quarantine candidate(s), est. "
                f"{out['wasted-minutes-est']} CI minutes wasted on reruns "
                f"(${out['wasted-usd-est']}). Full report in the job summary.")
    return (f"FlakeLedger: no flaky tests detected across {n_runs} run(s) "
            f"yet (history builds each run; flakes surface from run 2). "
            f"Full report in the job summary.")

def write_github_outputs(rows, path):
    """Append summary_outputs() to a $GITHUB_OUTPUT file. No-op if unset."""
    if not path:
        return {}
    outputs = summary_outputs(rows)
    with open(path, "a") as fh:
        for key, value in outputs.items():
            fh.write(f"{key}={value}\n")
    return outputs

def _escape_workflow_data(text):
    """Escape a workflow-command data value (GitHub docs: %, CR, LF)."""
    return (str(text).replace("%", "%25")
            .replace("\r", "%0D").replace("\n", "%0A"))

def annotation_lines(rows, limit=10):
    """::warning:: workflow commands for quarantine candidates, so flaky
    tests surface in the PR Checks tab with zero extra config. Capped to
    avoid annotation spam; rows arrive sorted by wasted minutes. Test ids
    are escaped so a crafted name cannot inject workflow commands."""
    candidates = [r for r in rows if r["flaky"]
                  and r["fail_rate"] >= 0.10 and r["runs"] >= 5]
    lines = []
    for r in candidates[:limit]:
        msg = (f"Flaky test {r['test']}: failed {r['fails']}/{r['runs']} runs "
               f"({r['fail_rate']:.0%} fail rate), est. "
               f"{r['wasted_minutes_est']} CI minutes wasted on reruns. "
               f"Quarantine candidate — see the FlakeLedger job summary.")
        lines.append(f"::warning title=FlakeLedger flaky test::"
                     f"{_escape_workflow_data(msg)}")
    if len(candidates) > limit:
        lines.append("::warning title=FlakeLedger flaky test::"
                     f"{len(candidates) - limit} more quarantine candidates "
                     "in the FlakeLedger job summary.")
    return lines


ATTRIBUTION = ("_By [FlakeLedger](https://github.com/gunraj20010/flakeledger) — "
               "price flaky tests in reruns and CI minutes. "
               "Free Action: `uses: gunraj20010/flakeledger@v1`_")

def report_md(rows, n_runs, attribution=True):
    flaky = [r for r in rows if r["flaky"]]
    total_min = sum(r["wasted_minutes_est"] for r in flaky)
    total_usd = sum(r["wasted_usd_est"] for r in flaky)
    lines = [
        "# FlakeLedger CI waste report",
        "",
        f"Runs analysed: {n_runs} · Tests seen: {len(rows)} · Flaky tests: {len(flaky)}",
        f"Estimated rerun waste: {total_min:.1f} minutes (${total_usd:.2f} at the configured minute rate). "
        "Estimate: one rerun per flaky failure, test time only, excludes queue/setup.",
        "",
        "| Test | Runs | Fails | Fail rate | Avg s | Wasted min (est) |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for r in flaky[:25]:
        lines.append(f"| `{_md_cell(r['test'])}` | {r['runs']} | {r['fails']} | {r['fail_rate']:.0%} | {r['avg_seconds']} | {r['wasted_minutes_est']} |")
    if not flaky:
        lines.append("| _No flaky tests detected in these runs_ | | | | | |")
    lines += ["", "Quarantine candidates (flaky, fail rate >= 10%, >= 5 runs): "
              + (", ".join(f"`{_md_cell(r['test'])}`" for r in flaky if r["fail_rate"] >= 0.10 and r["runs"] >= 5) or "none")]
    # Always-failing tests are not flaky (never passed), so they never
    # appeared above: a repo whose red is real read as "no flaky tests"
    # with the broken tests invisible unless the opt-in PR comment was on.
    # Name them separately -- broken, not flaky, never quarantine fodder.
    # >= 2 observations so a first-sighting failure is not called broken.
    broken = sorted((r for r in rows
                     if r["runs"] >= 2 and r["fails"] == r["runs"]),
                    key=lambda r: -(r["fails"] * r["avg_seconds"]))
    if broken:
        lines += ["", "## Always failing (broken, not flaky)",
                  "Failed every recorded run, so rerunning will not turn "
                  "these green and quarantining them would hide a real "
                  "failure. Fix or delete:", ""]
        for r in broken[:25]:
            lines.append(f"- `{_md_cell(r['test'])}` — failed "
                         f"{r['fails']}/{r['runs']} runs, "
                         f"avg {r['avg_seconds']}s")
        if len(broken) > 25:
            lines.append(f"- …and {len(broken) - 25} more always-failing "
                         "tests.")
    # First-run value: flake detection needs history, so a brand-new install
    # would otherwise report only zeroes and get removed before run 5. The
    # slowest tests and their share of test time are real from run 1.
    timed = [(r, r.get("last_seconds", r.get("avg_seconds", 0))) for r in rows]
    total_secs = sum(secs for _, secs in timed)
    if total_secs > 0:
        failing_now = [r for r in rows if r.get("last_status") == "fail"]
        lines += ["", "## Slowest tests (latest run)",
                  f"Total test time: {total_secs / 60:.1f} minutes across "
                  f"{len(rows)} tests"
                  + (f" · {len(failing_now)} failing in the latest run."
                     if failing_now else "."),
                  "", "| Test | Latest s | Share of test time |",
                  "|---|---:|---:|"]
        for r, secs in sorted(timed, key=lambda t: -t[1])[:5]:
            lines.append(f"| `{_md_cell(r['test'])}` | {secs} | "
                         f"{secs / total_secs:.0%} |")
    if n_runs < 5:
        lines += ["", f"Building history: {n_runs} run(s) recorded so far. "
                  "A test can only be called flaky once it has both passed "
                  "and failed across runs, and quarantine needs >= 5 runs — "
                  "keep the Action in your workflow and this report fills "
                  "in from the next runs. History is kept in your own "
                  "Actions cache; nothing leaves your repo."]
    if attribution:
        lines += ["", ATTRIBUTION]
    return "\n".join(lines) + "\n"

PAYLOAD_FIELDS = ("schema_version", "repo_id", "run_id", "commit_sha",
                  "branch", "test_id", "status", "duration_seconds",
                  "timestamp")

def hash_test_id(test_id, salt=""):
    """Salted SHA-256 of a test id; stable for same salt, opaque without it."""
    digest = hashlib.sha256((salt + "\0" + test_id).encode()).hexdigest()
    return "sha256:" + digest

def build_payload(run_files, repo_id="", run_id="", commit_sha="",
                  branch="", timestamp="", hash_names=False, hash_salt="",
                  single_run=False):
    """Exact upload payload: one record per test result, exactly the
    9 fields in PRIVACY.md, nothing else. Pure function; sends nothing.

    single_run: every file is a shard of ONE CI run (the Action install:
    Maven/Gradle emit one XML per class), so all records share run_id.
    Suffixing per file made one run look like dozens, which evicted all
    real history from the store's 50-run cap and kept PR verdicts at
    'unknown' forever. Legacy multi-run CLI use keeps per-file ids."""
    records = []
    for i, path in enumerate(run_files):
        rid = run_id if (single_run or len(run_files) == 1) else f"{run_id}-{i}" if run_id else os.path.splitext(os.path.basename(path))[0]
        # Document order, not sorted: retry sequence matters.
        for tid, status, secs in parse_run_list(path):
            records.append({
                "schema_version": 1,
                "repo_id": repo_id,
                "run_id": rid,
                "commit_sha": commit_sha,
                "branch": branch,
                "test_id": hash_test_id(tid, hash_salt) if hash_names else tid,
                "status": status,
                "duration_seconds": secs,
                "timestamp": timestamp,
            })
    return records

def upload_payload(records, url, timeout=10, api_key=""):
    """POST payload JSON. Only ever called behind explicit opt-in.
    api_key (hosted dashboard) goes in X-FlakeLedger-Api-Key, never printed."""
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["X-FlakeLedger-Api-Key"] = api_key
    req = urllib.request.Request(
        url, data=json.dumps(records).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status


# --- PR comment verdict: "is this red real?" -------------------------------
PR_COMMENT_MARKER = "<!-- flakeledger:pr-verdict -->"
MIN_HISTORY_RUNS = 5

def load_history(path):
    """Load per-test history from a JSON file. Accepts analyse() rows
    (list, or {"tests": [...]}) or payload records ({"test_id","status"}).
    Returns {test_id: {"runs","fails","passes"}}."""
    with open(path) as fh:
        data = json.load(fh)
    rows = data.get("tests", []) if isinstance(data, dict) else data
    hist = {}
    for r in rows:
        if "test_id" in r and "status" in r:  # payload record
            if r["status"] == "skip":
                continue
            h = hist.setdefault(r["test_id"], {"runs": 0, "fails": 0, "passes": 0})
            h["runs"] += 1
            h["fails" if r["status"] == "fail" else "passes"] += 1
        elif "test" in r:  # analyse row
            runs = int(r.get("runs", 0)); fails = int(r.get("fails", 0))
            hist[r["test"]] = {"runs": runs, "fails": fails,
                               "passes": int(r.get("passes", runs - fails))}
    return hist

def history_from_runs(run_files):
    hist = {}
    for f in run_files:
        for tid, status, _secs in parse_run_list(f):
            if status == "skip":
                continue
            h = hist.setdefault(tid, {"runs": 0, "fails": 0, "passes": 0})
            h["runs"] += 1
            h["fails" if status == "fail" else "passes"] += 1
    return hist

def flake_probability(h):
    """P(failure is a flake) estimate: share of history that both passed
    and failed, scaled by fail rate. 0 if never flaky, None if too little
    history to judge."""
    if not h or h["runs"] < MIN_HISTORY_RUNS:
        return None
    if h["fails"] == 0 or h["passes"] == 0:
        return 0.0
    return round(2 * min(h["fails"], h["passes"]) / h["runs"], 3)

def verdict_for(failing, history, threshold=0.10):
    """Classify each currently-failing test. Returns (overall, rows).
    overall: 'green' | 'likely-flake' | 'likely-real' | 'unknown'."""
    rows = []
    for tid in failing:
        h = history.get(tid)
        prob = flake_probability(h)
        if prob is None:
            verdict, why = "unknown", "not enough history (<5 runs)"
        elif h["fails"] == 0:
            verdict, why = "likely-real", "never failed in history; new failure"
        elif h["passes"] == 0:
            verdict, why = "likely-real", "fails every run; broken, not flaky"
        elif prob >= threshold:
            verdict, why = "likely-flake", f"flaky in history ({h['fails']}/{h['runs']} fails)"
        else:
            verdict, why = "likely-real", f"rarely flakes ({h['fails']}/{h['runs']} fails)"
        rows.append({"test": tid, "verdict": verdict, "why": why,
                     "flake_probability": prob,
                     "history_runs": h["runs"] if h else 0,
                     "history_fails": h["fails"] if h else 0})
    if not rows:
        overall = "green"
    elif any(r["verdict"] == "likely-real" for r in rows):
        overall = "likely-real"
    elif all(r["verdict"] == "likely-flake" for r in rows):
        overall = "likely-flake"
    else:
        overall = "unknown"
    return overall, rows

def pr_comment_md(overall, rows, threshold=0.10, attribution=True):
    head = {
        "green": "✅ **Is this red real? There is no red.** All tests passed.",
        "likely-flake": "🟡 **Is this red real? Probably not.** Every failing test is a known flake — a rerun is reasonable, and these belong on the quarantine list.",
        "likely-real": "🔴 **Is this red real? Probably yes.** At least one failing test is not explained by flakiness — read it before rerunning.",
        "unknown": "⚪ **Is this red real? Unknown.** Not enough history to judge — read the failure.",
    }[overall]
    lines = [PR_COMMENT_MARKER, "## FlakeLedger verdict", "", head, ""]
    if rows:
        lines += ["| Failing test | Verdict | Flake probability | History | Why |",
                  "|---|---|---:|---|---|"]
        for r in rows:
            prob = "—" if r["flake_probability"] is None else f"{r['flake_probability']:.0%}"
            hist = f"{r['history_fails']}/{r['history_runs']} fails" if r["history_runs"] else "none"
            lines.append(f"| `{_md_cell(r['test'])}` | {r['verdict']} | {prob} | {hist} | {r['why']} |")
        lines.append("")
    lines.append(f"_Threshold: flake probability ≥ {threshold:.0%} over ≥{MIN_HISTORY_RUNS} history runs. "
                 "Deterministic statistics over test results only; no source code or logs. "
                 "This comment updates in place on each run._")
    if attribution:
        lines += ["", ATTRIBUTION]
    return "\n".join(lines) + "\n"

def _gh_request(method, url, token, body=None, opener=None):
    req = urllib.request.Request(
        url, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json",
                 "X-GitHub-Api-Version": "2022-11-28"})
    with (opener or urllib.request.urlopen)(req, timeout=15) as resp:
        raw = resp.read()
        return resp.status, json.loads(raw) if raw else {}

def post_or_update_pr_comment(repo, pr_number, body, token,
                              api_url="https://api.github.com", opener=None):
    """Create the verdict comment, or update the existing marked one.
    Returns ("created"|"updated", comment_url)."""
    base = f"{api_url.rstrip('/')}/repos/{repo}/issues/{pr_number}/comments"
    page = 1
    while True:
        _status, comments = _gh_request("GET", f"{base}?per_page=100&page={page}",
                                        token, opener=opener)
        for c in comments:
            if PR_COMMENT_MARKER in (c.get("body") or ""):
                url = f"{api_url.rstrip('/')}/repos/{repo}/issues/comments/{c['id']}"
                _s, out = _gh_request("PATCH", url, token, {"body": body}, opener=opener)
                return "updated", out.get("html_url", "")
        if len(comments) < 100:
            break
        page += 1
    _s, out = _gh_request("POST", base, token, {"body": body}, opener=opener)
    return "created", out.get("html_url", "")

def pr_number_from_event(event_path):
    try:
        with open(event_path) as fh:
            event = json.load(fh)
        return int(event["pull_request"]["number"])
    except (OSError, ValueError, KeyError, TypeError):
        return None

def run_pr_comment(run_files, history_file="", threshold=0.10, repo="",
                   pr_number=None, token="", api_url="https://api.github.com",
                   opener=None, attribution=True, history_records=(),
                   current_is_all_files=None):
    """History = history_file if given, else prior-run records from the
    history store, else earlier files (legacy multi-run CLI use, where
    the current run is the last file). When history comes from elsewhere
    (the normal Action install), ALL files are shards of the current
    run — Maven/Gradle emit one XML per test class and sharded suites
    one per shard, so reading only the last file would silently miss
    every failing test in the other shards. Returns (overall, action, url)."""
    if current_is_all_files is None:
        current_is_all_files = bool(history_file or history_records)
    # Final status per test: a retry that passed is not a failure.
    current = {}
    for f in (run_files if current_is_all_files else run_files[-1:]):
        current.update(parse_run(f))
    failing = sorted(t for t, (s, _x) in current.items() if s == "fail")
    if history_file:
        history = load_history(history_file)
    elif history_records:
        history = {}
        for r in history_records:
            if r.get("status") not in ("pass", "fail"):
                continue
            h = history.setdefault(r["test_id"],
                                   {"runs": 0, "fails": 0, "passes": 0})
            h["runs"] += 1
            h["fails" if r["status"] == "fail" else "passes"] += 1
    else:
        history = history_from_runs(run_files[:-1])
    overall, rows = verdict_for(failing, history, threshold)
    body = pr_comment_md(overall, rows, threshold, attribution=attribution)
    action, url = post_or_update_pr_comment(repo, pr_number, body, token,
                                            api_url=api_url, opener=opener)
    return overall, action, url


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("junit", nargs="*", help="JUnit XML files or glob patterns, oldest first, one per CI run; omit to auto-detect common locations")
    p.add_argument("--strict", action="store_true",
                   help="exit 2 when no usable JUnit results are found (default: warn in the report and exit 0, never break the build)")
    p.add_argument("--minute-rate", type=float, default=0.006, help="USD per CI minute (default GitHub Linux approx)")
    p.add_argument("--json", action="store_true", help="emit JSON instead of markdown")
    p.add_argument("--quarantine", metavar="FILE", help="write quarantine candidate list as JSON")
    p.add_argument("--quarantine-days", type=int, default=14, help="quarantine expiry in days (default 14); expired entries must be fixed or renewed")
    p.add_argument("--quarantine-owner", default="", help="owner recorded on quarantine entries (team or person)")
    p.add_argument("--preview", action="store_true",
                   help="dry-run: print the exact 9-field upload payload and send nothing (default behaviour unless --upload)")
    p.add_argument("--no-preview", action="store_true",
                   help="hide the payload-preview section (e.g. keep test ids out of the job summary); the payload file is still written unless --payload-file '' is set")
    p.add_argument("--payload-file", metavar="FILE", default="flakeledger-payload.json",
                   help="where to write the preview payload (default flakeledger-payload.json; empty string disables)")
    p.add_argument("--upload", action="store_true",
                   help="opt-in: actually upload the payload. Without this flag nothing is ever sent")
    p.add_argument("--upload-url", default=os.environ.get("FLAKELEDGER_UPLOAD_URL", ""),
                   help="upload endpoint (required with --upload)")
    p.add_argument("--api-key", default=os.environ.get("FLAKELEDGER_API_KEY", ""),
                   help="hosted-dashboard API key (sent as X-FlakeLedger-Api-Key; pass from a secret)")
    p.add_argument("--hash-names", action="store_true",
                   help="replace test ids in the payload with salted SHA-256 hashes")
    p.add_argument("--hash-salt", default=os.environ.get("FLAKELEDGER_HASH_SALT", ""),
                   help="salt for --hash-names (or env FLAKELEDGER_HASH_SALT); keep it secret and stable")
    p.add_argument("--repo-id", default=os.environ.get("GITHUB_REPOSITORY", ""))
    p.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID", ""))
    p.add_argument("--commit-sha", default=os.environ.get("GITHUB_SHA", ""))
    p.add_argument("--branch", default=os.environ.get("GITHUB_REF_NAME", ""))
    p.add_argument("--timestamp", default=os.environ.get("FLAKELEDGER_TIMESTAMP", ""))
    p.add_argument("--pr-comment", action="store_true",
                   help="post/update one 'is this red real?' verdict comment on the PR (needs GITHUB_TOKEN, pull-requests: write)")
    p.add_argument("--pr-number", type=int, default=None,
                   help="PR number (default: from GITHUB_EVENT_PATH)")
    p.add_argument("--history-file", default="",
                   help="JSON history for the verdict (analyse rows or payload records); default: history store, else all JUnit files except the last")
    p.add_argument("--history-store", default="",
                   help="local JSON store of prior runs' test results, read before analysis and updated after (the Action restores/saves it via your Actions cache, so one JUnit file per CI run still builds flake history; nothing leaves your repo)")
    p.add_argument("--no-attribution", action="store_true",
                   help="omit the one-line FlakeLedger footer from the report and PR comment")
    p.add_argument("--annotations", metavar="FILE", default="",
                   help="write ::warning:: workflow commands for quarantine candidates to FILE (the Action prints them so they land in the Checks tab)")
    p.add_argument("--flake-threshold", type=float, default=0.10,
                   help="flake probability at/above which a failure is 'likely-flake' (default 0.10)")
    a = p.parse_args(argv)
    # Never break a build over a mistyped input value either: argparse
    # happily parses nan/inf/negatives, which would emit invalid JSON
    # (NaN), negative waste, or a quarantine that expires before it
    # starts. Warn and fall back to the documented defaults/clamps.
    if not math.isfinite(a.minute_rate) or a.minute_rate < 0:
        print(f"FlakeLedger: minute-rate {a.minute_rate} is not a usable "
              "USD/minute; using 0.006.", file=sys.stderr)
        a.minute_rate = 0.006
    if not math.isfinite(a.flake_threshold):
        print(f"FlakeLedger: flake-threshold {a.flake_threshold} is not "
              "usable; using 0.10.", file=sys.stderr)
        a.flake_threshold = 0.10
    elif not 0.0 <= a.flake_threshold <= 1.0:
        clamped = min(1.0, max(0.0, a.flake_threshold))
        print(f"FlakeLedger: flake-threshold {a.flake_threshold} outside "
              f"0-1; clamping to {clamped}.", file=sys.stderr)
        a.flake_threshold = clamped
    if a.quarantine_days < 0:
        print(f"FlakeLedger: quarantine-days {a.quarantine_days} is "
              "negative; using 14.", file=sys.stderr)
        a.quarantine_days = 14
    if a.junit:
        files, unmatched = resolve_junit_files(a.junit)
    else:
        files, unmatched = autodetect_junit_files(), []
    files, bad = parseable_files(files)
    if bad and not a.strict:
        print(f"FlakeLedger: skipped {len(bad)} unreadable XML file(s): "
              + ", ".join(bad), file=sys.stderr)
    if not files:
        # Never break a customer's build over missing/misconfigured
        # results: explain in the job summary, emit zero outputs, exit 0
        # (unless --strict). This is the first-install experience.
        # Same never-break rule as the results path: unwritable
        # outputs/annotations/quarantine/payload warn, never crash.
        # (This path is the first install; crashing here breaks the
        # very build the report promises not to fail.)
        try:
            write_github_outputs([], os.environ.get("GITHUB_OUTPUT", ""))
        except OSError as exc:
            print(f"FlakeLedger: outputs not written ({exc}).",
                  file=sys.stderr)
        for path, write in (
                (a.annotations, lambda fh: fh.write(
                    "::warning title=FlakeLedger::No JUnit test "
                    "results found; see the job summary for how to "
                    "point FlakeLedger at them.\n")),
                (a.quarantine,
                 lambda fh: json.dump({"quarantine": []}, fh, indent=2)),
                (a.payload_file,
                 lambda fh: json.dump([], fh, indent=2))):
            if not path:
                continue
            try:
                with open(path, "w") as fh:
                    write(fh)
            except OSError as exc:
                print(f"FlakeLedger: {path} not written ({exc}).",
                      file=sys.stderr)
        print("[]" if a.json else no_results_report(
            unmatched, bad, attribution=not a.no_attribution))
        if not a.json:
            print("FlakeLedger: no JUnit test results found — nothing "
                  "analysed. See the job summary for the one line that "
                  "makes your runner emit them.", file=sys.stderr)
        return 2 if a.strict else 0
    # Cross-run history: prior runs from the local store (restored from
    # the customer's Actions cache by the Action). Current run_ids are
    # excluded so a re-run of the same workflow never double-counts.
    # One Action invocation = one CI run, however many shard files it
    # found; legacy CLI runs (no store, not in Actions) keep per-file ids.
    single_run = bool(a.history_store
                      or os.environ.get("GITHUB_ACTIONS") == "true")
    local_records = build_payload(files, repo_id=a.repo_id,
                                  run_id=a.run_id,
                                  commit_sha=a.commit_sha, branch=a.branch,
                                  timestamp=a.timestamp,
                                  single_run=single_run)
    prior = []
    if a.history_store:
        current_ids = {r["run_id"] for r in local_records}
        prior = [r for r in load_history_store(a.history_store)
                 if r.get("run_id") not in current_ids]
    rows = analyse(files, a.minute_rate, history_records=prior)
    # With a history store, every file found this run is a shard of ONE
    # run (Maven/Gradle write one XML per class): counting files as runs
    # would tell a first installer "50 runs" and hide the building-
    # history note. Without a store, files are runs (legacy CLI use).
    n_runs = len({r.get("run_id") for r in prior}) + (
        1 if a.history_store else len(files))
    if a.history_store:
        try:
            update_history_store(a.history_store, prior, local_records)
        except OSError as exc:  # history must never break the build
            print(f"FlakeLedger: history store not updated ({exc}).",
                  file=sys.stderr)
    # Side-effect writes must never break the customer's build: a
    # read-only workspace or odd path warns on stderr and the report
    # still prints. (strict only fails on missing results, above.)
    try:
        write_github_outputs(rows, os.environ.get("GITHUB_OUTPUT", ""))
    except OSError as exc:
        print(f"FlakeLedger: outputs not written ({exc}).", file=sys.stderr)
    if a.annotations:
        try:
            with open(a.annotations, "w") as fh:
                for line in annotation_lines(rows):
                    fh.write(line + "\n")
        except OSError as exc:
            print(f"FlakeLedger: annotations not written ({exc}).",
                  file=sys.stderr)
    if a.quarantine:
        import datetime
        today = datetime.date.today()
        q = [{"test": r["test"], "owner": a.quarantine_owner,
              "quarantined_on": today.isoformat(),
              "expires_on": (today + datetime.timedelta(days=a.quarantine_days)).isoformat(),
              "fail_rate": r["fail_rate"], "runs": r["runs"]}
             for r in rows if r["flaky"] and r["fail_rate"] >= 0.10 and r["runs"] >= 5]
        try:
            with open(a.quarantine, "w") as fh:
                json.dump({"quarantine": q}, fh, indent=2)
        except OSError as exc:
            print(f"FlakeLedger: quarantine file not written ({exc}).",
                  file=sys.stderr)
    print(json.dumps(rows, indent=2) if a.json else report_md(rows, n_runs, attribution=not a.no_attribution))
    if not a.json:
        # stderr: the Action redirects stdout to the job summary, so
        # this is the line installers actually see in the step log.
        print(headline_line(rows, n_runs), file=sys.stderr)
    # Payload preview / upload. Default and --preview: dry-run, send nothing.
    records = build_payload(files, repo_id=a.repo_id, run_id=a.run_id,
                            commit_sha=a.commit_sha, branch=a.branch,
                            timestamp=a.timestamp, hash_names=a.hash_names,
                            hash_salt=a.hash_salt, single_run=single_run)
    if a.payload_file:
        try:
            with open(a.payload_file, "w") as fh:
                json.dump(records, fh, indent=2)
        except OSError as exc:
            print(f"FlakeLedger: payload file not written ({exc}).",
                  file=sys.stderr)
    if a.upload and not a.upload_url:
        # Misconfiguration warns like every other side effect; it must
        # not fail the build (and the PR verdict below still runs).
        print("FlakeLedger: upload is on but no upload-url is set; "
              "nothing sent. Set upload-url to your hosted ingest URL, "
              "or upload: false to silence this.", file=sys.stderr)
    elif a.upload:
        try:
            status = upload_payload(records, a.upload_url, api_key=a.api_key)
            # stderr in --json mode so stdout stays parseable JSON.
            print(f"FlakeLedger: uploaded {len(records)} test results (HTTP {status}).",
                  file=sys.stderr if a.json else sys.stdout)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            # Opt-in upload must never break the customer's build.
            print(f"FlakeLedger: upload failed ({exc}); build not failed.",
                  file=sys.stderr)
    elif a.no_preview or a.json:
        # Opted out (Action preview: "false"), or --json where a markdown
        # section would corrupt the JSON on stdout. Nothing is sent either
        # way; the payload file above still holds the exact payload.
        pass
    else:
        # Sample only: dumping every record would bury the report and can
        # exceed GitHub's 1 MB job-summary limit on a large suite. The
        # complete exact payload is in the payload file.
        sample = records[:3]
        print("## Payload preview (dry-run — nothing uploaded)")
        print(f"{len(records)} test results, exactly 9 fields each "
              f"({', '.join(PAYLOAD_FIELDS)}). "
              "Set upload: true to send this exact payload.")
        print("```json")
        print(json.dumps(sample, indent=2))
        print("```")
        if len(records) > len(sample):
            where = (f"the full {len(records)}-record payload is in "
                     f"`{a.payload_file}`" if a.payload_file else
                     "enable the payload file for the full payload")
            print(f"Showing {len(sample)} of {len(records)} records; {where}.")
    if a.pr_comment:
        token = os.environ.get("GITHUB_TOKEN", "")
        pr = a.pr_number or pr_number_from_event(os.environ.get("GITHUB_EVENT_PATH", ""))
        if not token or not pr or not a.repo_id:
            # Never break the customer's build over a comment.
            print("FlakeLedger: --pr-comment set but GITHUB_TOKEN / PR number / "
                  "repo missing; verdict comment skipped.", file=sys.stderr)
        else:
            try:
                overall, action, url = run_pr_comment(
                    files, history_file=a.history_file,
                    threshold=a.flake_threshold, repo=a.repo_id,
                    pr_number=pr, token=token,
                    api_url=os.environ.get("GITHUB_API_URL", "https://api.github.com"),
                    attribution=not a.no_attribution,
                    history_records=prior,
                    current_is_all_files=bool(a.history_store
                                              or a.history_file))
                print(f"FlakeLedger: PR verdict '{overall}' comment {action}: {url}",
                      file=sys.stderr if a.json else sys.stdout)
            except (urllib.error.URLError, OSError, ValueError) as exc:
                print(f"FlakeLedger: PR comment failed ({exc}); build not failed.",
                      file=sys.stderr)
    return 0

if __name__ == "__main__":
    sys.exit(main())
