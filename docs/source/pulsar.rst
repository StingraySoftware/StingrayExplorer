Pulsar timing
=============

The three **Pulsar** pages form one timing workflow:
**Period Search → Phase Folding → Phaseogram**. Start with a native event list,
including an event list produced by an existing photon selection or the
Simulator. A selected search candidate carries its source identity, frequency,
spin derivatives and reference epoch into the other pages.

Timing solution and input provenance
------------------------------------

The timing solution consists of a positive frequency in Hz and a reference epoch
in seconds relative to the input's MJD reference. The reference epoch is entered
as a decimal string. Leaving it blank selects the effective default recorded in
the result. Let ``t`` be the event time minus that epoch in seconds.
Each page takes the fractional part of
``frequency * t + fdot * t² / 2 + fddot * t³ / 6``.
The first and second frequency derivatives have units Hz/s and Hz/s².
Both default to zero, including when you open older projects. A frequency
search holds these derivatives fixed at all trials. A new search from a
Fourier peak resets the derivatives to zero.

The source event list is frozen by name, result ID, backend session and content
digest. Timing metadata and any recorded photon-selection provenance travel with
the result. The calculation uses the native time values, subtracts the origin
before narrowing numerical precision, and rejects unsupported phase precision.
It cannot recover precision already absent from the input data.

Search, folding and phaseograms use the selected clock as supplied. A declared
time system, reference frame or ephemeris is input provenance. Missing metadata
remains unknown. Use an appropriate corrected event list before applying a
physical pulsar ephemeris.

Check the warnings when selecting the observation. They identify local and
Earth-based references, missing or unfamiliar TIMEREF, time scales that need
checking against the timing solution, missing Solar System ephemerides for
barycentric data and missing or zero MJDREF. TDB with a SOLARSYSTEM label
alone cannot verify which corrections were applied. New results retain these
warnings with their original source metadata.

Timing corrections
~~~~~~~~~~~~~~~~~~

In **Period Search**, select an event list and open **Timing corrections**.
Both methods require an explicit positive MJDREF and stored GTIs. Choose a
new name, then **Correct photon times**. The cancellable calculation maps
every distinct photon time and GTI edge once. Coincident photons, gaps,
row order and aligned columns are preserved. The new list stores its parent
identity, input clock, parameters, warnings and range of time changes.

* **Geocentric TT to barycentric TDB** requires arrival times referenced
  to Earth’s centre. Enter fixed ICRS right ascension and declination in
  degrees. The calculation uses the TT to TDB scale offset and the
  projection of the Earth's barycentric position from ERFA EPV00 along
  that direction, divided by the speed of light. It omits proper motion
  and gravitational propagation delays. Spacecraft-local and observatory
  times require independent position and clock corrections first.
* **Spacecraft TT to barycentric TDB** requires clock-corrected TT with
  TIMEREF LOCAL. Enter the fixed ICRS coordinates and the maximum acceptable
  spacing in seconds. Use **Choose orbit and correct times** to select a
  position table. Apply any mission clock corrections before this step.
  The orbit method and limitations are described below.
* **Binary emission times** requires Solar System barycentric TDB. Supply
  the projected semimajor axis in light seconds, orbital period in seconds,
  periastron epoch in TDB seconds relative to MJDREF, eccentricity and
  argument of periastron in degrees. The calculation solves for emission
  time using the projected Keplerian delay at emission. It rejects solutions
  without a guaranteed increasing time mapping. The output has TIMEREF
  set to SOURCE. The model omits secular changes and relativistic delays.

Choose **Use corrected event list** to change the search input. Check your
timing solution and epoch before searching. The numeric MJDREF is retained
in the output time scale. Avoid applying the same correction twice.
The input clock resolution remains an instrument property. Paired analyses
that cannot verify the output ephemeris or source clock reject these inputs.

Spacecraft orbit format
~~~~~~~~~~~~~~~~~~~~~~~

The input is an ASCII CSV up to 8 MiB with 2–100,000 samples in strictly
increasing time order. Use this exact header and numeric values. The
following synthetic rows illustrate the units only.

.. code-block:: text

   MJDREF_TT,TIME_S,GCRS_X_KM,GCRS_Y_KM,GCRS_Z_KM
   58000.125,0,7000,0,20
   58000.125,2,6999.984,14,20

Use the same MJDREF as the event list on every row. TIME_S is elapsed TT
seconds from that reference. Positions are inertial geocentric GCRS
coordinates in kilometres within 100,000 km of Earth’s centre. Earth-fixed
vectors must be transformed first. Include all photon times and GTI
boundaries. Interpolation is linear and never extrapolates. Gaps larger
than the selected limit cannot intersect an observing interval or contain
a photon. The orbit digest, cadence limit and frame travel with the result.
Retain the original CSV separately for reproduction.

The spacecraft position adds a geometric projection and the first-order
time-scale term :math:`\boldsymbol{r}_{sc}\cdot\boldsymbol{v}_{Earth}/c^2`,
using the barycentric velocity of Earth as in
`PINT's satellite observer <https://nanograv-pint.readthedocs.io/en/latest/_modules/pint/observatory/satellite_obs.html>`_.
Interpolation, astrometry and clock quality limit the accuracy. Evaluate
the position error against the timing precision you need. A 1 km error
along the source direction produces about 3.34 microseconds of delay.
There is no gravitational propagation or proper-motion model. For mission
clock files and precision relativistic corrections see
`HEASoft barycorr <https://heasarc.gsfc.nasa.gov/docs/software/lheasoft/help/barycorr.html>`_.

Spin ephemeris input
~~~~~~~~~~~~~~~~~~~~~

**Phase Folding** and **Phaseogram** accept a pasted spin solution for the
selected TDB event list. Open **Spin ephemeris**, paste up to 2,048 ASCII
characters and choose **Check ephemeris**. For example, an isolated
synthetic source observed with the DE440 ephemeris could use

.. code-block:: text

   UNITS TDB
   TIMEREF SOLARSYSTEM
   EPHEM DE440
   PEPOCH 58000.125000000000001
   F0 1.75
   F1 -4D-6
   F2 1.7e-10

PEPOCH is the absolute MJD of phase zero. The preview subtracts the source
MJDREF in decimal arithmetic and converts days to seconds. F0 is the
frequency in Hz. F1 and F2 are its first two derivatives in Hz/s and Hz/s².
Omitted derivatives default to zero. UNITS, TIMEREF and EPHEM must match
the observation. For the corrections above, use EPHEM ERFA-EPV00 and
TIMEREF SOLARSYSTEM before binary correction, or SOURCE after correction.

Only the listed fields are accepted, with one value per line. This is a
spin-only input. Do not truncate a timing model that depends on other terms,
such as glitches, variable propagation or an uncorrected orbit. Use an
external timing package for those models.

Check the preview and choose **Apply spin solution**. Search and manual
timing controls remain available. Changing the selected source or a timing
coefficient detaches the model. A change to binning keeps it attached.
Recorded results retain the submitted text and the evaluated coefficients.
Opening a phaseogram from a recorded fold carries both forward.

Spin derivatives and exposure
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

For nonzero derivatives, the instantaneous frequency must remain within
1e-12 to 1e6 Hz across the observation, including gaps. Each good interval
is split at phase-bin crossings. The calculation inverts the phase polynomial
to obtain elapsed seconds per bin. A conservative limit of four million
crossings applies across the trial grid. If you exceed it, reduce the number
of phase bins or trial frequencies, or select a shorter observation.

Observing window
----------------

Source GTIs define the exposure. Photons are accepted using half-open intervals
``[start, stop)``. GTI starts are included and stops are excluded. Exactly adjacent
intervals share no photons. Photons outside the declared window do not contribute
to any of the three products, and the source itself remains unchanged.

Exposure comes from the full GTIs, including the portions before the first and
after the last detected photon. Gaps are unobserved time. A phase bin with no
exposure has no measured count rate; it must not be interpreted as a zero-flux
measurement.

Phase folding
-------------

Choose the source, reference epoch, frequency, phase-bin count and a new output
name. The product retains the complete phase grid, raw counts and phase exposure
in seconds, together with the profile and its recorded error convention. Raw
counts and exposure-corrected quantities remain separate so that unequal exposure
cannot be mistaken for pulse structure.

The adapter uses the declared timing solution and observing window explicitly.
Upstream folding defaults that estimate exposure from detected photon extrema
are not the observing-window contract of this page. Warnings and effective
settings are retained beside the result.

Pulsed fraction by band
~~~~~~~~~~~~~~~~~~~~~~~

In **Phase Folding**, select the event list and fill the timing solution
and phase bins. Open **Pulsed fraction by band**. Choose energy in keV or
integer PI channels, then enter 2–65 increasing nonnegative edges. Each
band includes its lower edge and excludes its upper edge. Check the energy
calibration before interpreting a keV selection. An energy column
stored with physical units is converted to keV for selection. The
project keeps the original units. The selected axis, arrival times
and GTI edges must have no masked entries. Select complete measurements
before folding.

**Measure pulsed fractions** uses the current form, including spin
derivatives, independently of any older fold displayed on the page.
Each phase rate is the observed count divided by that phase bin's GTI
exposure. For each band the reported fraction is

.. math::

   (r_{\max} - r_{\min}) / (r_{\max} + r_{\min}).

This includes background. Noise and the number of phase bins influence
both extrema. An exposed phase bin with zero counts can give a fraction
of one. An empty band or missing phase exposure gives no estimate.

Only request upper bounds for independent Poisson photons with the timing
model, band edges and phase binning fixed in advance. Conditioned on each
band total, each phase count has a binomial marginal. The calculation
uses Clopper–Pearson intervals with tail probability
:math:`(1-C)/(2BN)` for confidence level :math:`C`, :math:`B` bands and
:math:`N` phase bins. Divide the two endpoints by phase exposure. Use the
largest upper and smallest lower endpoint in the same fraction formula.
The common band total cancels. This gives conservative simultaneous
upper bounds for the observed phase-bin modulation. The model excludes
dead time, correlated events, timing uncertainty and selection after
examining the observation. Declared clock quantization withholds bounds.

Choose a separate storage name to keep the energy or PI table. ECSV,
JSON and FITS also retain phase counts and exposure seconds as metadata.

Period search
-------------

Declare minimum and maximum frequencies and a frequency count. The result records
the complete actual trial grid. The search statistics are:

* **Epoch folding**: the recorded phase-profile statistic at each frequency,
  with its binning and exposure treatment.
* **Z squared n**: the unbinned event statistic using a declared harmonic count.
  Its trigonometric sums use the event phases directly rather than a binned
  approximation.
* **H-test** searches orders from one through the selected harmonic limit.
  At each frequency it maximizes ``Z²(m) - 4(m - 1)``. Orders indistinguishable
  at floating point precision use the lowest tied order. Candidate rows and
  the full ``selected_harmonics`` column record the order. The fixed-order
  chi-square reference is withheld. Conditional calibration repeats order
  selection at every frequency in every simulated observation.

The search retains every statistic and its candidate table. Selecting a
candidate fills the corresponding frequency, exact epoch and source identity in
the folding or phaseogram draft. The table retains its sampled-grid values.

For an unbinned search, **Refine strongest peak** fits the highest candidate
between the adjacent trials. The fit seeks a stationary point of the harmonic
power sum with negative curvature. It requires at least 50 selected photons,
an interior candidate and a grid step no larger than half a cycle over the
elapsed duration at the highest harmonic. Edge peaks and unresolved grids
retain their original candidate table. **Fold refined peak** transfers the
fitted frequency at full precision, including the original epoch and fixed
derivatives.

The approximate standard error treats arrivals as independent samples. It
measures the first-order change in the fitted frequency when the individual
photon weights change. It divides the sample standard deviation of each
photon's influence on the slope by the square root of the count and the
absolute local curvature. Zero or unresolved scatter yields no error estimate.
The estimate is conditional on the chosen peak. It omits competing aliases,
selection bias, clock uncertainty, source variability and other systematic
effects. Grid probabilities describe the original grid only.

Statistics and probabilities are different products. The result declares where
its probability model is available and the assumptions it requires. Unequal
phase exposure, a sparse profile or a non-Poisson variable source can invalidate
a simple white-noise interpretation. Unsupported inference stays unavailable;
it does not become a zero probability. A local probability at one prescribed
frequency does not establish significance after a frequency search. Oversampling
the grid does not make the grid points statistically independent.

A positive recorded EventList clock resolution also withholds this continuous-
phase probability reference: clock-quantized photons can accumulate at one phase
even under a homogeneous source. Descriptive statistics are still retained.
Where a supported linear tail probability underflows to zero, its finite natural
logarithm and an underflow warning preserve the numerical interpretation.

Acceleration and transient searches
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

In **Period Search**, choose an event list, trial-frequency bounds,
sample count and harmonic count. Open **Acceleration and transient searches**.
These searches use unbinned :math:`Z^2_n` at each trial, independent of the
other search method, spin derivatives, refinement and calibration controls.

* **Constant acceleration** evaluates a linear frequency drift over the
  selected GTIs. Enter the acceleration range in m/s² and 2–256 trials.
  At each frequency :math:`f` the derivative is :math:`-af/c`, with
  positive acceleration away from the observer. The reference epoch
  defaults to the first GTI start. This is a first-order Doppler model.
  Intrinsic spin evolution and orbital curvature can also cause apparent
  drift. **Fold acceleration candidate** transfers the strongest trial,
  its epoch, derivative and original event identity into Phase Folding.
* **Transient pulsations** divides each uninterrupted observing interval
  into complete windows of the chosen duration. The phase origin resets
  at each window start. Windows include their start and exclude their stop.
  Explorer computes each boundary from the original GTI start and the
  decimal duration, then rounds once to the time precision of the data.
  A window ending exactly at the GTI stop after rounding is complete.
  Partial tails are discarded. Windows with fewer than two photons remain
  in the grid with no statistic. Expand **Window times from MJDREF** to
  check the exact bounds of each numbered row.

Choose **Search pulsation grid**. The map shows the sampled statistic and
the strongest trial. Sparse counts, incomplete phase coverage and clock
quantization can produce misleading peaks. These searches give no calibrated
detection probability. Each grid is limited to 65,536 cells, 256 rows and
100 million photon–trial–harmonic evaluations. Use a storage name to export
the grid. ECSV, JSON and FITS include timing and window metadata.

Phase dispersion on a light curve
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

On **Period Search**, expand **Phase dispersion minimization** and select an
identified stored light curve. Choose an increasing positive frequency grid
at or below half the inverse bin width, with 2 to 8,192 frequencies and 2 to
256 phase bins. The calculation accepts up to one million samples and twenty
million sample-frequency pairs. It requires more observed samples than
phase bins and positive sample variance.

The reference is the centre of the first accepted light-curve bin. The
calculation skips incomplete bins and rejected fractional exposures. Apply
any required fractional exposure correction to raw counts first. Time gaps
stay on the original clock. This is an unweighted measurement using observed
counts and a common bin width.

The statistic θ divides the pooled within-phase sample variance by the sample
variance of the entire accepted series. With N observations and K occupied
phase bins, the within-phase residual sum of squares is divided by N − K.
An empty group consumes no degree of freedom. A singleton consumes one and
adds no residual scatter. Single-group trials are excluded from ranking.
Look for minima and inspect the occupied and singleton counts. A minimum
can result from sparse coverage or aliases. It carries no detection
probability. Give the result a name for full grid export through General I/O.

Calibrating a prespecified search
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Select **Conditional Poisson** under **Search-wide calibration** when the
frequency grid, statistic, spin derivatives, selection and observing intervals
were specified independently of the photons under test. Choose 99 to 4,095
simulations and an integer PCG64 seed. This option starts off and a new
handoff from a Fourier peak turns it off. A search centred on an interesting
peak in the same data involves additional trials outside this grid.

The null assumes continuous homogeneous Poisson arrivals. Each simulation
holds the selected photon count fixed, samples times uniformly over the union
of the GTIs in live seconds and uses that same realization at every trial.
The reported probability compares the observed grid maximum with the simulated
maxima. With ``k`` simulations matching or exceeding the observed maximum and
``m`` simulations in total, the estimate is ``(k + 1) / (m + 1)``. Ties count
towards the tail. With 99 simulations the smallest reportable probability is
0.01. More simulations improve resolution. This estimate concerns the entire
declared grid. Individual candidate probabilities remain local.

A positive declared time resolution prevents this continuous calibration.
Check timing metadata even if the resolution is missing. This null cannot
model red noise, dead time, variable background or time windows derived from
the same count fluctuations. The budget permits up to 100,000 simulated
frequency evaluations and 100 million event-frequency-harmonic evaluations.
The saved product and full scientific export retain the seed, all simulated
maxima, exceedance count and probability. Reopening checks these values
without generating new realizations.

Phaseogram
----------

A phaseogram displays phase against time at one frequency and epoch. Its
scientific product retains the full count matrix, phase and time-bin edges,
exposure and masks. Time bins use the declared observing window, including gaps
and photon-free tails. The integrated profile and the time-resolved matrix share
the same timing solution and accepted photon set.

Displayed heatmaps are bounded numerical projections where necessary. The
recorded full shape and display shape distinguish a visual summary from the full
scientific matrix, which remains available for projects and exports. Display
choices do not change the underlying counts or exposure.

Pulse arrival times
~~~~~~~~~~~~~~~~~~~

Select **Measure pulse arrival times** to measure the phase of the first
Fourier harmonic of each row's exposure-corrected rates. This convention
locates the sinusoidal maximum, which can differ from the highest profile
bin or the fiducial phase of a timing template. The reported cycle is the
one closest in phase to the row centre. The calculation inverts the spin
polynomial for that cycle. Times in the table are offsets from the recorded
reference epoch in seconds on the input clock.

The phase error propagates independent Poisson count variances through the
argument of the complex first harmonic. Dividing by the instantaneous
frequency gives the timing error. No measurement is reported for interrupted
exposure, incomplete phase coverage, fewer than 50 events, an unresolved
error or a nearest cycle outside the row. The first-harmonic magnitude must
reach three times the square root of the summed rate variances. This is a
quality screen. It does not establish a detection probability.

The full export includes masked ``toa_time_offset``, ``toa_time_error``,
``toa_phase``, ``toa_phase_error`` and ``toa_cycle`` columns and a reason
for each withheld measurement in the product metadata. The errors exclude
clock and binning systematics, pulse shape evolution and uncertainty in
the spin model. These offsets are unsuitable for absolute timing without
independent clock, orbital and barycentric checks.

Jobs, projects and exports
----------------------------

Searches and other bounded calculations can run in cancellable analysis workers.
Admission checks event, grid, harmonic, exposure and storage costs before the
work starts. A failed or cancelled run retains the previous successful result,
its submitted settings and warnings. A late response cannot replace a result
after source replacement, backend restart or project restoration.

Saving a project preserves full numerical products and different unfinished
drafts. Fresh reopening restores the saved views without scientific POST
requests or new analysis jobs. Deterministic validation checks scientific
relations, provenance and view consistency, including arithmetic checks against
the frozen inputs. Reopening is not a new independent observation or a new
statistical calibration.

ECSV, JSON and FITS exports retain complete phase profiles, frequency grids or
multidimensional phaseograms with timing and lineage metadata. The renderer's
preview limit is not an export limit. Historical results whose live parent is
unavailable keep their historical identity and remain explicit about their
authority for further calculations.

Scientific validation and limits
----------------------------------

Regression tests use independent phase histograms, Fourier sums and GTI-exposure
integration on measured RXTE and NuSTAR photons. Conditional calibration tests
independently reproduce the ideal Poisson draws using the measured event count
and GTIs. Tests cover boundaries, empty bins, sparse and gapped observations,
large clock values, epoch translations and complete project/export round trips.
The Simulator's damped stochastic oscillator does not produce an exact coherent
pulsar phase model.

These products describe the declared timing solution on the recorded
input and observing window. Instrumental dead time, background variability,
binary motion and uncertain timing corrections require their own scientific
models. Search-grid extent and resource budgets are finite and recorded.

Relevant upstream sources are the
`Stingray pulse kernels
<https://docs.stingray.science/en/stable/_modules/stingray/pulse/pulsar.html>`_,
`search and phaseogram implementations
<https://docs.stingray.science/en/stable/_modules/stingray/pulse/search.html>`_
and `probability functions
<https://docs.stingray.science/en/stable/_modules/stingray/stats.html>`_.

Worked example — local NuSTAR timing
------------------------------------

This example follows the methods in
`Stingray's pulsar search guide
<https://docs.stingray.science/en/stable/notebooks/Pulsar/Pulsar%20search%20with%20epoch%20folding%20and%20Z%20squared.html>`_
using the genuine 4U 0142+61 magnetar observation 30001023002 from 27 March
2014. The published period of approximately 8.689158 s in
`the 2015 NuSTAR analysis
<https://doi.org/10.1088/0004-637X/808/1/32>`_
provides a reference around which to search. The published period used
barycentric correction. In this example the cleaned archive events still
have TIMESYS=TT, TIMEREF=LOCAL and CLOCKAPP=False. Retain the local clock
for reproducing the numbers below. Use appropriate mission clock and
barycentric corrections before physical comparison with a timing solution.

Download the cleaned
`FPMA event file
<https://heasarc.gsfc.nasa.gov/FTP/nustar/data/obs/00/3/30001023002/event_cl/nu30001023002A01_cl.evt.gz>`_
and, optionally, the corresponding
`FPMB event file
<https://heasarc.gsfc.nasa.gov/FTP/nustar/data/obs/00/3/30001023002/event_cl/nu30001023002B01_cl.evt.gz>`_.
See the `NuSTAR archive guide
<https://heasarc.gsfc.nasa.gov/docs/nustar/nustar_archive.html>`_
for the original observation products.
The checked compressed archive files have the following SHA256 digests.

.. code-block:: text

   FPMA 16bb367ef24254782b87a1995da1d217be49ad0726f29d54d411467f9948c80a
   FPMB 1ce9a7e73f9f7a322cef97ebd8957f60578a9382a28d0aff97a56717b0f70496

Prepare a source-selected event FITS outside Explorer. Use a circular
60-arcsec source region centred at the actual sky WCS reference pixel
(500.5, 500.5), with 2.45810736 arcsec per pixel, and retain events in the
diagnostic energy band 3 ≤ E < 79 keV using Stingray's NuSTAR PI-bin centres
``E = 1.62 + 0.04 * PI`` keV. Retain the original GTIs and clock metadata.
For official science reduction and instrument-specific corrections, refer to
`the NuSTAR analysis guide
<https://heasarc.gsfc.nasa.gov/docs/nustar/analysis/>`_ and
`nuproducts documentation
<https://heasarc.gsfc.nasa.gov/docs/software/lheasoft/help/nuproducts.html>`_.

The following Astropy extraction reproduces the precise local timing
qualification selection. It creates a new file without overwriting the
original and does not apply livetime, clock or barycentric corrections.

.. code-block:: python

   import numpy as np
   from astropy.io import fits

   with fits.open("nu30001023002A01_cl.evt.gz", checksum=True) as hdus:
       table = hdus["EVENTS"]
       rows = table.data
       radius = 60 / (abs(table.header["TCDLT38"]) * 3600)
       on_source = ((rows["X"] - 500.5)**2
                    + (rows["Y"] - 500.5)**2 <= radius**2)
       energy = 1.62 + 0.04 * rows["PI"]
       live = np.zeros(len(rows), dtype=bool)
       for start, stop in zip(hdus["GTI"].data["START"],
                              hdus["GTI"].data["STOP"], strict=True):
           live |= (rows["TIME"] >= start) & (rows["TIME"] < stop)
       keep = on_source & (energy >= 3) & (energy < 79) & live
       table.data = rows[keep]
       table.header.add_history("60 arcsec at SKY (500.5,500.5); 3<=E<79 keV")
       hdus.writeto("nu30001023002A_source.evt", checksum=True)

The selected FPMA file has 12,637 photons in the original 153 GTIs.
The same selection on FPMB yields 11,958 photons in 153 GTIs.
Their GTI exposures are approximately 26,140.2732 and 26,134.2732 s,
respectively, distinct from the shorter instrument livetimes.

1. Load the selected event FITS using **Data Ingestion**, then open
   **Pulsar → Period Search**. Check the warnings about the local time
   reference and TT scale.
2. Select **Z squared n**, two harmonics, 32 phase bins and
   **Refine strongest peak**. Set reference epoch to ``133623621`` seconds
   relative to the file's MJDREF (55197.00076601852). Set the frequency
   range to 0.11502594963976945–0.11514594963976945 Hz, with 121 trials.
   Leave both spin derivatives at zero and conditional calibration disabled.
3. Run the search. FPMA's strongest sampled peak is approximately
   0.11507894963976945 Hz with Z²₂ = 102.1829642449. Refinement gives
   about 0.11507928297405265 Hz with conditional error 8.15107e-7 Hz.
   FPMB gives 0.11507994963976945 Hz, Z²₂ = 98.2692613495 and refined
   0.11507998263748655 Hz with conditional error 1.19335e-6 Hz.
   The observed GTIs yield nonuniform phase exposure. Neither a local
   chi-square probability nor a calibrated global probability is reported
   for this search.
4. Transfer the refined frequency to **Phase Folding** with the same
   reference epoch and 32 phase bins. Retain the count and exposure
   profiles separately. Transfer the timing solution to **Phaseogram**,
   using 20 time bins and 32 phase bins. The summed matrix must reproduce
   the count profile, and its exposure must sum to the same phase exposure.

The regression reference uses Stingray 2.3.2 and evaluates the unbinned
``z_n_events(pulse_phase(times - epoch, frequency), 2)`` at every trial.
The guide's accelerated ``z_n_search`` bins phases and therefore may
return slightly different peak statistics even when the peak trial is
the same. An independent integration of phase-bin intersections with the
recorded GTIs checks the exposures. Refined frequency uncertainties are
conditional local estimates and exclude the uncorrected satellite
clock, instrument deadtime and search selection.
