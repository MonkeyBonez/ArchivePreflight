# Archive metadata and validation provenance

The repository's MIT license applies to the software and its own documentation.
Bundled acceptance receipts preserve public archive responses and their original
provenance; third-party archive metadata remain subject to their respective terms.
No stellar spectra, light-curve measurements, or private research captures are included.

- HARPS metadata: European Southern Observatory Science Archive Facility, La Silla.
  See the [ESO Data Access Policy](https://archive.hq.eso.org/cms/eso-data-access-policy.html)
  and its attribution and [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)
  terms. Original product IDs and service-response metadata are retained.
- Kepler listings: Mikulski Archive for Space Telescopes (MAST) at STScI,
  [Kepler archive](https://archive.stsci.edu/kepler/). The data originate from
  the NASA Kepler mission; the bundle contains object listings, not FITS products.
- Independent HARPS reference: Trifonov et al. (2020), [A&A 636, A74](https://doi.org/10.1051/0004-6361/201936686),
  served by the CDS VizieR [catalogue J/A+A/636/A74](https://cdsarc.cds.unistra.fr/viz-bin/cat/J/A+A/636/A74).
- Independent Kepler reference: NASA Exoplanet Archive, accessed at IPAC/Caltech,
  [Kepler DR25 KOI table](https://exoplanetarchive.ipac.caltech.edu/docs/API_kepcandidate_columns.html).

The original acceptance cohort, archive bytes, verdicts, and SQLite index are
preserved. The runtime copy adds an external capture directory so a pip
installation can leave the bundled acceptance assets read-only.
