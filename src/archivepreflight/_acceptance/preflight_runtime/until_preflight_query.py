"""Run the verified two-recipe metadata checker for a new exact HD or KIC identity."""

import argparse
from contextlib import nullcontext
from datetime import datetime
import json
from pathlib import Path
import re
import runpy

from .support import Context, atomic_text, json_text, lock, sha256
from .until_preflight_chunks import CHECKER, evaluate


def exact_case(kind, source):
    if kind == "harps" and (match := re.fullmatch(r"HD\s*0*([1-9][0-9]{0,6})", source, re.IGNORECASE | re.ASCII)):
        return {"lane": "giant-exoplanets", "native": f"HD{match[1]}", "window": "normal"}
    if kind == "kepler" and (match := re.fullmatch(r"(?:KIC\s*)?0*([1-9][0-9]{0,8})", source, re.IGNORECASE | re.ASCII)):
        return {"lane": "transiting-planets", "native": match[1], "window": "normal"}
    raise ValueError("Provide an exact HD identifier for HARPS or an exact KIC identifier for Kepler.")


def engine(root):
    file = root / CHECKER
    proof = json.loads(file.with_name("verification.json").read_text())
    files = proof["files_sha256"]
    protocol = file.with_name("preflight_until_protocol.json")
    for item in (file, protocol):
        if sha256(item) != files[item.name]:
            raise ValueError("Built preflight checker no longer matches its package evidence")
    return runpy.run_path(str(file)), json.loads(protocol.read_text()), files


def harps_outcome(found, receipts, checker, case, protocol):
    if found is None:
        return {"verdict": "query failed", "reason": "At least one exact date chunk was incomplete."}
    try:
        as_of = max((record["received_at"] for record in receipts), key=datetime.fromisoformat)
        verdict, counts = checker["score_harps"](found, case, protocol, as_of)
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        return {"verdict": "query failed", "reason": str(exc)}
    if verdict == "no coverage":
        return {**counts, "verdict": "needs judgment",
                "reason": "No qualifying visits under the HD spellings checked; alternate aliases are unverified."}
    return {"verdict": verdict, **counts}


def run(root, directory, kind, source, *, replay, query_base=None, expanded_verdicts=False):
    base = query_base if query_base is not None else root / "runs/until-done/preflight/queries"
    directory = directory.resolve()
    if directory == base.resolve() or not directory.is_relative_to(base.resolve()):
        raise ValueError("Use a named subdirectory under runs/until-done/preflight/queries")
    if replay and not directory.is_dir():
        raise ValueError("No saved query to replay")
    case = exact_case(kind, source)
    checker, protocol, hashes = engine(root)
    endpoint, original = checker["request_for"](case, protocol)
    manifest = {"kind": kind, "case": case, "checker": hashes,
                "scope": "Frozen public metadata recipe only; not a science or observation-precision claim."}
    with (nullcontext() if replay else lock(directory / "writer.lock")):
        request = directory / "request.json"
        output = directory / "result.json"
        if replay and not output.is_file():
            raise ValueError("No completed saved verdict to replay.")
        if output.is_file() and not replay:
            raise ValueError("Query already completed; use --replay or choose a new directory.")
        if request.is_file():
            if json.loads(request.read_text()) != manifest:
                raise ValueError("Requested identity or built recipe differs from the saved case")
        elif replay:
            raise ValueError("Missing saved query identity")
        else:
            atomic_text(request, json_text(manifest))

        def capture(label, params):
            saved = directory / label
            if not saved.is_dir():
                if replay or output.is_file():
                    raise ValueError("Expected exact receipt is unavailable")
                Context(base, directory, directory, "preflight-new-source").check_disk(2 * checker["BODY_CAP"])
                return checker["capture"](saved, endpoint, params)
            receipt = json.loads((saved / "receipt.json").read_text())
            body = (saved / "response.body").read_bytes()
            if (receipt["endpoint"], receipt["params"], receipt["sha256"], receipt["bytes"]) != (
                    endpoint, params, checker["digest"](body), len(body)):
                raise ValueError("Preflight request or archived metadata changed")
            return receipt, body

        if kind == "kepler":
            receipt, body = capture("inventory", original)
            outcome = checker["evaluate"](receipt, body, case, protocol)
            receipts = [receipt]
        else:
            lo, hi = protocol["harps"]["normal_window_mjd"]
            original_filter = f"t_min>={lo} AND t_min<{hi}"
            if original["QUERY"].count(original_filter) != 1:
                raise ValueError("The built HARPS window no longer binds to its query")

            def window(left, right):
                query = original["QUERY"].replace(original_filter, f"t_min>={left} AND t_min<{right}")
                return capture(f"{left}-{right}", original | {"QUERY": query})

            found, receipts = evaluate((lo, hi), window, lambda _, body: checker["harps_rows"](body))
            outcome = harps_outcome(found, receipts, checker, case, protocol)
        if expanded_verdicts and outcome["verdict"] == "needs judgment" and outcome.get("missing_quality_rows", 0):
            outcome = {**outcome, "verdict": "missing calibration",
                       "reason": "Some HARPS products lack required release or calibration metadata."}
        result = {**manifest, **outcome, "receipts": [
            {"query": record["params"], "http_status": record["http_status"], "sha256": record["sha256"]}
            for record in receipts
        ]}
        if output.is_file():
            if json.loads(output.read_text()) != result:
                raise ValueError("Offline replay differs from the recorded verdict")
        elif not replay:
            atomic_text(output, json_text(result))
        return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("kind", choices=("harps", "kepler"))
    cli.add_argument("source")
    cli.add_argument("directory", type=Path)
    cli.add_argument("--replay", action="store_true")
    args = cli.parse_args()
    try:
        result = run(Path.cwd(), args.directory, args.kind, args.source, replay=args.replay)
    except ValueError as exc:
        cli.error(str(exc))
    print(json_text({"mode": "offline replay" if args.replay else "capture or resume",
                     "source": result["case"]["native"], "verdict": result["verdict"],
                     "receipts": len(result["receipts"]), "scope": result["scope"]}), end="")
