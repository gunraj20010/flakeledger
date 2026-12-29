# Trust — how FlakeLedger earns it without a brand

FlakeLedger is built by a young founder in Delhi and operated with an AI
agent. You should not trust us because of who we are. Trust the design:
code you can read, running in your CI, sending a payload you can preview,
with public numbers including the bad ones.

Status honesty: the Action runs locally and sends nothing anywhere unless
you explicitly set `upload: true`. Payload preview/dry-run, hash mode
and the hosted dashboard (opt-in ingest, per-repo API key) are shipped.
Anything not yet live is marked **[planned]**.

## The trust stack

1. **Open-source client.** The GitHub Action / CLI that runs in your CI is
   public source under Apache-2.0 (see licence section). Read every line
   before you install it. Pin it by commit SHA if you want zero drift.
2. **Payload preview before first upload.** Dry-run is the default: the
   exact JSON that would be sent is printed to the job summary and written
   to `flakeledger-payload.json`. Upload only starts after you set
   `upload: true` (and an `upload-url`). Spec below.
3. **Minimal payload.** Test identifiers, pass/fail/skip, durations, and
   run metadata. Never source code, logs, environment variables, secrets,
   failure messages, or stack traces (see exact spec in PRIVACY.md).
4. **Hash mode.** If test names themselves are sensitive
   (internal codenames, customer names in fixtures), set `hash-names: true`
   and only salted hashes leave your CI. You keep the name mapping locally.
5. **Free for public repos, flat pricing.** No per-committer tax, no
   sales calls, no demo gate. Pricing is on the landing page, same for
   everyone.
6. **Public metrics.** Installs, trials, paid teams, MRR, churn, uptime,
   support load — published monthly, including misses (spec below).
7. **Exit is one line.** Remove the Action step and FlakeLedger stops
   seeing your CI. Delete your data from the dashboard or by email;
   deletion timeline in PRIVACY.md. Your quarantine list is a plain JSON
   file in your repo — it keeps working without us.

## Payload preview (shipped)

- Inputs: `preview: true` (default), `upload: false` (default). Nothing
  is sent unless `upload: true` and an `upload-url` are both set.
- Behaviour: builds the exact upload payload (one record per test result,
  exactly the 9 fields in PRIVACY.md), writes it to
  `flakeledger-payload.json`, prints it in full to the job summary, and
  sends nothing. With `hash-names: true`, `test_id` values are salted
  SHA-256 hashes; the salt comes from `hash-salt` (pass a secret) and
  never leaves your CI.
- The payload schema is versioned (`schema_version`) and published in this
  repo. Any schema change that adds a field ships with a changelog entry
  and a minor version bump; the Action never silently expands the payload.
- A `flakeledger verify` check [planned] lets anyone diff the payload a
  given Action version produces against the published schema in CI.

## Licence choice: Apache-2.0 for the client (recommendation)

Recommendation: **Apache-2.0** for the Action/CLI client; hosted service
proprietary. Reasoning:

- **Patent grant.** Apache-2.0 includes an express patent licence and
  retaliation clause. Enterprise/platform reviewers ask for this; MIT is
  silent on patents. For a tool that runs inside customer CI, that
  reassurance matters more than MIT's brevity.
- **Contributor terms built in.** Apache-2.0 §5 makes contributions
  inbound=outbound by default, reducing CLA friction for drive-by PRs.
- **Same adoption.** Both are permissive; Apache-2.0 does not deter
  commercial use, forks, or bundling. The moat is hosted history,
  benchmarks and workflow — not client code secrecy.
- **NOTICE/attribution** is manageable: one NOTICE file, keep it updated.
- MIT would be fine and is shorter; if a future dependency forces a
  choice, MIT-licensed components can be included in an Apache-2.0
  project. The reverse direction is the awkward one, so starting
  Apache-2.0 keeps options open.

Caveats: this is a product recommendation, not legal advice. Before
launch, a lawyer should confirm: licence compatibility of every bundled
dependency, trademark/name clearance for "FlakeLedger", and whether a
lightweight CLA or DCO is wanted once outside contributors arrive.

## Public metrics page (live)

Current numbers are published at
https://gunraj20010.github.io/flakeledger/metrics.html (machine-readable:
metrics.json), updated by hand from GitHub/records. The fuller monthly
spec below is the commitment as the numbers grow.

Published monthly at `/metrics`, updated by the 5th, numbers as of month
end, definitions fixed in this repo so they can't quietly move:

| Metric | Definition |
|---|---|
| Action installs/runs | Distinct repos running the Action in the month (public + private, split shown) |
| Private-repo trials | Teams that enabled upload for a private repo |
| Paid teams | Teams with an active paid subscription at month end |
| MRR | Monthly recurring revenue, USD, before fees |
| Churn | Paid teams cancelled in month / paid teams at month start |
| Week-4 retention | Share of trial teams still uploading in week 4 |
| Uptime | Hosted ingest + dashboard availability, from status page |
| Support load | Tickets opened, median first response, hours spent |
| Flakes quarantined | Aggregate count across teams (no per-team data) |

Rules: publish misses with the same prominence as wins; never restate a
past month without a visible correction note; synthetic/demo data never
counted; if a metric can't be measured honestly yet, show "not measured"
rather than an estimate dressed as a fact.

## Support: async only, honest SLA

- Channels: GitHub issues (public, preferred), email. No calls, no chat,
  no screen-shares — by design, and stated before purchase.
- Target first response: 1 business day for paid teams, 3 for free.
  These are targets from a tiny team, not contractual SLAs, until a paid
  tier explicitly says otherwise in writing.
- Security reports jump the queue: see SECURITY.md.
- Every support answer that reveals a product gap becomes a public issue
  or docs fix, so the next team self-serves.

## What we will never do

- Sell or share per-team data; benchmarks only as aggregates across
  enough teams that no team is identifiable (threshold in PRIVACY.md).
- Train models on customer data. FlakeLedger is deterministic statistics;
  there is no model to train.
- Dark-pattern pricing, seat-count audits, or holding quarantine data
  hostage on cancellation.
- Claim users, revenue or retention we don't have — in marketing, in
  investor applications, anywhere.

Items flagged for lawyer review before charging money: terms of service,
privacy policy enforceability across jurisdictions (India DPDP, GDPR,
CCPA/CPRA), DPA template for teams that ask, trademark, and the
aggregated-benchmark consent language. See PRIVACY.md and SECURITY.md.
