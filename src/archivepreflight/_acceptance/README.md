# SpaceTools Archive Preflight

Local, supervised metadata triage for two supported recipes: exact HD identifiers for qualifying pre-upgrade HARPS spectra, and exact KIC identifiers for public Kepler long-cadence products in the two fixed quarter ranges. `usable` means metadata eligibility under that recipe, not a calibrated measurement, telescope recommendation, or scientific sign-off.

## Install on the Pro

Unzip `SpaceTools-Preflight-Pro.zip` anywhere. Open Terminal and `cd` into `SpaceTools-Preflight-Pro`. Use **Python 3.11 or newer** on macOS. No `pip install`, credentials, other SpaceTools checkout, or local service is needed. New checks use the public ESO and STScI archives over HTTPS. Verification, saved replay, and index queries are offline.

## Check a source

```sh
python3 preflight.py check kepler 'KIC 11904151' --case my-kepler-check
python3 preflight.py check harps 'HD 160691' --case my-harps-check
python3 preflight.py check kepler 'KIC 11904151' --case my-kepler-check --replay
```

A new name starts a fresh metadata check and saves the receipt, response, and verdict inside the folder. Reusing a completed name requires `--replay`; use a different name for a fresh check. An incomplete or malformed response is `query failed`; a complete negative HD lookup without verified alternate aliases is `needs judgment`. Review those results manually rather than discarding a candidate. The completed original Kepler-10 example is included: `python3 preflight.py check kepler 'KIC 11904151' --case independent-kepler-10 --replay`.

## Verify the copy

```sh
python3 preflight.py verify
python3 preflight.py index --source 'Kepler-1'
python3 preflight.py index --verdict 'query failed'
```

Expected: **19/20 (95%)** agreement with the independent frozen labels, **20/20** archived verdicts replayed, **zero** false `usable`, **5/5** required simulated faults and **10/10** total faults handled safely. The replay recalculates the outcomes from saved bytes, checks the SQLite index and **62** receipt/body pairs, and makes no live queries. One originally capped HARPS lookup is a mismatch in the frozen 19/20 result. The SQLite index is read-only and covers the frozen acceptance cases, not new checks.

The `runs/` and `cache/` paths **inside this folder** hold the frozen code, labels, and archived receipts. Keep the folder intact when copying it. `SHA256SUMS.json` binds the included files; new captures do not alter that evidence.
