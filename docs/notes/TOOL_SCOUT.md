# TOOL_SCOUT: tools that could add value to DS Agents

Research note, read-only. Nothing was installed and no other file was changed. Written 2026-11-09.

Every version, date, licence and `Requires-Python` value below was read from the package's own PyPI or CRAN page on that day
(the package name in each table row links to the page that was read). Wheel sizes were read from
`https://pypi.org/pypi/<name>/<version>/json`. Any claim from another page carries its URL. "unverified" means I could not
read it. PyPI release date is used as the maintenance signal; I could not read commit dates on GitHub pages.

The three routes in, as defined by the brief:

- **K** = kernel library, baked into `ds-py`, `ds-py-ml` or `ds-r`. No network at runtime.
- **H** = host-side tool in the platform, called through `tools/registry.py` (M4b §4 tool seam).
- **A** = external API. Every call sends text to a third party and is governed by `data_policy`.

## 1. Summary: top 10 by value for effort

| # | Recommendation | Route | Target | Why it ranks here |
|---|---|---|---|---|
| 1 | **tea-tasting** (A/B analysis: CUPED, bootstrap, power) | K `ds-py` | M5, `stats.ab_test` (a Wave 1 cookbook), later `stats.experimental_design` | Pure Python, tiny wheel, MIT, released 2026-06, supports exactly what the first stats cookbook needs. Must be cross-checked against the table-chosen test, never override it. |
| 2 | **Ingest kit**: `python-calamine`, `charset-normalizer`, `frictionless` | K `ds-py` | M5, `data.ingest_files` (Wave 1), `eda.profile` | All MIT, all current. Fast Excel/ODS reading, encoding detection, and Table Schema inference that is language-neutral JSON (fits the rule on cross-process contracts). |
| 3 | **Static report kit**: `great_tables` + `vl-convert-python` in the kernel; `weasyprint` in the host renderer | K and H | M5-5 (`report.analysis_or_slides`, Wave 1), M9a `viz.chart` | Gives publication tables and offline PNG/SVG of Altair charts with no browser. Avoids `kaleido` 1.x, which needs Chrome. |
| 4 | **Derive-verify kit**: `z3-solver`, `mpmath`, `latex2sympy2-extended`, `hypothesis` (with `sympy` already planned) | K `ds-py` | M4-7 `math.derive_verify`, M9c `math.*` | Adds what sympy alone lacks: SMT proof of identities and inequalities, arbitrary-precision numeric cross-checks, LaTeX parsing, property-based random testing. Check the `z3-solver` provenance warning first (section 4). |
| 5 | **Citation resolvers**: Crossref, OpenAlex, arXiv (optional Unpaywall) as structured host tools | H calling A | M5 `citations_resolve`, M6-4, M9c `research.lit_review` | Turns "this DOI or arXiv id exists and says this" into a deterministic check. The query leaks only a DOI or title, which is public. Needs an OpenAlex key (free). |
| 6 | **sqlglot** | H and K | M9b `data.sql_extract`, M9c `db.sql_optimization`, `db.erd_normalized` DDL | MIT, released 2026-11-06. Parse and check SQL before it runs: prove an extract is read-only, transpile dialects, lint DDL. Cheap and offline. |
| 7 | **pymc-marketing** | K `ds-py-ml` | M9-1 image, M9b `mkt.clv`, `mkt.mmm` | Apache-2.0, released 2026-10-22, covers BG/NBD, Pareto/NBD, Gamma-Gamma and Bayesian MMM with adstock and saturation. Rides on PyMC, which is already planned. Replaces two worse options (`lifetimes`, Meridian). |
| 8 | **CausalPy** | K `ds-py-ml` | M9b `causal.did_synth_control` | Apache-2.0, PyMC-based, covers DiD and synthetic control with placebo-style checks. Same stack as item 7, so little extra weight. |
| 9 | **R statistics set for `ds-r`**: `metafor`, `pwrss`, `survey`, `robustbase` | K `ds-r` | M9-2 image, M9a `stats.power_sample_size`, M9b `stats.survival_analysis`, robust stats | Reference implementations. All current on CRAN in 2026. GPL, which is fine for a private image. |
| 10 | **Maxima as the independent second engine** for `math.derive_verify`, with **python-flint** as an optional rigorous-numerics tier. Replaces Wolfram|Alpha, which the owner rejected on 2026-11-09. | K `ds-py` (a Lisp CAS, not sympy-based; install path to be settled in a spike) | M4-3 image, M4-7 `math.derive_verify`, M9c `math.*` | Re-derives integrals, series and ODEs and checks identities with code that shares nothing with sympy. Offline, GPL (fine for a private image), about 130 MB. See the section "Wolfram|Alpha replacement". |

## 2. Already planned (do not re-add)

From TRD "Sandbox" > "Images":

- `ds-py`: numpy, pandas, polars, pyarrow, duckdb, scipy, statsmodels, scikit-learn, pingouin, lifelines, sympy, matplotlib, seaborn,
  plotly, altair, pandera, presidio-analyzer, jupyter_client, ipykernel, nbformat, plus the kernel agent.
- `ds-py-ml`: adds lightgbm, xgboost, catboost, optuna, shap, torch CPU, transformers, sentence-transformers, statsforecast, mlforecast,
  sktime, darts, dowhy, econml, pymc, arviz.
- `ds-py-gpu`: CUDA base plus torch CUDA.
- `ds-r`: R with tidyverse, IRkernel, arrow, duckdb, fable/forecast, lme4.

Named elsewhere in `COOKBOOKS.md` (so already in scope, but not in the image list): `soda` in `de.contract_and_dq`, `dbt-duckdb` in
`de.pipeline_package`, BERTopic, Chronos and TimesFM via Darts, MLflow in M8-4. See Rejected for the `soda` problem.

What the already-planned packages already cover, so skill packs should call them instead of adding packages. All confirmed present in
the statsmodels reference (`https://www.statsmodels.org/stable/stats.html`):

- power: `statsmodels.stats.power` (`TTestIndPower`, `NormalIndPower`, `FTestAnovaPower`, `GofChisquarePower`);
- multiple testing: `statsmodels.stats.multitest.multipletests`, and `scipy.stats.false_discovery_control` with methods `bh` and `by`
  (`https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.false_discovery_control.html`);
- meta-analysis: `statsmodels.stats.meta_analysis.combine_effects`;
- proportions and equivalence (TOST): `statsmodels.stats.proportion`;
- effect sizes: `statsmodels.stats.effect_size` helpers and `pingouin`;
- robust covariance (HC0 to HC3, HAC, cluster): `statsmodels.stats.sandwich_covariance`;
- rank tests: `statsmodels.stats.nonparametric`;
- schema inference: `pandera.infer_schema()` on a pandas frame. The docs call the result a rough draft that "shouldn't be used for
  validation without modification" (`https://pandera.readthedocs.io/en/stable/schema_inference.html`).

One licence note on a planned package: **pingouin is GPL-3.0** on PyPI (0.7.0, 2026-09-26). That is harmless for a private image, but it
matters if the image is ever shared. Most of what it offers is also in statsmodels and scipy.

## 3. Tables by area

Columns: name (links to the page read) | what it adds | route | licence | maintained (last release on PyPI or CRAN) | offline | milestone and cookbook ids | risk.
"py / size" notes are in the "offline" column where verified. `data_policy` risk is "none" for K and offline H tools, because no
text leaves the machine.

### 3.1 Math

| Name | What it adds | Route | Licence | Maintained | Offline | Milestone / cookbooks | Risk |
|---|---|---|---|---|---|---|---|
| [z3-solver](https://pypi.org/project/z3-solver/) | SMT solver: prove or refute identities, inequalities, bounds, and find counterexamples. A stronger check than "sympy simplifies to zero". | K | MIT | 5.3.3.0, 2026-10-29 | Yes. Wheel 37.9 MB (manylinux x86_64, read from the 5.3.3.0 JSON). Requires-Python not set. | M4-7 `math.derive_verify`; M9c `math.optimization_numerics` | PyPI flags this release as "Inconsistent provenance" (files built from different configurations). Pin an exact version and verify hashes before baking. |
| [mpmath](https://pypi.org/project/mpmath/) | Arbitrary-precision numerics: evaluate both sides of a derivation at 50 digits and compare. | K | BSD-3-Clause | 1.4.1, 2026-03-15 (1.5.0 alphas exist) | Yes. py >= 3.9. Already a sympy dependency. | `math.derive_verify`, `math.linear_algebra_numerics` | None. |
| [latex2sympy2-extended](https://pypi.org/project/latex2sympy2-extended/) | Parse LaTeX to SymPy, so an owner's LaTeX derivation can be checked line by line. | K | MIT | 1.11.0, 2026-01-10 | Yes. py >= 3.10. | `math.derive_verify` | Parsing is imperfect on ambiguous notation; treat a parse failure as "cannot verify", never as a pass. |
| [hypothesis](https://pypi.org/project/hypothesis/) | Property-based testing: attack a claimed identity with generated inputs and shrink counterexamples. | K | MPL-2.0 | 6.170.15, 2026-11-06 | Yes. py >= 3.11. | `math.derive_verify`, `math.optimization_numerics`, `repro.*` checks | Weak copyleft (MPL file-level), fine for use. Random search can miss rare cases, so it supports but does not prove. |
| [sympy](https://pypi.org/project/sympy/) (planned) | Symbolic CAS. | K | BSD | 1.14.0, 2025-04-27 (newest on PyPI; the page in the repo showed no release date) | Yes. Wheel 6.3 MB, py >= 3.9. | All `math.*` | Last PyPI release is over a year old, but the repo is very active (63,316 commits on master per `https://github.com/sympy/sympy`). |
| [symengine](https://pypi.org/project/symengine/) | C++ symbolic core, much faster than sympy for large expansions. | K | MIT | 0.15.0, 2026-10-31 | Yes. py >= 3.11. | `math.linear_algebra_numerics` (only if sympy is too slow) | Optional. Not needed until sympy is a measured bottleneck. |
| [cvxpy](https://pypi.org/project/cvxpy/) | Convex optimisation with a certificate of convexity (DCP rules). | K | Apache-2.0 | 1.9.3, 2026-09-19 | Yes. py >= 3.11. | M9c `math.optimization_numerics` (solver_choice) | Solver extras may add weight; size unverified. |
| [PuLP](https://pypi.org/project/PuLP/) | Linear and integer programming modeller. | K | MIT | 4.2.0, 2026-10-22 | Yes. py >= 3.12. Bundled solver: unverified. | `math.optimization_numerics`; covers atozmath's operations-research calculators (simplex, transportation, assignment) | None known. |
| [ortools](https://pypi.org/project/ortools/) | Google OR-Tools: LP, CP-SAT, assignment, routing. | K | Apache-2.0 | 9.15.6755, 2026-01-14 | Yes. py >= 3.9. Size unverified. | `math.optimization_numerics`; business scheduling | Heavier than PuLP; use only if PuLP and `scipy.optimize.linprog` are not enough. |
| [pint](https://pypi.org/project/pint/) | Units and dimensional analysis: catches unit errors in a derivation or a business formula. | K | BSD-3-Clause | 0.26.2, 2026-10-19 | Yes. py >= 3.12. | `math.derive_verify`, unit-economics steps | None. |
| [numdifftools](https://pypi.org/project/numdifftools/) | Numerical derivatives, Jacobians, Hessians to check a symbolic gradient. | K | not stated on the PyPI page (unverified) | 0.11.2, 2026-10-25 | Yes. py >= 3.10. | `math.optimization_numerics` (gradient checks) | Confirm the licence in the repo before baking. `scipy.differentiate` or sympy may be enough. |
| [numpy-financial](https://pypi.org/project/numpy-financial/) | NPV, IRR, PMT for unit economics. | K | BSD-3-Clause | 1.1.0, 2026-09-15 | Requires-Python **>= 3.13**, so the newest release does not install on the 3.12 image. | Business cookbooks | See Rejected. |
| [Wolfram|Alpha APIs](https://products.wolframalpha.com/api) | **Rejected by the owner on 2026-11-09.** Considered because it is the owner's named reference for computational maths and offers step-by-step output. | A | Proprietary service | n/a | No, network only | n/a | Replaced by the offline engines in the section "Wolfram|Alpha replacement". |

### 3.2 Statistics

| Name | What it adds | Route | Licence | Maintained | Offline | Milestone / cookbooks | Risk |
|---|---|---|---|---|---|---|---|
| [tea-tasting](https://pypi.org/project/tea-tasting/) | A/B analysis: CUPED/CUPAC, delta method for ratio metrics, bootstrap, power analysis. No Bayesian module on its page. | K | MIT | 2.0.0, 2026-06-07 | Yes. py >= 3.12. Wheel 52 KB; deps `narwhals`, `numpy`, `pyarrow`, `scipy` (read from the 2.0.0 JSON). | M5 `stats.ab_test`; M9b `stats.experimental_design` | Young project. Cross-check its numbers with the cookbook's own checks (`stat.srm`, `stat.power_recomputed`). |
| [scikit-posthocs](https://pypi.org/project/scikit-posthocs/) | Post-hoc pairwise tests after Kruskal-Wallis and ANOVA (Dunn, Conover, Nemenyi). | K | MIT | 0.17.1, 2026-10-09 | Yes. py >= 3.9. | M9a `stats.hypothesis_test`, `stats.multiple_testing` | None. |
| [pyfixest](https://pypi.org/project/pyfixest/) | Fast fixed-effects regression, clustered SEs, DiD and event-study estimators. | K | MIT | 0.70.0, 2026-11-08 | Yes. py >= 3.11. | M9b `stats.regression_inference`, `causal.did_synth_control` | Pre-1.0 API changes quickly. Pin. |
| [linearmodels](https://pypi.org/project/linearmodels/) | Panel, IV and system regressions. | K | NCSA (permissive) | 7.1, 2026-10-16 | Yes. py >= 3.10. | `stats.regression_inference`, `causal.observational_ate` (IV) | None. |
| [arch](https://pypi.org/project/arch/) | Bootstrap methods (stationary, block) and unit-root tests. | K | NCSA (permissive) | 8.0.0, 2025-10-21 | Yes. py >= 3.10. | `stats.descriptive_summary`, `ts.diagnostics` | Older release (a year). Fine as the code is stable. |
| [bambi](https://pypi.org/project/bambi/) | Formula-style Bayesian regression on PyMC. | K | MIT | 0.21.0, 2026-09-10 | Yes. py >= 3.12. | M9b `stats.bayesian_workflow` | Rides on PyMC, so only in `ds-py-ml`. |
| [lifelines](https://pypi.org/project/lifelines/) (planned) | KM, Cox PH, parametric survival. | K | MIT | 0.30.3, 2026-03-05 | Yes. py >= 3.11. | M9b `stats.survival_analysis` | None. |
| [scikit-survival](https://pypi.org/project/scikit-survival/) | ML survival (random survival forests, penalised Cox), time-dependent metrics. | K `ds-py-ml` | GPL-3.0-or-later | 0.28.0, 2026-07-05 | Yes. py >= 3.11. 4.0 MB wheels for cp311 to cp314 (read from the 0.28.0 JSON). | `stats.survival_analysis` (ML variant) | GPL; pins `scikit-learn` in a narrow range (`>=1.9.0,<1.10`), which can clash with the other ML packages. |
| [PyMARE](https://pypi.org/project/pymare/) | Mixed-effects meta-regression. | K | MIT | 0.0.13, 2026-09-29 | Yes. py >= 3.9. | A future meta-analysis cookbook (none in the catalogue today) | Pre-1.0. `statsmodels.combine_effects` is enough for a basic pooled estimate. |
| [metafor](https://cran.r-project.org/package=metafor) (R) | The reference meta-analysis package: fixed, random, mixed, multilevel, network. | K `ds-r` | GPL (>= 2) | 5.2-1, 2026-09-15 | Yes | Meta-analysis, `ds-r` | GPL. |
| [pwrss](https://cran.r-project.org/package=pwrss) (R) | Power, minimum sample size and minimum detectable effect for many tests. | K `ds-r` | GPL (>= 3) | 1.3.3, 2026-10-14 | Yes | M9a `stats.power_sample_size` | GPL. |
| [pwr](https://cran.r-project.org/package=pwr) (R) | Cohen-style power functions. | K `ds-r` | GPL (>= 3) | 1.3-0, 2020-03-17 | Yes | `stats.power_sample_size` (cross-check) | Not updated since 2020; it is a small, stable package. |
| [WebPower](https://cran.r-project.org/package=WebPower) (R) | Power for mediation, SEM, multilevel, longitudinal. | K `ds-r` | GPL (>= 3) | 0.9.4, 2023-10-13 | Yes | `stats.power_sample_size` (advanced designs) | Older. Use only if `pwrss` lacks the design. |
| [survey](https://cran.r-project.org/package=survey) (R) | Complex survey design: Taylor and replicate-weight variance, post-stratification, raking, calibration. | K `ds-r` | GPL-2 or GPL-3 | 4.5, 2026-02-24 | Yes | Survey-weighted analysis (no cookbook yet) | GPL. |
| [svy](https://pypi.org/project/svy/) | Python survey design, weighting and estimation; its page says results are validated against R `survey`. | K `ds-py` | MIT | 0.36.0, 2026-10-28 | Yes. py >= 3.11. | Survey-weighted analysis (no cookbook yet) | Newer project, so keep R `survey` as the reference to check against. |
| [robustbase](https://cran.r-project.org/package=robustbase) (R) | Robust regression and multivariate estimators. | K `ds-r` | GPL (>= 2) | 0.99-7, 2026-02-05 | Yes | `stats.descriptive_summary` (robust), outlier handling | GPL. Python side: `statsmodels.robust` and `scipy.stats.mstats` (not re-verified). |
| [MAPIE](https://pypi.org/project/MAPIE/) | Conformal prediction intervals for any scikit-learn model. | K `ds-py-ml` | BSD-3-Clause | 1.6.0, 2026-10-19 | Yes. py >= 3.10. | M9b `ml.tabular_regression`, `ts.forecast_ml` intervals | None. |
| [spotify-confidence](https://pypi.org/project/spotify-confidence/) | Confidence intervals for A/B analysis (wraps statsmodels). | K | Apache-2.0 | 4.1.0, 2026-02-26 | Yes. py >= 3.9. | `stats.ab_test` (overlap with tea-tasting) | Duplicates tea-tasting. Skip unless tea-tasting disappoints. |

### 3.3 Research (paper, citation and dataset search)

All are route **A** and run **host-side** through the light-web path (M6-4: SSRF guard, `web_searches`/`web_fetches` budgets, host allow-list).
What each call leaks is the search text or the identifier: a research topic, a title, a DOI. Under `local_only` every one must be refused.
Under `redacted` the query must be built only from public text (a topic or a cited identifier), never from a data value or a column name.
Deep literature review stays with ARGUS (TRD "Knowledge routing", `literature` kind). These are for resolving and verifying
citations, and for dataset discovery.

| Name | What it adds | Licence / terms | Limits as published | Key needed | Milestone / cookbooks | Risk |
|---|---|---|---|---|---|---|
| [Crossref REST API](https://www.crossref.org/documentation/retrieve-metadata/rest-api/) | DOI to metadata, reference lists, funders. The best citation-existence check. | The page says almost none of the metadata is subject to copyright and it may be used for any purpose; some abstracts may be copyrighted. | Public pool: 5 requests/s, concurrency 1. Polite pool: 10 requests/s, concurrency 5, needs `mailto` (`https://community.crossref.org/t/updates-to-rest-api-rate-limits/14872`). A search summary reported tighter list limits from July 2026; I could not open that post, so read the `x-rate-limit-*` response headers at runtime. | No key. `mailto` is an email address sent to a third party. | M5 `citations_resolve`; M9c `research.lit_review` | Leaks the DOI or title. Rate limits are changing, so do not hard-code numbers. |
| [OpenAlex](https://help.openalex.org/how-to-use-the-api/rate-limits-and-authentication) | Works, authors, citations, concepts; broad coverage; dataset-like records. | The page does not state the data licence (unverified). | Free key: $1/day budget, 30 requests/s; no key: 10 requests/s on a smaller budget. Per the announcement (`https://groups.google.com/g/openalex-users/c/rI1GIAySpVQ`): from 13 February a key is needed, 100,000 credits/day with a key, 100 without. The announcement says these figures are not final. | Yes, free (account at openalex.org). | M6-4; `research.lit_review`, `data.discover_public` | Figures disagree between the two pages (a $1/day budget versus 100,000 credits). Read the response headers at runtime. |
| [arXiv API](https://info.arxiv.org/help/api/tou.html) | Preprint metadata and links. | Metadata is CC0. Do not store or serve e-print PDFs or sources without the right-holder's permission. | One request per 3 s, single connection, across all your machines. | No | `research.lit_review`, `research.method_selection` | Slow by design; cache metadata, never PDFs. Python client [arxiv](https://pypi.org/project/arxiv/) 4.0.2 (2026-10-26, MIT). |
| [Semantic Scholar API](https://www.semanticscholar.org/product/api) | Paper search, citation graph, recommendations, TLDRs. | An "API License Agreement" exists at `/product/api/license`; I could not read it (unverified). | The page says most endpoints work without a key from a shared pool (stated as 1,000 requests/s for all unauthenticated users, with throttling); a key carries an introductory 1 request/s. Third-party guides give other numbers (unverified). | Optional key, delivered by email. | `research.lit_review` | Terms unread. Python client [semanticscholar](https://pypi.org/project/semanticscholar/) 0.12.0 (2026-03-29, MIT). |
| [Unpaywall](https://unpaywall.org/api/v2) | Open-access status and legal full-text link for a DOI. | Not read (unverified). | A search result for the official docs says the `email` parameter is mandatory and asks for at most 100,000 calls/day (secondary reading, unverified). | An email in every call. | `research.lit_review` (find the OA copy) | Same email disclosure as Crossref. |
| [PubMed E-utilities](https://www.ncbi.nlm.nih.gov/books/NBK25497/) | Biomedical literature. | Not read (page blocked by a browser check). | Search summary: 3 requests/s per IP without a key, 10/s with a key (secondary, unverified). | Optional free key. | Only if the owner works in biomedicine | Page not readable here. |
| [Europe PMC REST](https://europepmc.org/developers) | Life-science literature, preprints, open-access full text. | Not read (HTTP 403). | A search summary quotes staff replies of 10 requests/s per IP, no key (secondary, unverified). | No | As above | Not read directly. |
| [DataCite REST](https://support.datacite.org/docs/rate-limit) | Dataset DOIs and metadata. | Not read. | Authenticated: 3,000 requests per 5 minutes per IP. Unidentified: 500 per 5 minutes per IP. | Optional | M9c `data.discover_public` | None. |
| [Zenodo search](https://blog.zenodo.org/2025/11/25/2025-11-14-search-api-updates/) | Open datasets, software, papers. | Per-record licence in the record (`license` field, third-party report, unverified). | Maximum 30 requests per minute; page size 25 anonymous, 100 authenticated. | Optional token | `data.discover_public` | None. |
| [Hugging Face Hub API](https://huggingface.co/docs/hub/rate-limits) | Dataset and model search. Client [huggingface-hub](https://pypi.org/project/huggingface-hub/) 2.4.0 (2026-10-29, Apache-2.0). | Per-dataset licences. | Hub API per 5 minutes: anonymous 500 per IP, free user 1,000 (both "subject to change"). | A free token avoids the anonymous limit. | `data.discover_public` | Dataset licences vary; the `data.license_pii_audit` cookbook must read them. |
| [pyalex](https://pypi.org/project/pyalex/) / [habanero](https://pypi.org/project/habanero/) | Python clients for OpenAlex and Crossref. | MIT / MIT | pyalex 0.21 (2026-02-23); habanero 2.9.2 (2026-06-17) | n/a | M6-4 | Not checked whether pyalex sends the `api_key` that OpenAlex now requires (unverified). A thin `httpx` wrapper through the SSRF-guarded fetchers may be simpler than either client. |
| [OpenML](https://pypi.org/project/openml/) | Dataset catalogue with task metadata. | unverified | unverified (PyPI page did not load) | unverified | `data.discover_public` | Unverified. |

### 3.4 Data engineering

| Name | What it adds | Route | Licence | Maintained | Offline | Milestone / cookbooks | Risk |
|---|---|---|---|---|---|---|---|
| [python-calamine](https://pypi.org/project/python-calamine/) | Fast reading of Excel and ODF files (Rust binding). | K | MIT | 0.9.1, 2026-11-03 | Yes. py >= 3.11. | M5 `data.ingest_files` | None. Reads values and ignores macros. |
| [charset-normalizer](https://pypi.org/project/charset-normalizer/) | Detect text encoding of unknown CSV and text files. | K | MIT | 3.5.2, 2026-09-30 | Yes. py >= 3.7. | `data.ingest_files` | Detection is a guess; log the confidence and the chosen encoding. |
| [frictionless](https://pypi.org/project/frictionless/) | Table Schema inference and validation, a language-neutral JSON contract for tabular data. | K | MIT | 5.21.0 (release date unread) | Yes. py >= 3.8. | `data.ingest_files`, M9a `de.contract_and_dq` | Overlaps pandera. Use it for the portable schema, pandera for enforcement. |
| [datacontract-cli](https://pypi.org/project/datacontract-cli/) | Open Data Contract Standard: lint a contract, test data against it, detect breaking changes. | K or H | MIT | 1.2.9 (release date unread) | Yes for local files; some connectors need network. py 3.10 to 3.14. | `de.contract_and_dq`, `de.data_quality_gate` | A newer standard. Compare with frictionless before choosing; do not run both. |
| [sqlglot](https://pypi.org/project/sqlglot/) | SQL parser, transpiler and optimiser across dialects. | H and K | MIT | 30.30.0, 2026-11-06 | Yes. py >= 3.9. | M9b `data.sql_extract` (prove read-only, EXPLAIN-first), M9c `db.sql_optimization`, `db.erd_normalized` | A parse that succeeds does not prove a query is safe; keep the database role read-only as well. |
| [pandera](https://pypi.org/project/pandera/) (planned) | Dataframe contracts. | K | MIT | 0.35.0, 2026-10-25 | Yes. py >= 3.10. | `de.contract_and_dq`, `schema.tabular_contract` | None. |
| [duckdb](https://pypi.org/project/duckdb/) (planned) | In-process SQL over Parquet and CSV. | K | MIT | 2.0.0, 2026-10-21 | Yes for core, but core extensions (the page's example is `httpfs`) **autoinstall from the internet** when a query needs them (`https://duckdb.org/docs/2.0/extensions/overview.html`). | `de.elt_medallion`, `db.select_engine` | In a no-egress kernel an extension that is not pre-installed fails. Pre-install the needed extensions in the image, and test it with the network off. |
| [dlt](https://pypi.org/project/dlt/) | Declarative API ingestion with schema evolution and pagination. | H | Apache-2.0 | 1.32.0, 2026-10-29 | No, it makes HTTP calls | M9b `data.ingest_api` | It does its own HTTP, so it would bypass the SSRF-guarded fetchers that CLAUDE.md and TRD name for `data.api_pull`. Defer. |
| [datacompy](https://pypi.org/project/datacompy/) | Compare two dataframes (before and after a transform). | K | Apache-2.0 | 1.2.0 (release date unread) | Yes. py >= 3.10. | `de.elt_medallion` idempotency checks, `prep.clean_impute` before/after report | None. |
| [splink](https://pypi.org/project/splink/) | Probabilistic record linkage and deduplication. | K | MIT | 5.0.0, 2026-09-28 | Yes. py 3.10 to <4. | A future entity-resolution cookbook | Nice-to-have. |
| [evidently](https://pypi.org/project/evidently/) | Data and model drift reports. | K `ds-py-ml` | Apache-2.0 | 0.7.23, 2026-09-11 | Yes. py >= 3.10. | M9c `mlops.monitoring_drift` | Pre-1.0. PSI and KS in a skill check may be enough (the catalogue's `drift_metric` table). |
| [dbt-duckdb](https://pypi.org/project/dbt-duckdb/) | dbt adapter for DuckDB. | K or H | Apache-2.0 | 1.11.1, 2026-10-26 | Yes | M9c `de.pipeline_package` | Already named in the catalogue. |
| [ibis-framework](https://pypi.org/project/ibis-framework/) | One dataframe API over many SQL engines. | K | Apache-2.0 | 12.0.0, 2026-02-07 | Yes | `db.select_engine` (portability notes) | PyPI shows a "Change of provenance" notice on this release. Not needed now. |

### 3.5 Dashboards and static reporting

The platform renders host-side (`src/ds_agents/render/**`, M5-5) and the Mini App serves static files, so there is no live server per
report. Kernel libraries produce figures and tables. The host renderer assembles HTML and PDF.

| Name | What it adds | Route | Licence | Maintained | Offline | Milestone / cookbooks | Risk |
|---|---|---|---|---|---|---|---|
| [great_tables](https://pypi.org/project/great-tables/) | Publication-quality tables as static HTML. | K | MIT | 1.1.0, 2026-10-15 | Yes. py >= 3.10. Wheel 1.7 MB. | M5-5 `report.analysis_or_slides`; `report.decision_memo` | Output goes through the sanitiser (M5-5 strips scripts). |
| [vl-convert-python](https://pypi.org/project/vl-convert-python/) | Altair and Vega-Lite to PNG, SVG, PDF with no browser. Its page says it is self-contained with no browser or Node. | K | BSD-3-Clause | 1.9.0.post1, 2026-01-21 (2.0 release candidates exist) | Yes. Wheel 33.5 MB (manylinux x86_64). | `viz.chart`, `viz.statistical_graphics`, `report.*` | Large wheel. The page does not say "offline" in so many words (unverified wording), but it states it needs no browser. |
| [weasyprint](https://pypi.org/project/weasyprint/) | HTML and CSS to PDF. | H (host renderer) | BSD | 70.0, 2026-09-08 | Yes. Needs system Pango >= 1.44 (`https://doc.courtbouillon.org/weasyprint/stable/first_steps.html`). | M5-5 PDF output | System libraries must be in the image that renders. |
| [typst](https://pypi.org/project/typst/) | Typst typesetting bound to Python; PDF with good maths layout. | H | Apache-2.0 | 0.15.2, 2026-11-05 | Yes. Wheel 34.1 MB (manylinux x86_64). | M5-5 alternative PDF path for equation-heavy reports | A second typesetting language to learn. Pick one of weasyprint or typst, not both. |
| [plotly](https://pypi.org/project/plotly/) (planned) | Interactive figures; `write_html` inlines Plotly.js, "very large (5Mb+)" per `https://plotly.com/python/interactive-html-export/`. | K | MIT | n/a (not re-read) | Yes | `viz.chart`, report figures | Each interactive figure adds a large file. Use the shared-JS option once per report or prefer static output for long reports. |
| [itables](https://pypi.org/project/itables/) | Sortable, searchable HTML tables. | K | MIT | 2.9.1, 2026-07-22 | Needs its JS bundled; unverified whether it embeds it for offline use. | Optional | The JS question above. |
| [marimo](https://pypi.org/project/marimo/) | Reactive notebooks. `marimo export html` gives a "non-interactive HTML snapshot"; `export html-wasm` is "self-contained" (`https://docs.marimo.io/guides/exporting/`). | K | Apache-2.0 | 0.25.2, 2026-10-19 | Unclear whether export runs the notebook; unverified | Possibly `report.notebook_narrative` | A second notebook format next to Jupyter. Skip unless a clear need appears. |
| [nbconvert](https://pypi.org/project/nbconvert/) | Executed notebook to HTML, Markdown, PDF. | H | BSD-3-Clause | 7.17.2, 2026-10-12 | Yes. | M9b `report.notebook_narrative` | PDF via LaTeX needs a TeX install; use HTML and weasyprint instead. |
| [papermill](https://pypi.org/project/papermill/) | Parameterised notebook runs. | K or H | BSD | 2.7.0, 2026-02-27 | Yes | Probably duplicated by the kernel agent's journaled notebooks | Skip. |
| [quarto-cli](https://pypi.org/project/quarto-cli/) | Publishing system for HTML, PDF, slides from notebooks. | H | MIT | 1.11.9, 2026-11-02 | Install weight and bundled tools unverified. | Alternative to a custom renderer | A large moving part next to `render/**`. Not recommended while M5-5 is the plan. |
| [Jinja2](https://pypi.org/project/Jinja2/) | Templates. | H | BSD | 3.1.6, 2025-03-05 | Yes | M5-5 | CLAUDE.md and COOKBOOKS say templates are Mustache-style with no code in content; do not add Jinja logic to content. |

### 3.6 Marketing and business

| Name | What it adds | Route | Licence | Maintained | Offline | Milestone / cookbooks | Risk |
|---|---|---|---|---|---|---|---|
| [pymc-marketing](https://pypi.org/project/pymc-marketing/) | CLV (BG/NBD, Pareto/NBD, Gamma-Gamma, Shifted BG, Modified BG/NBD) and Bayesian MMM (adstock, saturation, time-varying effects, budget optimiser, lift-test calibration). | K `ds-py-ml` | Apache-2.0 | 1.3.0, 2026-10-22 | Yes. py >= 3.12. Wheel 915 KB; core deps include `pymc` 6.3, `arviz`, `xarray`, `h5py`, `scikit-learn` (read from the 1.3.0 JSON). | M9b `mkt.clv`, `mkt.mmm`, `mkt.funnel_cohort` | Tight pins (`pymc>=6.3.1,<6.4.0`, `numpy>=2.0,<2.5`); lock the whole `ds-py-ml` image together. MMM sampling is slow on CPU. |
| [CausalPy](https://pypi.org/project/causalpy/) | DiD, synthetic control, regression discontinuity, interrupted time series on PyMC. | K `ds-py-ml` | Apache-2.0 | 0.9.0, 2026-07-28 (1.0.0rc1 on 2026-10-06) | Yes. py >= 3.11. | M9b `causal.did_synth_control`; marketing lift tests | Pre-1.0. Pin the stable release. |
| [causalml](https://pypi.org/project/causalml/) | Uplift and meta-learners (the `uplift_modeling` cookbook). | K `ds-py-ml` | Apache-2.0 (per its README) | 0.18.0 (release date unread) | Yes. py >= 3.11. | M9b `causal.uplift_modeling` | Overlaps `econml` (planned). Add only if econml lacks Qini/AUUC tooling. |
| [statsforecast](https://pypi.org/project/statsforecast/) (planned) | Fast statistical forecasts. | K | Apache-2.0 | 2.1.1, 2026-07-16 | Yes | `ts.forecast_univariate`, business forecasting | None. |
| [prophet](https://pypi.org/project/prophet/) | Additive-trend forecasting with holidays; business-friendly. | K `ds-py-ml` | MIT | 1.5.0, 2026-10-05 | Yes. py >= 3.10. | Optional extra baseline in `ts.forecast_univariate` | Needs a Stan toolchain at build time; not confirmed. Often beaten by statistical baselines, so the cookbook must test it. |
| [ruptures](https://pypi.org/project/ruptures/) | Changepoint detection. | K | BSD-2-Clause | 1.1.10, 2025-09-10 | Yes. py 3.9 to <3.14. | M9b `ts.anomaly_detection` | A year since the last stable release. |
| [Robyn](https://github.com/facebookexperimental/Robyn) | Meta's MMM. R package; a Python API is in beta and needs the R package. | K `ds-r` | MIT | Release and commit dates not shown on the page (unverified) | Yes | `mkt.mmm` alternative | Prefer pymc-marketing; only revisit if R is wanted. |
| [CausalImpact](https://cran.r-project.org/package=CausalImpact) (R) | Bayesian structural time series for intervention effects. | K `ds-r` | Apache-2.0 | 1.4.1, 2025-09-26 | Yes | Intervention analysis | Needs `bsts`. |
| [BTYD](https://cran.r-project.org/package=BTYD) (R) | BG/NBD, Pareto/NBD, Gamma-Gamma for CLV. | K `ds-r` | GPL-3 | 2.4.3, 2021-11-17 | Yes | `mkt.clv` (R cross-check) | Old. Use pymc-marketing first. |
| [ChannelAttribution](https://pypi.org/project/ChannelAttribution/) | Markov-model multi-channel attribution. | K | GPL-3.0-or-later | 2.2.5, 2026-06-08 | Yes. py >= 3.8. | M9b `mkt.attribution` | GPL; the `attribution_method` table already names Shapley and Markov, which are short enough to write as a pure-Python skill check. Prefer that. |

Business calculators the catalogue needs but that need no new package: unit economics, payback and LTV/CAC are arithmetic on
artifacts (use `scipy`, `numpy`; `pint` for units). Pricing and elasticity use `statsmodels` GLMs. These belong in skill-pack checks
under the "every number traces to an artifact" rule, not in a calculator service.

## 4. atozmath: result

- **API:** none found. The site home page (`https://www.atozmath.com/`) mentions no API, terms of use or licence on the page itself; it shows
  "Copyright (c) 2026. All rights reserved." and footer links to Terms and Privacy.
- **Terms:** `https://www.atozmath.com/Terms.aspx` lists "spider, crawl, or scrape" the Website or its Content among prohibited uses, and
  says the agreement does not transfer any intellectual property. It does not say whether solutions may be copied or reused. A web search
  for an API or an automated-access permission found nothing.
- **Conclusion:** automated use is not permitted by anything I could read, and the terms bar scraping. Do not call it, and do not copy its
  solution text. Verdict: reject as a tool. The free-to-use idea can still be served by open-source code.

Its calculator menu (home page): Algebra, Pre-Algebra, College Algebra, Matrix and Vector, Numerical Methods, Statistics, Operation
Research, Word Problems, Calculus, Geometry. Open-source equivalents:

| atozmath area | Open-source cover (already planned unless marked) |
|---|---|
| Algebra, calculus, geometry (symbolic) | `sympy`, with `mpmath` for precision; `z3-solver` for proofs (new) |
| Matrix and vector | `numpy.linalg`, `scipy.linalg`, `sympy.Matrix` (exact rational results) |
| Numerical methods (roots, ODEs, interpolation, integration) | `scipy.optimize`, `scipy.integrate`, `scipy.interpolate`, `mpmath` |
| Statistics | `scipy.stats`, `statsmodels`, `pingouin` |
| Operations research (simplex, transportation, assignment) | `scipy.optimize.linprog` and `linear_sum_assignment`; `PuLP` or `ortools` (new, only if needed) |
| Word problems | The LLM plans, sympy computes. No tool needed. |

Step-by-step display, which atozmath is known for, is the one feature without an open-source drop-in. The `math.derive_verify` cookbook
should verify the model's own steps (each step equivalent to the last, via sympy, a second engine and z3) rather than generate steps.
Wolfram's Show Steps product was the only API that generates them, and the owner has rejected Wolfram, so step generation stays with the LLM
and step checking stays with the engines.

## 5. Rejected

| Name | Reason |
|---|---|
| atozmath | No API; terms prohibit scraping (section 4). |
| soda-core | The repository's LICENSE file is the **Elastic License 2.0** (`https://raw.githubusercontent.com/sodadata/soda-core/main/LICENSE`) and PyPI lists the licence as "Proprietary". `COOKBOOKS.md` names `soda` in `de.contract_and_dq`; change it to pandera plus frictionless or datacontract-cli. |
| lifetimes | Last release 0.11.3 on 2020-07-06 (`https://pypi.org/pypi/lifetimes/json`). pymc-marketing covers the same models and is current. |
| samplics | Its PyPI page says it is no longer maintained and recommends `svy`. |
| confseq (confidence sequences) | Last upload 2023-01-26, licence field empty (classifier says MIT); unmaintained. Write a mixture-SPRT check in a skill pack if sequential testing is needed. |
| gbstats (GrowthBook stats engine) | Last release 2024-06-20. tea-tasting is current. |
| pycausalimpact, tfp-causalimpact | Last releases 2020-05-11 and 2023-05-08. Use CausalPy or R CausalImpact. |
| google-meridian (Google MMM) | Apache-2.0, but pins TensorFlow, `tfp-nightly` and JAX; its page recommends a GPU and was tested on a T4. Much heavier than pymc-marketing for the same job. |
| ydata-profiling | Renamed to `fg-data-profiling`; the old package gets no further updates. Duplicates the platform's own `profiler.profile` (M4-7) anyway. |
| great-expectations | Apache-2.0 and current (1.24.1, 2026-10-22), but a heavy dependency tree and a second validation framework next to pandera. Duplicate. |
| kaleido 1.x | Needs Chrome or Chromium installed (`https://pypi.org/project/kaleido/`). Use vl-convert for Altair and static matplotlib for the rest. |
| numpy-financial 1.1.0 | Requires Python >= 3.13; the image is 3.12. Older releases may support 3.12 but I did not verify which. NPV and IRR are a few lines of numpy and scipy. |
| dlt | Makes its own HTTP calls, bypassing the SSRF-guarded fetchers. Defer to M9b and decide then. |
| quarto-cli | Large extra moving part next to `render/**`; no clear gain. |
| Wolfram|Alpha APIs | Rejected by the owner on 2026-11-09. Considered for step-by-step maths and as an independent check; see the replacement section for what takes its role. |
| Lean | Not evaluated. |
| Mathics3, symengine, Symbolica, full SageMath | Rejected for the second-engine role. Reasons are in the replacement section. |
| Web-only calculators (Evan Miller's, G*Power and similar) | Not callable and not evaluated. Use open-source equivalents as reference implementations and compare numbers in goldens. |

## 6. Interaction with the platform rules

- **Kernel route first.** Items 1 to 4 and 7 to 10 in the summary are all route K. The only cost is image size and a lockfile entry.
  Add them with the image they belong to (`ds-py` for M4/M5 items, `ds-py-ml` for M9-1, `ds-r` for M9-2) and record the digest in plan pins.
- **Host-side tools (route H).** The citation resolvers and sqlglot register in `tools/registry.py` as `ToolImpl`s. The resolvers are L2
  (network). They need the host allow-list, the `web_searches` or `web_fetches` budget kinds (or a new kind), and the same SSRF guard as
  `light_web.py`.
- **No code in content.** The skill packs stay pure functions in `skills/<pack>/checks/`; a new kernel library is imported by a check, not
  by cookbook text.
- **Offline checks.** DuckDB extensions autoinstall from the internet, so any extension a cookbook depends on must be pre-installed in the
  image. Test the image with the network disabled.
- **GPL packages.** pingouin (planned), scikit-survival, ChannelAttribution and the R packages are GPL. That is fine for a private PC.
  Record it so nobody redistributes an image by accident.

## 7. Needs the owner

### 7.1 Wolfram|Alpha: rejected by the owner (2026-11-09)

Considered because it was the owner's named reference for computational maths. Skipped entirely, so no AppID, no signup and no journal
question arise. The replacement is in the section "Wolfram|Alpha replacement" at the end of this note.

### 7.2 Keys, accounts and emails

| Item | Where | Free-tier limits as published | Needed for |
|---|---|---|---|
| OpenAlex API key | account at openalex.org, key at `openalex.org/settings/api` (per the announcement above) | 100,000 credits/day with a key, 100 without; 30 requests/s with a free key | Citation resolver |
| Contact email for Crossref `mailto` and Unpaywall `email` | none (you supply an address) | Crossref polite pool: 10 requests/s | Citation resolver. Decide which address you are willing to send to third parties. |
| Semantic Scholar API key | the API product page (`https://www.semanticscholar.org/product/api`), delivered by email | Introductory 1 request/s with a key; works without one | Optional |
| NCBI API key | free NCBI account | 10 requests/s with a key (secondary source) | Only for biomedical work |
| Hugging Face token | free account | Free user 1,000 Hub API requests per 5 minutes | Dataset discovery |
| Zenodo token | free account | 30 requests/min | Optional |

Secrets belong only in `.env` or container env, as CLAUDE.md requires. I did not read `.env`.

### 7.3 Other decisions

- **Drop `soda` from `de.contract_and_dq`.** Its licence is Elastic License 2.0 and PyPI marks it proprietary. Replace with pandera plus
  frictionless or datacontract-cli. Needs your agreement because it edits a catalogue row.
- **z3-solver provenance warning.** PyPI shows "Inconsistent provenance" on 5.3.3.0 (published 2026-10-29). Approve pinning an older release
  or a hash-verified build before it goes into `ds-py`.
- **GPL in the images** (pingouin, scikit-survival, R packages): confirm the image is private.
- **Citation APIs versus ARGUS.** ARGUS already does deep literature work. Confirm the citation resolvers are only for verifying and resolving
  citations, so the two do not overlap.
- **numpy-financial:** do not add; business formulas go into skill checks.

## 8. Not verified, so do not rely on it

- Release dates for frictionless, datacontract-cli, datacompy, causalml; the licence for numdifftools, the Semantic Scholar API, Unpaywall,
  PubMed and Europe PMC; the OpenML and marginaleffects pages (did not load); install weight for most packages not listed with a wheel size.
- Whether `itables` and `marimo` exports work fully offline.
- The current Crossref list-query limits after the July 2026 change; the Metadata Plus limits.
- Python version support above the PyPI `Requires-Python` field; no package was installed or imported.

## Wolfram|Alpha replacement (owner: skip Wolfram, 2026-11-09)

Wolfram|Alpha was considered as an independent check beside sympy for `math.derive_verify` and the later maths-heavy cookbooks. The
owner skipped it. This section finds the best offline replacement. Same evidence rules as the rest of the note: every claim names the
page read, and "unverified" marks what I could not read. Nothing was installed or run, so every install path below is a plan, not a
tested result.

### Recommendation

| Rank | Choice | Role | Why |
|---|---|---|---|
| Primary | **Maxima** (a Lisp CAS, installed either as the `passagemath-maxima` wheel or as the OS package) | A second symbolic engine: re-derives integrals, series and ODE solutions, and checks identities, with code that shares nothing with sympy. | It is the only candidate that is independent of sympy, documented to cover integration, Taylor series and ODEs, runs offline, and has a licence that suits a private image. Cost: about 50 to 130 MB and a subprocess call instead of a native Python API. |
| Optional | **python-flint** (FLINT and Arb) | A rigorous numeric tier: ball arithmetic with error bounds, independent of mpmath, plus numeric integration. Cannot derive anything symbolically. | 10.1 MB wheel, no dependencies, native Python. Cheap enough to add with the primary. |
| Already in the kit | z3-solver (item 4 of the summary) | Proves polynomial identities and inequalities. | Keep as is. Add cvc5 only if a second SMT solver is wanted. |
| Fallback | Giac | Swap in if the Maxima bridge proves too awkward in the spike. | Documented capabilities are similar; the Python side is Sage-coupled. |

### Comparison

"Independent of sympy" means the implementation shares no code with sympy. "Listed" means the capability appears on the source page I
read; "not documented" means that page does not mention it (the engine may still do it, I have not shown it).

| Engine | Independent of sympy | Licence | Maintained (last release read) | Offline, py 3.12, Linux | Install weight | What it can check independently |
|---|---|---|---|---|---|---|
| [Maxima](https://maxima.sourceforge.io/) via [passagemath-maxima](https://pypi.org/pypi/passagemath-maxima/10.8.13/json) | Yes. Lisp code; `passagemath-maxima` needs only `pexpect`, `passagemath-ecl`, `passagemath-environment` (the sympy dependency sits in the `symbolics` extra, which I would not install). | GPL (Maxima page); `GPL-2.0-or-later` (wheel metadata) | Wheel 10.8.13 uploaded 2026-10-12. Maxima's own release number and date are not on the page I read (unverified); a Debian sid listing found by search shows 5.49.0 (xmaxima, `https://aptpeek.dev/debian/sid/main/s390x/xmaxima/5.49.0+dsfg-2`). | Yes on paper. Wheel is `cp312 manylinux_2_28 x86_64`; `Requires-Python` `>=3.11,<3.15`. No network dependency in the metadata; not run here. | Wheel 31.3 MB plus the required `passagemath-ecl` wheel 97.3 MB, about 129 MB, plus `passagemath-environment` (size not read). OS package instead: Ubuntu 24.04 lists 50.3 MB installed, Debian sid amd64 lists 106.6 MB (search summary of the package listings, versions differ). | Integration, Taylor series, ODEs, differentiation and linear systems are listed on the Maxima page. Limits and simplification are not named there (unverified from that page). Numeric: arbitrary-precision floats (not documented on the page). Inequalities: not documented. |
| [python-flint](https://pypi.org/pypi/python-flint/0.9.0/json) | Yes (C library FLINT, which now includes Arb) | `MIT AND LGPL-3.0-or-later` (SPDX); the README says python-flint is MIT and FLINT/Arb are LGPL 2.1+; the page does not reconcile the two, so read the licence files before baking | 0.9.0, 2026-07-03 | Yes. One `cp310-abi3` manylinux x86_64 wheel serves 3.12. No dependencies. | 10.1 MB | Rigorous real and complex ball arithmetic ("rigorous error tracking"); `acb.integral` for numeric integration; `contains` and `overlaps` on balls; zeta, gamma and hypergeometric functions; polynomial, matrix and power-series types (docs: `https://python-flint.readthedocs.io/en/latest/` and `.../acb.html`). The `integral` method's rigour guarantee is not stated on the page I read. No symbolic derivation. |
| [Giac](https://www-fourier.univ-grenoble-alpes.fr/~parisse/giac.html) via [passagemath-giac](https://pypi.org/pypi/passagemath-giac/10.8.13/json) | Yes (C++) | GPL3, with a commercial dual licence on request (Giac page); `GPL-2.0-or-later` (wheel) | Giac stable 2.1.0-1, updated October 2026 (Giac page). Wheel 10.8.13 uploaded 2026-10-12. | Yes for the wheel (`cp312`, `Requires-Python` `>=3.11,<3.15`). The older `giacpy` 0.7.5 (2026-01-10) has Windows wheels only, so it does not work on Linux without a compiler. | Wheel 42.4 MB plus `passagemath-categories` (size not read). Debian `libgiac0t64` lists 25.0 MB installed (i386 listing, search summary). | Factorisation, simplification, solving, partial fractions, derivatives, integration, limits, series and linear algebra are listed. ODEs are not mentioned. Used as the engine of the HP Prime calculators and tested in French schools (Giac page); competitions are not mentioned. |
| [FriCAS](https://fricas.github.io/) via [passagemath-fricas](https://pypi.org/pypi/passagemath-fricas/10.8.13/json) | Yes (Axiom fork, Lisp) | Modified BSD (FriCAS page); wheel `GPL-2.0-or-later` | FriCAS 1.4.0; wheel 10.8.13 | Yes (`cp312` wheel) | Wheel 93.6 MB, and it also needs `passagemath-ecl`, which Maxima needs too, so it adds about 94 MB on top of Maxima | The FriCAS page lists no specific capabilities (unverified). Not recommended until a spike shows what it adds. |
| [z3-solver](https://pypi.org/pypi/z3-solver/5.3.3.0/json) | Yes | MIT | 5.3.3.0, 2026-10-29 (PyPI provenance warning, see section 7.3) | Yes. | 37.9 MB manylinux x86_64 | Polynomial real arithmetic: a solver source comment says it is "complete for nonlinear real arithmetic" (search summary of `nlsat_solver.cpp`). Transcendental functions are not supported, per an older Stack Overflow answer (current status unverified). So: polynomial and rational identities and inequalities, with counterexamples. Not integrals, limits, series or ODEs. |
| [cvc5](https://pypi.org/pypi/cvc5/1.4.2/json) | Yes | BSD 3-Clause (project page badge); the PyPI metadata has no licence field | 1.4.2, 2026-10-08 | Yes. `cp312` manylinux x86_64 wheel; no `Requires-Python` set. | 14.3 MB | A second SMT solver. Which theories it supports (for example nonlinear real arithmetic) is not named on the page I read (unverified). |
| [mpmath](https://pypi.org/project/mpmath/) (with its `iv` context) | Partly. Sympy declares mpmath as a dependency (not re-checked this session), so numeric agreement with it is weaker evidence than agreement with an independent library. | BSD-3-Clause | 1.4.1, 2026-03-15 | Yes | Small; already installed with sympy | Arbitrary-precision evaluation, and an `iv` interval context with rigorous containment and three-valued comparisons. The docs call it experimental, say "many functions do not yet properly support intervals", and say it is at least two times slower than plain `mp` (`https://mpmath.org/doc/current/contexts.html`). Use plain `mp` for sampling and flint for rigour. |
| [Mathics3](https://pypi.org/pypi/Mathics3/10.0.1/json) | **No.** Its metadata hard-requires `sympy>=1.13` (and `mpmath`, `scipy`, `numpy`). Whether each calculus function calls sympy is not verified, but a shared hard dependency means agreement cannot be counted as independent evidence. | GPL-3.0-or-later | 10.0.1, 2026-05-07 | Yes (py >= 3.11) | 3.3 MB wheel plus its dependencies | Rejected for this role. |
| [symengine](https://pypi.org/pypi/symengine/0.15.0/json) | Only the C++ core; it is built to sit under sympy (unverified here) and I found no integration, limit or ODE capability documented | MIT | 0.15.0, 2026-10-31 | Yes (`cp311-abi3` wheel) | 48.9 MB, no declared dependencies | Rejected: heavy for what it adds and no calculus to check with. |
| [Symbolica](https://pypi.org/project/symbolica/) | Yes (Rust) | Not on PyPI; the home page says "Free for personal and non-commercial use" (`https://symbolica.io/`); terms not read | 3.0.3, 2026-10-30 | Yes (py >= 3.9) | Not read | Capabilities not verified. Rejected: proprietary terms and no verified calculus coverage. |
| SageMath (full) | Mostly, but see the next row | GPL | n/a | Yes | The official source-install guide asks for about 6 GB of free disk (`https://doc.sagemath.org/html/en/installation/source`, via a search summary) | Everything, at a weight that does not fit a kernel image. |
| [passagemath-symbolics](https://pypi.org/pypi/passagemath-symbolics/10.8.13/json) | **No.** The modular Sage distribution declares `sympy` as a core dependency. | GPL | 10.8.13 | Yes | 44.2 MB wheel plus several `passagemath-*` dependencies | Not usable as an independent check; install only the `passagemath-maxima` or `passagemath-giac` wheels directly. |

Not evaluated: Lean, dReal, MetiTarski and Rubi-style integration rule sets. They may be good for proofs or inequalities with
transcendental functions, but I did not look at them.

### What each engine can verify

| Task | sympy (already planned) | Maxima | python-flint | z3 | mpmath |
|---|---|---|---|---|---|
| Integral (antiderivative or definite) | Derives | Re-derives (listed) | Numerically confirms a definite integral with `acb.integral` (rigour not stated in the docs read) | No | Quadrature at high precision |
| Limit | Derives | Not named on its page (unverified) | Numeric sampling only | No | Sampling only |
| Series | Derives | Taylor series listed | Series types (`arb_series`) for coefficients (docs list the types; coverage unverified) | No | Sampling only |
| ODE solution | Derives | ODEs listed | Residual at sampled points, with balls | No | Residual at sampled points |
| Simplification and identity | Simplifies, tests difference is zero | Re-simplifies; tests difference is zero (not documented on its page, so confirm in the spike) | Ball check at sampled points | Proves polynomial and rational identities | Sampling only |
| Inequality | Limited | Not documented | Interval proof on a sub-range | Proves polynomial inequalities | `iv` experimental |
| High-precision numeric cross-check | Via mpmath | Arbitrary-precision floats (not documented on its page) | Yes (ball arithmetic) | No | Yes |

### How `math.derive_verify` would use it

The agent writes the derivation; the engines only judge it. They never generate steps for the report (Wolfram's step generator was the one
feature this loses).

1. **Parse.** Each claim (an identity, a derivative, an antiderivative, a definite integral, a limit, a series, an ODE solution or an
   inequality) is parsed into sympy objects, using `latex2sympy2-extended` for LaTeX. A parse failure gives `unverifiable`, never a pass.
2. **Engine A, sympy.** It tests the claimed difference, or derives the result independently (integrate, limit, series, dsolve) and
   compares.
3. **Engine B, Maxima.** A small printer, with a whitelist of functions, translates the claim into Maxima syntax (`**` to `^`, `E` to
   `%e`, `pi` to `%pi`, `I` to `%i`). The kernel runs `maxima` in a subprocess with a timeout inside the step's wall budget and no
   network, asks it to re-derive the same quantity or test the difference, and parses the text answer back. A function outside the
   whitelist gives `unverifiable` for engine B, not a guess.
4. **Compare by value, not by text.** Closed forms differ by constants and branch choices, so the comparison is: differentiate each
   engine's antiderivative and check it equals the integrand; compare limits and series coefficients as numbers; compare ODE solutions by
   substituting back into the ODE.
5. **Numeric tier at sampled points.** Points come from the step's seed (`step_seed`, DSA_SEED), restricted to the stated domain and away
   from singularities. Both sides are evaluated with mpmath at 50 digits. If python-flint is installed, both sides are also evaluated as
   `acb` balls and must overlap; a ball too wide to decide is `inconclusive`, not a pass. Definite integrals are compared across mpmath
   quadrature and flint `acb.integral`.
6. **Inequalities.** Polynomial or rational ones go to z3 (negation must be `unsat`). Others get dense sampling plus ball bounds, and the
   verdict is at most `not_proved` unless the ball bounds cover the whole domain. Sampling alone is never `verified`.
7. **Verdict per step.**
   - `verified_independent`: sympy, Maxima and the numeric tier agree.
   - `verified_single_engine`: Maxima was unavailable, timed out or hit the whitelist. This is a named degradation with an event and a
     report banner, as the platform rules require, never a silent pass.
   - `conflict`: the engines disagree. Both outputs are recorded and the branch gates for the owner (`on_fail: gate`).
   - `refuted`: a sampled counterexample, with its values.
   - `unverifiable`: parse failure or unsupported function.

   The result uses the COOKBOOKS section 6.2 check result shape and is `computed` evidence; the engine names and versions come from the
   image digest and go into the lineage.

Limits to state honestly in the cookbook: two independent engines agreeing is strong evidence, not a proof; only the z3 certificates and
flint balls are proofs. Both CAS tools can be wrong about domains and branch cuts, so assumptions (real, positive, integer) are passed
explicitly, and the numeric tier is what catches a shared mistake.

### Image and test plan (a spike at M4-3, before the lockfile is frozen)

Two install paths, both unverified until run:

- **A. Wheels** in `requirements.lock` (pinned and hashed with the rest): `passagemath-maxima` and its required `passagemath-ecl`. Wheels
  are tagged `manylinux_2_28`, so the base image must provide glibc 2.28 or newer. I did not verify that the wheel exposes a runnable
  `maxima` command outside Sage; that is the first thing to test.
- **B. OS package** installed in the Dockerfile at build time (the build has network access, the running kernel does not): `maxima`
  rather than `xmaxima`. Installed size is 50 to 107 MB by release. I did not check what extra packages it pulls in.

Whichever path wins, test these inside the real hardening profile, not on the host:

1. `maxima` starts and answers `integrate(x*exp(-x), x);` with the network disabled, as user 10001, on a read-only root filesystem.
2. `/tmp` is a `noexec` tmpfs in the profile (TRD "Hardening"). Maxima on ECL may write and load compiled files; if it fails there, point
   its temp directory at a writable but executable location, or reject the path.
3. A runaway query is killed by the timeout and by the pids and memory limits, with no zombie process left in the kernel.
4. Outputs are identical across two runs with the same seed.

### What the owner needs to decide

No key or account is needed, since nothing leaves the machine. Decisions:

- Accept GPL-2.0-or-later for Maxima and the `passagemath` wheels in a private image (same position as the other GPL packages in section 6),
  and about 130 MB at most for the primary.
- Approve the M4-3 spike on the two install paths. If neither works under the hardening profile, the fallback is Giac, then python-flint
  plus z3 alone (numeric and polynomial checks only, with no independent symbolic engine).
