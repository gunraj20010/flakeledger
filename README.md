# FlakeLedger

**The reliability ledger for agent-written code.**

AI agents now start a large share of pull requests. Every one of those PRs
has to pass CI. Flaky tests make that gate lie: red builds nobody believes,
reruns that burn minutes, merges blocked by noise. FlakeLedger tells a team
exactly which tests are flaky, what each one costs in reruns and minutes,
and quarantines them before they block the next merge.

- Free open-source GitHub Action, runs inside your CI
- Reads JUnit test results only. No source code, logs or secrets leave your repo
- Flat pricing by test results, never per committer: $19 / $49 / $99 per month
- Deterministic statistics. No AI wrapper, no black box

## Quick start
```yaml
- uses: flakeledger/flakeledger-action@v1
  with:
    junit-glob: "test-results/*.xml"
```
The Action writes a waste report to the job summary and a
`flakeledger-quarantine.json` your workflow can read to skip known flakes
without deleting them.

Built in public by a young founder in Delhi, operated with an AI agent.
Metrics, pricing and roadmap are public. If the numbers are bad, you will
see that too.
