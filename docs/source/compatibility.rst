Stingray compatibility
======================

Supported releases
------------------

The application is developed against Stingray 2.3.2 and supports 13 releases:
2.2 (also written 2.2.0), 2.2.1 to 2.2.7, 2.2.9, 2.2.10, and 2.3.0 to 2.3.2.
Any other version, including pre-releases and development builds, is refused
when a project is saved or opened.

``pixi.toml`` and ``python-backend/requirements.txt`` allow only the newest
supported release, so updating the environment cannot install a Stingray that
cannot save projects. A test fails if either range admits a release outside the
supported set. To adopt a new Stingray release, add it to ``SUPPORTED`` in
``python-backend/services/project_compatibility.py``, to the CI matrix and to
this page, then widen both ranges.

Compatibility adapters
----------------------

Small adapters keep new calculations and exports consistent across releases.
They:

* bin events on the instrument clock in the same way on every release;
* on early readers, identify the unique RXTE PCA ``XTE_SE`` extension
  when the primary header lacks a mission, and use ``TIMEPIXR`` and
  ``TIMEDEL`` to apply missing photon centering exactly once;
* use the AstroSat LAXPC detector and keV energy columns on releases
  whose mission database omits those names, including detector-specific
  good-time intervals;
* propagate standard light-curve errors on both sides of Stingray's rebin-error
  fix;
* use the number of averaged spectra in the raw-coherence bias term;
* evaluate the intrinsic coherence one frequency at a time on 2.3.0, whose
  fallback kernels would otherwise take every value's type from the first
  frequency, and report it as unavailable before 2.3.0;
* back-port the low-count rms safety guard;
* filter by detector and time with explicit masks, because
  ``filter_detector_id`` only exists from 2.2.9 and ``filter_at_time_intervals``
  only from 2.2.4;
* fall back to 64-bit times where a release cannot handle extended precision
  (see :doc:`science`);
* give power confidence limits as central intervals with summed or averaged
  powers, as 2.3 does; earlier releases returned one-sided quantiles;
* pass measured powers to the upper-limit functions in the convention each
  release expects (2.2.9 read them as averages, other releases before 2.2.10 as
  sums), and divide by the per-segment photon count in the modulation upper
  limit, which releases before 2.2.10 overstated by √m for averaged spectra;
* request the third-order-cumulant bispectrum by name wherever Stingray offers
  a choice of estimator. Newer Stingray makes the Fourier-decomposition
  estimator the default and ignores the lag, window and scale settings unless
  the cumulant estimator is named.

Every upper limit on a signal power is checked against its definition. The
solver in 2.2.10 searches too narrow a range and misses the limit for many
powers summed or averaged over more than one spectrum or bin; such a limit is
reported as unavailable, with a note to use 2.3.0 or newer, rather than shown.

They also keep repeated FITS commentary cards when serialising, and drop FITS
reader options that an older release does not accept.

Stingray 2.3.0 has a Numba import regression. The application leaves that
fallback mode in place, evaluates the documented coherence expression directly,
and accelerates the unchanged Zhang dead-time coefficient kernels with Numba
when it is available.

Adapters never recompute saved results: saved values, IDs and records are kept
as they were.

When the installed release lacks a capability, for example a mission
conversion, the application reports it as unavailable rather than failing
silently.

Checking several releases
-------------------------

``scripts/scientific_compatibility.py`` runs the full backend suite or the
declared focused suite under separately installed Stingray releases. For the
qualification workflow, follow :doc:`qualification`. To check selected
releases, install each into its own folder with the scientific interpreter:

.. code-block:: bash

   python -m pip install --no-deps --target /path/to/sr-2.2.10 stingray==2.2.10

then pass one ``--runtime VERSION=DIRECTORY`` per release. An empty directory
means the release installed in the interpreter:

.. code-block:: bash

   python scripts/scientific_compatibility.py --coverage full \
     --runtime 2.2.10=/path/to/sr-2.2.10 --runtime 2.3.2= \
     --jobs 2 --output /path/to/new/evidence --workdir /path/to/new/work

``--require-supported`` checks that all 13 releases were included. With
``--install-runtimes``, the runner can populate a new ``--runtime-root`` with
the supported Stingray packages alone. Each release gets its own working
folder because older Stingray releases write probe files with fixed names.

The output includes ``results.json`` (schema
``stingray-explorer.compatibility.v3``), per-release logs and JUnit XML. It
records declared coverage, source and evidence digests, actual runtime
versions, warning summaries, process exits and exact observed skip reasons.
Strict qualification requires every applicable mission and optional reader
case to run. Full and focused results can overlap.

Hosted backend CI uses the explicitly selected ``--portable-ci`` option with
one release and full coverage. Its report includes exact unavailable evidence
in ``pending_evidence_skips`` and sets ``release_qualified`` to false. Cases
with missing private mission files or dependencies must match the declared
case, reason and runtime capability. Exceptional operational failures can be
verified with isolated controlled local engineering regressions. Such evidence
is distinct from observations of live archive outages. Scientific calculations
and mission workflows continue to use genuine mission observations.
Unrecognized or missing skip identities and test failures still fail the run.
Use the strict default with verified mission inputs for release qualification.

To check project interchange, run the following from the repository root.
Use a new output directory and supply the actual release string for each
installed runtime. An empty path selects the running Python installation.

.. code-block:: bash

   python python-backend/tests/run_project_compatibility_matrix.py \
     --runtime 2.2.10=/path/to/sr-2.2.10 --runtime 2.3.2= \
     --directory /path/to/new/project-matrix

Each runtime writes the RXTE PCA M82 excerpt as a project and as legacy
inline JSON. The two event selections use PI below 64 and PI at least 64,
with the same intersected GTIs and TDB clock. Each reader checks the
events, 0.125 s light curve, spectra, 8 s averages, dynamical spectrum,
bispectrum and saved identities. It also checks the export columns and
resaves to a temporary file to verify the version history. Rebinning by
two is compared with direct Stingray and independent bin means. The latter
allow for floating-point overlap at measured bin edges. Cross-spectrum
errors propagate separately for the real and imaginary components.

Continuous integration
----------------------

``.github/workflows/cross-platform.yml`` runs on every push to ``main`` and on
pull requests:

* the full backend suite on Ubuntu for each of the 13 releases and on
  macOS for 2.3.2, with a standalone qualification manifest for each job;
* the renderer and Electron unit tests, type checking, ESLint and the
  production build, with a desktop source qualification manifest;
* exchanging projects between Ubuntu (2.2.10) and macOS (2.3.2), with
  Windows (2.2.10) included when selected. The readers use 2.2.10.
  Every reader must restore the AstroSat Crab event columns, clock and
  identity. The RXTE M82 project must also reopen unless the saved split
  epoch requires an incompatible floating-point format. In that case the
  check requires an explicit precision error, unchanged input and no
  partial import. This refusal is recorded separately from successful reads;
* a repository check that no ``AI_DOCS/`` or ``.claude/`` path is tracked.

The scientific stack is pinned in ``ci/scientific-constraints.txt`` and the
test dependencies in ``ci/test-requirements.txt``. The backend jobs install
``python-backend/requirements.txt`` without its Stingray line, because that
line admits only the newest release and each job installs its own; a test
fails if the requirements CI installs would refuse a release in the matrix.

Windows
-------

The Windows secure export workflow checks NTFS grants, publication and FITS
snapshot cleanup on pull requests to ``main``. The complete Windows version
matrix and desktop build remain opt-in through ``include_windows``.

An open memory mapping can prevent Windows from removing a temporary FITS
file. The importer detaches borrowed columns before adjusting the photon
clock. RXTE calibration can also leave the input slice reachable through
temporary tracebacks. The importer collects those cycles before cleanup.
For a focused Windows check, run the following from the repository root
on a local NTFS volume with the development dependencies installed.

.. code-block:: console

   python -m pytest -q python-backend/tests/test_fits_snapshot_lifetime.py python-backend/tests/test_windows_mission_files.py

The checks cover the RXTE M82 and AstroSat Crab excerpts described in
:doc:`qualification`. Confirm that all cases execute on Windows. The NTFS
publication checks skip on other systems. A local run on Windows Arm64
with x64 Python covers the filesystem behaviour under emulation. Native
x64 packaging, installation and removal require separate verification.

Windows source installs need the Microsoft Visual C++ v14 runtime, which the
scientific extension wheels use; without it NumExpr and PyTables may fail to
import.

Future upstream diagnostics
---------------------------

The manual Cross-platform compatibility workflow has an optional upstream
preview diagnostic. It installs the current Stingray development revision
in its own job against the existing scientific constraints, reports the
actual resolved upstream commit and version, and checks the live API inventory
and a focused measured timing subset. It does not change the supported release
matrix or project compatibility policy. Diagnostic failures are non-blocking;
new versions need their own scientific and project qualification before support.

Reading the API inventory
-------------------------

Run ``python scripts/parity_manifest.py`` against the installed release.
The report includes older and future entries so its total can exceed the
number of installed symbols. A page, panel, option or export identifies a
renderer route with a matching backend identifier. Use
``python scripts/parity_manifest.py --suggest-used`` to locate calls with
the same name as a planned method. Check the receiver at the reported
locations. Several unrelated classes implement methods such as ``rebin``.

A ``workflow`` entry identifies a related calculation. It links the route
to a separate backend function and makes no claim of numerical equivalence
to every option of the upstream API. For example,

* :doc:`pulsar` describes the acceleration grid evaluated at the arrival
  times, the light-curve dispersion search with occupied phase bins, and
  the exposure-corrected first-harmonic maximum. The acceleration grid
  does not run an FFT acceleration search. The phaseogram measures a
  maximum without fitting a template.
  The overlap-and-save routines in the inventory support Stingray's FFT
  convolution. They have no separate controls. Interbinning and FFT
  search powers are calculation helpers for the FFT search. The event
  H-test stores the harmonic sums and chosen order for each frequency.
  Stingray's cumulative event-harmonic array is an internal step of that
  statistic. Binned-event and Gaussian-profile statistics are separate.
* Time filters on event inputs retain one selected observation with its
  full set of good intervals. On stored light curves, trimming retains
  complete accepted bins, joining requires compatible disjoint samples
  and rebinning propagates the supplied measurement errors. These
  controls cover specific operations on observations. They do not
  expose arbitrary arithmetic on generic time series.
* The Astropy adapter in :doc:`utilities` projects verified count
  curves and checks the original clock, flux and errors on return.
  The optional xarray and Lightkurve workflows use the same verified
  table exchange. Their independent Python environments were exercised
  with measured RXTE data, as documented there. Import of an arbitrary
  Astropy count table remains a separate planned method.
* The event partition workflow splits a stored observation by detector, good
  interval or measured time window. Arbitrary nested GTI-list iterators and
  direct partitioning of large FITS files into multiple output files remain
  distinct from that workflow.
* :doc:`modeling` describes the bounded PSD fits, including up to four
  Lorentzians, and the constant Poisson rate with measured live time.
  The complex delay fit uses a single nonnegative magnitude and one delay.
  General user-defined models and arbitrary cross-spectrum likelihoods
  remain outside those controls.
* The complex covariance in :doc:`science` is a function of frequency
  for a specified pair of inputs. An energy-resolved complex covariance
  spectrum is a distinct calculation and remains listed separately.
* The baseline offset control in :doc:`utilities` calls the Stingray ALS
  baseline operation, which uses robust scatter and constant-offset
  fitting internally. The scientific light-curve transform preserves
  chronological sampling. Ordering time bins by their measured counts
  would violate that sampling requirement.
* The energy-transfer calculation in :doc:`simulator` creates a fresh
  Stingray Simulator for each specified set of response channels. It
  records predictions for every channel with the original driver and
  response parameters. Upstream methods that retrieve or delete channels
  from a mutable Python Simulator object have no separate controls.

Several other symbols are implementation details of workflows still in
the inventory, including the Lomb–Scargle Fourier kernels, template-fit
model derivatives, the mean harmonic-phase minimization objective, and
the abstract likelihood and posterior classes. The general Gaussian-process
work remains planned, with its numerical diagnostics to be exposed through
the renderer as part of that workflow.

Internal helpers include constructors reached through other Stingray
methods, generic object introspection, exception classes, and file operations
handled by the desktop permission and publication checks. The ``planned``
entries retain options without verified routes. Among the current scientific
boundaries are direct FITS/iterable partitioning and arbitrary time-series
arithmetic, joint cross-spectrum iterators, additional dynamical cross
diagnostics, Lomb–Scargle cross spectra, energy-resolved complex covariance,
and the logarithmic rebinning of GTI-corrected periodograms. The current
FAD workflow stores corrected power arrays and diagnostics. Reconstruction
of typed Stingray periodograms from an arbitrary FAD table remains separate.
Additional boundaries include standalone FITS GTI-table loading, automatic
segment-size estimation, arbitrary likelihoods and general Gaussian-process
models, period-derivative conversion and binary ephemeris file input,
binned pulsar statistic variants and template fitting, and the general
spectroscopy API. Generated observations and energy transfer follow the
methods in :doc:`simulator`; the generic Stingray event and inverse-CDF
simulation interfaces and additional model shapes have their own entries.
The newer-release bispectrum and Fourier estimators, portable-table
functions, acceleration-search grid and statistical functions remain in the
separate newer-release inventory until qualification of the release that
provides them. Existing bispectrum, data exchange, pulsar and statistical
controls have their own supported-release entries. The inventory cannot
establish release readiness or scientific agreement.

Distribution and optional components
------------------------------------

The first distribution target is the Apple Silicon ZIP described in
:doc:`macos_distribution`. The following choices apply to this target.

* Intel macOS builds are deferred pending native dependency, installation
  and scientific checks. Numeric archive tests under translation cover
  only the tested representations.
* A DMG is configured as a possible builder output. Distribution is
  deferred until the disk image, copy to Applications, trust checks and
  cleanup have been tested on a clean host.
* Automatic updates are deferred. Keep project snapshots and install a
  verified release manually. An updater would need its own authenticated
  release channel, recovery checks and protection for unsaved work.
* Windows installers and Linux packages require separate native
  qualification, including dependencies, launch, file access and removal.
  A project exchange or an unpacked build covers only part of that work.

The dashboard runs several observations and exports a local Python
replay script as described in :doc:`analysis`. Notebook generation and an
unattended runner for new observations are deferred. The replay verifies
an existing snapshot. For the scope of pandas,
HENDRICS and the optional xarray and Lightkurve adapters see
:doc:`utilities`. Keep the optional adapters outside the required desktop
installation. The verified Lightkurve environment has a different pandas
requirement from the desktop runtime.

Validation records
------------------

The first dated compatibility records are in ``docs/validation/``. Records of
later validation runs are archived outside the repository, and Git ignores new
files written to that folder.
