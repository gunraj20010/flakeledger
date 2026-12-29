# Privacy — exact payload, retention, deletion

Plain-language summary first, spec after. Status honesty: the
FlakeLedger Action runs fully locally and **sends nothing anywhere**
unless you explicitly set `upload: true` with an `upload-url`. Hosted
upload is live on that opt-in basis; account/billing items below are
still **[planned]**. This is a product spec, not a legal
privacy policy — the enforceable policy needs lawyer review before
charging money (flagged at the end).

## The short version

- We collect test results, not your code. No source, no logs, no secrets,
  no failure messages, no stack traces, no environment variables.
- You can preview the exact payload before anything is uploaded.
- Cross-run history (last 50 runs) is stored only in your own repo's
  GitHub Actions cache (`.flakeledger/history.json`), under your
  control; disable with `history: "false"` or delete the cache.
- Test names can be hashed so even they never leave your CI in plain text.
- Your data is never sold, never used to train models (there is no
  model), and benchmarks are aggregates only.
- Delete everything, any time, with a stated timeline.

## Exact payload spec (upload mode, opt-in)

Per test result, the client sends only:

| Field | Example | Notes |
|---|---|---|
| `schema_version` | `1` | Payload format version |
| `repo_id` | opaque ID | Assigned at signup; not your repo URL unless you choose to link it for PR comments |
| `run_id` | GitHub run ID | To group results and detect reruns |
| `commit_sha` | `9f2c…` | To tell "same code, different result" (flake) from "code changed" |
| `branch` | `main` | Optional; can be disabled |
| `test_id` | `auth.LoginTest::test_token_refresh` | Class + test name from JUnit; hashed instead if `hash-names: true` |
| `status` | `pass` / `fail` / `skip` | Derived from presence of failure/error/skipped element only |
| `duration_seconds` | `42.0` | From JUnit `time` attribute |
| `timestamp` | run start time | For history windows |

That is the complete list. Adding any field requires a schema version
bump, a changelog entry, and payload-preview visibility before upload
(see TRUST.md).

## What is never sent

- Source code, file contents, diffs
- CI logs, stdout/stderr, console output
- Failure messages, assertion text, stack traces — the client checks only
  whether a `<failure>`/`<error>` element exists, never reads its text
  (this matches the current open-source parser; verify in
  `flakeledger.py`)
- Environment variables, secrets, tokens, runner IPs/hostnames
- Developer names/emails from commits; PR titles/bodies
- Anything from outside the JUnit files you point the Action at

Why so strict: failure messages routinely contain tokens, URLs with
credentials, customer data from fixtures, and internal hostnames. A
flaky-test ledger does not need them, so it never touches them.

## Account data [planned]

There are no user accounts or billing yet: hosted API keys are issued
manually on request (repo issue form), and no payment details are
collected. When accounts launch:

- Email address (login, billing, incident notices), team name, plan.
- Payment details are handled by the payment processor; card numbers
  never touch FlakeLedger servers. Processor identity published at
  launch.
- Dashboard usage analytics: first-party, aggregate, no third-party
  ad/trackers on marketing or dashboard pages.

## Retention

- Test-result history: kept for your plan's history window (30 / 90 /
  365 days by tier), then deleted or reduced to anonymous aggregates.
  Downgrading shortens the window; data outside it is deleted on the
  same schedule, with an export offered first.
- Account/billing records: kept while the account is active and as long
  as tax/accounting law requires after closure (exact period set with
  accountant/lawyer review).
- Support emails/issues: kept for product-history purposes; personal
  data in them deleted on request.
- Backups: rolling, encrypted, expire within 30 days of deletion from
  live systems.

## Deletion and export

- Export: full history export (JSON/CSV) from the dashboard, any time,
  no fee, no retention dark patterns.
- Delete a repo: its history is removed from live systems within
  7 days, backups within 30 days.
- Delete the account: all team data removed on the same timeline;
  confirmation email when live deletion completes.
- Removing the Action from your workflow stops all future collection
  immediately — no server-side switch needed.

## Aggregated benchmarks

Cross-team benchmarks (e.g. median flake rate by framework) are computed
only over aggregates of at least 20 teams, with no per-team values
published and no way to query a single team's contribution. Teams can
opt out of benchmark inclusion in settings; opting out never degrades
the product. Consent/opt-out wording needs lawyer review before launch.

## Subprocessors [planned]

Live today: Railway (hosted ingest/dashboard hosting). No payment
processor, transactional email sender or status-page provider yet —
each is added to this list before it is used. No AI processors. No
analytics/advertising subprocessors.
Changes announced in the changelog at least 14 days before taking
effect for existing teams.

## Your rights / legal flags

Depending on jurisdiction (India DPDP Act, GDPR, CCPA/CPRA and others),
users may have rights of access, correction, deletion, portability and
objection. The product design above (export, deletion timelines,
minimal payload) is built to honour those rights in practice. The
formal privacy policy, lawful-basis analysis, DPA template,
cross-border transfer assessment, and data-residency position must be
reviewed by a qualified lawyer before FlakeLedger charges money or
markets to teams in regulated industries. Nothing in this file is legal
advice.
