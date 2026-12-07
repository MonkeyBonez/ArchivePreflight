"""Replay the built HARPS checker with an independently recorded, bounded date split."""

import argparse
from datetime import datetime
import json
from pathlib import Path
import runpy
import time
from xml.etree.ElementTree import ParseError

from .support import Context, atomic_text, json_text, lock, sha256


BASE = Path("runs/until-done/preflight")
CHECKER = BASE / "checker/preflight_until_checker.py"
OUTPUT = BASE / "harps-chunk-followup"
CASE = "G02"
MAX_CALLS = 12


def evaluate(whole, fetch, rows_for, *, max_calls=MAX_CALLS):
    pending = [whole]
    accepted = []
    attempts = []
    while pending and len(attempts) < max_calls:
        lo, hi = pending.pop(0)
        record, payload = fetch(lo, hi)
        attempts.append({"window": [lo, hi], **record})
        if record["transport_error"] == "response byte limit exceeded":
            mid = (int(lo) + int(hi)) // 2
            if lo < mid < hi:
                pending[0:0] = [(lo, mid), (mid, hi)]
                continue
        if record["transport_error"] or record["http_status"] != 200:
            return None, attempts
        try:
            rows = rows_for(record, payload)
            if any(not lo <= float(row["t_min"]) < hi for row in rows):
                raise ValueError("Exposure lies outside its exact query window")
        except (ParseError, ValueError, KeyError, TypeError):
            return None, attempts
        accepted.extend(rows)
    if pending or len({row["dp_id"] for row in accepted}) != len(accepted):
        return None, attempts
    return accepted, attempts


def run(root, *, replay_only=False):
    folder = root / OUTPUT
    with lock(folder / "writer.lock"):
        checker = runpy.run_path(str(root / CHECKER))
        protocol = json.loads((root / CHECKER.with_name("preflight_until_protocol.json")).read_text())
        cases = json.loads((root / CHECKER.with_name("selectors.json")).read_text())["cases"]
        case = next(case for case in cases if case["id"] == CASE)
        endpoint, original = checker["request_for"](case, protocol)
        lo64, hi64 = protocol["harps"][f"{case['window']}_window_mjd"]
        original_filter = f"t_min>={lo64} AND t_min<{hi64}"
        if original["QUERY"].count(original_filter) != 1:
            raise ValueError("Cannot bind the exact frozen original HARPS window")
        report = folder / "result.json"
        before = time.perf_counter()

        def capture(lo, hi):
            params = original | {"QUERY": original["QUERY"].replace(original_filter, f"t_min>={lo} AND t_min<{hi}")}
            directory = (root / "cache/preflight/until-done/live" / CASE
                         if (lo, hi) == (lo64, hi64) else folder / f"{lo}-{hi}")
            if not (directory / "receipt.json").is_file():
                if replay_only or report.is_file():
                    raise ValueError("Expected frozen chunk receipt is missing")
                Context(root, folder, folder, "preflight-harps-chunks").check_disk(2 * checker["BODY_CAP"])
                receipt, payload = checker["capture"](directory, endpoint, params)
            else:
                receipt = checker["read"](directory / "receipt.json")
                payload = (directory / "response.body").read_bytes()
                if receipt["endpoint"] != endpoint or receipt["params"] != params:
                    raise ValueError("Saved chunk differs from the exact frozen query")
            if checker["digest"](payload) != receipt["sha256"] or len(payload) != receipt["bytes"]:
                raise ValueError("Saved HARPS chunk does not match its hash and count")
            return receipt | {"receipt": str(directory.relative_to(root) / "receipt.json")}, payload

        extracted, attempts = evaluate((lo64, hi64), capture, lambda _, payload: checker["harps_rows"](payload))
        if extracted is None:
            verdict = {"verdict": "query failed", "reason": "At least one bounded date chunk remained incomplete."}
        else:
            as_of = max((item["received_at"] for item in attempts), key=datetime.fromisoformat)
            label, metric = checker["score_harps"](extracted, case, protocol, as_of)
            verdict = {"verdict": label, **metric}
        decision = {**verdict, "scope": "One post-acceptance engineering check; not a rerun of the 20-case benchmark.",
                    "case": CASE, "checker_sha256": sha256(root / CHECKER), "attempts": attempts}
        if report.is_file():
            saved = json.loads(report.read_text())
            if decision != {key: val for key, val in saved.items() if key != "wall_seconds"}:
                raise ValueError("Chunked replay differs from the saved decision")
            return saved
        decision["wall_seconds"] = time.perf_counter() - before
        atomic_text(report, json_text(decision))
        return decision


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--replay", action="store_true")
    result = run(Path.cwd(), replay_only=cli.parse_args().replay)
    print(json_text({key: val for key, val in result.items() if key not in {"attempts", "night_witnesses"}}), end="")
