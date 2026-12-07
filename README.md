# ArchivePreflight

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Zenodo DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.24948666.svg)](https://doi.org/10.5281/zenodo.24948666)

ArchivePreflight checks public archive **metadata** before you spend time downloading or analysing an observation. It tells you whether the product is listed, is indexed to the right star, and meets the selected recipe's requirements for your question. It returns `usable`, `no coverage`, `query failed`, `missing calibration`, or `needs judgment`, and saves a receipt for each check so you can reproduce the answer.

> **`usable` means the archive metadata qualifies. It is not scientific sign-off or permission to reject candidates unattended. You still decide.**

## Install

Use Python 3.11 or newer on macOS or Linux. Install from GitHub for now (PyPI is planned):

```sh
pip install git+https://github.com/MonkeyBonez/ArchivePreflight.git
```

## Quickstart

Check Kepler-10 (`KIC 11904151`) and replay the saved result without a network request:

```sh
archivepreflight check kepler 'KIC 11904151' --case kepler-10
archivepreflight check kepler 'KIC 11904151' --case kepler-10 --replay
```

The JSON includes `"verdict": "usable"` and `"receipt": "/…/archivepreflight/kepler-10/result.json"`. The receipt links to the archived response and digest via its saved request metadata. Run `archivepreflight example` for the bundled offline example or `archivepreflight index --source Kepler-1` to look up a benchmark receipt. Live checks save under `$XDG_STATE_HOME/archivepreflight` or `~/.local/state/archivepreflight` by default; use `--state-dir` to override.

**A scientific “no” is different from `no coverage`.** For HD 107094, 76 exposures on 53 nights matched the right star, but the time span and signal sensitivity were insufficient to distinguish the proposed planet from a slow velocity drift. This is an example of a question the observations couldn't answer, not a live checker verdict or a rejection of the planet.

| Verdict | Meaning |
| --- | --- |
| `usable` | The indexed products satisfy the selected metadata recipe. |
| `no coverage` | A complete lookup didn't find the required coverage **for this recipe**. |
| `query failed` | The response could not be verified, e.g. timeout or truncation. Check manually. |
| `missing calibration` | Some required HARPS calibration or release metadata are missing. Review the documented products manually. |
| `needs judgment` | The automated evidence is inconclusive, e.g. an alternate target alias has not been checked. |

## Supported archives

| Archive | Verified scope |
| --- | --- |
| ESO HARPS | Exact public HD identifiers, pre-fibre-upgrade range MJD `[53010, 57170)`. Public reduced single-observation spectra with resolving power ≥100,000 and listed S/N ≥20, on at least three distinct dates spanning ≥30 days. |
| STScI Kepler | Exact KIC identifiers. Public calibrated long-cadence products in at least one quarter from **Q1–Q3** and one from **Q13–Q17**. |

Everything else stays manual until verified, including post-upgrade HARPS, Kepler short cadence and K2. Neither recipe checks detailed phase coverage, source blending, or measurement sensitivity for a specific hypothesis.

## Validation

```sh
archivepreflight verify
```

In the frozen live benchmark, **19/20** fresh cases agreed with independently frozen labels, **5/5** required injected failures returned `query failed` (**10/10** including extended faults), and there were **zero false `usable` verdicts**. Median end-to-end time was **0.78 s/source**. The offline suite reproduces all 20 archived verdicts and verifies the receipt index and 62 archived receipt/body pairs without network access.

The sole mismatch was **HD 160691**, whose initial HARPS response hit the byte cap. The date-splitting fix returned `usable` in a separate live check: **9 requests, 22.5 s**. That is a performance note, not an outstanding failure. Large date ranges can require several chunks and take around 20 seconds or longer.

## How to cite

Use [CITATION.cff](CITATION.cff) or GitHub's **Cite this repository** entry. For v1.0.2, cite the [Zenodo release DOI](https://doi.org/10.5281/zenodo.24948666); to cite the project across versions, use the [concept DOI](https://doi.org/10.5281/zenodo.24948665). A Research Notes of the AAS (RNAAS) note is planned; cite it for the method once published.

## License and contributing

MIT. Copyright © 2026 **Snehal Mulchandani**, sole owner. Built with help from AI agents. [Archive and catalogue acknowledgments](NOTICE.md) cover the third-party metadata fixtures separately.

Report bugs, unexpected verdicts, and recipe proposals in [GitHub Issues](https://github.com/MonkeyBonez/ArchivePreflight/issues). Share only public identifiers and metadata you are allowed to disclose.
