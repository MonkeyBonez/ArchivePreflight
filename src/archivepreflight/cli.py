"""Check archive metadata, replay a receipt, or verify the frozen benchmark."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from ._acceptance.preflight_runtime.until_preflight_index import select
from ._acceptance.preflight_runtime.until_preflight_query import run


ACCEPTANCE = Path(__file__).resolve().with_name("_acceptance")
VERDICTS = ("usable", "no coverage", "query failed", "missing calibration", "needs judgment")


def default_state():
    state_home = os.environ.get("XDG_STATE_HOME")
    base = Path(state_home).expanduser() if state_home else Path.home() / ".local" / "state"
    return base / "archivepreflight"


def check(recipe, source, name, state, replay=False, example=False):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", name):
        raise ValueError("Use a case name of at most 80 letters, digits, dots, underscores or hyphens.")
    base = ACCEPTANCE / "runs/until-done/preflight/queries" if example else state.resolve()
    record = run(ACCEPTANCE, base / name, recipe, source, replay=replay, query_base=base,
                 expanded_verdicts=not example)
    result = base / name / "result.json"
    summary = {
        "source": record["case"]["native"],
        "recipe": recipe,
        "verdict": record["verdict"],
        "scope": record["scope"],
        "receipt": str(result),
        "archive_requests": len(record["receipts"]),
    }
    if "reason" in record:
        summary["reason"] = record["reason"]
    return summary


def verify():
    command = [sys.executable, "-B", str(ACCEPTANCE / "preflight.py"), "verify"]
    result = subprocess.run(command, capture_output=True, text=True,
                            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, check=False)
    if result.returncode:
        raise ValueError(result.stderr.strip() or "Frozen benchmark verification failed.")
    return json.loads(result.stdout)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    capture = commands.add_parser("check", help="check a public HD or KIC, or replay a saved receipt")
    capture.add_argument("recipe", choices=("harps", "kepler"))
    capture.add_argument("source")
    capture.add_argument("--case", required=True, help="local name for the check")
    capture.add_argument("--state-dir", type=Path, default=default_state())
    capture.add_argument("--replay", action="store_true")
    commands.add_parser("example", help="replay the bundled Kepler-10 example offline")
    commands.add_parser("verify", help="run the frozen acceptance suite offline")
    index = commands.add_parser("index", help="query the read-only benchmark receipt index")
    filters = index.add_mutually_exclusive_group()
    filters.add_argument("--source")
    filters.add_argument("--verdict", choices=VERDICTS)
    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            result = check(args.recipe, args.source, args.case, args.state_dir, replay=args.replay)
        elif args.command == "example":
            result = check("kepler", "KIC 11904151", "independent-kepler-10", default_state(),
                           replay=True, example=True)
        elif args.command == "verify":
            result = verify()
        else:
            result = select(ACCEPTANCE, args.source, args.verdict)
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"archivepreflight: {exc}\n")
    print(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))
    return 0
