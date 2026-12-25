#!/usr/bin/env python3
"""FlakeLedger: rank flaky tests and wasted CI minutes from JUnit XML runs.
Runs inside customer CI. No source code, logs or secrets are read or sent.
Deterministic statistics only; no AI."""
import argparse, hashlib, json, os, sys, urllib.request
import xml.etree.ElementTree as ET
from collections import defaultdict

def parse_run(path):
    """Return {test_id: (status, seconds)} for one JUnit XML file."""
    out = {}
    root = ET.parse(path).getroot()
    for case in root.iter("testcase"):
        tid = f"{case.get('classname','')}::{case.get('name','')}"
        secs = float(case.get("time") or 0)
        if case.find("failure") is not None or case.find("error") is not None:
            status = "fail"
        elif case.find("skipped") is not None:
            status = "skip"
        else:
            status = "pass"
        out[tid] = (status, secs)
    return out

def analyse(run_files, minute_rate=0.006, rerun_factor=1.0):
    history = defaultdict(list)   # tid -> [status,...]
    durations = defaultdict(list)
    for f in run_files:
        for tid, (status, secs) in parse_run(f).items():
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
            "wasted_minutes_est": round(wasted_min, 2),
            "wasted_usd_est": round(wasted_min * minute_rate, 4),
        })
    rows.sort(key=lambda r: (-r["flaky"], -r["wasted_minutes_est"], -r["fails"]))
    return rows

def report_md(rows, n_runs):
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
        lines.append(f"| `{r['test']}` | {r['runs']} | {r['fails']} | {r['fail_rate']:.0%} | {r['avg_seconds']} | {r['wasted_minutes_est']} |")
    if not flaky:
        lines.append("| _No flaky tests detected in these runs_ | | | | | |")
    lines += ["", "Quarantine candidates (flaky, fail rate >= 10%, >= 5 runs): "
              + (", ".join(f"`{r['test']}`" for r in flaky if r["fail_rate"] >= 0.10 and r["runs"] >= 5) or "none")]
    return "\n".join(lines) + "\n"

PAYLOAD_FIELDS = ("schema_version", "repo_id", "run_id", "commit_sha",
                  "branch", "test_id", "status", "duration_seconds",
                  "timestamp")

def hash_test_id(test_id, salt=""):
    """Salted SHA-256 of a test id; stable for same salt, opaque without it."""
    digest = hashlib.sha256((salt + "\0" + test_id).encode()).hexdigest()
    return "sha256:" + digest

def build_payload(run_files, repo_id="", run_id="", commit_sha="",
                  branch="", timestamp="", hash_names=False, hash_salt=""):
    """Exact upload payload: one record per test result, exactly the
    9 fields in PRIVACY.md, nothing else. Pure function; sends nothing."""
    records = []
    for i, path in enumerate(run_files):
        rid = run_id if len(run_files) == 1 else f"{run_id}-{i}" if run_id else os.path.splitext(os.path.basename(path))[0]
        for tid, (status, secs) in sorted(parse_run(path).items()):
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

def upload_payload(records, url, timeout=10):
    """POST payload JSON. Only ever called behind explicit opt-in."""
    req = urllib.request.Request(
        url, data=json.dumps(records).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("junit", nargs="+", help="JUnit XML files, oldest first, one per CI run")
    p.add_argument("--minute-rate", type=float, default=0.006, help="USD per CI minute (default GitHub Linux approx)")
    p.add_argument("--json", action="store_true", help="emit JSON instead of markdown")
    p.add_argument("--quarantine", metavar="FILE", help="write quarantine candidate list as JSON")
    p.add_argument("--preview", action="store_true",
                   help="dry-run: print the exact 9-field upload payload and send nothing (default behaviour unless --upload)")
    p.add_argument("--payload-file", metavar="FILE", default="flakeledger-payload.json",
                   help="where to write the preview payload (default flakeledger-payload.json; empty string disables)")
    p.add_argument("--upload", action="store_true",
                   help="opt-in: actually upload the payload. Without this flag nothing is ever sent")
    p.add_argument("--upload-url", default=os.environ.get("FLAKELEDGER_UPLOAD_URL", ""),
                   help="upload endpoint (required with --upload)")
    p.add_argument("--hash-names", action="store_true",
                   help="replace test ids in the payload with salted SHA-256 hashes")
    p.add_argument("--hash-salt", default=os.environ.get("FLAKELEDGER_HASH_SALT", ""),
                   help="salt for --hash-names (or env FLAKELEDGER_HASH_SALT); keep it secret and stable")
    p.add_argument("--repo-id", default=os.environ.get("GITHUB_REPOSITORY", ""))
    p.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID", ""))
    p.add_argument("--commit-sha", default=os.environ.get("GITHUB_SHA", ""))
    p.add_argument("--branch", default=os.environ.get("GITHUB_REF_NAME", ""))
    p.add_argument("--timestamp", default=os.environ.get("FLAKELEDGER_TIMESTAMP", ""))
    a = p.parse_args(argv)
    rows = analyse(a.junit, a.minute_rate)
    if a.quarantine:
        q = [r["test"] for r in rows if r["flaky"] and r["fail_rate"] >= 0.10 and r["runs"] >= 5]
        with open(a.quarantine, "w") as fh:
            json.dump({"quarantine": q}, fh, indent=2)
    print(json.dumps(rows, indent=2) if a.json else report_md(rows, len(a.junit)))
    # Payload preview / upload. Default and --preview: dry-run, send nothing.
    records = build_payload(a.junit, repo_id=a.repo_id, run_id=a.run_id,
                            commit_sha=a.commit_sha, branch=a.branch,
                            timestamp=a.timestamp, hash_names=a.hash_names,
                            hash_salt=a.hash_salt)
    if a.payload_file:
        with open(a.payload_file, "w") as fh:
            json.dump(records, fh, indent=2)
    if a.upload:
        if not a.upload_url:
            print("FlakeLedger: --upload set but no --upload-url; nothing sent.", file=sys.stderr)
            return 2
        status = upload_payload(records, a.upload_url)
        print(f"FlakeLedger: uploaded {len(records)} test results (HTTP {status}).")
    else:
        print("## Payload preview (dry-run — nothing uploaded)")
        print(f"{len(records)} test results, exactly 9 fields each "
              f"({', '.join(PAYLOAD_FIELDS)}). "
              "Set upload: true to send this exact payload.")
        print("```json")
        print(json.dumps(records, indent=2))
        print("```")
    return 0

if __name__ == "__main__":
    sys.exit(main())
