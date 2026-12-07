"""Anonymous metadata-only checks for the frozen Kepler and HARPS recipes."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import socket
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener
import xml.etree.ElementTree as ET


RUN = Path(__file__).resolve().parent
CACHE = RUN.parents[2] / "cache/preflight/until-done"
BODY_CAP = 512 * 1024
ESO = "https://archive.eso.org/tap_obs/sync"
KEPLER = "https://stpubdata.s3.amazonaws.com/"
FIELDS = (
    "dp_id,target_name,instrument_name,dataproduct_type,calib_level,n_obs,"
    "em_res_power,snr,t_min,t_max,obs_release_date"
)
S3 = "{http://s3.amazonaws.com/doc/2006-03-01/}"


def utc():
    return datetime.now(timezone.utc).isoformat()


def digest(payload):
    return sha256(payload).hexdigest()


def serialize(payload):
    return (json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()


def save(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path.with_suffix(path.suffix + ".staging")
    staged.write_bytes(serialize(payload))
    staged.replace(path)


def read(path):
    return json.loads(path.read_bytes())


def hd(value):
    match = re.fullmatch(r"HD\s*0*(\d+)", value, flags=re.IGNORECASE)
    return int(match[1]) if match else None


def kepler_prefix(native):
    kic = f"{int(native):09d}"
    return f"kepler/public/lightcurves/{kic[:4]}/{kic}/"


def aliases_for(case):
    number = hd(case["native"])
    if number is None or number == 0:
        raise ValueError("Invalid native HD number")
    numbers = {str(number), f"{number:06d}", f"{number:07d}"}
    aliases = {f"{prefix}{n}" for n in numbers for prefix in ("HD", "HD ", "HD  ")}
    for alias in case.get("verified_aliases", []):
        compact = "".join(alias.upper().split())
        if not re.fullmatch(r"[A-Z0-9+.-]+", compact):
            raise ValueError("invalid verified native alias")
        aliases.update((alias.upper(), compact))
        if match := re.fullmatch(r"([A-Z]+)([0-9]+[A-Z]?)", compact):
            aliases.add(f"{match[1]} {match[2]}")
    return aliases


def request_for(case, protocol):
    if case["lane"] == "transiting-planets":
        return KEPLER, {"list-type": 2, "prefix": kepler_prefix(case["native"]), "max-keys": 256}
    names = ",".join(f"'{name}'" for name in sorted(aliases_for(case)))
    start, stop = protocol["harps"][f"{case['window']}_window_mjd"]
    adql = (
        f"SELECT {FIELDS} FROM ivoa.ObsCore WHERE instrument_name='HARPS' "
        f"AND target_name IN ({names}) AND t_min>={start} AND t_min<{stop} "
        "AND obs_collection='HARPS' AND dataproduct_type='spectrum'"
    )
    return ESO, {"REQUEST": "doQuery", "LANG": "ADQL", "FORMAT": "votable",
                 "MAXREC": 3000, "QUERY": adql}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def exchange(endpoint, params, timeout=18, body_cap=BODY_CAP):
    if urlsplit(endpoint).scheme != "https":
        raise ValueError("Expected a public HTTPS metadata endpoint")
    url = f"{endpoint}?{urlencode(params)}"
    started = utc()
    before = time.monotonic()
    http, error, body, headers = None, None, b"", {}
    try:
        opener = build_opener(NoRedirect())
        try:
            response = opener.open(url, timeout=timeout)
        except HTTPError as exc:
            response = exc
        with response:
            http = response.code
            headers = {name: value for name, value in response.headers.items()
                       if name.lower() in {"date", "content-type", "content-length", "retry-after"}}
            while len(body) <= body_cap:
                if time.monotonic() - before > timeout:
                    raise TimeoutError("metadata deadline exceeded")
                chunk = response.read1(min(16384, body_cap + 1 - len(body)))
                if not chunk:
                    break
                body += chunk
        if len(body) > body_cap:
            error = "response byte limit exceeded"
    except (OSError, socket.timeout) as exc:
        error = f"{type(exc).__name__}: {exc}"
    return dict(endpoint=endpoint, params=params, url=url, requested_at=started, received_at=utc(),
                elapsed_seconds=time.monotonic() - before, http_status=http, http_headers=headers,
                transport_error=error, bytes=len(body), sha256=digest(body)), body


def capture(directory, endpoint, params, body_cap=BODY_CAP):
    receipt, body = exchange(endpoint, params, body_cap=body_cap)
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "response.body").write_bytes(body)
    save(directory / "receipt.json", receipt)
    return receipt, body


def valid_receipt(receipt, body):
    if len(body) != receipt["bytes"] or digest(body) != receipt["sha256"]:
        raise ValueError("receipt integrity mismatch")
    if receipt["transport_error"] or receipt["http_status"] != 200:
        raise ValueError(receipt["transport_error"] or f"HTTP {receipt['http_status']}")


def finite(value):
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError("nonfinite metadata")
    return parsed


def harps_rows(body):
    root = ET.fromstring(body)
    resources = root.findall("./{*}RESOURCE[@type='results']")
    if len(resources) != 1:
        raise ValueError("missing unique TAP results resource")
    result = resources[0]
    status = [i.get("value") for i in result.findall("./{*}INFO[@name='QUERY_STATUS']")]
    if not status or set(status) != {"OK"}:
        raise ValueError(f"incomplete TAP result: {status}")
    table, = result.findall("./{*}TABLE")
    fields = tuple(f.get("name", "").lower() for f in table.findall("./{*}FIELD"))
    expected = tuple(FIELDS.split(","))
    if fields != expected:
        raise ValueError("unexpected TAP metadata schema")
    tabledata = table.find("./{*}DATA/{*}TABLEDATA")
    if tabledata is None:
        raise ValueError("missing TAP rows container")
    rows = []
    for tr in tabledata.findall("./{*}TR"):
        rows.append(dict(zip(fields, (td.text or "" for td in tr.findall("./{*}TD")), strict=True)))
    return rows


def score_harps(rows, case, protocol, received_at):
    start, stop = protocol["harps"][f"{case['window']}_window_mjd"]
    as_of = datetime.fromisoformat(received_at).date()
    nights = {}
    incomplete = 0
    aliases = aliases_for(case)
    for row in rows:
        if (not row["dp_id"] or row["target_name"] not in aliases
                or row["instrument_name"] != "HARPS" or row["dataproduct_type"] != "spectrum"):
            raise ValueError("unexpected HARPS identity or product")
        first, last = finite(row["t_min"]), finite(row["t_max"])
        if not start <= first < stop or last < first:
            raise ValueError("unexpected HARPS observation clock")
        try:
            release = datetime.fromisoformat(row["obs_release_date"].replace("Z", "+00:00")).date()
            level, count = int(row["calib_level"]), int(row["n_obs"])
            resolving_power, signal_to_noise = finite(row["em_res_power"]), finite(row["snr"])
        except (TypeError, ValueError):
            incomplete += 1
            continue
        if (release <= as_of and level >= 2 and count == 1 and
                resolving_power >= 100000 and signal_to_noise >= 20):
            nights.setdefault(math.floor(first), []).append(row["dp_id"])
    dates = sorted(nights)
    usable = len(dates) >= 3 and dates[-1] - dates[0] >= 30
    # The window itself can rule out the baseline even when some rows lack quality metadata.
    veto = stop - start < 29
    verdict = "usable" if usable else "needs judgment" if incomplete and not veto else "no coverage"
    return verdict, {"rows": len(rows), "qualifying_nights": len(nights),
                     "baseline_days": dates[-1] - dates[0] if dates else 0,
                     "missing_quality_rows": incomplete,
                     "night_witnesses": {str(day): sorted(set(ids))[:1] for day, ids in sorted(nights.items())}}


def score_kepler(body, case, protocol):
    root = ET.fromstring(body)
    prefix = kepler_prefix(case["native"])
    if (root.tag != S3 + "ListBucketResult" or root.findtext(S3 + "Name") != "stpubdata"
            or root.findtext(S3 + "Prefix") != prefix or root.findtext(S3 + "IsTruncated") != "false"):
        raise ValueError("incomplete or unexpected Kepler object listing")
    keys = [item.findtext(S3 + "Key", "") for item in root.findall(S3 + "Contents")]
    if (root.findtext(S3 + "KeyCount") != str(len(keys)) or len(set(keys)) != len(keys)
            or any(not key.startswith(prefix) for key in keys)):
        raise ValueError("inconsistent Kepler object listing")
    kic = f"{int(case['native']):09d}"
    pattern = rf"{re.escape(prefix)}kplr{kic}-(\d{{13}})_llc\.fits"
    products = {match[1]: key for key in keys if (match := re.fullmatch(pattern, key))}
    conf = protocol["kepler"]
    first = sorted(set(conf["early_quarters"]) & products.keys())
    second = conf["late_quarters"] if case["window"] == "normal" else conf["out_of_mission_stamps"]
    second = sorted(set(second) & products.keys())
    return ("usable" if first and second else "no coverage"), {
        "rows": len(keys), "early": [products[x] for x in first], "late": [products[x] for x in second],
    }


def evaluate(receipt, body, case, protocol):
    try:
        valid_receipt(receipt, body)
        if case["lane"] == "transiting-planets":
            verdict, summary = score_kepler(body, case, protocol)
        else:
            verdict, summary = score_harps(harps_rows(body), case, protocol, receipt["received_at"])
        return {"verdict": verdict, **summary}
    except (ET.ParseError, ValueError, KeyError, TypeError) as exc:
        return {"verdict": "query failed", "reason": str(exc), "rows": None}


def replay(directory, case, protocol):
    receipt = read(directory / "receipt.json")
    if (receipt["endpoint"], receipt["params"]) != request_for(case, protocol):
        raise ValueError("stored query is not the frozen query")
    return evaluate(receipt, (directory / "response.body").read_bytes(), case, protocol)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", help="case ID in the frozen control protocol")
    parser.add_argument("--replay", type=Path, help="read an existing query receipt instead of requesting metadata")
    parser.add_argument("--output", type=Path, help="new directory for one live capture")
    args = parser.parse_args()
    if (args.replay is None) == (args.output is None):
        parser.error("choose exactly one of --replay or --output")
    if args.output and args.output.exists():
        parser.error("--output must not already exist")
    protocol = read(RUN / "preflight_until_protocol.json")
    if (RUN / "selectors.json").exists():
        protocol["cases"] = read(RUN / "selectors.json")["cases"]
    case = next((x for x in protocol["cases"] if x["id"] == args.case), None)
    if case is None:
        parser.error("unknown case")
    if args.replay:
        result = replay(args.replay, case, protocol)
    else:
        receipt, body = capture(args.output, *request_for(case, protocol))
        result = evaluate(receipt, body, case, protocol)
        save(args.output / "verdict.json", result)
    print(serialize(result).decode(), end="")


if __name__ == "__main__":
    main()
