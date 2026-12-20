PSD model comparison and QPO assessment
==========================================

**Modeling → Model Comparison** assesses a candidate feature against a declared
continuum model. It builds on the stored fits in :doc:`modeling` and the full
posterior products in :doc:`posterior`.

Compare fits on identical bins
------------------------------

Choose a reference and a second fit from any of the presets or component
combinations. This comparison uses the stored fit values without refitting
or sampling. Both fits must still have their original spectrum, with the
same result identity, selected Fourier indices, frequencies, observed powers,
averaging and normalization. Two similarly named spectra are insufficient.

The second row shows differences relative to the reference. For *n* fitted
bins and *k* free parameters, AIC is ``2 k − 2 log L`` and BIC is
``k log(n) − 2 log L``. Here *L* uses the normalized Gamma likelihood.
Negative differences favor the second fit by that criterion. The calculation
cancels common terms before summing, so differences can retain more precision
than subtracting the displayed totals.

The nesting message checks a sufficient condition. Shared parameters must
fit inside the second model's bounds. Additional peaks must allow zero height.
A power law can appear within a bending continuum when the index increase
allows zero. These conditions do not establish regular likelihood-ratio
asymptotics. A vanishing peak can leave its width and centroid unidentified.
Use the separate calibrated assessment below for supported candidate tests.
Enter a new output name to preserve both fit IDs, their conventions and the
statistics for General I/O export and project reopening.

Posterior-predictive candidate assessment
-----------------------------------------

The candidate assessment uses a power law plus constant noise as the null model,
and the same continuum plus a Lorentzian as the alternative. The calculation
reports posterior-predictive tail estimates under the declared independent-bin
Gamma model. It does not compute a posterior probability that a QPO exists or
Bayesian evidence.

Selecting compatible inputs
-------------------------------

Choose a stored null fit, an alternative fit and an adequate full posterior
belonging to that exact null fit. Their immutable identities, source spectrum,
actual fitted frequency bins, powers, normalization and temporal averaging must
agree. Display previews alone cannot authorize a calculation.
If the parents record verified nearest-float64 power evaluation, both fits
must have the same encoding and exact native observed powers. The observed
refits and posterior-predictive calculations reuse the recorded evaluation
convention, and the native values and proof remain in the saved result.

Both fits must use the same bounds and fixed/free choices for their shared
continuum parameters. Shared fixed values must agree. For this first protocol,
the null posterior's explicit prior support must lie within those fitting
bounds. A wider prior remains valid for posterior sampling, but requires a new
compatible fit or posterior before assessment; the application never truncates
the saved chain to make it eligible.

The Lorentzian amplitude must be free, with a lower bound of zero. A free
centroid searches only its declared interval within the fitted band. A fixed
centroid defines a targeted test. The FWHM can be fixed or searched, but its
allowed values must be at least the original Fourier resolution. The result
records which coordinates were fixed and which were searched.

The original PSD eligibility restrictions still apply. Frequency-rebinned,
noise-subtracted, dead-time-corrected and unsupported historical spectra do not
become eligible through model comparison.

Simulation protocol
-------------------

The calculation first refits both models to the observed powers using the
submitted optimizer controls. For each replicated spectrum it then:

#. Selects a physical parameter draw from the complete verified null posterior.
#. Evaluates the null mean spectrum at the original selected Fourier bins.
#. Draws Gamma powers with that mean and the parent's temporal averaging factor.
#. Refits the null model, then refits the alternative with the same declared
   bounded search procedure used for the observation.
#. Records both statistics, fit diagnostics and any failure.

The alternative's first starting point embeds the newly fitted null model at
zero Lorentzian amplitude. Free centroid and width starting values come from
the declared bounds, using their arithmetic and geometric midpoints
respectively. They do not reuse a feature location or width selected by the
observed alternative fit. Further attempts use the existing deterministic,
data-dependent starting rules, including a residual-peak proposal calculated
separately for each data set. A free centroid requires at least two attempts.
These rules describe a bounded numerical search; optimizer convergence does
not prove that every likelihood maximum has been found.

Simulations use local recorded PCG64 random streams. They do not change the
process-wide NumPy random state. Simulation counts, bin counts, starting
attempts and iteration limits are checked against a work allowance before
worker admission. An assessment accepts at most 8,192 fitted bins, with a
separate 32 MiB metadata allowance for its complete numerical record. The
fitting and posterior pages retain their own limits. Inputs are never silently
rebinned to fit an assessment allowance.

This simulation/refitting approach follows the statistical strategy discussed
in the `Stingray modeling guide
<https://docs.stingray.science/en/stable/notebooks/Modeling/ModelingExamples.html#calibrating-likelihood-ratio-tests>`_
and `Vaughan's posterior-predictive spectral checks
<https://arxiv.org/abs/0910.2706>`_. The application retains its independently
validated normalized Gamma likelihood and optimizer.

Statistics and interpretation
-----------------------------

The likelihood-improvement statistic is

.. math::

   T_{\mathrm{LRT}} = 2\left(\log L_{\mathrm{alternative}}
                                  - \log L_{\mathrm{null}}\right).

The implementation evaluates the mathematically equivalent Gamma likelihood
difference from model ratios to preserve small improvements when the absolute
normalized log densities are large. Both full log densities remain recorded.

The highest-outlier statistic is

.. math::

   T_{\mathrm{max}} = \max_i\frac{2mP_i}{S_{\mathrm{null,fit}}(f_i)}.

The maximum is taken across the complete fitted frequency band. Its reported
frequency identifies the largest residual there; it need not coincide with the
best-fitting Lorentzian centroid. Both comparisons include the repeated search
declared for that statistic. They do not account for additional choices made
outside the recorded protocol, such as trying several data selections and
reporting only the most unusual outcome.

For each statistic the result displays the observed value, simulated reference
distribution, number of exceedances and simulation count. A 95% exact binomial
interval describes Monte Carlo uncertainty conditional on the retained
posterior sample and protocol. It does not measure uncertainty caused by
incomplete MCMC exploration or a misspecified continuum. The binomial interval
uses the convention documented by `SciPy
<https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.binomtest.html>`_.

Zero exceedances give a finite upper bound at the chosen simulation count;
they do not establish zero probability. More simulations are needed to resolve
smaller tails. Posterior-predictive tail estimates are model checks and need
not behave like uniformly distributed frequentist p-values.

Failed replicated fits are retained. A failure qualifies the assessment and
withholds a single tail estimate. Conservative interval bounds count each
failed replicate as an unknown possible exceedance, preserving the original
denominator. No failed trial is silently removed or replaced.

The calibration remains conditional on the bin-center Gamma PSD model. It has
no observation-window convolution, frequency-bin integration or time-domain
simulation of observing gaps. A result therefore does not establish general
physical false-positive calibration for every observation.

Saving, reopening and exporting
-------------------------------

The full assessment stores both observed refits, parent identities, declared
search rules, all trial statistics and success flags, selected physical
posterior draws, fitted parameter vectors, random-stream information, warnings
and failures. Replaying the recorded Gamma draws permits numerical checks of
the saved likelihoods and statistics without rerunning MCMC or optimization.
Successful stored refits are also checked against the projected likelihood
score and applicable local precision guard at their saved parameter values.
This checks numerical convergence locally; it does not certify a global
likelihood maximum.
Exact replay requires a compatible recorded numerical environment. NumPy's
distribution generators do not promise identical streams across arbitrary
versions, builds and platforms; see its `random compatibility policy
<https://numpy.org/doc/stable/reference/random/compatibility.html>`_. A failed
replay is refused rather than silently certifying different simulated powers.

Charts use a separately identified bounded preview. A historical preview
without its full numerical product remains unverified and cannot authorize a
full trial-table export. Editing the input form preserves the completed
assessment and its original submitted controls.

Projects preserve the full product and the separate unsent draft. Reopening
does not repeat the calibration. ECSV, JSON and FITS exports retain every trial
and the complete scientific metadata through the verified export workflow.
Cancellation stops the worker and preserves the previous completed result.

The job sidebar receives an independent bounded event stream for each
subscriber. Connecting or reconnecting starts with an authoritative snapshot
of all retained jobs, including completed jobs and the empty case. Pending
updates drain cooperatively without a fixed delay per progress event; a slow
subscriber receives a current snapshot when its buffer fills. Terminal job
records cannot be revived by an older progress snapshot. Reconciled completion
records also refresh loaded-data queries and retain the existing notification
deduplication policy.
