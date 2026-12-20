Power-spectrum fitting
======================

The Model Builder and Maximum Likelihood Fitting pages fit a stored single or
averaged power spectrum. They share the same draft and latest successful fit.
Select a spectrum, choose a model and frequency range, set initial parameters
and finite bounds, then run the fit. Parameters can be fixed at their starting
values or left free.

The spectrum selector records the immutable result ID as well as the name.
Changing the selected parent invalidates an older pending response, including
changing away and back to the same name. Backend publication also checks that
the source identity still matches. A fit never replaces its parent spectrum.

Supported inputs
----------------

The default likelihood accepts original, uniformly spaced, positive-frequency
power spectra with positive powers, Poisson error provenance and validated
averaging information. The frequency interval selects actual stored bins; it
does not interpolate or rebin them.

Noise-subtracted, dead-time-corrected, complex, dynamical and
unsupported legacy products are refused with an explanation. Transformation
ancestry is checked as well as current attributes: renormalising an unsupported
ancestor does not make it eligible. Invalid or uncertain sampling information
is not replaced by an assumed averaging factor.

The supported normalizations are Leahy, fractional rms, absolute rms and
unnormalized powers. The optimizer uses float64 arithmetic. Observed powers
normally must be exactly representable in float64. On wider native platforms,
the backend can also verify the original common-mean normalization of a
Poisson event spectrum or its directly binned, unchanged light curve against
the stored raw Fourier powers. A recorded single renormalization is verified
using its own operation order. When that exact verification succeeds, the
model uses the nearest positive normal float64 powers, and the fit retains
the original native powers, normalization proof, precision and conservative
absolute and relative rounding bounds. A scientific warning records this
evaluation convention. Other nonrepresentable powers are refused.

On platforms with wider native
floating-point coordinates, the backend can verify an original uniform
Fourier grid exactly from its native bin width and Fourier length. It can
also verify the exact native centers of a whole-number linear rebin of that
grid. The model uses the nearest float64 centers only after these checks.
The source spectrum retains its native coordinate dtype and values, and the
fit records the source precision and model evaluation encoding. Other
extended-precision frequency coordinates are refused. Each fit is limited
to 100,000 selected bins.

Grouped Gamma likelihood
------------------------

To fit a single frequency rebin, retain the original spectrum and its
rebinned result. Use **Send to → Fit a model** on the rebinned spectrum,
or select the product in Model Builder. Review the group sizes and enable
**Use grouped Gamma likelihood**. Changing the source requires a new choice.

The backend reconstructs each group from consecutive positive-frequency
Fourier powers. It checks frequency centers, bin widths, arithmetic means,
normalization, source IDs and averaging before fitting and again before
storing. A whole-number linear factor may omit a final incomplete group.
For a logarithmic rebin, the saved factor determines each successive
edge. Every original frequency must appear in exactly one group, including
the last frequency. A mismatch between these edges and the stored groups
prevents a new fit. Previously stored fits retain their original bins.
When a native normalized source has wider powers, the backend also verifies
the complete original normalization, exact group membership and replayed
group values. A linear group with fractional shared-bin weights is ineligible
for this native precision evaluation. Stingray's logarithmic rebinning uses
float64 input ordinates in its bin statistics. Its actual group memberships
and float64 grouped values are checked against the native source, preserving
that recorded upstream convention.
Fractional
linear factors share powers across groups and are refused. Rebinning twice
or renormalizing after grouping is outside this model.

For *m* temporal averages and *k* Fourier bins in a group, the conditional
Gamma shape is *m k* and the scale is the model mean divided by *m k*.
This assumes a common mean throughout that group. A continuum that changes
rapidly or a narrow peak can violate the assumption. Check the original
spectrum in these cases. The fitted constant level weights each group by
its count. Fitting the unweighted mean of the grouped powers would give
the smallest groups excessive influence.

The record keeps *m* as the temporal averaging count. In the exported table
``fourier_bins`` gives *k* and the column ``m`` gives the effective shape
for each row. Descriptive comparison requires identical group membership.
Posterior sampling supports the same verified group geometry. Calibrated
QPO assessment requires original Fourier bins.

Model conventions
-----------------

Three presets are available:

* **Constant noise:** a positive mean power independent of frequency.
* **Power law plus constant:** a positive continuum amplitude multiplied by
  ``(frequency / 1 Hz) ** (-index)``, plus the noise term. The reference
  frequency is fixed at 1 Hz.
* **Power law, Lorentzian and constant:** the same continuum and noise terms,
  plus one Lorentzian. Its amplitude is the peak height above the other
  components, its centroid is in Hz, and its width is the full width at half
  maximum in Hz. The amplitude is not an integrated power or fractional rms.

Select **Component builder** under **Model preset** to combine constant
noise, a continuum and zero to four Lorentzians. The builder keeps its own
parameter draft. You can hide peaks and restore their unfinished values.
Only active parameters enter a fit. The simplest combinations use the three
original preset identifiers.

With frequency *f* in Hz, the continuum choices are

* No additional continuum above the constant noise.
* A power law as defined above.
* A bending power law, ``A * f**(-index) * ((b + 1)/(b + f))**s``.
  The positive bend scale *b* is in Hz and *s* is the nonnegative increase
  in index. The amplitude at 1 Hz is *A*.
* A cutoff power law, ``A * f**(-index) * exp(-f/c)``. The positive cutoff
  *c* is in Hz. Here *A* is the amplitude at 1 Hz before attenuation.

**Use source defaults** distributes the initial peak centroids across the
available band. Review each height, width and centroid before fitting.
Interchangeable peaks can swap labels. Use separate centroid bounds for
specific features and inspect the curves and uncertainties. A coincident
pair can leave individual heights undetermined even if the total fits well.

All component powers use the normalization of the selected parent spectrum.
The model describes the mean power at each bin center. This first workflow
does not convolve the model with the observation window or integrate it over
the bin width. Leakage and correlations from a finite observation can therefore
affect physical interpretation. A fitted Lorentzian narrower than the parent
frequency resolution carries an explicit limitation; an unresolved free width
does not receive an unqualified curvature uncertainty.

The Lorentzian convention matches the peak-height convention of
`Astropy Lorentz1D
<https://docs.astropy.org/en/stable/api/astropy.modeling.functional_models.Lorentz1D.html>`_.

Likelihood and optimization
---------------------------

For a power ``P`` with modeled mean ``S`` and known averaging factor ``m``, the
likelihood is a Gamma density with shape ``m`` and scale ``S / m``. At ``m=1``
it reduces to the exponential density. The normalized log likelihood per bin is:

.. math::

   \log p(P\mid S,m) = m\log m - \log\Gamma(m)
      + (m-1)\log P - m\log S - mP/S.

The implementation uses this expression and independently checked derivatives
and curvature. Matching an upstream optimizer's best-fit values alone would
not establish that its likelihood or uncertainty scale is correct. See the
`SciPy Gamma distribution definition
<https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.gamma.html>`_
and `Stingray modeling documentation
<https://docs.stingray.science/en/stable/notebooks/Modeling/ModelingExamples.html>`_.

Optimization uses bounded starting values and multiple deterministic starts.
When at least three starts are requested for a continuum model with a free
index, one alternate start estimates the initial slope from the measured
low- and high-frequency averages. This can improve recovery from a steep
initial index, though a multi-start solution remains a local optimization.
The recorded version-one QPO assessment search keeps its original start
protocol for reproducibility.
The result records the submitted settings, actual fitted bins, optimizer
status, iterations and selected start. Cancelling stops the worker. A failed
or nonconverged attempt keeps the previous successful fit visible and does not
publish a successful fit record.

When an interior local covariance is available, a residual-score check also
compares optimization accuracy with the claimed uncertainty scale. A Newton
displacement exceeding 0.1 in that uncertainty metric, or a nonfinite check,
prevents successful publication. This matters especially for very large
averaging factors, where a small numerical residual can exceed the statistical
error even though the optimizer's ordinary stopping test has passed.

Interpreting the result
-----------------------

The result includes the component and total model curves, the observed/model
ratio and a parameter table. Editing the draft does not relabel the completed
fit: its submitted settings remain available beside it.

Reported standard errors come from local likelihood curvature. They are
asymptotic approximations, not profile-likelihood intervals or calibrated
credible intervals. A parameter at a bound, singular curvature or failed
optimization prevents an unqualified uncertainty estimate. Fixed parameters
are identified separately.

The raw ``-2 log L`` statistic can be negative because it uses a continuous
probability density. It is distinct from the saturated Gamma deviance. AIC and
BIC comparisons require the same parent data, normalization and fitted bins.
Neither the optimizer status, a Lorentzian component nor an improvement in
these statistics is a calibrated QPO detection probability.

Saving, reopening and export
----------------------------

A fit is a registered scientific product with its own result ID and parent
identity. It stores numerical curves, parameters, bounds, fixed/free flags,
warnings, uncertainty and convergence details, likelihood conventions and
software versions. It contains no executable model expression or optimizer
object.

Project saving preserves these values and the current unsent draft. Reopening
displays the saved fit read-only without refitting. General I/O exports the
stored fit through the verified publication workflow, preserving its identity
and calculation record in metadata-capable formats. Selecting an export name
cannot substitute a different result under that name.

To sample a recorded fit with explicit priors, use :doc:`posterior`. Its
posterior summaries and predictive checks retain the same PSD likelihood and
bin-center model assumptions.

To compare a compatible continuum fit against a continuum-plus-Lorentzian
alternative using repeated simulations and refitting, use :doc:`assessment`.

Time-domain likelihoods
-----------------------

Open **Fit a light curve in the time domain** in Model Builder or Maximum
Likelihood Fitting. Choose a stored curve with two to 100,000 bins. Only
accepted bins entirely within good times enter the calculation. The export
includes original bin indices, offsets from the first observed center,
live exposure, rates, predictions, residuals and individual log densities.
A new output name preserves the result in the project.

**Constant Poisson rate** fits total observed counts divided by total live
exposure. A bin with live fraction *f* contributes ``dt * f`` seconds.
For values previously divided by *f*, the fit recovers the original integer
counts before evaluating the Poisson probability. Weighted events, net
background-subtracted counts and fractional photon counts are incompatible.
The displayed large-count error is the square root of the total counts
divided by live exposure. Zero total counts put the optimum at the boundary,
where the symmetric error is unavailable. Positive deviance residuals flag
bins above the fitted expectation.

**Gaussian process (OU)** fits a constant mean with stationary
Ornstein–Uhlenbeck fluctuations. Supply a Gaussian curve with strictly
positive independent measurement errors. Choose the stationary rms *s*
in counts per second and correlation time *t* in seconds. The latent
covariance between two bin centers a time *d* apart is
``s² exp(-abs(d)/t)``. The measurement variance adds to the diagonal.
The fit uses actual elapsed time through gaps. A scalar filter gives the
same likelihood as a dense covariance calculation without building that
matrix. Predictions condition on earlier observations and the fitted mean.
Residuals divide each prediction error by its conditional standard deviation.

The kernel parameters are fixed. The quoted mean uncertainty is conditional
on them. This model samples rates at bin centers and can be inaccurate when
the correlation time approaches or falls below the integration time. Check
the noise assumptions for derived or weighted curves. Do not compare the
Poisson log probability of discrete counts directly to a Gaussian log density
in rate units.

Fitting a cross-spectrum delay
------------------------------

On **Cross Spectrum** or **Averaged Cross Spectrum**, compute an original
complex spectrum from distinct channels. Choose an inclusive frequency band
and a positive delay limit under **Cross-spectrum delay fit**. Positive delay
means that input 1 lags input 2. Reversing the inputs reverses the sign.

**Fit complex delay** fits the real and imaginary powers together. At each
trial delay *d*, it finds the nonnegative amplitude *A* that minimizes the
sum of squared complex residuals from ``A exp(2π i f d)``. The scan covers
both signs, with at least 32 intervals per cycle at the highest fitted
frequency. It refines the strongest grid maximum where a stationary point
is bracketed. The search extends at most half the Fourier segment on either
side of zero. It accepts 3 to 65,536 original frequencies, at most 128 cycles
per side and at most eight million frequency and delay combinations.

Select **Residual** in either plot legend to inspect deviations from the fit.
The residual power fraction divides the sum of squared residual magnitudes
by the total squared magnitude of the measured cross powers. Save the fit
under a new name to export both components of the measurements, predictions
and residuals. Use the result as a descriptive summary. Bins receive equal
weight, a frequency-dependent magnitude can distort the fit, and competing
peaks or a boundary maximum may leave the delay ambiguous. This procedure
gives no confidence interval or detection probability.
