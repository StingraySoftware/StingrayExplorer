Simulator and injection recovery
================================

The **Simulator** page generates reproducible photon-counting observations and
measures how a declared PSD fitting/search procedure behaves on synthetic data.
**Generate observation** and **Injection recovery** share the same window
and generator conventions. **Simulate from PSD** draws one Gaussian series
on a stored spectrum's grid. **Pulse recovery** tests a frequency search
by selecting photons from a recorded event list.
The PSD fits use the likelihood described
in :doc:`modeling`. See :doc:`assessment` for posterior-predictive checks.

Recovering an injected pulse
-----------------------------

Choose **Simulator → Pulse recovery** and select an event list with
explicit good-time intervals (GTIs). Choose the injected frequency,
frequency step and number of steps to each side. For example, 16 steps
at 0.0025 Hz around 1.25 Hz give 33 frequencies spanning 1.21–1.29 Hz.
Set the amplitude, peak phase in cycles, number of paired trials and
random seed. Enter a new **Store as** name for export and project reuse,
then select **Run pulse recovery**.

Time is measured in seconds from the first GTI start. Only arrivals
in the half-open GTI union participate. Each recorded photon at phase
:math:`\phi` is kept independently with probability

.. math::

   p = \frac{1 + A\cos(2\pi(\phi-\phi_{\rm peak}))}{1 + A}.

The amplitude :math:`A` ranges from zero (keep every photon) to one.
This modulates the selection of source and background photons alike.
The measured pulsed fraction can differ from :math:`A`. For each trial
the control draws the same number of photons uniformly without replacement
from all good arrivals. Two child streams of NumPy's SeedSequence drive
independent PCG64 generators for thinning and controls, in that order.

The upper plot compares the original unbinned Rayleigh power
:math:`Z^2_1` with each arm's mean. Bars show sample standard deviations
across trials with at least two retained photons. The lower plot counts
unique maxima at each frequency. Only an unambiguous maximum at the
injected frequency counts as recovery. Inspect the adjacent bins to
distinguish small offsets from distant peaks. Ties and unusable draws
count as misses. At least two usable trials are required.

The 95% Wilson intervals describe repeated random selections conditional
on this observation and grid. The window, intrinsic variability and clock
resolution influence both arms. These intervals do not establish the
significance of a signal in the original observation.

Simulating from a measured or fitted PSD
----------------------------------------

First store a single or averaged Poisson power spectrum in QuickLook.
Use a full unrebinned grid with positive powers and an even length of
8 to 32,768 time bins per segment. In **Simulator → Simulate from PSD**,
select the spectrum and choose a shape.

* **Measured powers** uses the recorded periodogram, including any
  counting noise. Its fluctuations become part of the assumed shape.
* **Power law** specifies power proportional to frequency raised to
  the negative of the index. Index 1 gives flicker noise.
* **Stored PSD fit** uses model powers from a fit of that exact
  spectrum, including its constant component. There is no extrapolation
  or sampling of fit uncertainty. Frequencies outside the fit are zero.

The shape is divided by its maximum. The highest Fourier bin, at
Nyquist, is set to zero because it was excluded from the observed
spectrum. This keeps both quadratures of the highest observed frequency.
The input series length, time bin and mean counts per bin come from
one segment, using the average segment count for an averaged spectrum.
The fractional rms sets the standard deviation divided by the mean.

Following the user-defined spectrum example in the
`Simulator tutorial <https://docs.stingray.science/en/stable/notebooks/Simulator/Simulator%20Tutorial.html>`_,
Explorer calls ``Simulator.simulate(shape)``. It uses ``red_noise=1``
to retain the original frequency spacing and ``poisson=False``.
The worker sets both the simulator's random state and NumPy's seed
because Stingray 2.3.2 uses the module generator for Fourier amplitudes.
Replay with the recorded versions and seed. The time axis begins at zero.
There is no observing window, instrumental response, independent count
uncertainty or photon sampling. Negative model values are retained.

Give each result a new name to save and export it. Read the exported
table as two independent pairs of columns. ``time`` (s) and ``counts``
(ct) contain the entire draw. ``frequency`` (Hz) and ``shape``
(dimensionless) span half as many rows and have trailing blanks.
The shape describes the input to the simulator.

Adding detector dead time to measured photons
----------------------------------------------

Use **Data Ingestion → Derive event lists → Dead time**. Start from
an ordered event list. The operation tests every recorded arrival,
including rows outside GTIs. Filter before applying the model if the
intended input is a subset. Filtering first removes triggers from
excluded photons, which changes the physical assumption. A GTI
boundary alone does not reset a window.

By default the detector is live at the first event and all arrivals
share a clock. Choose **Independent window per detector ID** when
readouts are independent. Distinct instruments can reuse a numeric ID,
so check the IDs before joining observations. A simultaneous photon
from another independent detector can still be recorded. Switch on
**Paralyzable detector** if even a rejected arrival extends the blind
interval. The setting affects all clocks in the model.

The result is a new event list with fewer or equal rows. It retains
the original event times, detector labels, energies and available GTIs.
This experiment adds losses to data that may already include instrument
effects. It cannot infer missing events or estimate the instrument's
actual dead time. For noise correction in a power spectrum see
:doc:`analysis`.

Predicting a delayed signal from observations
---------------------------------------------

Use **QuickLook Analysis → Light Curve → Transform light curve →
Predict delayed response**. This follows the impulse response section
of the `Stingray simulator tutorial <https://docs.stingray.science/en/stable/notebooks/Simulator/Simulator%20Tutorial.html>`_
with a measured driver. It calls ``Simulator.simple_ir`` and the
deterministic convolution branch of ``Simulator.simulate``. There is
no random draw, direct component or fitted physical geometry.

For delay D, width W and weight a, the predicted count at index i is

.. math::

   y_i = a \sum_{j=0}^{W-1} x_{i-D-j}, \qquad
   \sigma^2_{y_i} = a^2 \sum_{j=0}^{W-1}\sigma^2_{x_{i-D-j}}.

The total gain is aW. The model uses the count as the Poisson variance
or the supplied Gaussian measurement variance. The estimates assume
independent driver measurements and fixed response weights. Overlapping
predictions are correlated. The output is a model light curve with
propagated Gaussian errors. Do not interpret it as new photon data.
Stingray 2.3.2 can issue a general warning about Poisson assumptions
when constructing a Gaussian light curve. Check the exported
``err_dist`` and ``counts_err`` before further analysis. Use a method
that accepts measured Gaussian errors and accounts for correlations.

The calculation uses full convolution and keeps only indices from
D + W − 1 through the last observed bin of each continuous run.
This keeps the physical time axis and prevents padding or leakage
across gaps. Correct partial exposures first. Select at most 262,144
observed bins and 1,024 runs. Delay plus width must fit every run
and cannot exceed 65,536 bins.

For the :doc:`qualification` RXTE M82 example, view the full-band
``m82_lc`` curve at 0.125 s. Use 80 bins of delay and a width of 40
bins with weight 0.1 to match the tutorial's 10 s delay and 5 s
width. Choose ``echo`` and **Apply transformation**. Expect 673
predictions and gain 4. Use **View echo** to inspect them or
**Export echo** to save an ECSV table with the source identity,
response parameters, count errors and retained good times.
Save the project. From ``python-backend``, run
``python -m tests.check_rxte_impulse PROJECT.srproj echo.ecsv``.
The checker compares all predictions to Stingray and independent sums,
allowing relative error 2 × 10⁻¹³ and absolute error 10⁻¹² counts
for FFT roundoff. Times, units and exported values must match exactly.

Two-peak tutorial response
~~~~~~~~~~~~~~~~~~~~~~~~~~

Select **Predict two-peak response** to use the second example in the
same tutorial. The ``relativistic_ir`` preset uses peak times 3 and
4 s, end time 10 s, heights 1 and 1.4, rise 0.6 and decay 0.1. This
illustrative shape does not infer a black hole geometry. Stingray
samples the exponentials on the bin grid. Their summed weight changes
with time resolution. The result records the gain and kernel length.
Use 2 to 256 whole bins per second to keep the endpoints aligned
and the intermediate exponential finite.

On the original ``m82_lc`` curve, use the output name ``peaks``.
At 0.125 s the response has 81 coefficients. Expect 712 predictions.
The model convolves the input variances with the squared coefficients.
Save a new project and export this prediction as ECSV, then run
``python -m tests.check_rxte_impulse --two-peak PROJECT.srproj peaks.ecsv``.
This also checks the two sampled exponentials independently.

Predicting energy channels
~~~~~~~~~~~~~~~~~~~~~~~~~~

The `transfer function tutorial <https://docs.stingray.science/en/stable/notebooks/Transfer%20Functions/TransferFunction%20Tutorial.html>`_
describes the matrix and its projections. To apply a response to each
channel, open **Energy transfer** under the measured **Light Curve**.
Choose a single uninterrupted, fully exposed Poisson series. Enter
the first energy edge and the common channel width in keV. These
are model labels. They do not select measured events, assign photon
energies or apply a detector response.

Enter one row per channel in order of increasing energy. Each row
contains the delay in bins, width in bins and positive weight per bin,
separated by commas. Use 2 to 16 channels. The driver needs at least
as many bins as there are channels. The matrix has at
most 65,536 cells. The delay plus width must fit inside the driver.

For the same RXTE M82 example, view ``m82_lc`` and keep the first
edge and channel width at 2 keV. Enter the following rows.

.. code-block:: text

   0, 1, 1
   80, 40, 0.1

Store as ``channels`` and click **Predict energy channels**.
The 2–4 keV prediction reproduces the driver. The 4–6 keV model
uses the tutorial delay of 10 s and width of 5 s. Each prediction
propagates counting variance as for the rectangular response above.
All channels share the driver and their errors are correlated.

* **Energy and delay matrix** shows one row per channel with zero
  weight outside its response. The horizontal axis is lag in seconds.
* **Mean across channels** averages each column. Explorer supplies
  explicit zero-based channel bounds because Stingray 2.3.2 can omit
  the last channel by default on a square matrix.
* **Mean across all lags** includes the zero weights. Multiply this
  mean by the number of lags to recover the channel gain.
* **Predicted counts** uses seconds from the first observed bin
  centre. The delayed prediction starts at bin index 119. Earlier
  values and their uncertainties are missing.

Export the stored result as ECSV and save a new project. The table
is ordered by channel and then sample index. Use ``lag`` for the
weights and ``time_offset`` for the predictions. From ``python-backend``,
run ``python -m tests.check_rxte_transfer PROJECT.srproj channels.ecsv``.
The checker verifies every row against direct Stingray channel
convolutions and means, independent photon sums, masks and units.
Use project snapshots to reopen results. Stingray's pickle-based
transfer file format is unsupported.

Generating an observation
----------------------------------------

Choose a duration, time-bin size, mean rate, red-variability settings, optional
oscillator settings, segment size and seed. A full observing interval is used
unless explicit good-time intervals (GTIs) are supplied. This initial protocol
requires GTI edges, duration and segment size to align with the simulation grid.
Unsupported geometry is refused rather than rounded into different exposure.

The source rate is a positive, piecewise-constant log-Gaussian Cox process.
It contains an independent stationary red AR(1) component and a stationary
two-coordinate damped stochastic oscillator. Both are initialized in their
stationary distributions; no arbitrary burn-in or per-realization rescaling
is used. The red component's lag covariance decays exponentially. The
oscillator's lag covariance combines exponential damping and a cosine.

For component fractional-rms controls :math:`r_r` and :math:`r_q`, define
:math:`v_r=\log(1+r_r^2)` and :math:`v_q=\log(1+r_q^2)`. If their Gaussian
states are :math:`z_r(t)` and :math:`z_q(t)`, the rate is

.. math::

   \lambda_i=\mu\exp\left[z_r(t_i)+z_q(t_i)-(v_r+v_q)/2\right].

Its ensemble mean is the requested rate :math:`\mu`; its combined intrinsic
fractional rms is :math:`\sqrt{\exp(v_r+v_q)-1}`. An individual realization
need not have exactly that sample mean or rms. Poisson counts are drawn once,
with conditional mean :math:`\lambda_i\Delta t`. A fitted white-noise PSD
component is not simulated and then counted again.

The latent oscillator frequency and damping-width controls describe the
generating process. Exponentiation, finite duration, sampling and counting
change its observed PSD. Those controls are not exact recovery truth for the
centroid, amplitude or width of a fitted Lorentzian. The red component also
has a bending spectrum rather than an exact unbroken power law.

Separate local PCG64 streams generate the red process, oscillator, counts and
optional photon arrival times. Complete seed namespaces and initial/final
states are retained. Requesting photon times does not change the rate or
count realization. Conditional photon times are uniform within each exposed
bin, with the exact generated count in that bin.

The log-Gaussian Cox construction is described by `Moller, Syversveen and
Waagepetersen (1998)
<https://doi.org/10.1111/1467-9469.00115>`_. The application uses an independently
tested adapter to specify stationary initialization, isolated random streams,
positive rates and complete scientific persistence. It does not silently
clip a Gaussian light curve into a positive source or normalize away ensemble
fluctuations.

Observing windows and spectra
----------------------------------------

The source continues evolving through gaps. The complete latent grid and its
hypothetical Poisson counts remain recorded, while a separate mask identifies
the bins that were observed. A gap is not measured zero flux. Native light
curves and photon lists contain only exposed observations.

An actual Stingray averaged power spectrum is constructed from complete
segments inside the GTIs, initially in Leahy normalization. The result records
the exact selected segments, segment totals, averaging count, frequency grid
and discarded tails. No interpolation, gap filling or scientific rebinning is
performed to make an experiment eligible.

A complete segment with zero total counts needs special treatment: supported
Stingray releases otherwise omit it silently. The simulator preserves that
valid count realization and reports its PSD as unavailable. A window with no
complete segment similarly remains a valid observation without an available
PSD. A recovery trial
with such a segment remains a failed analysis trial. It is never replaced,
given artificial counts or removed from the experiment's denominator.

Injection-recovery experiments
----------------------------------------

Select a stored generated observation by its immutable identity. Its captured
recipe supplies the duration, sampling, rate, red variability, observing
window, oscillator frequency/damping and segment settings. A recovery request
then declares positive oscillator-rms levels, calibration and validation
counts, a target false-positive fraction, frequency/search bounds, shared
continuum parameter constraints, optimizer controls and a new seed.

The experiment uses three disjoint sets of random namespaces:

#. Null observations used only to calibrate a decision threshold.
#. Held-out null observations used to measure false-positive behavior.
#. Injected observations at each declared oscillator-rms level, used to
   measure detection behavior.

Null observations set the oscillator rms to zero. Injected observations change
only that component's rms; the red process and other generating controls stay
the same. Each observation passes through the actual GTI, light-curve,
segmentation and PSD path, followed by the same frozen paired-fit search.
The score is the stable twice-Gamma-log-likelihood improvement between a
power-law-plus-constant fit and the same continuum plus a Lorentzian. This is
a working fit/search score under the declared generative experiment, not a
claim that the generator has exactly that parametric PSD.

The experiment does not run MCMC and a complete posterior-predictive assessment
inside every trial. Its independent calibration ensemble supplies the score
threshold directly.

Finite calibration and failures
-------------------------------

For :math:`M` calibration trials and target :math:`\alpha`, the order-statistic
rank is

.. math::

   k=\left\lceil(M+1)(1-\alpha)\right\rceil.

The requested fraction must be attainable, with :math:`k\le M`. Rank selection
uses exact arithmetic for the represented input fraction. The threshold is
the :math:`k`-th sorted calibration score. A detection requires a score
**strictly greater** than the threshold; tied zero-improvement fits are not
detections.

The record includes :math:`(M+1-k)/(M+1)` as the finite exchangeability reference
under the declared null and deterministic scoring procedure. It is not a
guarantee about the false-positive probability conditional on one particular
realized threshold. Held-out measurements and their intervals condition on
that realized threshold.

Every requested trial is retained. If any calibration analysis fails, the
threshold is unavailable and rate estimates are withheld. Failed held-out or
injected analyses remain unknown outcomes in their original denominators.
Conservative 95% Clopper-Pearson bounds allow each unknown outcome to fall on
either side; a single point estimate is shown only for complete decisions.
Counts, failure stages, warnings and validity flags are preserved separately.
These intervals are pointwise for each reported group, conditional on the
frozen threshold. They do not provide simultaneous coverage across an injection
grid or quantify variation from choosing a different calibration ensemble.

For injections, detection anywhere in the declared search is reported
separately from localized recovery. The latter additionally requires the fitted
centroid to lie within a declared tolerance of the generating oscillator
frequency. That tolerance defaults to the generator's damping-width control
and remains part of the frozen decision rule. A centroid offset is descriptive
relative to that oscillator; it is not an assertion of exact Lorentzian
parameter truth. Null controls have a false-positive fraction and no injected
frequency to recover.

Saving, reopening and exporting
-------------------------------

Full observation products contain all bins, rates, hypothetical counts,
exposure masks, GTIs, optional complete photon times, random-stream records,
effective settings and scientific warnings. Native light curves, optional
event lists and available PSDs receive their own identities and protected
names when published with the product.

Full recovery products contain all trial roles and injection levels, complete
rate/count trajectories, selected PSD powers, fitted parameter vectors,
likelihoods, scores, diagnostics, failures and threshold/summary records.
Renderer views use separately identified bounded projections. A preview alone
cannot authorize a complete scientific export.

Projects preserve full products alongside separate unfinished input drafts.
Reopening checks the saved grid, exposure, physical relationships, spectra,
fit claims, identities and reproducibility metadata, then restores the recorded
display without generating random observations, optimizing, sampling or
submitting a new scientific job. Complete replay of the stochastic draws is a
separate independent verification step, performed by the validation reader;
project reopening does not authenticate every interior rate/count draw against
its random stream. ECSV, JSON and FITS preserve full numerical products, including
multidimensional recovery columns and complete scientific metadata. Exact RNG
replay for independent verification requires the recorded compatible numerical
environment, as described by `NumPy's random compatibility policy
<https://numpy.org/doc/stable/reference/random/compatibility.html>`_.

Resource limits are checked before worker admission and allocation. The initial
protocol bounds trajectory bins, materialized photon times, trial counts,
injection levels, total rate/count cells, estimated fit work, full-product
size and metadata. Unsupported requests are refused rather than silently
reducing their size. Cancellation preserves the previously completed result.

The initial limits are 262,144 trajectory bins, 1,024 GTIs and two million
expected or realized full-grid counts. Optional photon output requires at
most 80,000 expected observed photons and refuses a realization above 100,000
photons before allocating that event array. Recovery accepts 32--2,048 trials
per role or injection level, at most eight distinct positive injection levels,
and at most 4,096 trials in total. Its rate-plus-count trajectory allowance is
four million scalar cells, and its fit-work allowance is 500 million estimated
fit cells. Full products and metadata are bounded at 128 MiB and 32 MiB
respectively. The configured target fraction must also be attainable at the
chosen calibration count.

Interpretation
--------------

Results measure operating behavior for the recorded generator, observing
window and analysis rule. They do not establish universal QPO significance,
automatic window-corrected parameter inference or calibrated credible-interval
coverage. Latent generating controls and fitted PSD parameters remain distinct.
The piecewise-constant intensity model also specifies how photons are generated
within a bin; it does not exactly integrate an otherwise continuously varying
log-Gaussian process or automatically correct continuous-time aliasing.

Time-domain resampling is useful for investigating spectral-window effects;
accounting for the full distribution of distorted periodograms is a separate
inference problem. See `Vaughan (2010), section 10.1
<https://arxiv.org/html/0910.2706#S10.SS1>`_.
