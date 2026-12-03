# Package 7: Simulator and injection recovery

Authorized scope: replace the Simulator placeholder with a reproducible, bounded
time-domain observation generator and an empirical injection/recovery experiment.
Preserve completed scientific products, warnings, unfinished drafts, project
compatibility and all earlier validation records and beta archives.

## Scientific contract

- Generate a stationary Gaussian red AR(1) process and an independent stationary
  two-coordinate damped rotation for an oscillator. Initialize both processes
  from their stationary distributions. Component variances are
  `log1p(red_rms**2)` and `log1p(qpo_rms**2)`.
- Define the piecewise-constant bin intensity as
  `mean_rate * exp(red + oscillator - total_variance / 2)`. Draw Poisson counts
  exactly once. Do not clip negative rates or rescale each realization to a
  requested mean or rms. Reject nonfinite realizations without redrawing.
- The ensemble fractional rms of the combined intensity is
  `sqrt(expm1(total_variance))`. Generator frequency/damping controls describe
  the latent oscillator; they are not exact Lorentzian fitted-PSD truth.
- Evolve and draw the full latent grid through gaps. Apply explicit, validated,
  bin-aligned good-time intervals to observations. Out-of-exposure counts are
  hypothetical generated values, never measured zero flux.
- Use separate local PCG64 streams for red variability, oscillator variability,
  counts and optional uniform-within-bin photon times. Event materialization
  must not alter generated rates or counts. Preserve complete seed namespaces
  and states without converting child streams to truncated scalar seeds.
- Construct actual observed Lightcurve/EventList objects and use the existing
  Stingray averaged-PSD path with explicit binning and complete segments.
  Preserve effective segment count, discarded tails, normalization and warnings.
- Recovery uses one frozen, explicitly bounded paired Gamma-likelihood fitting
  search and the likelihood-improvement statistic. It does not nest MCMC or a
  complete Package 6 posterior-predictive assessment inside each replicate.
- Partition realizations into null calibration, held-out null and positive
  injection levels with disjoint role/grid/index random namespaces. Keep red
  variability unchanged when changing the oscillator component.
- For M calibration trials and target alpha, use order-statistic rank
  `k = ceil((M + 1) * (1 - alpha))`, require `k <= M`, and declare a detection
  only when `T > sorted_calibration[k - 1]`. Ties are conservative. Record the
  finite exchangeability reference `(M + 1 - k) / (M + 1)`; it is not a guarantee
  of the false-positive rate conditional on a particular realized threshold.
- Any failed calibration fit makes the threshold unavailable. Retain every
  trial and failure. Unknown held-out outcomes retain their original denominator
  and conservative binomial intervals, with no single rate when incomplete.
- Report any detection separately from localized recovery. The latter also
  requires the fitted centroid to lie within a declared positive tolerance of
  the generating oscillator frequency; default to its damping-width control.
  Null controls have no localization-recovery claim.

## Product and resource contract

- Single-observation requests include duration, dt, mean rate, component rms,
  red timescale, oscillator frequency/FWHM, GTIs, segment size, event option,
  seed and output name. Recovery captures the exact stored observation recipe
  by immutable name/ID, then declares group counts, injection levels, fit bounds,
  optimizer controls, alpha and a new seed.
- Full products and bounded renderer views have separate schemas. Store the
  actual arrays, generating controls, all trial roles, selected PSD powers,
  fitted values, diagnostics and warnings. Reopening must not generate random
  data, optimize, sample or submit scientific jobs.
- Publish a generated product and its native Lightcurve, optional EventList and
  valid PSD atomically, with protected distinct names and identities.
- Start with at most 262144 trajectory bins, 100000 materialized observed
  photons, 4096 recovery trials, eight injection levels, four million recovery
  trajectory cells, 500 million estimated fit cells, 128 MiB full product and
  32 MiB metadata. Admission estimates precede allocation and detached copies.
- Preserve full records in project files and ECSV, JSON and FITS. Optional
  event times remain complete under their bounded allowance. Recovery exports
  retain multidimensional trial trajectories and complete selected PSDs.

## Verification and ownership

Independent owners implement scientific tests, storage/export tests, renderer
race tests, authenticated HTTP workflows, version compatibility, native desktop
acceptance and artifact proofs. Production owners coordinate an exact public
schema before integration. Root owns the guide and final evidence aggregation.

Required acceptance: generate a genuine observation; analyze it; run recovery;
cancel a separate worker without losing the completed result; navigate with a
different unsent draft; native Save and Save As; restart and fresh-profile reopen;
verify complete ECSV/JSON/FITS independently; require zero generation/recovery
POSTs during reopen and normal process exit with no owned children remaining.

Run full backend/renderer and static checks after source freeze, plus focused
scientific and persistence tests on all 13 supported Stingray releases. Build a
new local macOS arm64 beta, prove extracted byte/mode/symlink/signature identity
and portable startup, and independently bind final reports to source and archive.

Results describe measured behavior for the declared generator, observing window
and analysis rule. Automatic window-corrected inference, instrument dead time,
universal QPO significance and credible-interval coverage are separate work.
Trusted signing, notarization and clean-host release acceptance remain separate
release gates. No Git commands or environment/secret-file reads are authorized.
