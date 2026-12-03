# Package 8: Pulsar search, folding and phaseogram

Authorized scope: implement the existing three Pulsar pages as a connected,
constant-frequency timing workflow. Preserve all previous results, projects,
warnings, validation records and beta archives. Do not run Git commands or read
environment files, credentials or secret values.

## Shared scientific contract

- Analyze an immutable native EventList, including an already selected or
  simulated EventList. Preserve its selection and timing provenance. Apply its
  declared good-time intervals with one explicit boundary convention before
  every calculation; never infer observing exposure from the first and last
  detected photons.
- Use a declared reference epoch in seconds relative to the source MJD reference.
  Accept a decimal string for that epoch and subtract it before narrowing times
  to binary64. Record the exact source reference, effective origin, phase model,
  time system, reference frame and correction status. This package performs no
  barycentric, binary, acceleration or ephemeris correction.
- Keep the phase model constant-frequency. Reference-epoch changes must produce
  the corresponding phase rotation, and all three products must use that same
  model. Validate numerical phase precision before work begins.
- Folding retains raw phase counts, phase-bin edges, full GTI-derived phase
  exposure in seconds, count-rate profiles, uncertainty conventions and exposure
  masks. An unexposed bin is missing, never a measured zero rate.
- Phaseograms retain the full phase-by-time count and exposure matrices, exact
  bin edges and integrated profile. Time bins and exposure derive from the
  observing window, including photon-free tails and gaps. Bounded renderer
  projections do not replace the full scientific product.
- Search uses an explicit bounded one-dimensional frequency grid, epoch-folding
  and exact unbinned event Z-squared-n statistics, with bounded harmonics. Preserve
  every evaluated frequency and statistic, candidate selection and the exact
  requested/effective settings. Retain all accepted photons at every trial.
- Use actual Stingray phase/folding/statistic kernels where their semantics
  match the declared contract. Independently characterize and adapt upstream
  first-photon epoch shifts, event-endpoint omission, photon-derived exposure
  windows, singleton failures and doubled phaseogram display conventions.
  Record adapter behavior without claiming exposure of unsupported APIs.
- Distinguish descriptive search statistics from null probabilities. Preserve
  assumptions and unsupported inference explicitly. Never infer independent
  trials from oversampled grid length. No universal pulsar detection significance
  or calibrated frequency uncertainty is claimed.

## Product and lifecycle contract

- Public routes cover configuration, create fold/search/phaseogram, list and
  identity-bound retrieval. Expensive work uses the existing cancellable analysis
  worker and resource admission. Estimate event, grid, harmonic, exposure and
  full-product costs before allocations or detached source copies.
- Frozen products and bounded views have separate schemas. Source identity,
  backend session, content digest, output-name availability and request authority
  fence publication. Same-ID source mutation cannot authorize a stale product.
- A completed result, its warnings and submitted settings survive later edits,
  failed/cancelled work and navigation. Candidate handoff carries the selected
  frequency, exact source identity and reference epoch into folding/phaseogram.
- Save full numerical arrays, identities, warnings, scientific assumptions and
  unfinished drafts in projects. Fresh reopen validates deterministic product
  relations and restores views without scientific POST requests. Unknown or
  unavailable live parents remain explicit historical provenance, not new
  authority.
- Export complete search grids, phase profiles and multidimensional phaseograms
  to ECSV, JSON and FITS, with timing units and provenance. Reject checksum-valid
  scientific contradictions in projects and historical view claims.
- Native navigation must reach all three pages. Preserve unsaved-work protection,
  normal application shutdown and owned-worker cleanup.

## Independent verification

Separate owners implement production math, backend integration, persistence,
renderer, independent scientific oracles, independent storage/export tests,
HTTP/job identity tests, renderer race tests, supported-version compatibility,
native acceptance and frozen packaging. Root owns documentation and final
evidence aggregation. Test expectations must not call the production helper
whose behavior they assert.

Scientific oracles include direct Fourier sums, explicit phase histograms,
independent GTI integration, analytically specified coherent Poisson pulsations
and homogeneous-Poisson nulls. Cover sparse data, empty bins, uneven exposure,
GTI boundaries, shifted/large epochs, harmonics and invalid/resource-limited
requests. Package 7's damped stochastic oscillator is not coherent pulsar truth.

Required native acceptance: genuine EventList -> search -> candidate -> folding
-> phaseogram; cancel another job; preserve different unsent drafts; native Save
and Save As; backend restart and fresh-profile reopen; independent complete
ECSV/JSON/FITS verification; zero scientific reruns on reopen; normal application
exit and no owned children. Capture and inspect actual result/reopened plots.

After source freeze, run complete backend and renderer suites, static checks,
strict documentation build and meaningful focused tests across all 13 supported
Stingray releases. Build a new local macOS arm64 beta, exercise frozen endpoints
and existing workflows, prove extracted archive byte/mode/symlink/signature
identity and portable startup, and independently bind all final evidence to the
unchanged source and archive. Preserve all five existing beta ZIPs and 80 existing
validation files against the packaging baseline.

Trusted signing, notarization, clean-machine Gatekeeper acceptance, hosted CI,
other-platform native acceptance and publication remain separate release gates.
