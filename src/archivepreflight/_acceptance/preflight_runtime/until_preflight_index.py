"""Index verified preflight metadata receipts locally without requerying archives."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from .support import Context, json_text, lock, sha256


BASE = Path("runs/until-done/preflight")
LIVE = Path("cache/preflight/until-done/live")
DATABASE = BASE / "metadata-index.sqlite3"
SCHEMA = """
CREATE TABLE checks (
    case_name TEXT PRIMARY KEY, source TEXT NOT NULL, lane TEXT NOT NULL,
    verdict TEXT NOT NULL, endpoint TEXT NOT NULL, requested_at TEXT NOT NULL,
    receipt TEXT NOT NULL, sha256 TEXT NOT NULL, observation_count INTEGER
);
CREATE INDEX checks_by_source ON checks(source, lane);
CREATE INDEX checks_by_verdict ON checks(verdict, lane);
CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def build(root):
    folder = root / BASE
    db = root / DATABASE
    terminal = folder / "terminal-evidence.json"
    source = json.loads(terminal.read_text())
    if source["state"] != "BUILT":
        raise ValueError("The terminal preflight acceptance has not passed")
    selectors = {row["id"]: row for row in json.loads((folder / "checker/selectors.json").read_text())["cases"]}
    index = json.loads((folder / "receipt-index.json").read_text())
    hashed = {str(LIVE.parent / row["path"]): row for row in index["receipts"]}
    records = []
    indexed = set()
    for outcome in source["observations"]:
        case = outcome["case_id"]
        if case in indexed:
            raise ValueError("Duplicate frozen preflight case")
        indexed.add(case)
        selector = selectors[case]
        relative = LIVE / case / "receipt.json"
        receipt_file = root / relative
        body = receipt_file.with_name("response.body")
        frozen = hashed[str(relative)]
        if (sha256(receipt_file) != frozen["receipt_sha256"]
                or sha256(receipt_file) != outcome["receipt_sha256"] or sha256(body) != frozen["body_sha256"]):
            raise ValueError(f"Archived response no longer matches the frozen receipt for {case}")
        receipt = json.loads(receipt_file.read_text())
        verdict = json.loads(receipt_file.with_name("verdict.json").read_text())
        if verdict["verdict"] != outcome["verdict"]:
            raise ValueError(f"Frozen preflight verdict changed for {case}")
        records.append((case, selector["source"], selector["lane"], verdict["verdict"], receipt["endpoint"],
                        receipt["requested_at"], str(relative), receipt["sha256"], verdict.get("rows")))
    if indexed != selectors.keys() or len(records) != source["metrics"]["fresh_total"]:
        raise ValueError("Incomplete packaged preflight index")
    with lock(db.with_suffix(".lock")):
        Context(root, folder, folder, "preflight-index").check_disk(2 * 2**20)
        temp = db.with_suffix(".pending.sqlite3")
        if temp.exists():
            temp.unlink()
        try:
            with closing(sqlite3.connect(temp)) as connection, connection:
                connection.executescript(SCHEMA)
                connection.executemany("INSERT INTO checks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", records)
                connection.execute("INSERT INTO metadata VALUES ('terminal_sha256', ?)", (sha256(terminal),))
            temp.replace(db)
        finally:
            temp.unlink(missing_ok=True)
    return {"database": str(DATABASE), "rows": len(records), "terminal_sha256": sha256(terminal)}


def select(root, source, verdict):
    uri = (root / DATABASE).resolve().as_uri() + "?mode=ro"
    clause = " WHERE source = ?" if source else " WHERE verdict = ?" if verdict else ""
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        expected = connection.execute("SELECT value FROM metadata WHERE key = 'terminal_sha256'").fetchone()
        if expected is None or expected[0] != sha256(root / BASE / "terminal-evidence.json"):
            raise ValueError("Preflight index does not bind the currently frozen result")
        return [dict(r) for r in connection.execute("SELECT * FROM checks" + clause + " ORDER BY case_name",
                                                   (source or verdict,) if source or verdict else ())]


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    actions = cli.add_mutually_exclusive_group(required=True)
    actions.add_argument("--build", action="store_true")
    actions.add_argument("--source")
    actions.add_argument("--verdict", choices=("usable", "no coverage", "query failed", "needs judgment"))
    args = cli.parse_args()
    print(json_text(build(Path.cwd()) if args.build else select(Path.cwd(), args.source, args.verdict)), end="")
