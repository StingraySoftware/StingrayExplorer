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

This workflow performs no barycentric or binary-orbit correction and no time
scale conversion. A declared time system, reference frame or ephemeris is input
provenance; missing metadata remains unknown. Use an appropriate corrected
event list before applying a physical pulsar ephemeris.

Check the warnings when selecting the observation. They identify local and
Earth-based references, missing or unfamiliar TIMEREF, time scales that need
checking against the timing solution, missing Solar System ephemerides for
barycentric data and missing or zero MJDREF. TDB with a SOLARSYSTEM label
alone cannot verify which corrections were applied. New results retain these
warnings with their original source metadata.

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

Period search
-------------

Declare minimum and maximum frequencies and a frequency count. The result records
the complete actual trial grid. The two search statistics are:

* **Epoch folding**: the recorded phase-profile statistic at each frequency,
  with its binning and exposure treatment.
* **Z squared n**: the unbinned event statistic using a declared harmonic count.
  Its trigonometric sums use the event phases directly rather than a binned
  approximation.

The search retains every statistic and its candidate table. Selecting a
candidate fills the corresponding frequency, exact epoch and source identity in
the folding or phaseogram draft. Candidate frequency is a sampled-grid result;
the page does not infer an unbiased frequency estimate or confidence interval
from the width of a displayed peak.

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
integration, along with separately specified coherent Poisson pulsations and
homogeneous-Poisson null observations. Tests cover boundaries, empty bins, sparse
and gapped observations, large clock values, epoch translations and complete
project/export round trips. The Simulator's damped stochastic oscillator is not
an exact coherent-pulsar truth model.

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
