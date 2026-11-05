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
   * - Event List
     - A summary of a loaded event list: times, energies, GTIs and metadata.
   * - Light Curve
     - A binned light curve from an event list (``EventList.to_lc``), with
       rebinning and GTI handling.
   * - Power Spectrum
     - ``Powerspectrum`` of a light curve, in Leahy, fractional rms, absolute
       rms or no normalisation, with linear or logarithmic rebinning.
   * - Avg Power Spectrum
     - ``AveragedPowerspectrum.from_lightcurve`` over fixed-length segments.
   * - Cross Spectrum
     - ``Crossspectrum.from_events`` between two event lists or two bands.
   * - Avg Cross Spectrum
     - ``AveragedCrossspectrum.from_events`` over fixed-length segments.
   * - Dynamical Power Spectrum
     - ``DynamicalPowerspectrum``: power against frequency and time. Long
       calculations can run as a cancellable background job.
   * - Coherence
     - Raw coherence of an averaged cross spectrum, bias-corrected with the
       number of averaged spectra.
   * - Time Lags
     - Time lag against frequency (``AveragedCrossspectrum.time_lag``), with
       uncertainties.
   * - Cross Correlation, Auto Correlation
     - ``CrossCorrelation`` and ``AutoCorrelation`` of light curves.
   * - Dead Time Corrections
     - The Zhang et al. model correction of a power spectrum, and the Fourier
       Amplitude Difference (FAD) correction from two independent detectors.
   * - Bispectrum
     - ``Bispectrum`` of a light curve.
   * - Power Colors
     - Per-segment power colours following Heil, Uttley & Klein-Wolt (2015);
       see :doc:`science`.
   * - Covariance Spectrum, Avg Covariance Spectrum
     - ``CovarianceSpectrum`` against a reference band.
   * - RMS, Lag and Excess Variance Spectra
     - ``RmsSpectrum``, ``LagSpectrum`` and ``ExcessVarianceSpectrum``:
       variability against energy.
   * - Variable Energy Spectrum
     - Counts, fractional rms and lag against energy, from one set of
       parameters.

The **Modeling** (Model Builder, MLE and MCMC fitting), **Pulsar** (period
search, phase folding, phaseogram) and **Simulator** pages are placeholders for
work that is still planned.

Results
-------

Every result has a unique ID, the ID of the backend session that made it, and a
frozen record of its inputs and of the settings you asked for and the settings
actually used (for example a segment length rounded to whole bins). Editing the
form, or a later failed run, never relabels a plot already on screen.

Rebinning or deriving a product makes a new result that names its parent; it
never overwrites the original, and a stored name cannot silently be reused.

Power-spectrum tools
--------------------

Once a power spectrum or averaged power spectrum is stored under a name, its
page offers these tools. Renormalising and subtracting white noise each store a
new derived spectrum.

- **Rebin presets** fill in a common logarithmic fraction (0.01 to 0.1) or
  linear factor (2 to 16).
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
- **Fractional rms in a band** gives ``compute_rms`` with its uncertainty, and
  the integrated power (``integrate_power_in_frequency_range``), after removing
  the ideal level, a custom level, or nothing when the noise was already
  subtracted.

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
- **Modulation upper limit** (``modulation_upper_limit``) takes the highest
  power in a band, or in the whole spectrum, and gives the largest sinusoidal
  amplitude and pulsed fraction it allows at the chosen confidence. For an
  averaged spectrum it uses the photons per segment.

These statistics assume nothing but white noise is present. Red noise or a
broad QPO produces many spurious detections.

*Send to* passes a result to the next step. A light curve can go to the power
spectrum or averaged power spectrum pages, and a power spectrum to the averaged
or dynamical pages.

Background jobs
---------------

Calculations that can take minutes run in a separate worker process. The job
panel shows progress and, where available, a preview of partial results. A job
can be cancelled at any time; cancelling stops the worker and every process it
started, and the job is shown as *cancelled*, not as failed. Each worker runs
under a memory limit, so a calculation that grows too large is stopped instead
of exhausting the machine.

After a backend restart
-----------------------

Plots that were on screen stay visible but are marked read-only, and any action
that needs the backend asks for a current result. To keep a workspace between
launches, save it as a project (see :doc:`projects`).
