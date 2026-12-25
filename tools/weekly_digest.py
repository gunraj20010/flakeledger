#!/usr/bin/env python3
"""Weekly digest generator: rows JSON + metrics.json -> markdown digest.

Deterministic, no AI. Honest zeros stay zeros.
Usage: python3 tools/weekly_digest.py rows.json --repo owner/name \
           --runs 42 --week-of 2026-12-28 [--metrics docs/metrics.json]
"""
import argparse, json, sys

def digest(rows, repo, n_runs, week_of, metrics=None):
    flaky = sorted((r for r in rows if r.get("flaky")),
                   key=lambda r: -r["wasted_minutes_est"])
    total_min = sum(r["wasted_minutes_est"] for r in flaky)
    total_usd = sum(r["wasted_usd_est"] for r in flaky)
    lines = [f"# FlakeLedger weekly digest — {repo} (week of {week_of})", "",
             f"Runs analysed: {n_runs} · Tests seen: {len(rows)} · "
             f"Flaky tests: {len(flaky)}",
             f"Estimated rerun waste this week: {total_min:.1f} minutes "
             f"(${total_usd:.2f}). Estimate: one rerun per flaky failure, "
             "test time only.", ""]
    if flaky:
        lines += ["## Top flakes by wasted minutes", ""]
        for r in flaky[:10]:
            lines.append(f"- `{r['test']}` — {r['fails']}/{r['runs']} fails "
                         f"({r['fail_rate']:.0%}), ~{r['wasted_minutes_est']} min wasted")
        q = [r["test"] for r in flaky if r["fail_rate"] >= 0.10 and r["runs"] >= 5]
        lines += ["", "## Quarantine candidates", "",
                  ", ".join(f"`{t}`" for t in q) or "None this week."]
    else:
        lines.append("No flaky tests detected this week. The gate told the truth.")
    if metrics:
        lines += ["", "## FlakeLedger public numbers", "",
                  f"Stars {metrics['stars']} · Paid teams {metrics['paid_teams']} · "
                  f"Revenue ${metrics['revenue_usd']} (updated {metrics['updated']}). "
                  "Misses published too: https://gunraj20010.github.io/flakeledger/metrics.html"]
    return "\n".join(lines) + "\n"

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("rows_json")
    p.add_argument("--repo", required=True)
    p.add_argument("--runs", type=int, required=True)
    p.add_argument("--week-of", required=True)
    p.add_argument("--metrics")
    a = p.parse_args(argv)
    rows = json.load(open(a.rows_json))
    metrics = json.load(open(a.metrics)) if a.metrics else None
    print(digest(rows, a.repo, a.runs, a.week_of, metrics), end="")
    return 0

if __name__ == "__main__":
    sys.exit(main())
