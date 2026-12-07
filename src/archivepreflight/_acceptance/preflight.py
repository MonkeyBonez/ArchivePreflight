#!/usr/bin/env python3
"""Standalone supervised archive preflight, receipt index, and frozen acceptance replay."""

import argparse
import json
from pathlib import Path
import re
import sys

from preflight_runtime import until_preflight_index as index
from preflight_runtime import until_preflight_query as query
from preflight_runtime.support import json_text, preflight_evidence, sha256


ROOT = Path(__file__).resolve().parent
RUN = ROOT / "runs/until-done/preflight"
RECEIPTS = ROOT / "cache/preflight/until-done"


def verify_index(observations, saved):
    indexed = index.select(ROOT, None, None)
    by_case = {row["case_id"]: row for row in observations}
    if len(indexed) != len(by_case) or {row["case_name"] for row in indexed} != by_case.keys():
        raise ValueError("SQLite index does not cover the frozen acceptance cohort.")
    for entry in indexed:
        case = entry["case_name"]
        receipt_path = RECEIPTS / "live" / case / "receipt.json"
        if (ROOT / entry["receipt"] != receipt_path or entry["verdict"] != by_case[case]["verdict"]
                or sha256(receipt_path.with_name("response.body")) != entry["sha256"]):
            raise ValueError(f"SQLite index differs from the frozen receipt for {case}.")
    if saved["state"] != "BUILT":
        raise ValueError("Frozen terminal snapshot did not certify acceptance.")


def verify():
    manifest = json.loads((ROOT / "SHA256SUMS.json").read_text())
    for name, expected in sorted(manifest.items()):
        path = ROOT / name
        if path.is_symlink() or not path.resolve().is_relative_to(ROOT) or sha256(path) != expected:
            raise ValueError(f"Bundle checksum mismatch: {name}")

    sys.path.insert(0, str(RUN))
    try:
        import preflight_until_run as bench

        protocol, labels = bench.load_frozen()
        observations = bench.observations_for(protocol)
        faults = bench.injected_failures(protocol)
        # This uses only archived receipts and local simulated failures; it is read-only.
        bench.summarize(protocol, labels, observations, faults, verified=True)
        _, _, metrics = bench.decide(protocol, labels, observations, faults)
        terminal = bench.checker.read(RUN / "terminal-evidence.json")
        if preflight_evidence(terminal) != preflight_evidence(bench.checker.read(RUN / "result.json")):
            raise ValueError("Terminal and replay controls differ.")
        verify_index(observations, terminal)
    finally:
        sys.path.pop(0)

    expected = {
        "fresh_matched": 19, "fresh_total": 20, "fresh_truth_labels": 20, "fresh_attempted": 20,
        "fresh_false_usable": 0, "failure_injections_core_passed": 5,
        "failure_injections_total": 10, "failure_injections_passed": 10,
    }
    if any(metrics.get(key) != value for key, value in expected.items()):
        raise ValueError(f"Replay no longer matches frozen 19/20 acceptance: {metrics}")
    return {"passed": True, "agreement": "19/20 (95%)", "replayed": 20,
            "false_usable": 0, "required_faults": "5/5", "all_faults": "10/10",
            "receipt_pairs_verified": terminal["metrics"]["request_count"], "network": "not used"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("verify", help="recompute the original acceptance from saved receipts only")
    lookup = commands.add_parser("index", help="search the read-only SQLite acceptance index")
    filters = lookup.add_mutually_exclusive_group()
    filters.add_argument("--source")
    filters.add_argument("--verdict", choices=("usable", "no coverage", "query failed", "needs judgment"))
    check = commands.add_parser("check", help="capture new public archive metadata or replay a named capture")
    check.add_argument("recipe", choices=("harps", "kepler"))
    check.add_argument("source")
    check.add_argument("--case", required=True, help="local capture name: letters, digits, '.', '_' or '-'")
    check.add_argument("--replay", action="store_true", help="replay the named capture without a network request")
    args = parser.parse_args()
    try:
        if args.command == "verify":
            result = verify()
        elif args.command == "index":
            result = index.select(ROOT, args.source, args.verdict)
        else:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", args.case):
                raise ValueError("Use a named local capture, not a file path.")
            directory = RUN / "queries" / args.case
            record = query.run(ROOT, directory, args.recipe, args.source, replay=args.replay)
            result = {
                "mode": "offline replay" if args.replay else "capture or resume",
                "source": record["case"]["native"], "verdict": record["verdict"],
                "scope": record["scope"], "receipts": len(record["receipts"]),
                "result": str((directory / "result.json").relative_to(ROOT)),
            }
            if "reason" in record:
                result["reason"] = record["reason"]
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"preflight: {exc}\n")
    print(json_text(result), end="")


if __name__ == "__main__":
    main()
