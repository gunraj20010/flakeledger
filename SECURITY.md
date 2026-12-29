# Security policy

FlakeLedger's client runs inside your CI. That is a privileged place, and
this policy treats it that way. Status honesty: the Action runs fully locally and sends nothing anywhere
unless you explicitly set `upload: true` with an `upload-url`. The hosted
ingest/dashboard is live (opt-in upload with a per-repo API key); items
still marked **[planned]** are commitments, not claims about
infrastructure that exists yet.

## Reporting a vulnerability

- Open a private security advisory on the GitHub repo
  (Security tab → Report a vulnerability). There is no security email
  address yet; do not send vulnerability details to a public issue.
- Please include: affected version/commit, reproduction steps, impact.
  A proof-of-concept against your own repo is ideal.
- We acknowledge within 2 business days and aim to confirm or refute
  within 5. Security reports jump the support queue.
- Please give us a reasonable window to fix before public disclosure;
  we will credit reporters in the changelog unless they ask not to be.
- No bug bounty yet — we are pre-revenue and will say so plainly rather
  than imply one. If that changes, this file changes first.
- Safe harbour: good-faith research against your own repos/accounts will
  not be met with legal threats. Don't access other teams' data.

## Client (GitHub Action / CLI) security model

- **Least privilege.** The Action needs read access to the JUnit files you
  point it at and write access to the job summary / quarantine file. It
  does not need `contents: write`, secrets access, or a PAT. Docs will
  show the minimal `permissions:` block and warn against broader grants.
- **No network by default.** Local mode makes zero network calls. Upload
  mode (opt-in, `upload: true`) talks only to the ingest endpoint you set
  in `upload-url`, over HTTPS; the endpoint is a visible input, not
  buried in code. The PR-verdict comment, when enabled, talks only to
  the GitHub API with the token you pass.
- **No code execution from data.** Test-result XML is parsed with
  Python's stdlib ElementTree, which does not fetch external entities or
  DTDs. Test names are treated as untrusted strings everywhere they are
  rendered (PR comments, dashboard) to prevent markdown/HTML injection.
- **Supply chain.** Releases are tagged; docs recommend pinning by full
  commit SHA. Dependencies are kept near-zero (stdlib-first); any added
  dependency gets licence + maintenance review. Dependabot watches the
  GitHub Actions used by this repo's own workflows (weekly).
- **Deterministic, no AI.** No model calls, no prompt surface, no
  third-party AI processors in the data path.

## Hosted service security

Live today: TLS on the hosted endpoint, per-repo API keys required for
ingest and reports, and per-IP rate limiting. Still **[planned]** before
charging money:

- TLS everywhere; HSTS on dashboard/API domains.
- Per-team API tokens, hashed at rest, revocable from the dashboard;
  tokens scoped to ingest-only vs dashboard access.
- Encryption at rest for stored test-result history; backups encrypted
  with the same standard.
- Tenant isolation enforced in the data layer with tests, not just UI
  filtering; one team's tokens can never read another team's history.
- Secrets in a managed secret store, never in the repo; production
  access is named-person only and logged.
- Dependency and container scanning in CI; criticals patched or the
  affected feature disabled, with a status-page note either way.
- No production data in dev/test environments; synthetic fixtures only.

## Incident and status policy [planned]

- Public status page at `/status` covering ingest API and dashboard,
  with 90-day history. Uptime from that page feeds the public metrics
  page (see TRUST.md) — same numbers, no second set of books.
- Severity: Sev-1 = data exposure or ingest down >1h; Sev-2 = dashboard
  down or degraded ingest; Sev-3 = cosmetic/reporting delay.
- Sev-1/2 get a status-page entry within 1 hour of confirmation, updates
  at least every 4 hours until resolved, and a public postmortem within
  5 business days: timeline, root cause, data affected, fix, prevention.
- If customer data is exposed: notify affected teams by email without
  undue delay, state exactly which fields (per the payload spec in
  PRIVACY.md) were involved, and what we have done. Regulatory
  notification duties (India DPDP, GDPR 72-hour clock where applicable)
  need lawyer review before launch — flagged, not improvised.
- The client fails safe: if ingest is down, the Action still writes the
  local report and quarantine file and exits non-fatally by default, so
  FlakeLedger downtime never blocks your merges. `strict: "true"` is
  available for teams that prefer failing when no usable results are
  found.

## Scope and honesty

Pre-revenue, tiny team, no SOC 2 / ISO 27001 — and we will not imply
otherwise in sales material or security questionnaires. When a customer
requires a certification we don't have, the honest answer is "not yet,
here is exactly what we do instead," pointing at this file, TRUST.md and
PRIVACY.md. Certification roadmap gets published when revenue justifies
it, not before.

Flagged for lawyer/professional review before charging money: incident
notification obligations per jurisdiction, DPA/security addendum
templates, penetration-test timing, and cyber-insurance need.
