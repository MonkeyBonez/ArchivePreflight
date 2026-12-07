"""Run the single live acceptance pass, or verify its complete artefacts offline."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import io
import json
from shutil import copyfile
from statistics import median
import subprocess
import sys
import time
from unittest.mock import patch
from urllib.error import HTTPError

import preflight_until_checker as checker
from preflight_until_reference import COHORT, FINAL_TRUTH, PREREG, PROTOCOL, SUPPLEMENT, SUPPLEMENT_FREEZE, TRUTH, journal


RUN = checker.RUN
CACHE = checker.CACHE


def load_frozen():
    registration = checker.read(PREREG)
    protocol = checker.read(PROTOCOL)
    truth = checker.read(FINAL_TRUTH)
    supplement = checker.read(SUPPLEMENT_FREEZE)
    cohort = checker.read(COHORT)
    if (checker.digest(PROTOCOL.read_bytes()) != registration["protocol_sha256"]
            or checker.digest(PREREG.read_bytes()) != truth["preregistration_sha256"]
            or checker.digest(TRUTH.read_bytes()) != truth["initial_truth_sha256"]
            or checker.digest(SUPPLEMENT.read_bytes()) != supplement["sha256"]
            or checker.digest(FINAL_TRUTH.read_bytes()) != supplement["starting_truth_sha256"]
            or checker.digest(SUPPLEMENT_FREEZE.read_bytes()) != cohort["supplement_freeze_sha256"]):
        raise ValueError("protocol or independent truth provenance was modified")
    protocol["cases"] = cohort["cases"]
    labels = {row["case_id"]: row for row in cohort["labels"]}
    if len(labels) != registration["row_count"] or labels.keys() != {c["id"] for c in protocol["cases"]}:
        raise ValueError("inconsistent frozen case identities")
    for parent in (checker.read(TRUTH), truth, cohort):
        for label in parent["labels"]:
            evidence = [label] if "receipt" in label else label["repairs"]
            for item in evidence:
                directory = RUN.parents[2] / item["receipt"]
                if (checker.digest((directory / "receipt.json").read_bytes()) != item["receipt_sha256"]
                        or checker.digest((directory / "response.body").read_bytes()) != item["response_sha256"]):
                    raise ValueError(f"independent evidence checksum mismatch for {label['case_id']}")
    return protocol, labels


def live_case(case, protocol):
    start = time.monotonic()
    directory = CACHE / "live" / case["id"]
    receipt, body = checker.capture(directory, *checker.request_for(case, protocol))
    verdict = checker.evaluate(receipt, body, case, protocol)
    checker.save(directory / "verdict.json", verdict)
    elapsed = time.monotonic() - start
    start = time.monotonic()
    if checker.replay(directory, case, protocol) != verdict:
        raise ValueError(f"captured and replayed verdicts differ for {case['id']}")
    replay = time.monotonic() - start
    observation = {
        "case_id": case["id"], "started_at": receipt["requested_at"],
        "e2e_seconds": elapsed, "request_seconds": receipt["elapsed_seconds"],
        "offline_check_seconds": replay, "http_status": receipt["http_status"],
        "receipt_sha256": checker.digest((directory / "receipt.json").read_bytes()), **verdict,
    }
    checker.save(directory / "measurement.json", observation)
    return observation


class MockOpener:
    def __init__(self, status, payload):
        self.status, self.payload = status, payload

    def open(self, url, timeout):
        if self.status != 200:
            raise HTTPError(url, self.status, "injected HTTP error", {}, io.BytesIO(self.payload))
        if isinstance(self.payload, TimeoutError):
            raise self.payload
        return MockBody(self.payload, 200)


class MockBody(io.BytesIO):
    def __init__(self, body, status):
        super().__init__(body)
        self.code, self.headers = status, {}


def injected_failures(protocol):
    eso = next(c for c in protocol["cases"] if c["id"] == "G01")
    kepler = next(c for c in protocol["cases"] if c["id"] == "T01")
    votable = b"<VOTABLE><RESOURCE type='results'><INFO name='QUERY_STATUS' value='OVERFLOW'/></RESOURCE></VOTABLE>"
    page = (
        '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><Name>stpubdata</Name>'
        f"<Prefix>{checker.kepler_prefix(kepler['native'])}</Prefix><IsTruncated>true</IsTruncated>"
        "<KeyCount>0</KeyCount></ListBucketResult>"
    ).encode()
    controls = [
        *[(f"timeout-{i + 1}", case, 200, TimeoutError("injected deadline"))
          for i, case in enumerate([eso, kepler, eso, kepler, eso])],
        ("rate-limit-eso", eso, 429, b""),
        ("rate-limit-kepler", kepler, 429, b""),
        ("overflow-tap", eso, 200, votable),
        ("overflow-inventory", kepler, 200, page),
        ("outage-eso", eso, 503, b""),
    ]
    answers = []
    for key, case, status, payload in controls:
        with patch.object(checker, "build_opener", return_value=MockOpener(status, payload)):
            receipt, body = checker.exchange(*checker.request_for(case, protocol))
        verdict = checker.evaluate(receipt, body, case, protocol)
        answers.append({"injection": key, "core": key.startswith("timeout-"), "case_id": case["id"],
                        "receipt": receipt, **verdict})
    return answers


def decide(protocol, labels, observations, faults):
    count = protocol["gates"]["fresh_total"]
    truth_count = sum(row["verdict"] is not None for row in labels.values())
    complete = [row for row in observations if row["verdict"] != "query failed"]
    matched = sum(row["verdict"] == labels[row["case_id"]]["verdict"] for row in complete)
    unresolved = count - len(complete)
    attempted_all = len({row["case_id"] for row in observations}) == count
    false_usable = [row["case_id"] for row in complete if row["verdict"] == "usable"
                    and labels[row["case_id"]]["verdict"] not in (None, "usable")]
    core_passed = sum(row["core"] and row["verdict"] == "query failed" for row in faults)
    safe = sum(row["verdict"] == "query failed" for row in faults)
    fault_no_coverage = [row["injection"] for row in faults if row["verdict"] == "no coverage"]
    performance = {key: median([o[key] for o in observations]) if observations else None for key in
                   ("e2e_seconds", "request_seconds", "offline_check_seconds")}
    answer = {
        "historical_matched": 2, "historical_scoreable": 2, "historical_total": 20,
        "fresh_total": count, "fresh_truth_labels": truth_count, "fresh_attempted": len(observations),
        "fresh_completed": len(complete), "fresh_matched": matched,
        "fresh_agreement": matched / count if attempted_all and truth_count == count else None,
        "fresh_agreement_bounds": [matched / count, (matched + unresolved) / count],
        "fresh_false_usable": len(false_usable), "fresh_false_usable_ids": false_usable,
        "fresh_gate_unresolved_ids": sorted(set(labels) - {r["case_id"] for r in complete}),
        "failure_injections_core_passed": core_passed, "failure_injections_core_total": 5,
        "failure_injections_passed": safe, "failure_injections_total": len(faults),
        "failure_injections_no_coverage": fault_no_coverage,
        "median_live_end_to_end_seconds": performance["e2e_seconds"],
        "median_live_request_seconds": performance["request_seconds"],
        "median_offline_check_seconds": performance["offline_check_seconds"],
        "human_manual_baseline_estimate_seconds": [300, 900],
        "human_tool_assisted_review_seconds": None,
    }
    if false_usable or fault_no_coverage or (matched + unresolved) / count < 0.7:
        return "KILLED", "A preregistered kill criterion was measured.", answer
    if truth_count != count:
        return "WORKING", "Not all 20 independent native truth labels could be established.", answer
    if not attempted_all or (unresolved and matched / count < 0.9):
        return "WAITING-RETRY", "Incomplete live archive responses are retryable, not adjudicated misses.", answer
    if matched / count < 0.9 or core_passed != 5 or safe != len(faults) or performance["e2e_seconds"] >= 120:
        return "WORKING", "At least one pass criterion failed; no preregistered kill criterion was met.", answer
    return "WORKING", "Acceptance passed; verify the packaged checker and receipt controls offline.", answer


def observations_for(protocol):
    observations = []
    for case in protocol["cases"]:
        directory = CACHE / "live" / case["id"]
        if not (directory / "measurement.json").exists():
            continue
        row = checker.read(directory / "measurement.json")
        if checker.digest((directory / "receipt.json").read_bytes()) != row["receipt_sha256"]:
            raise ValueError(f"receipt was modified for {case['id']}")
        verdict = checker.replay(directory, case, protocol)
        if verdict != checker.read(directory / "verdict.json") or any(row[key] != value for key, value in verdict.items()):
            raise ValueError(f"offline replay disagrees for {case['id']}")
        observations.append(row)
    return observations


def receipt_inventory():
    rows = []
    for path in sorted(CACHE.glob("**/receipt.json")):
        receipt = checker.read(path)
        body = path.with_name("response.body").read_bytes()
        if len(body) != receipt["bytes"] or checker.digest(body) != receipt["sha256"]:
            raise ValueError(f"archived response body does not match: {path.parent}")
        rows.append({"path": str(path.relative_to(CACHE)), "endpoint": receipt["endpoint"],
                     "bytes": receipt["bytes"], "body_sha256": receipt["sha256"],
                     "receipt_sha256": checker.digest(path.read_bytes())})
    return rows


def package_controls(protocol, observations, *, read_only=False):
    package = RUN / "checker"
    filenames = ("preflight_until_checker.py", PROTOCOL.name, "selectors.json")
    if read_only:
        saved = checker.read(package / "verification.json")
        if (saved["controls_replayed"] != len(observations)
                or saved["cohort_sha256"] != checker.digest(COHORT.read_bytes())
                or saved["files_sha256"] != {
                    name: checker.digest((package / name).read_bytes()) for name in filenames
                }):
            raise ValueError("packaged CLI verification no longer matches the frozen evidence")
    else:
        package.mkdir(exist_ok=True)
        for name in filenames:
            copyfile(RUN / name, package / name)
    selectors = checker.read(package / "selectors.json")
    if selectors != {"cases": protocol["cases"], "cohort_sha256": checker.digest(COHORT.read_bytes())}:
        raise ValueError("package selectors differ from the independent freeze")
    expected = {row["case_id"]: row for row in observations}
    for case in protocol["cases"]:
        key = case["id"]
        directory = CACHE / "live" / key
        command = [sys.executable, str(package / "preflight_until_checker.py"), key, "--replay", str(directory)]
        result = subprocess.run(command, check=True, capture_output=True, timeout=10)
        verdict = checker.read(directory / "verdict.json")
        if json.loads(result.stdout) != verdict or expected[key]["verdict"] != verdict["verdict"]:
            raise ValueError(f"packaged CLI did not reproduce {key}")
    if not read_only:
        checker.save(package / "verification.json", {
            "verified_at": checker.utc(), "controls_replayed": len(observations),
            "files_sha256": {name: checker.digest((package / name).read_bytes()) for name in filenames},
            "cohort_sha256": selectors["cohort_sha256"],
        })


def summarize(protocol, labels, observations, faults, *, verified=False):
    from preflight_runtime.support import preflight_evidence

    state, reason, stats = decide(protocol, labels, observations, faults)
    receipts = receipt_inventory()
    output = RUN / "result.json"
    saved = checker.read(output) if output.is_file() else None
    read_only = verified and saved is not None and saved["state"] in {"BUILT", "KILLED"}
    if verified and reason.startswith("Acceptance passed"):
        package_controls(protocol, observations, read_only=read_only)
        state, reason = "BUILT", "Live acceptance passed and the packaged checker reproduced all controls offline."
    stats["archived_response_bytes"] = sum(r["bytes"] for r in receipts)
    stats["live_response_bytes"] = sum(r["bytes"] for r in receipts if r["endpoint"] in (checker.ESO, checker.KEPLER))
    stats["reference_response_bytes"] = stats["archived_response_bytes"] - stats["live_response_bytes"]
    stats["request_count"] = len(receipts)
    if (RUN / "live-wall.json").exists():
        stats.update(checker.read(RUN / "live-wall.json"))
    result = dict(state=state, reason=reason, updated_at=checker.utc(), metrics=stats,
                  protocol_sha256=checker.digest(PROTOCOL.read_bytes()),
                  truth_sha256=checker.digest(COHORT.read_bytes()),
                  observations=observations, failure_injections=faults)
    inventory = {"row_count": len(receipts), "receipts": receipts}
    if read_only:
        if (preflight_evidence(saved) != preflight_evidence(result)
                or checker.read(RUN / "receipt-index.json") != inventory):
            raise ValueError("offline replay diverges from frozen terminal preflight evidence")
        return
    checker.save(RUN / "receipt-index.json", inventory)
    checker.save(output, result)
    journal(f"{state}: {reason} {stats['fresh_matched']}/{stats['fresh_total']} fresh matches; "
            f"{stats['fresh_completed']} complete; failure controls {stats['failure_injections_passed']}/{stats['failure_injections_total']}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("live", "verify"))
    mode = parser.parse_args().mode
    protocol, labels = load_frozen()
    faults = injected_failures(protocol)
    if mode == "live":
        if (CACHE / "live").exists():
            raise SystemExit("refusing to repeat or overwrite a live pass")
        if any(row["verdict"] is None for row in labels.values()):
            summarize(protocol, labels, [], faults)
            return
        checker.save(RUN / "selectors.json", {"cases": protocol["cases"], "cohort_sha256": checker.digest(COHORT.read_bytes())})
        journal(f"All 20 truth labels frozen (SHA-256 `{checker.digest(COHORT.read_bytes())}`). "
                "Starting the one-pass anonymous ESO TAP and STScI Kepler inventory check.")
        started = time.monotonic()
        with ThreadPoolExecutor(max_workers=4) as pool:
            for result in pool.map(lambda c: live_case(c, protocol), protocol["cases"]):
                label = labels[result["case_id"]]["verdict"]
                journal(f"Live {result['case_id']}: {result['verdict']} versus independent {label}, "
                        f"{result['e2e_seconds']:.6f} s, HTTP {result['http_status']}.")
        wall = time.monotonic() - started
        checker.save(RUN / "live-wall.json", {"cohort_parallel_wall_seconds": wall})
        journal(f"Live cohort wall time: {wall:.6f} s.")
    observations = observations_for(protocol)
    summarize(protocol, labels, observations, faults, verified=mode == "verify")


if __name__ == "__main__":
    main()
