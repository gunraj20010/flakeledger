# FlakeLedger

**The reliability ledger for agent-written code.**

[![FlakeLedger public metrics](https://gunraj20010.github.io/flakeledger/badge.svg)](https://gunraj20010.github.io/flakeledger/metrics.html)

AI agents now start a large share of pull requests. Every one of those PRs
has to pass CI. Flaky tests make that gate lie: red builds nobody believes,
reruns that burn minutes, merges blocked by noise. FlakeLedger tells a team
exactly which tests are flaky, what each one costs in reruns and minutes,
and quarantines them before they block the next merge.

- Free open-source GitHub Action, runs inside your CI
- Reads test results only — JUnit XML, or native Jest/Vitest/Playwright/Mocha/Mochawesome/RSpec/Cucumber/Flutter/Allure/pytest/Newman JSON, TeamCity service messages, TAP, TestNG/Robot Framework XML, `go test -json`, .NET TRX/NUnit/xUnit and CTRF, auto-detected. No source code, logs or secrets leave your repo
- Free for public repos, forever — full Action, no account. Paid plans buy hosted history across runs, flat by repo count, never per committer: $19 / $49 / $99 per month
- Deterministic statistics. No AI wrapper, no black box

## Quick start
```yaml
- uses: gunraj20010/flakeledger@v1
  if: always()
```
**Step 0 — make your runner emit test results** (most don't until asked;
Maven/Gradle reports already are JUnit and auto-detected, and several
runners' native JSON is read as-is — no extra dependency):

| Runner | One line |
|---|---|
| pytest | `pytest --junitxml=test-results/junit.xml` (or existing `--json-report` `.report.json` — read as-is, reruns kept as flake signal) |
| Vitest | `vitest run --reporter=default --reporter=junit --outputFile.junit=test-results/junit.xml` (or native `--reporter=json --outputFile=test-results/vitest.json` — read as-is) |
| Playwright | `reporter: [['list'], ['junit', { outputFile: 'test-results/junit.xml' }]]` in config (or native `['json', { outputFile: 'test-results/playwright-results.json' }]` — retries read as flake signal) |
| Jest | `jest --json --outputFile=test-results/jest.json` — read as-is, no extra dependency (or add `jest-junit` to `reporters`) |
| Go | `gotestsum --junitfile test-results/junit.xml -- -count=1 ./...` (or `go test -json ./... > test-results/go-test.json` — read as-is) |
| Cypress | `reporter: 'junit'`, `reporterOptions.mochaFile: 'results/junit-[hash].xml'` (or existing Mochawesome JSON in `cypress/reports/` — read as-is, retries kept as flake signal) |
| Mocha | `mocha --reporter json > test-results/mocha.json` — read as-is, no extra dependency, retries kept as flake signal |
| .NET | `dotnet test --logger:"trx;LogFileName=results.trx"` (TRX, NUnit and xUnit.net XML are read too) |
| RSpec | `rspec --format json --out test-results/rspec.json` — read as-is, no `rspec_junit_formatter` gem |
| Flutter/Dart | `flutter test --file-reporter json:test-results/flutter.json` — read as-is, retries kept as flake signal |
| TAP | `node --test --test-reporter=tap > test-results/results.tap` (tape/AVA/Perl TAP too) — read as-is, no converter |
| Cucumber | `--format json:reports/cucumber.json` — read as-is, failed hooks fail the scenario, undefined steps are skips not passes |
| TestNG | Nothing to change — `test-output/testng-results.xml` is read as-is, retried attempts count as flake signal, config methods ignored |
| Allure | Nothing to change — `allure-results/*-result.json` is read as-is, broken counts as fail, retries keep flake signal |
| Robot Framework | Nothing to change — `output.xml` / `results/output.xml` is read as-is, keyword steps are not counted as tests, merged reruns keep flake signal |
| Newman/Postman | `newman run collection.json --reporters json --reporter-json-export test-results/newman.json` — read as-is, request errors and failed assertions are fails, data iterations stay distinct cases |
| TeamCity | Save the service-message log as `test-results/teamcity.txt` (e.g. PHPUnit `--teamcity`, Jest/IntelliJ TeamCity reporters) — read as-is, retries kept as flake signal |
| Bazel/sbt/Nightwatch | Nothing to change — `bazel-testlogs/**/test.xml`, `target/test-reports/*.xml` and `tests_output/*.xml` JUnit reports are auto-detected |
| CTRF | Already emitting `ctrf/ctrf-report.json` (Playwright/Jest/Vitest/Cypress CTRF reporters)? Nothing to change — it is auto-detected |

That is the whole install. FlakeLedger auto-detects results in the usual
places (`test-results/`, `reports/`, `junit*.xml`, Maven/Gradle report
dirs, `TestResults/`, `ctrf/`). If your runner writes elsewhere, add
`junit-glob: "path/to/*.xml"`. If no results are found it warns in the job
summary and exits 0 — it never breaks your build over its own setup
(`strict: "true"` opts into failing instead).
Maven Surefire/Failsafe reruns are read properly too: a test that failed then passed on rerun (`<flakyFailure>` in the report) counts as flaky from run 1, not as a clean pass.
The Action writes a waste report to the job summary, emits a
`::warning::` annotation for each quarantine candidate so flaky tests
show up in the PR Checks tab (disable with `annotations: "false"`), and
writes a `flakeledger-quarantine.json` your workflow can read to skip
known flakes without deleting them.

**History builds itself.** A test is only flaky if it has both passed
and failed across runs, and most CI runs produce one JUnit file — so
FlakeLedger remembers the last 50 runs' test results in your own repo's
Actions cache (`.flakeledger/history.json`, test results only, nothing
leaves your repo). Run 1 records a baseline; flakes surface from run 2,
quarantine candidates from run 5. Disable with `history: "false"`.

## Outputs: gate or notify on waste

Give the step an `id` and later steps can read the headline numbers —
numeric only, no test names:

```yaml
- id: flakeledger
  uses: gunraj20010/flakeledger@v1
  if: always()  # report even when the test step failed — that is the point
  with:
    junit-glob: "test-results/*.xml"
- if: ${{ fromJSON(steps.flakeledger.outputs.wasted-minutes-est) > 30 }}
  run: echo "::warning::Flaky tests wasted ${{ steps.flakeledger.outputs.wasted-minutes-est }} CI minutes (est. $${{ steps.flakeledger.outputs.wasted-usd-est }})"
```

Outputs: `flaky-count`, `quarantine-count`, `wasted-minutes-est`,
`wasted-usd-est`.

## Inputs reference

Every input is optional; the defaults give the zero-config install above.

| Input | Default | What it does |
|---|---|---|
| `junit-glob` | auto-detect | Glob of test-result files, one per run, oldest first |
| `strict` | `"false"` | Fail the step when no usable results are found |
| `history` | `"true"` | Remember prior runs via your repo's Actions cache |
| `minute-rate` | `"0.006"` | USD per CI minute for the waste estimate — set your runner's real rate so the $ figure is yours, not GitHub's list price |
| `preview` | `"true"` | Sample the exact upload payload in the job summary, send nothing |
| `upload` | `"false"` | Opt-in upload of the previewed payload; nothing is sent unless true |
| `upload-url` | — | Hosted-dashboard ingest URL (required when `upload` is true) |
| `api-key` | — | Hosted-dashboard API key, pass from a secret |
| `hash-names` | `"false"` | Replace test ids in the payload with salted SHA-256 hashes |
| `hash-salt` | — | Salt for `hash-names`; pass from a secret, keep it stable |
| `pr-comment` | `"false"` | Post/update one "is this red real?" verdict comment on the PR |
| `pr-number` | from event | PR number for `pr-comment` when the event payload has none (e.g. `workflow_run`) |
| `history-file` | prior result files | JSON history file for the verdict |
| `annotations` | `"true"` | `::warning::` annotations for quarantine candidates in the Checks tab |
| `attribution` | `"true"` | One-line FlakeLedger footer on the report/PR comment |
| `flake-threshold` | `"0.10"` | Flake probability at/above which a failure counts as likely-flake |
| `github-token` | — | Token for `pr-comment`; pass `secrets.GITHUB_TOKEN` |

## Payload preview, opt-in upload, hash mode

By default the Action is a dry-run: it prints a sample of the exact upload
payload — one record per test result, exactly 9 fields (`schema_version`,
`repo_id`, `run_id`, `commit_sha`, `branch`, `test_id`, `status`,
`duration_seconds`, `timestamp`) — in the job summary, writes the complete
payload to `flakeledger-payload.json`, and **sends nothing**. Set
`preview: "false"` to keep that sample (and your test ids) out of the job
summary. Upload happens only if you explicitly opt in:

```yaml
- uses: gunraj20010/flakeledger@v1
  if: always()
  with:
    junit-glob: "test-results/*.xml"
    upload: "true"            # default "false": preview only, nothing sent
    upload-url: "https://flakeledger-production.up.railway.app/ingest"
    api-key: ${{ secrets.FLAKELEDGER_API_KEY }}  # hosted-dashboard key
    hash-names: "true"        # optional: salted SHA-256 test ids
    hash-salt: ${{ secrets.FLAKELEDGER_HASH_SALT }}
```

With `hash-names: true`, test ids leave your CI only as salted SHA-256
hashes (`sha256:...`); keep the salt secret and stable so history joins up.
See PRIVACY.md for the full payload spec and TRUST.md for the design.

Built in public by a young founder in Delhi, operated with an AI agent.
Metrics, pricing and roadmap are public. If the numbers are bad, you will
see that too.

## PR verdict comment: "is this red real?"

Opt in and FlakeLedger posts **one** comment on the pull request — updated
in place on every run, never a new comment per push — judging each failing
test against its history:

```yaml
permissions:
  pull-requests: write
steps:
  - uses: gunraj20010/flakeledger@v1
    if: always()
    with:
      junit-glob: "test-results/*.xml"   # every file = this run (shards/per-class XML included)
      pr-comment: "true"                 # default "false"
      github-token: ${{ secrets.GITHUB_TOKEN }}
      # history-file: "flakeledger-history.json"  # optional; default: the cached history store
      # flake-threshold: "0.10"                   # optional
```

The report and verdict comment carry a one-line FlakeLedger footer so
teammates who see them can find the Action. Remove it any time with
`attribution: "false"`.

Verdicts, from deterministic statistics over test results only:

- 🟡 **Probably not real** — every failing test is a known flake
  (flake probability ≥ threshold over ≥5 history runs). Rerun is reasonable.
- 🔴 **Probably real** — a failing test never failed before, fails every
  run, or rarely flakes. Read it before rerunning.
- ⚪ **Unknown** — under 5 history runs; not enough evidence.
- ✅ **No red** — all tests passed.

Flake probability = `2 × min(fails, passes) / runs` over history: 0 for a
test that never flakes, near 1 for a coin-flip test. The history file may
be analyse rows (`[{"test","runs","fails","passes"}]`) or payload records
(`[{"test_id","status"}]`). If the token or PR number is missing, the
comment is skipped with a warning — it never fails your build.

## Hosted dashboard (live)

Live at **https://flakeledger-production.up.railway.app/** — the Action's
opt-in upload sends the exact 9-field payload previewed in your job summary
to `POST /ingest` there (with your `api-key`), and your ranked report renders
at `/report/<owner>/<repo>` (your browser prompts for the key: username
anything, password is your API key — it never goes in the URL).
`server.py` is that ingest + dashboard
(strict schema — source code/logs/secrets are rejected),
`GET /report/<owner>/<name>` renders the ranked waste report (flaky tests by
wasted minutes, waste total, quarantine candidates with expiry; `?format=json`
for JSON), `GET /health` is public. Stdlib Python + SQLite, no dependencies.

**Free pilot API key:** [request one](https://github.com/gunraj20010/flakeledger/issues/new?template=hosted-pilot.yml)
(no card; a per-repo key is issued privately — never paste a secret into
the public issue). Install not finding results?
[Get install help](https://github.com/gunraj20010/flakeledger/issues/new?template=install-help.yml). Questions or results to share?
[Discussions](https://github.com/gunraj20010/flakeledger/discussions).

Deploy: see **[DEPLOY.md](DEPLOY.md)** — Railway Free is the recommended
$0 host (no card, persistent volume); `Dockerfile`, `railway.json`, `fly.toml`
and `render.yaml` are included. Set `FLAKELEDGER_DB=/data/flakeledger.db`,
`HOST=0.0.0.0`, a volume at `/data`, and an API key (below).

## Hosted server hardening

`server.py` (ingest + report) supports, via environment:

- `FLAKELEDGER_REPO_KEYS` — per-repo API keys,
  `owner/name:key,owner2/name2:key2`. A repo key only authorises ingest and
  reports for its own repo; use one key per customer repo.
- `FLAKELEDGER_QUARANTINE_DAYS` (default 14) — quarantine expiry shown on
  the report; entries must be fixed or renewed with an owner by then.

- `FLAKELEDGER_API_KEY` — when set, `/ingest` and `/report/...` require
  `X-FlakeLedger-Api-Key: <key>` (or `Authorization: Bearer <key>`, or
  HTTP Basic with the key as password for browser report viewing);
  `/health` stays public. Legacy `FLAKELEDGER_INGEST_TOKEN` /
  `X-FlakeLedger-Token` still works. Comparisons are constant-time.
- `FLAKELEDGER_RATE_LIMIT` (default 120) requests per
  `FLAKELEDGER_RATE_WINDOW_SECS` (default 60) per IP on data endpoints;
  excess returns `429` with `Retry-After`.

## Waste reports and weekly digest

`tools/waste_report_page.py` renders a public CI waste-report page ([example, synthetic data](https://gunraj20010.github.io/flakeledger/waste-report-example.html)); `tools/weekly_digest.py` renders a weekly markdown digest; `tools/make_badge.py` regenerates the metrics badge from `docs/metrics.json`.
