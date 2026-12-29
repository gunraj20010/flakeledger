# Contributing to FlakeLedger

Thanks for looking. FlakeLedger is built by a young founder in Delhi and
operated with an AI agent; contributions are reviewed on the same terms
as our own work — does it help a team price its flaky tests, and can it
be verified?

## Ground rules

- **Never break the build.** The Action must warn and exit 0 on missing,
  corrupt or unexpected input unless the user opted into `strict: "true"`.
- **Test results only.** Parsers read pass/fail/skip, durations and test
  ids. Never read failure-message text, logs, source or environment data.
- **No new dependencies** without discussion first: the client is
  Python-stdlib-only so it runs on any runner with Python.
- **Honest numbers.** No invented users, benchmarks or comparisons in
  code, docs or marketing pages.

## Development

```bash
python3 -m unittest discover -s tests -v
```

That is the whole setup — no install step. CI runs the same suite plus a
dogfood run of the Action on `examples/`.

## Adding a test-result format

1. Add a synthetic fixture (hand-written, no real project data) under
   `tests/` or `examples/`.
2. Parse retries/reruns as flake signal where the format records them;
   skipped is not a pass; config/setup entries are not tests.
3. Add auto-detection for the format's conventional output location.
4. Document the one-line emit command in the README runner table.

## Pull requests

Keep them small and single-purpose. Say what user-visible behaviour
changes and which test proves it. By contributing you agree your work is
licensed under Apache-2.0 (inbound = outbound, per the licence).

## Reporting problems

Install trouble or a wrong report: use the "Install help / bug" issue
form — never paste secrets or tokens into a public issue. Security
issues: see SECURITY.md (private advisory, not a public issue).
Questions and paid-plan interest: GitHub Discussions.
