Analysis pages
==============

The **QuickLook** section has one page per analysis. Each page has sensible
defaults, keeps its Run button disabled until the inputs are valid, and shows
Stingray's warnings next to the result.

Pages
-----

.. list-table::
   :header-rows: 1
   :widths: 28 72

   * - Page
     - What it computes
   * - QuickLook dashboard
     - Light curves and single or averaged power spectra for up to eight
       event lists using the same settings and layout.
   * - Event List
     - Times, energies, GTIs and metadata. **Distributions** uses the first
       10,000 rows in list order or the entire list if shorter. It includes
       events outside GTIs and omits missing energies from the energy plot.
       A short prefix may miss changes later in the observation.
   * - Light Curve
     - A binned light curve from an event list (``EventList.to_lc``), with
       rebinning and GTI handling.
   * - Lomb–Scargle
     - A floating-mean periodogram of a stored light curve using its
       observed bin centres. Supports irregular sampling and gaps.
   * - Power Spectrum
     - ``Powerspectrum`` of a light curve, in Leahy, fractional rms, absolute
       rms or no normalisation, with linear or logarithmic rebinning.
   * - Avg Power Spectrum
     - ``AveragedPowerspectrum.from_lightcurve`` over fixed-length segments.
   * - Cross Spectrum
     - ``Crossspectrum.from_events`` between two event lists or two bands,
       or ``Crossspectrum.from_lightcurve`` for a stored pair.
   * - Avg Cross Spectrum
     - ``AveragedCrossspectrum.from_events`` or
       ``AveragedCrossspectrum.from_lightcurve`` over fixed-length segments.
   * - Dynamical Power Spectrum
     - ``DynamicalPowerspectrum``: power against frequency and time. Long
       calculations can run as a cancellable background job.
   * - Coherence
     - Raw coherence of an averaged cross spectrum, bias-corrected with the
       number of averaged spectra, and the intrinsic coherence
       (``AveragedCrossspectrum.intrinsic_coherence``) with its uncertainty;
       see :doc:`science`.
   * - Time Lags
     - Time or phase lag against frequency (``AveragedCrossspectrum.time_lag``
       and ``phase_lag``), with uncertainties, or from a single cross spectrum
       (``Crossspectrum``) without them.
   * - Cross Correlation, Auto Correlation
     - ``CrossCorrelation`` and ``AutoCorrelation`` of light curves.
   * - Dead Time Corrections
     - The Zhang et al. model correction of a power spectrum, and the Fourier
       Amplitude Difference (FAD) correction from two independent detectors.
   * - Bispectrum
     - ``Bispectrum`` of a light curve.
   * - Power Colors
     - Per-segment power colours, hue and the hue-rms diagram following
       Heil, Uttley & Klein-Wolt (2015); see :doc:`science`.
   * - Covariance Spectrum, Avg Covariance Spectrum
     - ``CovarianceSpectrum`` against a reference band.
   * - RMS, Lag and Excess Variance Spectra
     - ``RmsSpectrum``, ``LagSpectrum`` and ``ExcessVarianceSpectrum``:
       variability against energy.
   * - Variable Energy Spectrum
     - Counts, fractional rms and lag against energy, from one set of
       parameters.
   * - Colour Diagrams
     - Colour-colour and hardness-intensity diagrams, and the colours and
       intensity against time, from photon counts in energy (or PI) bands per
       segment (``EventList.get_color_evolution`` and
       ``get_intensity_evolution``); see :doc:`science`.

The **Modeling → Model Builder** and **Maximum Likelihood Fitting** pages share
the stored-PSD fitting workflow described in :doc:`modeling`. **MCMC Fitting**
extends a recorded fit with explicit priors, posterior diagnostics and
predictive checks, as described in :doc:`posterior`. **Model Comparison** adds
the simulation-based PSD model checks described in :doc:`assessment`.
The **Simulator** provides reproducible time-domain observations and empirical
injection-recovery experiments, as described in :doc:`simulator`.
**Pulsar** connects constant-frequency period search, phase folding and
phaseograms on native event lists, as described in :doc:`pulsar`.

Comparing observations
----------------------

Load the event files in **Data Ingestion**, then open **Analysis → QuickLook
→ Dashboard**. Select the panels in the order you want them to appear.
Choose the bin width in seconds and, for averaged powers, a segment length
of at least three bins. Choose one or two columns. Narrow windows stack
the panels vertically.

Select the observations and press **Run dashboard**. A photon selection
applies to every observation. Its preview shows only the first selected
observation. Check that the energy calibration, PI ranges and timing
references make sense for each file. A single power spectrum requires
continuous exposure. For data with gaps, choose one good interval or
use the averaged spectrum. Unavailable panels show the reason alongside
the results that did succeed.

Choose **Combine panels** below an observation to put its panels
into a single figure. The figure follows the report's panel order,
photon selection and column count. Failed panels keep their positions
and are labelled unavailable. Each axis can be zoomed independently
of the original plots. Use the combined figure's toolbar to download
its current view as SVG or PNG. Save the JSON report alongside the
figure for full identities, selections and warnings.

**Approximate averaged power errors** shows one estimated standard
error above and below each power. The estimate divides the measured
power by the square root of the number of segments. Use it for
independent segments of a stationary process. A small segment count
can give a very asymmetric sampling distribution. The bars are not
confidence intervals or detection thresholds. This option requires
at least two averaged segments and finite nonnegative powers.

**Save configuration** writes a new JSON file containing portable choices.
**Open configuration** reuses them with the current observation choices.
For example, the following configuration requests three panels::

    {
      "version": 1,
      "panels": ["lightcurve", "power", "averaged_power"],
      "analysis": {"dt": 0.125, "segment_size": 8, "norm": "leahy"},
      "layout": {"columns": 2}
    }

The optional ``analysis.selection`` uses the usual half-open ranges,
for example ``{"pi_range": [200, 400]}``. Configurations are limited to
64 KiB. Each observation can span up to 16,384 time bins including
gaps. Explorer checks this limit after rounding the requested bin width
to a whole number of detector ticks when the resolution is known. The
configuration keeps your request. Check each panel for the actual width.
Increase the bin width or select a shorter interval for longer files.
The complete JSON report must fit in 6 MiB.

**Export report** writes the displayed snapshot with the submitted
settings, observation IDs, panel results, warnings and failures.
Changing a field after running keeps the report intact. A project
retains the report and the editable settings separately. The worker
uses private intermediate results, leaving the catalogue unchanged.
To keep a standalone product for General I/O, run the individual
analysis with a storage name.

**Export Python replay** saves a Python script that identifies the displayed
report by its SHA-256 digest. Keep a project snapshot containing that
report and the original observations. Use a matching trusted checkout
and its Python environment. For example, from the repository root::

    python -I replay.py ./python-backend analysis.srproj

The script checks the archive and report identity, recomputes successful
panels from the saved photons, and compares counts, frequencies, time
bins and powers with the report. Power comparisons use relative and
absolute tolerances of 1e-12. Originally unavailable panels are listed
separately. A missing or replaced source for a successful panel, a
different report or a numerical mismatch stops verification. Replaying
does not overwrite the project or contact the desktop application.

Results
-------

Every result has a unique ID, the ID of the backend session that made it, and a
frozen record of its inputs and of the settings you asked for and the settings
actually used (for example a segment length rounded to whole bins). Editing the
form, or a later failed run, never relabels a plot already on screen.

Rebinning or deriving a product makes a new result that names its parent; it
never overwrites the original, and a stored name cannot silently be reused.

The covariance, rms, lag, excess-variance and variable-energy spectra, the
auto- and cross-correlations, both dead-time corrections and the colour
diagrams, as well as time lags, coherence, power colours and bispectra,
are kept only on their page unless you fill in **Store as (optional)**. With a name, the result
is also stored, with its inputs, selections, requested and effective settings
and the Stingray version, so it appears in **Utilities → I/O Functionality**
for export and is saved with the project. The values shown on the page are the
same either way. The name follows the derived-name rules, and an existing name
is refused before anything is calculated. Another analysis cannot store under
the name of such a result either; it reports an error and the stored result is
kept.

**RMS Energy Spectrum**, **Covariance Spectrum** and **Averaged Covariance
Spectrum** report absolute amplitudes and their errors in counts per
second (``ct / s``). Fractional amplitudes and errors are dimensionless.
Export uses the recorded normalization to supply missing column units
in older projects. A blank FITS unit for a fractional amplitude is expected.

For a single event list, Stingray's ``RmsSpectrum`` takes the absolute
difference between mean power and Poisson noise before computing the
square root. The **RMS Energy Spectrum** and **Variable Energy Spectrum**
pages preserve that convention. A positive rms alone does not establish
variability. For example, use the bundled RXTE M82 data with 0.1 s bins,
8 s segments, 0.1–1 Hz and five linear bands from 0.5 to 10 keV. Mean
power falls below noise in the 6.2–8.1 and 8.1–10 keV bands, yet the
fractional rms estimates are about 0.328 and 0.409. Explorer omits rms
estimates in bands averaging fewer than ten photons per complete segment,
including on older Stingray releases that would return a value.

**Covariance Spectrum** uses the longest good-time interval (GTI) to
choose a segment length in whole time bins. Multiple GTIs can fit that
length. **Averaged Covariance Spectrum** lets you choose the length.
Both pages show how much of the selected good time the eligible segments
cover. For example, twelve 8-second segments cover 96 seconds of the
99.00435471534729 seconds in the RXTE M82 example. An incomplete tail
can remain even when every GTI contributes. Time outside GTI boundaries
does not count toward coverage. Individual energy bands may have too
few photons for a measurement. Older results without exposure records
show that coverage is unavailable.

Check the Stingray version when comparing sparsely populated covariance bands.
For example, the bundled RXTE M82 observation with 0.01 s bins, 8 s
segments and five linear bands from 0.5 to 10 keV has 74 photons in
the first band over 12 complete segments. Stingray 2.3.2 skips this
band because its mean is below ten photons per segment. Stingray 2.2
reports a value and omits the one-photon segment from the Fourier
average. The rate used for the noise correction still includes that
photon. Explorer preserves each version's result. A missing band
does not indicate zero variability.

Before creating dense arrays for energy spectra and colour diagrams,
Explorer estimates their working memory against the current single-worker
budget. A short observation can still require too much memory. Increase
the bin duration for a large FFT or reduce the number of energy bands.
If the segment boundaries are too numerous, use longer segments or a
shorter selection. Excess variance bins the elapsed time including gaps
before excluding unexposed bins. The estimate cannot guarantee that the
calculation will fit if other processes use more memory.

**Excess Variance Spectrum** requires at least two fully exposed bins
after the GTI cuts. If fewer bins remain, choose a shorter time bin or
more good time. With sufficient exposure, a negative noise-subtracted
variance is a valid signed estimate. Select **none** to see it in
counts squared. The fractional rms and its error are undefined for a
negative estimate. When revisiting older projects, check the bin count
before interpreting measurements from short intervals.

**Variable Energy Spectrum** stores each measurement and its uncertainty
in separate columns. The
`Stingray count spectrum <https://docs.stingray.science/en/stable/_modules/stingray/varenergyspectrum.html#CountSpectrum>`_
includes every selected photon inside the good times and the energy band,
including photons in partial segments. Counts and their square-root
uncertainties have units of ``ct``. Fractional rms and its error are
dimensionless. JSON, QDP and XSPEC source metadata represent that unit
with an empty string. Older exports may have null units for both rms
columns. Exporting a saved fractional result supplies missing column
units without changing the saved record. Lags are in seconds.
The Fourier calculations use complete segments
and the requested frequency range. A band can have counts and still
lack a usable rms or lag uncertainty. Keep missing values distinct
from zero.

Lag and covariance require at least two reference photons in the
same complete segment. The total number of photons in a reference
band can be misleading. In the RXTE M82 example, the three photons at
106–106.2 keV occur in different 8 s segments. Two fall in the same
24 s segment. Adjust the reference band or the segment length when
the reference cannot be measured.

An undefined lag uncertainty can accompany a finite lag. For example,
use **Lag-Energy Spectrum** with the RXTE M82 observation, 0.01 s bins,
8 s segments, 0.1–1 Hz, five linear bands from 0.5 to 10 keV and a
2–4 keV reference. All five lags are finite. The first two bands overlap
the reference and have negative estimated phase variance. In the last
band the noise-corrected coherence is zero. Explorer leaves those three
error bars blank. For disjoint bands it applies the Stingray 2.3
uncertainty convention even on 2.2, which can return a finite error
based on uncorrected coherence.

In **Auto Correlation** and **Cross Correlation**, variance normalization
uses noise-subtracted variances. It can exceed one in magnitude. For
example, binning the RXTE M82 list at 2 s gives an autocorrelation peak
of about 13.71 at zero lag. If one light curve has a negative corrected
variance and the other a positive one, the denominator has no real
value. The result retains the lag axis, leaves the values undefined and
omits the shift. Use **none** to inspect the correlation in counts squared.

For energy-resolved rms, lag and covariance, check the stored
``fft_origin_s`` parameter. A nonzero value is the offset in seconds
subtracted from a working copy of the selected events and GTIs to avoid
accumulating rounding error from the mission epoch. Use that same origin
for both the subject and reference bands when comparing with Stingray.

For nearly touching intervals, also check for ``fft_gti_guard``. Stingray
can accept a nominal stop slightly beyond a GTI boundary and include a
photon from the next GTI twice. For independent segment FFTs, Explorer
separates the affected GTIs on the working clock. After subtracting the
origin, add ``step_s`` to the GTI at each zero-based ``before_gti`` index,
all subsequent GTIs and the corresponding arrivals in every channel.
The shifts accumulate. The calculation checks that the segment grid
and the photon timestamps translate back exactly. No observing time is
added. The input, selection and original time reference stay unchanged.
Check older results with gaps below 10 microseconds under a new name.

The FAD result stores ``cs`` (the magnitude of the corrected cross spectrum) and
``cs_real`` (its real part). Both use the same units as the individual and
summed powers. Fractional power density is in inverse Hz, absolute power
density in (counts/s)² per Hz and unnormalized power in counts².
Leahy powers are dimensionless, including the Zhang model and its
corrected and uncorrected spectra.

The colour-diagram result stores each segment's
start, stop and centre time, both colours, the intensity and their errors as
columns, and its bands as metadata. Each stored result gets its own identity, and
the page says when the stored copy has been removed or another result has
since been stored under the same name, so the plot is only a snapshot.

For colour diagrams with short segments at large mission times, check
``segment_origin_s`` in the stored parameters. Subtract this offset from
the event and GTI times before comparing with Stingray and add it back
to the segment times. This prevents a rounded time step from accumulating
across the observation. Older results without this field used the original
clock. Recompute under a new name to check for boundary changes.

For example, the RXTE M82 data have 9,900 complete 0.01 s segments.
Only 466 contain the two or more photons required for a colour measurement.
Individual colours can still be undefined when either band is empty.
If the two colours are valid in different segments, only the time plots
and any available hardness-intensity pairs can be drawn.

Stingray can accept a segment that extends slightly past a GTI stop.
If it reaches into another GTI, Explorer runs the same estimators on
separate photon lists at that boundary. Each photon belongs to its own
half-open GTI. The rate still uses the nominal segment duration, while
the reported exposure excludes time outside the GTI. The warning and
``isolated_gti_boundaries`` parameter identify these calculations. For
comparison in Python, filter each GTI separately before calling
``get_color_evolution`` and ``get_intensity_evolution``. An unrestricted
call across such a boundary can count a photon twice.

On **Dead Time Corrections**, **Show Zhang model** overlays the predicted
Leahy noise for the non-paralyzable detector. The dashed line marks the
ideal level of two. Use the same detector dead time, binning, rate and
background assumptions for the model and the correction. The model
uses the actual rate from accepted Fourier segments. The export includes
``power_model`` even where the measured power is zero. Older projects
without this column keep their original two curves. Recalculate under
a new name to include the model.

When available, **Show power uncertainties** displays the uncorrected and
corrected periodogram standard errors returned by Stingray. These are stored and
exported as ``power_uncorrected_err`` and ``power_corrected_err`` in the same
Leahy units as the powers. The correction scales the measured errors by the
same frequency-dependent factor as the powers. It does not propagate
uncertainty in the assumed detector dead time, rate or background. Negative
or undefined errors remain unavailable. Older saved results without these
columns retain their original plots and exports.

For **FAD correction**, choose two independent, simultaneous detectors
and a bin width compatible with both time resolutions. A fractional
number of time bins per segment is rounded to the nearest whole count
(ties to even). The histogram and Fourier grid use the same effective
duration. The original request remains in the record. A supplied
smoothing length is a Gaussian width in frequency bins. Leave it blank
to use the default width of 3 Hz. With very short segments this can
leave the correction unsmoothed. For example, 4.8 ms segments give
a width of 0.0144 frequency bins. Below 0.125 bins the Gaussian kernel
samples only its centre, so a near-zero Fourier difference can produce
extreme powers. Explorer warns about this case and keeps the original
calculation. Choose an appropriate width in bins or longer segments.
Explorer estimates memory before building either dead-time grid. The
estimate includes the segment boundaries, FFT arrays and output columns,
plus the FAD smoothing kernel or the Zhang model grid. Increase the time
bin if one segment has too many samples. For many short segments, try
longer segments or a shorter interval. A small input file can still
produce a large grid. For example, a 96 s segment at the RXTE M82 clock
resolution has 100,663,296 time bins.

The FAD self-check compares the scatter of the averaged, corrected
Fourier differences with the expected value of two divided by the square
root of the number of segments. FAD Δ is the signed fractional difference.
Stingray requires its absolute value to be below 0.05. A failed check
flags an unreliable correction without identifying the cause. Verify
detector independence, time overlap, segmentation and smoothing. An
undefined Δ (for example with identical inputs) leaves the check
unavailable. The project keeps the warning and any undefined bins.

Both corrections exclude photons at and after each good-time stop.
For FAD, first intersect the two sets of good times and apply that
same selection to both detectors when comparing with Stingray. Each
detector must contribute at least two photons in the same complete
segment. Separate segments with enough photons in only one detector
do not qualify. Stingray accepts segment ends within 10 microseconds
of a GTI boundary. That tolerance determines segment eligibility and
does not extend the photon selection. Recheck older results near a
boundary if the original input retained photons outside good times.
The same ``fft_gti_guard`` convention as for energy-resolved spectra
applies if a nominal segment reaches into a later GTI. Both FAD detectors
use the same guard.

Both corrections can use a local time origin for the Fourier calculation.
At large mission times, stepping through segments in absolute seconds can
move photons across bin edges. To reproduce a stored result with Stingray,
read ``fft_origin_s`` from its provenance parameters and subtract that many
seconds from the photon times and GTIs on working copies before computing
the spectrum. Use the same offset for both FAD inputs. The original times,
reference epoch and selections are preserved. Older records without this
parameter used the original mission seconds.

.. rubric:: NuSTAR dead-time worked comparison

NuSTAR has two focal plane modules, FPMA and FPMB. Each has a separate
processor, shared among that module's four CdZnTe detectors. Use the same
observation from the two modules for FAD. Two energy bands or two chips
within FPMA still share that module's dead time. The
`NuSTAR timing analysis paper <https://iopscience.iop.org/article/10.1088/0004-637X/800/2/109>`_
describes their independent dead times. FAD returns corrected powers and
the signed cospectrum. Its scatter diagnostic is separate from statistical
errors on individual Fourier bins. Stingray's FAD table does not supply
per-bin standard errors.

For a reproducible small observation, download the two cleaned event files
for the magnetar 4U 0142+61 from
`the public HEASARC archive <https://heasarc.gsfc.nasa.gov/FTP/nustar/data/obs/00/3/30001023002/event_cl/>`_,
``nu30001023002A01_cl.evt.gz`` and ``nu30001023002B01_cl.evt.gz``.
The original files contain 47,410 and 44,943 photon rows, respectively.
They have a TT LOCAL reference clock and declare ``CLOCKAPP=False``.
The following comparisons concern local spacecraft timing. Before measuring
absolute pulsar frequencies against a Solar System ephemeris, apply the
mission's clock and barycentric corrections.

First prepare source apertures from both original files. The example uses
the measured WCS reference pixel (500.5, 500.5) and a 60 arcsec circular
aperture, at 2.45810736 arcsec per sky pixel. The desktop currently accepts
the resulting source event FITS files. Prepare them with the
`NuSTARDAS source-region tools <https://heasarc.gsfc.nasa.gov/docs/software/lheasoft/help/nuproducts.html>`_
or the following explicit extraction for this particular observation.
It preserves the original GTI tables, photon times and metadata, excludes
undefined sky coordinates, and writes new files with checksums.

.. code-block:: python

   from astropy.io import fits

   radius_pixels = 60 / 2.45810736
   for module in ("A", "B"):
       original = f"nu30001023002{module}01_cl.evt.gz"
       with fits.open(original, memmap=False) as hdus:
           events = hdus["EVENTS"].data
           keep = ((events["X"] - 500.5)**2
                   + (events["Y"] - 500.5)**2 <= radius_pixels**2)
           hdus["EVENTS"].data = events[keep].copy()
           hdus.writeto(f"{module}-aperture.evt", checksum=True)

Import both new files in Data Ingestion. In **FAD correction**, choose
FPMA first and FPMB second. For each input choose 3 to 79 keV and the
same half-open time interval
[133624321.0, 133627821.02499427) in mission seconds. Choose a bin width of
0.0625 s, a segment duration of 32 s, fractional normalization and a
smoothing sigma of 3 frequency bins. The retained photons number
1700 and 1631, respectively. The 109 complete segments yield a grid of
255 frequencies from 0.03125 Hz to 7.96875 Hz. The FAD diagnostic is about
-0.00349317 and passes the 5% tolerance. Full arrays were compared with
Stingray 2.3.2 and independent half-open histograms and Fourier
calculations.

For the Zhang model use FPMA with the same energy range, interval and
binning. The 109 complete segments keep 1695 photons over 3488 s, giving
0.4859518348623853 counts/s. With a 0.0025 s model dead time and 200
correction terms, specify an additional measured rate of
1.258887614678899 counts/s. This rate is the difference between the
full cleaned-module count rate and the selected source rate over those
complete segments. Model powers and propagated standard errors match
the corresponding direct Stingray arrays. The additional rate accounts
for measured cleaned events outside the source selection. Vetoed and
untelemetered events can also consume detector livetime. For absolute
exposure, use NuSTAR's housekeeping-based livetime and exposure correction.
The ``PRIOR`` column of the selected cleaned list alone is incomplete.

A larger example uses the bright pulsar Vela X-1, observation 10002007001,
from
`HEASARC <https://heasarc.gsfc.nasa.gov/FTP/nustar/data/obs/00/1/10002007001/event_cl/>`_.
Products ``nu10002007001A01_cl.evt.gz`` and
``nu10002007001B01_cl.evt.gz`` contain 1,710,560 and 1,638,052 rows.
Use a 120 arcsec source aperture around the same reference pixel and
the same 3–79 keV band. Select the common half-open interval
[79560481.25000381, 79560993.25000381), with dt=1/1024 s,
16 s segments, fractional normalization and sigma=48. This example uses
48,508 and 47,312 measured photons, all 32 segments, and 8191 frequency
bins. FAD Δ is approximately 0.01189042 and passes the tolerance.
The full corrected powers and signed cross-spectrum values matched
independent and direct Stingray calculations. It exercises much higher
count rates. Both detectors have about one third dead time from their
original housekeeping-based headers.

In the
`Stingray NuSTAR Quicklook guide <https://docs.stingray.science/en/stable/notebooks/DataQuickLook/Quicklook%20NuSTAR%20data%20with%20Stingray.html>`_,
the example assumes source-reduced events with barycentric times. The
above two different official observations retain their recorded clock
and reproduce the shared spectral workflow with explicit local selections.

When a plot offers **Export result**, it opens General I/O with the
displayed result selected. Editing a calculation form does not change
which result the button exports. Check the result ID before saving.

To find an earlier calculation, open **Stored results** in General I/O
and choose the record by name and ID. You can reopen plots and inspect
the original inputs for PSD fits, posteriors, assessments, simulated
observations, QPO recoveries and pulsar results without rerunning them.
Other records show their identity and export availability.
**Export selected result** selects that specific record for export.
If the record disappears, refresh and select the intended result explicitly.

Choose a fresh destination when you change the result or format.
**Previous successful export** refers to an earlier file. Check for
**Exported to** and the intended path to confirm the new export.

Power-colour exports include each segment's band variances and errors
in separate A through D columns, with the frequency ranges in Hz in the
metadata. As with the energy spectra, apply ``fft_origin_s`` and any
``fft_gti_guard`` to a working copy when comparing the periodograms.
The exported times are the original segment centres in mission seconds,
including any segments with too few photons to compute a variance.

A bispectrum export has one row per matrix cell. The two
frequency coordinates in Hz locate the real part, imaginary part,
magnitude and phase (radians). The two lag coordinates in seconds locate
the third-order cumulant. Use the numerical export for the full arrays.
The plot toolbar also offers PNG and SVG downloads of the current view.
SVG files can contain raster images for heatmaps and WebGL traces.

Navigation and background jobs
------------------------------

Press **Cmd+K** on macOS or **Ctrl+K** on other platforms to search pages.
Use the arrow keys to select a result, Enter to open it and Escape to close
search. **Send to** opens the destination form for review. For example, an
eligible stored power spectrum can be sent to fitting. A peak from an
unfiltered event-based power spectrum can seed a pulsar search around the
measured frequency in Hz. A cross spectrum passes both event selections and
the bin width to time lags. An averaged cross spectrum can also seed coherence.
Both destinations use the actual bin width and complete-segment duration
recorded with the source spectrum. For example, averaging a requested
8.01 s segment on a 0.0625 s grid can use an 8 s window. The original
request is retained in the source provenance. Older results that lack
effective timing metadata use their recorded request.

For event-based **Averaged Cross Spectrum**, averaged **Time Lags** and
**Coherence**, the FFT uses a common clock for both detectors. Stingray
skips a segment if either event list contains fewer than two photons in it.
If no shared segment qualifies, try a longer segment within a GTI or a
wider selection in each band. To reproduce
the calculation with Stingray, subtract the recorded ``fft_origin_s`` from
both sets of arrival times and the common GTIs before segmenting. The offset
can be zero. Filter each detector to the common half-open GTIs. If
``fft_gti_guard`` is present, apply its per-boundary separation to both
inputs as for the energy-resolved spectra. The saved spectrum reports its exposure intervals in the
original time coordinates.

On either cross-spectrum page, **Time Lags** or **Coherence**, turn on
**Use stored light curves** to choose two distinct Poisson light curves.
Choose the same bin width when creating the curves. **Send to** carries both
curve IDs in their original order and the segment size for averaged results.
If a curve has been replaced, select its new version explicitly.

On **Averaged Cross Spectrum**, select **Use stored light curves**,
choose the two curves and set a segment duration and normalization.
**Compute cross map** runs a cancellable dynamical analysis independently
of **Compute**. Use **Cross component** to switch between real, imaginary,
magnitude and phase views. Blank time intervals separate observing runs.
A zero magnitude has undefined phase. Set **Store cross map as** to keep
the full table for export. The map accepts up to four million samples
per input and 65,536 time-frequency cells.

Give a cross spectrum a name to access **Cross normalization**,
**Cospectral significance** and **Complex covariance** below its plots. Choose a different target
normalization and enter a new name to retain a converted copy. The
conversion leaves the original spectrum and its follow-up actions in place.

For a positive-peak test, check that the channels have independent white
Poisson noise. The test uses the real Leahy cross power of the original
frequency bins. Choose a family-wise probability between zero and one.
The results show the strongest bin and mark bins passing the corrected
threshold with diamonds. Give the table a name to export all bins. The
noise confirmation applies only to the selected source. See :doc:`science`
for the model and limits.

Use **Complex covariance** to measure the variability of the first
channel correlated with the second. Leave the reference noise blank for
the ideal Poisson estimate, enter a measured noise density in absolute rms
units, or enter zero to keep all reference power. The real and imaginary
points have separate conditional error bars. Name the table to retain
the frequency grid, reference powers, gaps and both components for export.

Generate a light curve or select an existing one and click **View**.

For ordinary photon counts, Explorer checks the memory needed for the
whole time grid before creating the light curve. The check uses the
instrument-compatible bin width. It includes gaps between GTIs, even
if the final plot omits those bins or shows fewer points. The same
check applies when power spectra and dynamical previews first bin
the events. If the grid is too large, increase the bin width or select
a shorter range of events before binning. For compatible averaged power
spectra, segment streaming avoids creating the whole light curve.

For a weighted light curve, import an event file with the desired column
listed in **Advanced Options → Additional Columns**. Enter its name under
**Event weight column** on the Light Curve page. For example, use
``WEIGHT`` for a column of that name. Leave this field blank to count
photons. The field belongs to the selected observation. A change of
observation cannot silently apply a different observation's weights.

Weighted binning runs as a cancellable job with a maximum of two million
input events and two million complete observed bins. It accepts a scalar
numeric column containing finite values with at least one nonzero
contribution. OGIP imports retain missing integer weights marked with
``TNULLn``, including in scaled columns and partial reads. If the weight
column has masked rows, select photons with valid weights before computing.
The stored result includes the selected column name, a digest of its
values and a warning about the error model. See :doc:`science`.

Under **Segment variability**, enter a whole number of bins in seconds.
Each segment must have at least two bins. A job can return up to 65,536
segments. The quantity selector switches between the rate, sample rms,
signed excess variance, intrinsic rms and fractional variability from one
calculation. Name the table to export all columns. See :doc:`science` for
the noise model and treatment of gaps.

Under **Transform light curve**, give each new curve a name. The original
remains available. Transformations run as cancellable jobs, with direct
links to view or export each product.

* **Trim by time** keeps complete bins in the selected good times.
* **Split at gaps** writes one curve per continuous run, up to 64 per
  request. For example, the name ``orbit`` gives ``orbit_01`` and
  ``orbit_02`` for two runs. A name conflict prevents the whole split.
* **Join observations** requires disjoint observations with the same
  reference, instrument, bin width and error model. Only complete bins
  within good times are retained. The app preserves gaps and places
  the earlier observation first. Extra columns must have matching units.
  For instance, counts and counts per second cannot share one column.
  Split and joined curves retain the units and missing values of the
  corresponding rows in extra columns.
* **Shift times** adds seconds to the bin centres and GTIs while leaving
  the reference epoch fixed. This changes physical times.
* **Change reference epoch** preserves physical times by adding
  (old MJDREF − new MJDREF) × 86,400 seconds to both centres and GTIs.
  The time system is unchanged. This does not perform a barycentric correction.
* **Correct exposure** keeps bins at or above the chosen fraction of
  live time. It excludes zero exposure, rejected input rows and bins
  outside good times. A lower threshold cannot recover a rejected row.
  Reload the file with a different threshold if you need that measurement.
  Rebinning raw counts combines the live time within each new bin
  before exposure correction. A bin split across two output bins
  contributes in proportion to the overlap, assuming uniform live time
  within the original bin. Rebinning already corrected counts instead
  adds their scaled values and propagates the individual uncertainties.
* **Subtract background** uses stored background counts and area ratios
  or a second light curve. For a separate curve, choose the multiplier
  that converts its counts to the source region. Check that the regions
  are independent. Both curves need matching observed bins, clocks and
  bin widths. Correct partial exposures first. Subtraction and Bayesian
  excess variance both require complete background counts and area
  ratios in the bins they use. Masked values outside those bins are
  allowed.
* **Subtract baseline** fits an asymmetric least-squares baseline to
  each uninterrupted run. Increase **Smoothing** to penalize curvature.
  A small **Asymmetry** gives less weight to positive excursions. Each
  run needs at least three bins. The limit is 1,024 runs and five million
  bins times iterations. Inspect the fitted values in the export and
  consider how detrending affects low-frequency variability.
* **Predict delayed response** applies a rectangular impulse response
  to the stored measurements. Set the delay and width in whole bins
  and a positive weight per contributing bin. The panel shows the
  corresponding seconds and total gain. For an average of four bins
  starting two bins in the past, enter 2, 4 and 0.25. Only bins with
  complete history in the same continuous run are retained. See
  :doc:`simulator` for assumptions and an RXTE example.
* **Predict two-peak response** uses the fixed Stingray tutorial
  response. The first 10 s of each run supply the required history.
  The model's gain depends on the time resolution.

On **Power Spectrum**, choose **Light curve** and select a stored
Poisson curve. **Compute GTI periodogram** fills internal gaps on a
separate grid. Use the same normalization control as the ordinary
spectrum. Inspect the window power below the corrected spectrum.
Crosses mark frequencies above the chosen window threshold. Increase
the threshold to flag fewer bins. Give this job its own output name
to export all powers, approximate errors and flags through General I/O.
The limit is four million input samples and 131,072 bins including gaps.

After computing a **Dynamical Power Spectrum**, scroll below the heatmap
to **Dynamical diagnostics**. Choose time and frequency grouping factors,
or enter a frequency band for tracking, shift-and-add or fractional rms.
The background job reads the original full-resolution matrix. Each derived
table can contain up to 65,536 rows. Give the diagnostic a separate name
to save and export it through General I/O. The input spectrum keeps its
original grid and identity. See :doc:`science` for band and noise conventions.

On **Averaged Power Spectrum**, select **Observations** to pool segments
from 2 to 16 stored Poisson light curves with at most four million bins
in total. Use **Add observation** for each curve. If a curve was replaced,
remove its old entry and select the new one explicitly. Check that the bin
width, clock, instrument, calibration and source selection agree. Choose
a segment size of 3 to 1,048,576 whole bins. Each observation must supply
at least one complete nonempty segment. Enable the cancellable background
job for long runs. Enter a name to keep the spectrum for rebinning or
export. Check the exposure beside each observation and the warnings for
excluded tails and empty segments. Used Fourier windows may touch but
must not overlap. Even a small overlap can count a photon twice. Check
the actual GTIs and the light-curve bin edges before pooling.

For an event list on **Averaged Power Spectrum**, **Stream segments** bins
photons in chunks of 65,536 and passes complete segments to
``AveragedPowerspectrum.from_lc_iterable``. This avoids building a light
curve over the entire observation. The input events and any detached
copies still occupy memory. File loading limits and the background worker
memory budget still apply.

Use sorted events and explicit, non-overlapping good time intervals (GTIs).
Align GTI boundaries with the time bins measured from the first GTI
start. A partial bin at the very end is discarded if it has less than
99% exposure. For a nearly complete last bin, trim to an exact boundary
before streaming because Stingray may round the bin count up.
Choose a segment of 3 to 1,048,576 whole bins at the
effective instrument bin width. A photon chunk can end inside a bin or
segment. Accumulation continues across chunks, discards incomplete tails
at each GTI end and skips empty segments. The default calculation and
stored light curve inputs continue to use ``from_lightcurve``.
On Windows, Stingray's light curve constructor can report conversion of
integer photon counts to floating point. Streamed counts are accumulated
as floating-point arrays and do not trigger this constructor advisory.
Both calculation paths retain detector-clock warnings.

Select **Run as a cancellable background job** before computing a single or
averaged power or cross spectrum, a correlation, an energy spectrum, a colour
diagram, a dead-time correction, time lags, coherence, power colours or a
bispectrum. Dynamical Power Spectrum has a separate **Run in background
(cancellable)** option and can show a preview. Leave the option off to use the
original direct calculation. The setting applies to the calculation itself.
Rebinning and diagnostics have separate controls.

For example, choose a stored light curve on **Averaged Power Spectrum**, set
the segment length, enable background execution and press **Compute**. You can
navigate away, return to that page and press **Cancel analysis** while the job
is queued or running. A cancellation leaves the previous successful plot and
its submitted inputs available. You can also open **Jobs** in the header when the
sidebar is collapsed. A new named result requires a free name when the worker finishes.
If an input is deleted or replaced during the calculation, the worker cannot
publish under the replacement's name.

The in-memory history retains the last 100 finished jobs and clears on
backend restart. A cancelled worker can remain visible until it releases
its files. **Show completed** opens the history. **Clear completed jobs**
removes finished entries without changing the saved project or its results.
If a worker is still releasing files or the app is reading its result,
wait for it to finish and clear the remaining entry again. Save a project
to retain your scientific results.

Dynamical spectrum display
--------------------------

Dynamical heatmaps contain at most 512 frequency groups and 512 time groups.
Smaller matrices retain their original display cells. Larger matrices use
nonoverlapping index groups covering the full axes, and show the arithmetic
mean of finite cell powers in each group. Nonfinite values are omitted from
the display mean; a group with no finite powers is shown as missing.

This is a visual summary, not a scientific rebinning or an integrated-power
estimate. The response records the original and displayed shapes, group edges,
axis-center ranges and omitted-value counts. Time groups can span observing
gaps; the page identifies those cases, and the ranges do not represent
continuous exposure.

The full scientific matrix remains stored and is preserved by projects and
exports. Leaving the output name blank generates a unique stored name.
Legacy projects keep their original full renderer snapshots. Their plot uses a
bounded view, but reading and preserving those historical snapshots can still
require memory proportional to the saved data.

Lomb–Scargle periodogram
-------------------------

Choose **QuickLook → Lomb–Scargle** or use **Send to** on an identified
light curve. Set the positive minimum and maximum frequencies in Hz and
the number of equally spaced samples, including both endpoints. Choose
a grid fine enough to sample the peaks of interest. The displayed peak
is the largest sampled value. Its frequency is limited by the grid.

Leave the weighting option off for an equal-weight fit. Enable it only
for Gaussian measurements with known positive errors. An optional
storage name makes the periodogram available in General I/O. Use
**Cancel analysis** to stop a run. Settings, warnings, results and
unfinished edits are saved in the project.

Power-spectrum tools
--------------------

Once a power spectrum or averaged power spectrum is stored under a name, its
page offers these tools. Renormalising and subtracting white noise each store a
new derived spectrum. Leave **Store as** empty for an unnamed calculation.
For a stored result, enter a name of 1 to 64 characters starting with a
letter or digit. The name can include spaces, dots, underscores and hyphens.
Remove leading or trailing spaces before submitting.

For example, at 0.0625 s per bin, an 8.01 s request produces 128 bins per
segment, or 8 s. The reported frequency step is 0.125 Hz. The result
retains both durations. A fractional rms power density has units of
inverse Hz. Its integral over frequency is dimensionless.

- **Rebin presets** fill in a common logarithmic fraction (0.01 to 0.1) or
  linear factor (2 to 16). Rebin the original spectrum when changing a
  logarithmic binning choice; further rebinning of a logarithmically binned
  spectrum is refused because its frequency-bin metadata cannot be preserved
  reliably by supported Stingray releases. Linear groups combine the
  standard errors of independent input bins in quadrature, applying
  each overlap weight before squaring. Explorer records a correction
  when the installed Stingray sums weighted standard errors as variances.
  This changes the uncertainties of new results on affected versions.
  Previously saved errors are preserved. Rebin from the original spectrum
  to obtain corrected errors. Noninteger factors can split a bin across
  adjacent groups. Their reported errors omit this covariance.
- **Renormalise** converts the spectrum to Leahy, fractional rms, absolute rms
  or no normalisation (``to_norm``).
- **White noise** shows the ideal Poisson level (``poisson_level``: 2 in Leahy,
  2/rate in fractional rms, 2 × rate in absolute rms), draws it on the plot,
  and subtracts it. You can enter a measured level instead. Dead time lowers
  the real level, and a light curve with Gaussian errors has no ideal one.
  Subtraction also removes the noise from the unnormalised powers, so a later
  renormalisation keeps it removed, and a spectrum cannot have its noise
  subtracted twice. A noise-subtracted spectrum has negative powers, so its
  plot uses a linear power axis.
  Both the subtraction level and the custom rms level use the displayed
  spectrum's units. A change of spectrum or normalisation can change
  their meaning. Explorer keeps your entries visible and asks you to
  re-enter each affected level before using it. The same check applies
  to older projects that did not record which spectrum a level belonged
  to. Clear the subtraction field to use ideal Poisson noise where valid.
- **Fractional rms in a band** gives ``compute_rms`` with its uncertainty, and
  the integrated power (``integrate_power_in_frequency_range``), after removing
  the ideal level, a custom level, or nothing when the noise was already
  subtracted. The rms includes whole bins with centres in the requested
  band. The integral weights bins by the portion of their width inside
  the band, so it can differ from the squared rms.

Significance and limits
-----------------------

The same pages test a stored power spectrum for periodic signals. Both tools
convert other normalisations to Leahy, and both refuse a spectrum whose white
noise was subtracted or that comes from data with Gaussian errors, because they
rely on the white-noise distribution of Poisson powers.

- **Significant powers** lists the frequencies whose false-alarm probability
  (``classical_significances``) is below a threshold, most significant first,
  with the Gaussian equivalent in σ. With trial correction, on by default, the
  probabilities are corrected for every frequency bin. The powers and the
  matching detection level can be marked on the plot.
  If a probability rounds to zero, use the displayed natural logarithm
  (ln p) when available. Stingray approximates the logarithm and Gaussian
  equivalent in the extreme tail. A finite log probability still depends
  on the noise assumptions below.
- **Modulation upper limit** (``modulation_upper_limit``) takes the highest
  power in a band, or in the whole spectrum, and gives the largest sinusoidal
  amplitude and pulsed fraction it allows at the chosen confidence. For an
  averaged spectrum it uses the photons per segment. Frequency-rebinned
  spectra are refused; compute the limit from the original single or averaged
  spectrum instead. Renormalizing that original spectrum remains supported.

These statistics assume nothing but white noise is present. Red noise or a
broad QPO produces many spurious detections.

*Send to* passes a result to the next step. A light curve can go to the power
spectrum or averaged power spectrum pages, and a power spectrum to the averaged
or dynamical pages. For event-based spectra the destination receives the
submitted photon selection, time bin and normalization. Sending an averaged
spectrum to the dynamical page also copies the submitted segment length.
Changes you made to the form after running the calculation stay on the
source page. When the result includes a source ID, replacing an observation
under the same name requires a new selection. Check the source yourself
for older records that only contain a name.

From **Colour Diagrams**, choose **Send to** and then **Light curve of
the intensity band** to count photons in the same energy or PI interval.
The light curve uses the submitted segment length as its time bin.
**Power colours** keeps the original detector and time selection across
the full passband. Check the Fourier bands against the segment length
and time resolution before computing. If you used one segment per
good-time interval, check the destination's bin or segment length yourself.

Both destinations check the original observation ID. If you delete an
observation and reuse its name, select the replacement explicitly. Saved
diagrams remain visible after reopening a project. Recompute the diagram
to start a new analysis from the restored observation.

Background jobs
---------------

Calculations that can take minutes run in a separate worker process. The job
panel shows progress and, where available, a preview of partial results. A job
can be cancelled at any time; cancelling stops the worker and every process it
started, and the job is shown as *cancelled*, not as failed. Each worker runs
under a memory limit, so a calculation that grows too large is stopped instead
of exhausting the machine.

Cancellation and worker memory checks continue while the backend prepares
and sends the analysis input. A large array may still take time to finish
serializing. The backend keeps the input memory reserved until the sender
has stopped. If the backend exits unexpectedly, the worker watches for
that loss and stops its child processes before exiting.

Spawned analysis workers also share a memory allowance. Admission reserves each
worker's complete cap and accounts for retained input allocations, counting
shared arrays once. Jobs wait before spawning when their allowance cannot fit;
waiting jobs remain cancellable. Default allowances leave room for the
renderer, backend state and other applications. This limits scientific worker
admission and retained inputs; it is not a hard RSS limit for the whole app or
for every imported dataset.

Moving between pages
--------------------

The latest successful result, submitted settings and warnings remain available
when moving to another page and returning. An analysis already in progress can
finish while its page is away. Its completion is accepted only while it still
owns that analysis request and backend session; a newer run, reset, project
restore or backend restart invalidates the old response.

Spectrum diagnostics belong to the exact parent result ID used to compute
them. Replacing that parent or leaving its panel invalidates pending diagnostic
responses. Completed diagnostics survive navigation and project saving,
including the noise line and significance markers belonging to that parent.

After a backend restart
-----------------------

Plots that were on screen stay visible but are marked read-only, and any action
that needs the backend asks for a current result. Completed diagnostics remain
visible beside their matching frozen parent. Late responses from the previous
backend cannot replace the frozen results. To keep a workspace between
launches, save it as a project (see :doc:`projects`).
