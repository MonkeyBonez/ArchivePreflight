"""Small standard-library support layer for the portable preflight commands."""

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile


class Context:
    def __init__(self, root, output, inputs, fingerprint):
        self.root = root

    def check_disk(self, additional_bytes):
        if shutil.disk_usage(self.root).free < additional_bytes + 16 * 2**20:
            raise OSError("Not enough free disk for a bounded metadata check.")


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def json_text(value):
    return json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n"


def atomic_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(text)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


@contextmanager
def lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("A check is already running in that directory.") from exc
        yield


def preflight_evidence(result):
    """Compare evidence without the nondeterministic clocks of synthetic fault injection."""
    if "failure_injections" not in result:
        return result
    stable = {key: value for key, value in result.items() if key != "updated_at"}
    stable["failure_injections"] = [
        {**item, "receipt": {key: value for key, value in item["receipt"].items()
                            if key not in {"elapsed_seconds", "requested_at", "received_at"}}}
        for item in result["failure_injections"]
    ]
    return stable
