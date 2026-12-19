Scientific conventions
======================

These rules apply to every calculation. They exist so that a result means what
its label says.

Times and references
--------------------

* Analyses of two inputs require the same finite MJD reference and compatible
  time-system, time-reference and ephemeris metadata. Metadata known for only
  one input is refused. Metadata unknown for both is allowed, but does not
  establish a verified common time reference. Align different origins or time
  scales explicitly before the analysis.
* Paired Fourier analyses bin both inputs from a common origin, with a bin
  width compatible with both instruments' known time resolutions. The returned
  effective settings describe what was calculated, including any rounding of
  the segment length.

Good time intervals
-------------------

* Event List and Data Ingestion show the elapsed-time rate over the span
  between the earliest and latest photons. The good-time rate counts only
  photons inside ordered, nonoverlapping stored intervals, divided by their
  combined duration. Each interval includes its start and excludes its stop.
  Two adjacent intervals therefore count a boundary photon exactly once.
  A missing interval table does not establish exposure. A rate is undefined
  when its time span is zero, even if several photons share a timestamp.
* GTI selections on a light curve are intersected with its own exposure, and
  only complete bins on the original grid are kept. Gaps are excluded from the
  stored product and from the mean rate. For an exactly representable
  grid, even a one-step change in a GTI boundary can exclude a bin.
  For other grids, the allowance for roundoff must be smaller than
  0.1% of a bin. Short intervals without an eligible bin stay in the
  selection record. Explorer skips these intervals when calling
  Stingray's compiled mask, which can otherwise skip later samples if
  it encounters multiple intervals between consecutive bin centres.
  This also affects excess variance measured in energy bands.
* A masked count is a missing measurement. Its underlying numerical
  value cannot establish a photon count. If a light curve contains
  masked counts, use **Trim** to select a complete interval before
  computing a spectrum or rebinning. For masked time values, GTI
  boundaries or exposure flags, first check the original observation.
* **Power Spectrum** uses one continuous run of complete, accepted bins.
  Selecting a shorter GTI trims the input before the FFT. For missing
  samples or multiple runs, choose **Avg Power Spectrum** to start a new
  segment grid at each run, or use the GTI periodogram on a stored curve.
  Use **Correct exposure** first for partial bins. Check the propagated
  errors and noise model before interpreting the powers.
* Correlation and bispectrum need one continuous interval. Exactly adjacent
  intervals count as continuous; any positive gap is refused. Use GTI
  Functionality to choose a continuous interval before analyzing a gapped
  observation. Bispectrum bins start at the GTI boundary, exclude photons
  outside that exposure, and discard an incomplete final bin. With
  :math:`N` complete bins, choose an integer maximum lag :math:`L < N`.
  For measured triples at every pair of lags, use :math:`2L < N`.
  Otherwise some pairs have no overlapping samples and contribute zero
  to the transform. Those zeros do not establish an absence of coupling.
  Explorer uses Stingray's cumulant frequency labels from
  :math:`-1/(2\Delta t)` to :math:`1/(2\Delta t)` inclusive.
  Their spacing is :math:`1/(2L\Delta t)`, which differs from the
  ordinary DFT spacing :math:`1/((2L+1)\Delta t)` of the same matrix.
  A positive cross-correlation shift means the first list lags the second.
  Stingray selects the first maximum. Explorer shows a shift only if the
  correlation is finite and one lag has a numerically distinct maximum.
  To allow for rounding in the sums and normalization, Explorer treats
  peaks within :math:`8\epsilon \lceil\log_2 N\rceil \max |C|` of the
  highest value as unresolved. Here :math:`N` counts lag samples,
  :math:`C` is the correlation and :math:`\epsilon` is the double
  precision machine epsilon. The result keeps the full lag axis, values
  and a warning. This tolerance concerns numerical resolution only.
  A unique peak alone does not establish a significant delay.
* The model dead-time correction derives its detected rate from the photons
  and exposure in the segments that actually contributed to the power
  spectrum. Photons outside GTIs, short GTIs, and incomplete segment tails do
  not contribute to that rate.

Weighted event light curves
---------------------------

The first selected good-time interval anchors the bin grid. A photon on
the left edge contributes to that bin. A photon on the right edge belongs
to the next bin only if that bin is fully observed. Incomplete bins are
discarded, gaps stay empty and fully observed bins without photons have
zero weight and zero estimated error.

Each bin stores the sum of the photon weights. For independent Poisson
arrivals and fixed weights, its estimated variance is the sum of the
squared weights. The app supplies the square root as a standard error and
uses the Gaussian error interface. It does not propagate uncertainty in
the weights. Signed weights can produce negative counts, so avoid methods
that require ordinary Poisson counts. With unit weights the sums reduce
to photon counts on the same grid.

Light curve corrections
-----------------------

For a measured count N and fixed exposure fraction f, the corrected
count is N/f. Its measurement variance is N/f² for Poisson data or
(σ/f)² for a supplied standard error σ. FITS rate errors are converted
to count errors using the bin duration. The reader retains the original
fractions as ``input_frac_exp`` so corrections apply only once. The original
grid can include zero placeholders for rejected FITS samples. The
``exposure_accepted`` flags distinguish them from measured zero counts.
Use **Correct exposure** to produce a curve with explicit gaps before
analyzing individual runs. When rebinning, a flagged input invalidates
the entire affected output bin. The new live fraction is the average
over that bin. Error propagation uses each input fraction separately.
Background and fitted baseline counts follow the same rebinning grid
as the measurements.

Fractional rebin factors split a bin in proportion to its overlap with
each output interval. Explorer uses floating-point counts for this
calculation. Stingray 2.3.2 can truncate the shares when given integers.
The output uses propagated Gaussian errors, with each input error
multiplied by its overlap fraction before summing in quadrature.
Adjacent bins can share photons. The error bars do not include that
covariance. Use whole-bin factors for independent Poisson measurements.

For an independent background B with scale a, the net count is S − aB
and its variance is Var(S) + a² Var(B). The stored-column option uses
``bg_counts`` and ``bg_ratio`` with Poisson background noise and the same
live exposure as the source. Negative net counts are retained. The export
includes ``background_estimate`` and ``background_error`` in count units.

When grouping whole bins, Explorer adds the stored background counts.
Missing measurements mask the affected sum. A single scale cannot
describe different area ratios or different exposure corrections in a
group, so Explorer masks that ratio. Fractional grouping splits photon
counts across bins and masks the raw background columns. Subtract the
background before rebinning in these cases. The subtracted estimate
and its propagated uncertainty follow the same weights as the net counts.

Baseline fitting starts with equal weights and penalizes squared second
differences. At each iteration, bins above the fit get weight p and
bins below it get weight 1 − p, where p is **Asymmetry**. Each run has
its own fit. The export includes ``baseline_counts``. Reported residual
errors include input measurement uncertainty only. They exclude fit
uncertainty and the correlations induced by detrending.

Light curve segment variability
-------------------------------

Consecutive groups restart at gaps. The calculation drops incomplete
tails and bins crossing GTI edges, and refuses retained bins with partial
exposure. All measurements use count rates in counts per second.

The sample rms is the square root of the sample variance (divisor N − 1).
For Poisson counts the noise variance is the mean count variance per bin
(see the exposure correction above) divided by the squared bin duration. For Gaussian errors it is the mean squared
supplied rate uncertainty. The standard error on the mean rate is
``sqrt(noise variance / N)``. It describes independent measurement
errors only.

Excess variance is the sample variance minus the noise variance. Its
square root gives intrinsic rms. Fractional variability divides that rms
by the mean rate. Negative excess variance stays signed and its rms is
undefined. A nonpositive mean also makes fractional variability undefined.
Background and detector dead time require separate treatment.

Energy-resolved excess variance
-------------------------------

**Excess Variance Spectrum** uses Stingray's ``excess_variance`` on the
observed counts per bin for each energy band. With normalization
``none``, it subtracts the mean squared count uncertainty from the
variance of the counts (divisor N). The result and its uncertainty
are in counts squared. The count uncertainties are the symmetric
half-widths of the Poisson confidence intervals used by Stingray.

A negative estimate means the measured scatter is below the estimated
noise level. Its sign is retained. The propagated uncertainty can be
undefined because Stingray uses the fractional rms in its calculation.
A blank uncertainty is not a measurement of zero. With ``fvar``, the
quantity plotted is the intrinsic rms divided by the mean count per bin.
This ratio is dimensionless and is undefined for negative excess
variance or zero mean.

Photon selections
-----------------

Energy and PI ranges are half-open, ``[lo, hi)``, so adjacent bands never share
a photon. The selection and the event counts before and after it are stored in
the result's record. See :doc:`data`.

Energy-resolved analyses sort times and every aligned photon attribute on a
detached analysis copy. Reordering the same photons cannot change a spectrum,
and the order and values in the loaded event list remain unchanged.

Bayesian blocks on photon counts
--------------------------------

On **Light Curve**, generate or view a stored Poisson curve. Expand
**Bayesian blocks** and choose a positive penalty per block. A larger
penalty favors fewer changes. The default of 4 is an exploratory choice.
It does not specify a false alarm probability.

The fit uses the
`Astropy Events fitness <https://docs.astropy.org/en/stable/api/astropy.stats.Events.html>`_
for binned Poisson counts. For each candidate block, sum the observed
photons N and the exposure T. The score is N ln(N/T) less the penalty,
with zero log term for N = 0. Dynamic programming maximizes the total
score within each continuous run. The time grid retains the full width
of the first and last bins. Directly passing bin centres to Astropy's
``bayesian_blocks`` instead places the outer boundaries at those centres.
This changes the exposure and can change the best partition.

Only complete bins within GTIs contribute. Missing bins, rejected bins
and zero exposure separate runs. Measured zero counts remain in the fit.
For raw fractional exposures, T includes only the observed portion of
each bin. For previously scaled counts the original exposure is used
to recover integer photon counts before fitting. Weighted events and
Gaussian measurement errors are unsupported.

Use at most 100,000 input bins and 20 million candidate intervals in
total, counting n(n+1)/2 for each run of n bins. One continuous run
can contain at most 6,324 bins. Trim or rebin longer observations.
Name the table to retain counts, exposure, rates and central 68.27%
Garwood limits in General I/O. Limits assume fixed boundaries and
exclude the uncertainty of choosing change points. Block edges are
seconds relative to the first retained bin centre, recorded as
``origin`` in mission seconds. Original bin indices start at zero
and the stop index is exclusive.

Bayesian excess variance
------------------------

In **QuickLook → Light Curve**, select a stored curve and expand
**Bayesian excess variance**. The result estimates the intrinsic
standard deviation of the log₁₀ source rate in dex. The displayed
interval spans the 10th to 90th posterior percentiles. A lower
percentile above zero alone cannot establish variability because the
prior excludes zero. Name the result to export the scatter grid and
dimensionless cumulative probabilities from General I/O.

The `Stingray Bexvar tutorial <https://docs.stingray.science/en/stable/notebooks/Bexvar/Bexvar%20tutorial.html>`_
describes the independent log-normal rates and Poisson measurements.
Time ordering and gaps do not enter the fit. Use integer photon counts
in complete bins inside GTIs. Rejected bins and exposures at or below
10% are excluded. Recorded exposure scaling is undone once. The time
origin is the first retained bin centre in mission seconds.

When available, supply both background counts and source-to-background
area ratios per bin. Without those columns, Stingray assumes zero
measured background counts and equal extraction areas. The model still
integrates over background uncertainty. A posterior near a prior
boundary or with no detected photons needs particular caution.

Explorer uses Stingray's rate grid at density 100 and its background
marginalization. The mean log₁₀ rate has a uniform prior over the grid
range. The log₁₀ of the scatter in dex has a uniform prior from −2 to 2.
Stingray's public function uses UltraNest to draw posterior samples.
Explorer integrates the same likelihood deterministically by the
trapezoid rule with 257 log-scatter nodes and twice the number of rate
points plus one mean node. It rejects fits if halving either resolution
changes the cumulative probability by more than 0.005 at shared nodes.

Use at most 100,000 input bins, 96 distinct combinations of counts,
background, area ratio and exposure, and 512 rate points. The product
of these combinations, rate points, mean nodes and scatter nodes must
stay within two billion. Trim the observation if the fit exceeds a
limit. Rebinning changes the timescale of the measured scatter.

Harmonic waveform
-----------------

In **QuickLook → Light Curve**, view a stored curve and expand
**Harmonic waveform**. Choose the fundamental Fourier bin *k* and
8 to 512 phase samples. With *N* completely exposed, equally spaced
bins of duration *dt*, the frequencies are *k* and *2k* divided by
the duration *N dt*. Both must be strictly below Nyquist. Select a
continuous interval of 5 to 100,000 bins with integer Poisson counts.
Gaps, partial bins and harmonics with unresolved phase prevent reconstruction.

The panel reconstructs the mean and two measured Fourier components.
Phase increases from zero at the first bin centre. For a forward DFT
coefficient *C*, fractional rms is √2 times its magnitude divided by the total counts,
and the reported Fourier phase is the argument of *C*. The phase
difference is (φ₂/2 − φ₁) modulo π. Stingray's ``spectroscopy.waveform``
subtracts the Fourier phase, so Explorer evaluates it at the negative
of the displayed angle to follow increasing time.

At phase θ, each count in zero-based time bin *j* contributes
(1 + 2 cos α + 2 cos 2α) / (*N dt*) to the rate, where
α = θ − 2π *k j* / *N*. The pointwise variance sums the measured
counts times the squared weights. This includes covariance between
the mean and both harmonics. The reconstructed points are correlated.
Negative rates can arise from truncating the Fourier series and are
retained. These amplitudes include counting noise. They cannot establish
a QPO detection or constrain uncertainty in a fitted frequency.

Name the result to export phase in radians, count rate and its Poisson
error in counts per second. Use ECSV to keep the phase convention,
source identity, sampling and harmonic measurements with the table.

GTI-corrected periodograms
---------------------------

Use a regular grid of nonnegative Poisson counts. The first and last
fully observed bins define the span. At least three accepted bins and
a positive mean are required. The method rejects irregular sampling,
partial exposures and exposure-scaled counts. Use Lomb–Scargle for
uneven sample times.

Let *N* be the grid length, *f* the fraction of complete observed bins
and *m* the mean count in those bins. Fill internal missing bins with
*m*. Divide both the requested Stingray periodogram and its approximate
single-spectrum errors by *f*. In Leahy normalization this gives twice
the squared Fourier amplitude divided by the observed photon count.
The input light curve stays unchanged.

The visibility curve contains *m/f* in observed bins and zero elsewhere.
Flag frequencies where its Leahy power exceeds −2 ln Φ(−σ), where Φ
is the standard normal cumulative distribution. The exported
``retained`` column is false for flagged bins. This threshold diagnoses
the sampling window. It does not measure source detection significance.
Gaps can correlate nearby powers and change recovered amplitudes even
at retained frequencies.

To inspect leakage, enter an optional **Probe frequency** strictly between
zero and the Nyquist frequency. The calculation projects a unit complex
sinusoid sampled at the bin centers onto the positive Fourier frequencies.
It subtracts the mean over the observed bins and fills missing residuals
with zero. The squared magnitude divided by the squared number of observed
bins gives ``sampled_response``. The same calculation with all bins present
gives ``continuous_response``. Both are dimensionless. They describe the
response to an ideal sampled tone without finite integration attenuation.
They neither adjust the measured powers nor remove the effects of gaps.

Multitaper spectra
------------------

On **Power Spectrum**, choose a stored light curve and a normalization.
Expand **Multitaper spectrum**. Use one continuous interval of 16 to
65,536 evenly spaced, fully exposed Poisson bins. Trim the curve before
analysis if it includes gaps. No gap filling or exposure rescaling occurs.

The panel follows the
`Stingray multitaper example <https://docs.stingray.science/en/stable/notebooks/Multitaper/multitaper_example.html>`_.
For a reproducible mission example load ``xte_gx_test.evt.gz`` as OGIP,
bin at 0.125 s, select absolute normalization, use NW 4 and enable
adaptive weights. The 792 bins give 395 frequencies and seven tapers
with Stingray 2.3.2. The example uses the measured RXTE observation in
place of the notebook's generated time series.

NW is the time-bandwidth product. The smoothing half-width is NW
divided by the duration in seconds. Larger values reduce scatter but
can merge close peaks. Stingray removes the mean, uses periodic discrete
prolate spheroidal sequences with concentration above 90 percent and
combines their powers with fixed or adaptive weights. Version 2.3.2
omits the first and last real FFT bins even for odd input lengths.
Its one-sided combination includes a factor of two before standard
power normalization. Avoid subtracting the usual Leahy level of two
or applying ordinary periodogram significance calculations.

Specify a name to retain the result for projects and General I/O.
At **Multitaper rebin factor** 1, the exported ``power_err`` is
Stingray's single-spectrum error field, equal to power in 2.3.2.
The lower plot displays ``log_power_variance``, the dimensionless
leave-one-taper-out variance of natural log power.

A larger integer factor averages consecutive frequencies and powers in
complete groups. For example, 7 yields 56 groups of width 7/99 Hz for
the RXTE curve. The final three frequencies are omitted. The taper
half-width stays at 4/99 Hz. Stingray combines power errors in quadrature
and divides by the group size. The lower plot now shows the mean of the
original jackknife variances. Treat both as descriptive statistics.
Nearby tapered powers can be correlated and the mean variance does
not measure uncertainty in the grouped log power.

Stingray 2.3.2 can gain or lose an entire group when a bin boundary
rounds across the end of the grid. If the count differs from the number
of complete groups, Explorer repeats ``Multitaper.rebin`` in units of
the original Fourier spacing and converts the centres back to Hz. A
warning and the saved ``rebin_grid`` field identify this correction.
The provenance also records the native and grouped spacings, the factor
and the number of omitted frequencies.

Lomb–Scargle conventions
-------------------------

For each requested frequency, fit a constant, cosine and sine by
least squares at the observed time centres. Times are offset by the
first retained centre before fitting. With Gaussian weighting, divide
each residual by its supplied standard error. The standard power is
``1 - RSS(f) / RSS(constant)``, where RSS is the sum of squared residuals
using the same weighting for both models. It is dimensionless. It does
not use a Fourier noise level or give the probability of a detection.

The input must have a fixed positive bin width, finite values and at
least four nonoverlapping bins in increasing order. When there are GTIs,
only complete bins within them enter the fit. Gaps remain on the time
axis. Partial exposure, constant observations and degenerate fits are
refused. The binned-data search is restricted to frequencies strictly
below ``1 / (2 dt)``. This conservative application limit uses
the bin width. Irregular sampling has no single universal Nyquist limit. At most 8,192 frequencies
and 20 million sample-frequency pairs are evaluated per run.

Dynamical cross spectra and timing across instruments
-----------------------------------------------------

Use aligned Poisson light curves with the same bin width and time
reference. For different instruments, verify the absolute clock calibration,
reference frames, ephemeris and barycentric corrections before interpreting
a lag. The app checks recorded clock metadata and sample alignment.
It cannot establish the accuracy of instrument clocks or correct an
unknown delay. Use the light-curve epoch and shift operations for known
offsets and record the reason for the adjustment.

The map uses complete common segments within uninterrupted observing
runs. It excludes incomplete tails and segments with an empty channel.
Each row of the exported table identifies a segment centre and a positive
Fourier frequency below Nyquist. The complex product is the conjugate
of the first amplitude times the second. All retained segments use the
same mean counts for normalization. Average complex components before
taking the phase. Each cell has only one Fourier estimate.

Cross normalization and cospectral probabilities
-------------------------------------------------

Cross normalization scales the complex powers and both error components
by the same positive factor. Use the geometric mean of the two channels'
mean counts per segment in the normalization formulas below. A conversion
keeps the original frequency bins and their weights.

For a linear rebin, real and imaginary standard errors propagate
separately. For each component, multiply each error by its fractional
overlap with the output bin, combine the weighted errors in quadrature
and divide by the sum of the weights. This assumes independent input
bins. Adjacent fractional groups share inputs, so their errors are
correlated. The table contains marginal component uncertainties only.

Stingray 2.3.2 stores both errors in one complex number. Its linear
rebin squares that complex number, mixing the components. Explorer
uses the real-valued propagation rule for each component and records
``component_quadrature`` in the rebin parameters. The complex powers
themselves still come from Stingray. Use the original measurement to
repeat a rebin if an older result lacks this convention.

The cospectrum is the real part of the cross spectrum. Under the independent
white-noise Fourier model, each Leahy cospectral ordinate for one segment
has a unit-scale Laplace distribution. For an average of ``m`` independent
segments, the null is the difference of two independent unit-scale gamma
variables of shape ``m``, divided by ``m``. The app evaluates the upper tail
in log space and reports log base ten probabilities. The Bonferroni
probability is the smaller of one and the local probability multiplied by
the number of tested bins. The correction covers only this spectrum.

Shared photons, dead time, intrinsic red noise and nonstationary rates can
invalidate the null. Check the count statistics and channel independence
before interpreting any peak. The test requires the original Fourier grid,
up to 65,536 bins, 8,192 segments and 20 million bin-segment pairs.

Complex covariance
------------------

The reference is the second input. For each bin of width ``df``, use
absolute rms normalization for the cross spectrum ``C`` and the reference
power density ``P2``. Multiply ``C`` by ``sqrt(df / (P2 - N2))`` to obtain
the complex covariance in counts per second. The phase follows the stored
product of the conjugate of the first Fourier amplitude and the second.
The default noise density ``N2`` is twice the reference count rate.
Check for shared photons, background corrections and dead time.
A measured reference noise density can be supplied explicitly.

The error bars scale the real and imaginary cross-power errors separately.
They condition on the measured reference power and the chosen noise level.
They omit the uncertainty of the denominator and its correlation with
the numerator. A nonpositive reference excess leaves a gap in both
components. At least one defined bin is required. The table supports up
to 65,536 frequency bins, including linear and logarithmic groups.

Averaging several observations
------------------------------

The pooled average starts a new segment grid at every observation and
every gap. Only complete bins within good times contribute. No segment
extends across an observation boundary, even when the observations touch.
The calculation rejects overlapping Fourier windows, partial exposure,
negative counts and Gaussian errors. It discards incomplete tails and
segments containing no photons. Excluding empty segments can bias sparse
observations. Check the recorded counts of discarded segments.

For each positive Fourier frequency below Nyquist, average the squared
Fourier amplitudes with equal weight per retained segment. Longer
observations therefore contribute more segments. With mean total counts
``C`` per segment and segment duration ``T``, multiply the average by
``2 / C`` for Leahy, ``2 T / C²`` for fractional rms or ``2 / T`` for
absolute rms. Unnormalized powers use a factor of one. The standard
error estimate is the power divided by the square root of the number
of segments. Verify comparable rates, variability and energy selection
before interpreting this common-mean spectrum.

Power-spectrum binning and limits
---------------------------------

A whole-number linear rebin combines complete groups of consecutive
Fourier bins. An incomplete final group is omitted. When rounding the
frequency spacing in Hz changes the number of complete groups, Explorer
repeats the Stingray rebin in units of the original bin spacing, restores
the frequencies in Hz and records a warning. This also keeps both auto
spectra aligned with a rebinned cross spectrum. Saved results retain
their original grids.

Integrated power uses each frequency bin's effective width. Logarithmic
rebinning keeps the original frequency spacing in Stingray's ``df`` and the
per-bin rebin factors in ``k``. The effective widths are ``df * k``.
Power Spectrum and Averaged Power Spectrum label these bins as variable
even after a normalization change. Use the original uniformly spaced
spectrum to start a pulsar search around a peak. Bins that
partly overlap the selected band contribute only their overlapping widths.
The separate fractional-rms estimate follows Stingray's ``compute_rms``:
it uses whole bins whose centers lie within the band. Its square can differ
from clipped integrated fractional power when the band edges cut through bins.

The modulation upper limit requires the original Fourier frequency bins.
Averaging over time segments remains supported, but frequency-rebinned
spectra are refused: averaging neighboring frequency bins dilutes a narrow
sinusoid differently from averaging time segments. Use the original single or
averaged power spectrum for this limit. Renormalizing it does not change its
frequency bins.

Further rebinning of a logarithmically binned spectrum is refused because the
supported Stingray releases do not reliably preserve its bin widths and
averaging metadata. Start again from the original spectrum. Saved numerical
results are preserved; unsupported historical rebin chains are refused for
new toolkit calculations rather than silently repaired.

Scientific warnings
-------------------

Light curves retain warnings from construction and rebinning with their
calculation record, including instrument-clock adjustments to the requested
bin width. These warnings survive project saving and reopening and exports
that retain metadata. The light-curve and power-spectrum pages show recorded
warnings beside the result. Pending or failed reruns retain the previous
result's warnings; a new successful calculation supplies its own warnings.

Power colours
-------------

Power colours use noise-subtracted, integrated fractional variances, with
PC1 = C/A and PC2 = B/D as defined by
`Heil, Uttley & Klein-Wolt (2015) <https://arxiv.org/abs/1405.2024>`_, and
errors propagated in quadrature.

* The calculation assumes ideal Poisson counting noise. It does not model
  detector dead time or background.
* Both ratios and the hue require positive variances at least three
  propagated standard errors above zero in **all four bands**. If any band
  fails, the segment keeps its variance estimates and reports null ratios
  and hue. Segments with fewer than two photons retain their time positions
  with null variances and do not enter the common mean rate.
* These are exploratory per-segment estimates, with approximate errors for
  sparsely sampled bands. Do not read them directly as source states.

Stingray's own ``power_color`` returns the inverse ratio A/C and adds relative
errors linearly, so the application performs this small calculation itself.

Each segment with valid colours also gets a hue, plotted against the total
fractional rms on a hue-rms diagram next to the colour diagram:

* The hue is Stingray's ``hue_from_power_color``: the clockwise angle of
  (log PC1, log PC2) about the paper's centre (4.51920, 0.453724), measured
  from the upper-left diagonal and reported in degrees from 0 to 360. That
  centre is defined for PC1 = C/A and PC2 = B/D, the colours used here. The
  function is the same in every supported Stingray release.
* Stingray gives no hue error. The application propagates the same
  periodogram errors through the logarithms and the angle, including bins that
  two bands share. Near the centre this linear error is unreliable, and hue
  errors above 30 degrees produce a warning.
* The total rms is the square root of the summed band variances. With the
  default contiguous bands this is the paper's 0.0039-16 Hz rms; bands that
  leave gaps produce a warning. It is null unless the summed variance is
  positive.
* Results saved before this addition have no hue; the page reports it as
  unavailable rather than recomputing it.

Colour-colour and hardness-intensity diagrams
---------------------------------------------

The **Colour Diagrams** page counts photons in half-open bands, [low, high),
in keV or PI channels, in each segment, with Stingray's
``EventList.get_color_evolution`` and ``get_intensity_evolution``:

* A colour is the counts in its hard band divided by the counts in its soft
  band. The colour-colour diagram plots colour 2 against colour 1, and the
  hardness-intensity diagram the intensity against the colour you choose.
* The colour error is Stingray's: the colour times the sum of the two bands'
  relative Poisson errors, sqrt(N)/N. Adding them linearly rather than in
  quadrature gives a conservative error for independent bands. Overlapping
  soft and hard bands share photons, so the page warns about them.
* The intensity is the band's count rate, N/T for a segment of length T, with
  error sqrt(N)/T. It is not corrected for dead time or background.
* Segments of the chosen length are laid out inside each good-time interval;
  GTIs shorter than a segment are skipped, with a warning that gives the
  exposure used. Without a segment length each GTI is one segment.
  Stingray can accept a segment that ends slightly beyond a GTI boundary.
  In that case the page warns you and reports only the covered time inside
  that GTI. The segment edges, intensity and its uncertainty retain
  Stingray's nominal duration.
* A segment with no photons in one of a colour's bands has no colour and is
  left as a gap. Stingray skips segments with at most one photon; the page
  reports how many.
* In every supported release, Stingray splits a photon list as if it were an
  evenly sampled light curve when the list has a clock resolution ``dt``
  (2.2.x), or when ``dt`` is close to the median photon spacing (2.3.x). The
  segments are then not of the requested length. The application passes a
  copy with ``dt`` set to 0, so every release splits the photons by time.

Dynamical spectra
-----------------

The stored time of each power column is the centre of its actual sampled
window. The instrument clock can round the requested bin width, and an FFT
uses a whole number of those bins. Check the effective bin width and segment
duration in the result. Entirely empty FFT windows skipped by the estimator
remain gaps in time. A nonempty one-photon window is retained.

The following diagnostics use the full stored powers.

* **Rebin time and frequency** takes arithmetic means over nonoverlapping
  rectangles. Time groups restart at gaps. Incomplete groups at the end
  of each run and the high-frequency edge are dropped with a warning.
  Each exported row gives the group centre in seconds and Hz and its
  mean power in the original normalization.
* **Track peak frequency** chooses the largest power in each time column
  among bin centres inside the closed search band. The lowest frequency
  wins ties. **Shift and add** aligns those peaks at zero offset, then
  averages equal-width windows of whole bins with equal segment weights.
  A window extending beyond the available grid is refused. Selecting peaks
  this way also aligns noise peaks, so these plots cannot establish a detection.
* **Fractional rms by segment** integrates the overlap of each frequency bin
  with the requested band. For a common count rate R and resolution df, the
  factors converting Leahy, absolute and unnormalized powers to fractional
  density are 1/R, 1/R² and 2 df/R² respectively. The flat noise density
  entered in fractional units is subtracted before integration. The default
  zero includes counting noise. Check for varying source rates, background
  and dead time before assuming flat noise. A negative variance is recorded
  with undefined rms. This exploratory measurement has no detection threshold.

Lags and coherence
------------------

The phase lag is the argument of the cross spectrum, in radians between -pi
and pi, and the time lag is the phase lag divided by 2 pi f. Positive lags mean
the first list or light curve lags the second.

For a pair of stored Poisson light curves, the clocks, bin widths and bin
grids must agree. Only full bins present in both curves inside their good
times are used. Partial exposure requires correction first. No interpolation
or gap filling is applied. A single cross spectrum needs one continuous run.
Averaging takes whole segments of at least three bins from each common run
and drops incomplete tails. Check the original selections for shared photons
that can bias the cross spectrum and coherence.

At large mission times the floating-point tolerance can approach the bin
width. If it reaches a quarter of a bin, Explorer requires exactly aligned
centres and resolvable half-bin edges. For example, at 503797845 s the
RXTE GoodXenon tick of :math:`2^{-20}` s spans 16 double-precision steps. Two bands
on that grid can be paired. A shift of even one of those steps fails the
alignment check. A resolved clock does not imply a statistically useful
measurement. Inspect photon counts and the number of segments.

* For averaged spectra, Stingray gives the Bendat & Piersol uncertainty
  sqrt((1 - g²)/(2 g² m)), where g² is the raw coherence and m the number of
  segments. It holds only for many segments. Where g² is zero the uncertainty
  is undefined: it is left null, with a warning. g² is set to zero where the
  noise bias exceeds the cross power, as in Stingray 2.3. Older releases
  compute the uncertainty differently (2.2 to 2.2.3 use the wrong averaging
  count in the bias, and up to 2.2.10 the bias is dropped instead of setting
  g² to zero), so on those releases the application computes the Stingray 2.3
  values from the same inputs; every release gives the same error bars.
  The lag-energy spectrum uses this rule for bands disjoint from the
  reference. When a band overlaps the reference,
  `Stingray's shared-reference calculation <https://docs.stingray.science/en/stable/_modules/stingray/fourier.html#error_on_averaged_cross_spectrum>`_
  uses Ingram (2019), equation 19. Its estimated phase variance can be
  negative even with positive raw coherence. In either case a finite
  lag remains visible with a warning and a null uncertainty.
* A single cross spectrum over the one common good-time interval gives lags
  without uncertainties, because Stingray returns none. Event lists whose
  common exposure has gaps must be averaged instead.

Single event cross spectra and their lags start at the common GTI start.
They use only complete bins and exclude photons at the final right edge.
The result records the interval used under ``analysis_gti`` and warns
when a fractional tail was discarded. To compare in Python, select the
same half-open interval in each band and pass that interval as ``gti``
to ``Crossspectrum.from_events``. At large epochs, subtract the common
start from both photon arrays and use a GTI from zero to the number of
complete bins times the bin width.

For example, the RXTE observation in :doc:`qualification` has 99.0043547 s
of common exposure. With 0.125 s bins, the analysis uses 792 bins over
99 s. Passing the full interval to Stingray 2.3.2 spreads those same
792 bins over the longer duration while retaining the 99 s Fourier
frequency grid. This can change every complex power. Older saved results
remain unchanged. Recompute under a fresh name to compare the two grids.

The raw coherence is that of Stingray 2.3, ``AveragedCrossspectrum.raw_coherence``
(`Ingram 2019 <https://doi.org/10.1093/mnras/stz2409>`_): the noise bias of
the m averaged segments is removed from the squared cross amplitude and the
result divided by the full powers.

* Where the noise bias exceeds the cross amplitude the raw coherence is 0, the
  same g² that the lag uncertainties use. The bias term is zero above 500
  segments.
* Its uncertainty is that of Vaughan & Nowak (1997), never smaller than 1/m.
* Older releases differ (2.2 to 2.2.3 use the wrong averaging count in the
  bias, and up to 2.2.10 the bias is dropped instead of setting the coherence
  to 0), so the application computes the Stingray 2.3 values from the same
  inputs on every release.

The intrinsic coherence follows
`Vaughan & Nowak (1997) <https://doi.org/10.1086/310430>`_: the noise bias is
removed from the squared cross amplitude, and the Poisson level from both
powers. It is shown beside the raw coherence, which divides by the full
powers.

* Its uncertainty is VN97 eq. 8, which assumes high powers and high coherence.
  Values are not clipped to the range 0 to 1; the Coherence plot widens its
  axis so values and error bars outside 0 to 1.2 stay visible.
* It is null where either power is within three standard errors of its
  Poisson level, for example with too few counts or too little variability.
  It is 0, with no uncertainty, where the bias exceeds the cross amplitude.
  Both cases, and fewer than 50 averaged segments, produce warnings.
* The bias term is zero above 500 segments (Ingram 2019). It can optionally be
  iterated on the coherence itself, as in Ingram (2019), section 5.
* It needs Stingray 2.3.0 or newer. On older releases it is reported as
  unavailable, and the raw coherence is unchanged.

Results saved before these additions have no phase lags or intrinsic
coherence; the pages say so rather than recompute them.

Floating-point precision
------------------------

Older Stingray releases cannot build light curves from extended-precision
(``float128``) times on x86-64 Linux. The application checks this at run time;
when the installed release cannot, it uses 64-bit times and records
``time_precision: "float64"`` in the result's record.
