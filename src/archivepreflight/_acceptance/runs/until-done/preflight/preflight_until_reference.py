"""Freeze independent labels before issuing any candidate archive query."""

from concurrent.futures import ThreadPoolExecutor
import csv
import io
import math

from preflight_until_checker import CACHE, RUN, capture, digest, hd, read, save, utc, valid_receipt


PROTOCOL = RUN / "preflight_until_protocol.json"
PREREG = RUN / "preregistration.json"
TRUTH = RUN / "truth.json"
FINAL_TRUTH = RUN / "truth-final.json"
SUPPLEMENT = RUN / "preflight_until_supplement.json"
SUPPLEMENT_FREEZE = RUN / "supplement-registration.json"
COHORT = RUN / "cohort.json"
RV_BANK = "https://vizier.cfa.harvard.edu/viz-bin/asu-tsv"
NEXSCI = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync"
REF_CAP = 384 * 1024


def journal(message):
    with (RUN / "journal.md").open("a") as log:
        log.write(f"\n{utc()} — {message}\n")
        log.flush()


def read_tsv(body, header):
    lines = [line for line in body.decode().splitlines() if line and not line.startswith("#")]
    if len(lines) < 3 or lines[0] != header:
        raise ValueError("unexpected HARPS RVBank metadata schema")
    if any(set(value.strip()) != {"-"} for value in lines[2].split("\t")):
        raise ValueError("missing HARPS RVBank TSV separator")
    return list(csv.DictReader([lines[0], *lines[3:]], delimiter="\t"))


def label_harps(case, protocol, records, cross_id=None):
    matches = [r for r in records if (r["Name"].strip() == cross_id if cross_id
                                     else hd(r["Name"].strip()) == hd(case["native"]))]
    if not matches:
        raise ValueError("source wasn't independently identified by published RVBank")
    start, stop = protocol["harps"][f"{case['window']}_window_mjd"]
    nights = {}
    for row in matches:
        if not row["BJDDRS"].strip() or not row["SNRDRS"].strip():
            continue
        bjd, snr = float(row["BJDDRS"]), float(row["SNRDRS"])
        mjd = bjd - 2400000.5
        if math.isfinite(snr) and snr >= 50 and start + 1 < mjd < stop - 1 and 0.06 < mjd % 1 < 0.94:
            nights.setdefault(math.floor(mjd), {"BJD_DRS": bjd, "SNR_DRS": snr})
    unique = sorted(nights)
    if case["window"] == "normal":
        if len(unique) < 3 or unique[-1] - unique[0] < 32:
            raise ValueError("published records do not establish the required HARPS baseline")
        witness = [nights[d] for d in (unique[0], unique[len(unique)//2], unique[-1])]
        verdict, reason = "usable", "independent high-S/N reduced-exposure dates cover both ends of baseline"
    elif case["window"] == "short":
        assert stop - start < 1
        witness = []
        verdict, reason = "no coverage", "specified sub-day clock window cannot attain a 30-day baseline"
    elif case["window"] == "pre_operation":
        assert stop < 52671  # 2003-02-01, before the independently documented HARPS first light
        witness = []
        verdict, reason = "no coverage", "specified clock window predates HARPS first light"
    else:
        raise ValueError("unknown HARPS reference window")
    return dict(verdict=verdict, reason=reason, native_records=sorted({r["Name"].strip() for r in matches}),
                catalogue_rows=len(matches), witnesses=witness)


def label_kepler(case, records):
    matches = [r for r in records if r["kepid"] == case["native"] and
               r["kepler_name"].split(" ")[0] == case["source"] and r["koi_disposition"] == "CONFIRMED"]
    for row in matches:
        mask = row["koi_quarters"]
        if len(mask) < 17 or set(mask) - {"0", "1"} or "1" not in mask[:3]:
            continue
        if case["window"] == "out_of_mission":
            verdict, reason = "no coverage", "specified 2014 release stamps are outside the prime Kepler mission"
        elif case["window"] == "normal" and "1" in mask[12:17]:
            verdict, reason = "usable", "native DR25 pipeline searched data in both quarter groups"
        else:
            continue
        return dict(verdict=verdict, reason=reason, native_records=[row["kepid"], row["kepoi_name"]],
                    witnesses=[{"koi_quarters": mask, "kepler_name": row["kepler_name"]}])
    raise ValueError("independent DR25 KOI records do not establish exact target and bracket")


def reference_case(case, protocol, base="reference"):
    key = case["id"]
    if case["lane"] == "transiting-planets":
        endpoint = NEXSCI
        params = {
            "query": "select kepid,kepoi_name,kepler_name,koi_disposition,koi_quarters "
                     f"from q1_q17_dr25_koi where kepid={int(case['native'])} order by kepoi_name",
            "format": "csv",
        }
    else:
        endpoint = RV_BANK
        params = {"-source": "J/A+A/636/A74/rvbank", "-out": "Name,BJDDRS,SNRDRS",
                  "-out.max": 3500, "Name": f"HD*{hd(case['native'])}"}
    directory = CACHE / base / key
    receipt, body = capture(directory, endpoint, params, REF_CAP)
    try:
        valid_receipt(receipt, body)
        if endpoint == NEXSCI:
            records = list(csv.DictReader(io.StringIO(body.decode())))
            label = label_kepler(case, records)
        else:
            records = read_tsv(body, "Name\tBJDDRS\tSNRDRS")
            label = label_harps(case, protocol, records)
        label.update(reference_rows=len(records))
    except (ValueError, KeyError, TypeError) as exc:
        label = {"verdict": None, "reason": str(exc), "reference_rows": None}
    label.update(case_id=key, receipt=str(directory.relative_to(RUN.parents[2])),
                 receipt_sha256=digest((directory / "receipt.json").read_bytes()),
                 response_sha256=receipt["sha256"], response_bytes=receipt["bytes"])
    return label


def repair_case(case, protocol, base="reference-repair", explicit_id=None):
    directory = CACHE / base / case["id"]
    selector = {"-source": "J/A+A/636/A74/list", "-c": case["source"], "-c.rs": 3,
                "-out": "Name,RAJ2000,DEJ2000,SimbadName", "-out.max": 3}
    if explicit_id:
        selector["Name"] = explicit_id
    cone_receipt, body = capture(directory / "identity", RV_BANK, selector, REF_CAP)
    reads = [(directory / "identity", cone_receipt)]
    try:
        valid_receipt(cone_receipt, body)
        row, = read_tsv(body, "Name\tRAJ2000\tDEJ2000\tSimbadName")
        name = row["Name"].strip()
        if not name or not row["RAJ2000"].strip() or not row["DEJ2000"].strip():
            raise ValueError("RVBank identity row lacks name or coordinates")
        payload = {"-source": "J/A+A/636/A74/rvbank", "-out": "Name,BJDDRS,SNRDRS",
                   "-out.max": 3500, "Name": name}
        receipt, body = capture(directory / "record", RV_BANK, payload, REF_CAP)
        reads.append((directory / "record", receipt))
        valid_receipt(receipt, body)
        records = read_tsv(body, "Name\tBJDDRS\tSNRDRS")
        label = label_harps(case, protocol, records, cross_id=name)
        label.update(reference_rows=len(records), identity=row)
    except (ValueError, KeyError, TypeError) as exc:
        label = {"verdict": None, "reason": str(exc), "reference_rows": None}
    label.update(case_id=case["id"], repairs=[
        {"receipt": str(path.relative_to(RUN.parents[2])),
         "receipt_sha256": digest((path / "receipt.json").read_bytes()),
         "response_sha256": receipt["sha256"], "response_bytes": receipt["bytes"]}
        for path, receipt in reads
    ])
    return label


def repair():
    if FINAL_TRUTH.exists() or (CACHE / "reference-repair").exists() or (CACHE / "live").exists():
        raise SystemExit("refusing another independent alias correction")
    protocol = read(PROTOCOL)
    labels = {label["case_id"]: label for label in read(TRUTH)["labels"]}
    cases = [case for case in protocol["cases"] if labels[case["id"]]["verdict"] is None]
    if len(cases) > 8 or any(case["lane"] == "transiting-planets" for case in cases):
        raise SystemExit("reference alias correction exceeds its bounded scope")
    journal("Before live queries, correcting only independent RVBank name lookup for eight unresolved sources. Use CDS's name-resolved 3-arcsec cone on the publication's source table; require exactly one row and then query its exact native RVBank ID. Source IDs, windows, quality thresholds and truth rules unchanged.")
    with ThreadPoolExecutor(max_workers=4) as pool:
        for label in pool.map(lambda case: repair_case(case, protocol), cases):
            labels[label["case_id"]] = label
            journal(f"Reference alias correction {label['case_id']}: {label['verdict'] or 'unresolved'} — {label['reason']}.")
    save(FINAL_TRUTH, {"frozen_at": utc(), "row_count": len(labels), "labels": list(labels.values()),
                       "initial_truth_sha256": digest(TRUTH.read_bytes()),
                       "preregistration_sha256": digest(PREREG.read_bytes())})


def consolidate():
    if COHORT.exists() or SUPPLEMENT_FREEZE.exists() or (CACHE / "live").exists():
        raise SystemExit("refusing to repeat supplementation or change live criteria")
    content = SUPPLEMENT.read_bytes()
    supplement = read(SUPPLEMENT)
    protocol = read(PROTOCOL)
    by_id = {case["id"]: case for case in protocol["cases"]}
    labels = {row["case_id"]: row for row in read(FINAL_TRUTH)["labels"]}
    save(SUPPLEMENT_FREEZE, {"frozen_at": utc(), "sha256": digest(content),
                             "protocol_sha256": digest(PROTOCOL.read_bytes()),
                             "starting_truth_sha256": digest(FINAL_TRUTH.read_bytes())})
    journal("No checker case has been fetched. G03 lacked independent archive evidence; froze G07 as a replacement under unchanged criteria. N02 gets one exact GJ139 cross-ID check, with N07 frozen first as the fallback if the match cannot establish a label.")

    def replacement(case):
        row = reference_case(case, protocol, "reference-supplement")
        if row["verdict"] is None:
            row = repair_case(case, protocol, "reference-supplement-alias")
        return row

    g07 = supplement["replacement"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        execution = pool.submit(replacement, g07)
        n02 = repair_case(by_id["N02"], protocol, "reference-supplement-alias", explicit_id="GJ139")
        changes = {"G03": (g07, execution.result())}
    if n02["verdict"] is None:
        n07 = supplement["fallback_if_n02_alias_cannot_establish_label"]
        changes["N02"] = (n07, replacement(n07))
    else:
        changes["N02"] = (by_id["N02"], n02)
    final_cases, final_labels = [], []
    for key, case in by_id.items():
        case, label = changes.get(key, (case, labels[key]))
        if identity := label.get("identity"):
            case = {**case, "verified_aliases": sorted({identity["Name"].strip(), identity["SimbadName"].strip()} - {""})}
        final_cases.append(case)
        final_labels.append(label)
    assert len({c["id"] for c in final_cases}) == len({c["source"] for c in final_cases}) == 20
    save(COHORT, {"frozen_at": utc(), "row_count": 20, "cases": final_cases, "labels": final_labels,
                  "supplement_freeze_sha256": digest(SUPPLEMENT_FREEZE.read_bytes())})
    for key, (case, label) in changes.items():
        journal(f"Final independent label {case['id']} (slot {key}): {label['verdict'] or 'unresolved'} — {label['reason']}.")


def main():
    protocol_bytes = PROTOCOL.read_bytes()
    protocol = read(PROTOCOL)
    cases = protocol["cases"]
    assert len(cases) == len({case["id"] for case in cases}) == len({case["source"] for case in cases}) == 20
    if PREREG.exists() or TRUTH.exists() or (CACHE / "reference").exists() or (CACHE / "live").exists():
        raise SystemExit("refusing to overwrite preregistration or fetch another reference pass")
    save(PREREG, {"frozen_at": utc(), "row_count": len(cases),
                  "protocol_sha256": digest(protocol_bytes),
                  "survey_sha256": digest((RUN.parents[2] / protocol["criterion_source"].split(",")[0]).read_bytes())})
    journal("Froze all 20 previously unused source identities, archive selectors, lane-specific criteria and decision bars before requesting any fresh source records. Independent CDS HARPS RVBank and NExScI DR25 reference capture started.")
    labels = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for label in pool.map(lambda case: reference_case(case, protocol), cases):
            journal(f"Reference {label['case_id']}: {label['verdict'] or 'unresolved'} — {label['reason']}.")
            labels.append(label)
    save(TRUTH, {"frozen_at": utc(), "row_count": len(labels), "labels": labels,
                 "preregistration_sha256": digest(PREREG.read_bytes())})


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--repair-native-aliases", action="store_true")
    group.add_argument("--consolidate", action="store_true")
    args = parser.parse_args()
    (consolidate if args.consolidate else repair if args.repair_native_aliases else main)()
