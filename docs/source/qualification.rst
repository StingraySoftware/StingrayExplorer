Release qualification
=====================

The qualification runner executes the existing test suites, scientific
checkers and Electron harnesses. It records their results against a source
snapshot and assembles a manifest for the required checks. The local release
profile supports native Apple Silicon candidates. The Intel macOS candidate
code and locked environment are retained for future native verification, and
Intel macOS release qualification is deferred. The source and CI profiles
can run on their respective supported hosts.

Tools and working directories
-----------------------------

Install the locked Pixi development and default environments and the npm
dependencies for the checkout as described in :doc:`installation`. Use a
scientific interpreter with the test dependencies for source checks and the
locked default interpreter for freezing the backend. They can be separate
interpreters. Check that both start and can import their required packages
before starting qualification. Recreate an invalid prefix explicitly from the
existing lock and verify its imports before passing it to the runner.

Source checks require Node.js, npm, pytest, Ruff, Sphinx and actionlint. Local
native qualification additionally requires a native macOS graphical session,
the native Electron binary, Apple's ``codesign`` and ``ditto`` utilities, and
Playwright in a separate tool directory. The host scientific interpreter
supplies fixtures, process monitoring and independent export readers. The
application launches its embedded backend and uses its bundled runtime.

Future Intel macOS qualification can use the existing ``osx-64`` lock on an
actual Intel Mac. Intel macOS is currently unqualified.
The candidate records the ``x86_64`` Python and native launcher architecture,
checks both Mach-O launchers and names the archive ``macos-x64``. A running
x86-64 process translated by Rosetta is rejected by the qualification host
check. Allow the normal macOS ad-hoc signing operations only with explicit
signing authorization. The separate Package 10 distribution rehearsal is
bound to the previously qualified Apple Silicon Package 9 artifact; an Intel
release requires its own independently audited baseline and final distribution
acceptance.

The following example runs from the checkout. Put the work and evidence in a
new directory with enough space for builds, the archive, extraction, profiles
and exports. Set ``qual_actionlint`` to the absolute path of the installed
`actionlint <https://github.com/rhysd/actionlint#quick-start>`_ binary.

.. code-block:: bash

   qual_run=$(mktemp -d "${TMPDIR:-/tmp}/stingray-qualification.XXXXXX")
   qual_python="$PWD/.pixi/envs/dev/bin/python"
   qual_runtime="$PWD/.pixi/envs/default/bin/python"
   qual_node=$(command -v node)
   qual_npm=$(command -v npm)
   qual_ruff="$PWD/.pixi/envs/dev/bin/ruff"
   qual_actionlint=$(command -v actionlint)
   "$qual_python" -m venv "$qual_run/docs-tools"
   "$qual_run/docs-tools/bin/python" -m pip install -r docs/requirements.txt
   "$qual_npm" install --prefix "$qual_run/playwright" --save-exact \
     --ignore-scripts --no-audit --no-fund playwright@1.65.1

Use an explicit ``--root`` for a checkout other than the one containing the
runner. The path options accept absolute paths. Relative paths depend on the
directory from which the command is invoked. The qualification run owns its
work and evidence directories. Keep previous release archives and validation
records in their original locations.

Preflight and source validation
-------------------------------

A preflight checks the host, interpreters, installed tools and required file
locations for the selected profile. It saves the source and preservation
baselines for the run. Source validation executes the full backend, renderer
and measured mission renderer suites, TypeScript, renderer and Electron ESLint, Ruff, strict Sphinx,
actionlint, the production build and adversarial tests of the qualification
tooling. Run preflight and source checks with the same explicit settings:

.. code-block:: bash

   "$qual_python" scripts/qualify_release.py preflight --profile source \
     --output "$qual_run/source" --workdir "$qual_run/source-work" \
     --python "$qual_python" --node "$qual_node" --npm "$qual_npm" \
     --docs-python "$qual_run/docs-tools/bin/python" \
     --ruff "$qual_ruff" --actionlint "$qual_actionlint"

   "$qual_python" scripts/qualify_release.py source \
     --output "$qual_run/source" --workdir "$qual_run/source-work" \
     --python "$qual_python" --node "$qual_node" --npm "$qual_npm" \
     --docs-python "$qual_run/docs-tools/bin/python" \
     --ruff "$qual_ruff" --actionlint "$qual_actionlint"

   "$qual_python" scripts/qualify_release.py collect --profile source \
     --output "$qual_run/source"

``source --subset desktop`` and ``source --subset backend`` run only the
corresponding check groups. ``source --subset static`` runs Ruff, strict
Sphinx, workflow lint and qualification-script regression checks without
repeating backend or renderer suites. It records those four actual gate
receipts; the complete source profile still requires every source gate.
Choose the source profile for the complete source suites. The full source profile also requires the measured mission renderer
suite using the same scientific and desktop runtimes as its other source
checks. A skipped observation-derived scenario leaves this gate incomplete.
It requires the verified mission observations documented in the desktop
acceptance README; the hosted desktop-only profile does not make this claim.
A desktop-only hosted run also records individually enumerated native
fault-control gates from ``scripts/renderer_pending_evidence.json``. The
actual test receipt must contain exactly those pending identities. The
limited hosted result carries the reasons and cannot qualify a release.
The combined source and local release profiles reject pending renderer
evidence even when all executed tests pass.
A production renderer build belongs to source validation. Frozen
workers and native workflow execution require their own gates.

The default full backend selection records explicit skips for repository
hygiene cases that invoke Git. Use ``--allow-git`` where Git execution is
authorized, as in the cross-platform workflow. The workflow lint gate uses
actionlint's own rules and records its version. ShellCheck and Pyflakes are
outside that gate.

Supported Stingray releases
---------------------------

The full run provisions all 13 supported Stingray releases into separate,
run-owned directories from SHA-256-pinned wheels. It uses the selected
scientific Python for the other dependencies. To use prepared installations,
pass ``--runtime-root`` with one directory per release. For example:

.. code-block:: bash

   for qual_version in 2.2 2.2.1 2.2.2 2.2.3 2.2.4 2.2.5 2.2.6 2.2.7 \
       2.2.9 2.2.10 2.3.0 2.3.1 2.3.2; do
     "$qual_python" -m pip install --no-deps \
       --target "$qual_run/stingray-runtimes/$qual_version" "stingray==$qual_version" || break
   done

The focused matrix uses the repository's declared scientific and workflow
test selection. Choose ``--coverage full`` to run the entire backend suite for
every release. For standalone testing of one or more releases, see
:doc:`compatibility`. A full backend run and a focused matrix exercise
overlapping cases. Read their counts by suite and installed release.

Full local candidate
--------------------

The full invocation starts with local-release preflight. To check prerequisites
separately, use ``preflight --profile local-release`` with the same tool
options. The default compatibility selection is focused. Keep the candidate
output paths fresh. When custom paths are omitted the runner records where it
builds the application and archive.

.. code-block:: bash

   "$qual_python" scripts/qualify_release.py full \
     --output "$qual_run/local-release" --workdir "$qual_run/release-work" \
     --python "$qual_python" --runtime "$qual_runtime" \
     --node "$qual_node" --npm "$qual_npm" \
     --tools-dir "$qual_run/playwright" \
     --docs-python "$qual_run/docs-tools/bin/python" --ruff "$qual_ruff" \
     --actionlint "$qual_actionlint" \
     --app "$qual_run/candidate/Stingray Explorer.app" \
     --archive "$qual_run/candidate/stingray-explorer-macos-arm64.zip"

   "$qual_python" scripts/qualify_release.py verify --profile local-release \
     --output "$qual_run/local-release"

The runner also exposes individual ``compatibility``, ``candidate``, ``frozen``,
``native`` and ``portable`` steps. Use the same evidence and work directories
for steps contributing to one manifest and pass the same candidate paths.

When only Electron or renderer inputs change, ``candidate`` can reuse an
accepted raw frozen backend outside the new work directory. Supply both
``--reuse-raw-backend`` and ``--reuse-raw-receipt-sha256`` with the exact
prior raw bundle and its accepted receipt digest. The runner verifies the
scientific source and runtime identity, native architecture, full bundle
bytes and dependency closure before rebuilding the application. The new
candidate still receives its own application and archive receipts; the
original raw bundle stays unchanged.
``collect --profile local-release`` checks that all required gates have current
passing evidence. Use ``--help`` on a step for its options.

The native harnesses use the shipped application and exercise the core
workspace, PSD modeling, posterior sampling, PSD assessment, Simulator and
Pulsar. The assessment, Simulator and Pulsar also run separate fresh-profile
reopens with scientific-request counters. Independent readers verify stored
arrays, matrices and metadata using the full exported ECSV, JSON and FITS
products. The extracted-app startup smoke checks the production renderer,
embedded backend, isolated runtime and normal exit. Named workflow acceptance
additionally requires the corresponding workflow harness.

Evidence and failure handling
-----------------------------

``run.json`` uses the ``stingray-explorer.qualification-run.v1`` schema and
records the source and preservation baselines. Each numbered attempt under
``gates/`` contains a ``receipt.json`` with schema
``stingray-explorer.qualification-attempt.v1``, its SHA-256, the command log
and any gate-specific evidence. The collected ``qualification-manifest.json``
uses schema ``stingray-explorer.qualification.v1`` and lists the required gates,
attempt history, accepted results and unresolved findings for its profile.

Gate evidence has its own scope, such as source, frozen backend, named native
workflow or portable startup. Test logs and JUnit XML keep warnings, failures
and test outcomes. The matrix includes the declared test coverage, runtime
versions, exact skip identities and allowances. Unexpected skips fail the
appropriate gate. Local source and release qualification also fail when
required mission or optional adapter evidence is unavailable.

Hosted backend CI explicitly requests ``--portable-ci`` for each full,
single-release run. The ``ci-backend`` collector preserves exact pending
cases and their reasons in the compatibility evidence, with
``release_qualified`` set to false. The local release collector requires the
strict compatibility evidence.

The candidate build receipt binds the backend executable and runtime tree to
the sources and dependencies used to build them. The application and archive
records bind those checks to bytes, modes, native signatures and symbolic links.
Extraction is checked against the application tree before startup. Runtime
gates require the actual process exit status and account for owned children;
forced failure cleanup still leaves a failed gate.

Retain failed attempts and diagnose their recorded errors. If a source file
changes, start a run for the new snapshot. If a candidate changes, rebuild and
validate that candidate's artifacts. Collection and verification use current
source and recorded file digests. Keep the complete evidence tree, work tree,
application and archive at the recorded paths for verification. An independent
final audit can recheck the evidence and archive and record its own findings
separately from the manifest.

CI and public release
---------------------

The cross-platform workflow uses the same qualification records for its
per-release backend checks and desktop source job. The packaged workflow
collects build, archive and frozen-worker evidence on native macOS arm64 and,
when selected, Linux x64. The local GUI workflow and extracted-app startup are
separate evidence. A lint check covers the workflow definitions.

Native Linux arm64 qualification uses the ``linux-aarch64`` Pixi lock on an
actual aarch64 Linux host. The candidate and ``ci-frozen`` preflight accept
this architecture, and the candidate archive name includes ``linux-arm64``.
The ordinary Linux package command below produces the configured AppImage,
DEB and RPM artifacts on that native host. Before recording platform
acceptance, verify the ELF machine and bundled dependency receipts, install
and remove the packages on their applicable systems, launch the extracted
application, and compare actual mission workflows and complete reopened
exports with independent calculations on the same recorded clock and GTIs.

.. code-block:: bash

   pixi install --locked
   npm ci
   npm run package:linux -- --arch=arm64

The local macOS candidate uses ad-hoc signing. A public macOS release still
requires Developer ID signing, notarization, and Gatekeeper acceptance on a
clean machine. Hosted CI execution, any other claimed platform or architecture
acceptance, and publication each require separate observed evidence.

RXTE desktop comparison
-----------------------

Use the bundled ``files/data/xte_gx_test.evt.gz``, a processed RXTE PCA
GoodXenon excerpt of M82_ULX starting 2009-12-18T23:51:44. The file
omits the observation ID. Record this limitation. Identify the input by
the SHA-256 digest and four HDU checks in ``tests/mission_rxte.py``.
The following steps adapt the Stingray
`event list <https://docs.stingray.science/en/latest/notebooks/EventList/EventList%20Tutorial.html>`_
and `power spectrum <https://docs.stingray.science/en/latest/notebooks/Powerspectrum/Powerspectrum_tutorial.html>`_
guides to these measured photons.

#. In a fresh workspace, open the event file with the native menu.
   Keep the name ``xte_gx_test`` and load all 3,518 rows. Inspect both
   GTI warnings. For this file, 103 photons lie outside the good times.
#. In **Light Curve**, select that event list and all photons.
   Use 0.125 s bins and store as ``m82_lc``. Expect 792 bins.
#. Choose **Send to → Power spectrum**, select Leahy normalization,
   store as ``m82_power`` and compute. Expect 395 frequencies.
#. On that page set the GTI periodogram threshold to 3, the probe to
   1.375 Hz and the output to ``m82_window``. Compute and export this
   result to a new ECSV destination. Expect 395 rows.
#. In **Avg Power Spectrum** select the stored light curve. Set the
   segment length to 8 s, choose Leahy and store as ``m82_avg``.
   Expect 12 segments and 31 frequencies.
#. Save a new project. Record the result IDs. Restart the backend
   after a successful save, reopen the file in the empty backend and
   compare the IDs, settings and plots. Historical results stay read-only.
#. From ``python-backend``, run
   ``python -m tests.check_rxte_project PROJECT.srproj WINDOW.ecsv``.
   The checker compares the project against the installed Stingray version,
   original FITS histogram, Fourier sums, Poisson confidence limits and the
   uninterrupted sampling response.

The photon clock is TDB at the solar system barycenter. The event times
receive a half-tick correction of 2⁻²¹ s. Both GTI extensions explicitly
declare zero offset. Their intersection supplies the interval boundaries.
Stingray 2.3.2 also shifts the GTIs by half a tick when reading the events.
The direct comparison therefore sets the reference GTI to the intersection
of the original table bounds before binning. The checker requires exact
agreement for counts, time, frequency, Stingray powers and errors. The
independent double-precision transforms allow absolute and relative errors
of 10⁻¹² for roundoff in the order of summation and near Fourier nulls.

Fractional light curve bins
~~~~~~~~~~~~~~~~~~~~~~~~~~~

Follow the rebinning step in the Stingray
`light curve tutorial <https://docs.stingray.science/en/stable/notebooks/Lightcurve/Lightcurve%20tutorial.html>`_
with the same full-band RXTE curve. On **Light Curve**, select
``m82_lc`` under **Stored light curves** and click **View**. Enter
**Rebin factor** 1.5 and click **Rebin**. Expect 528 bins of 0.1875 s
and a warning about correlations. Choose **Export result**, check
the selected object is ``m82_lc_r1.5``, export as ECSV and save a new
project. From ``python-backend``, run
``python -m tests.check_rxte_rebin PROJECT.srproj CURVE.ecsv``.

The checker compares all centres, GTIs, counts, units, clock metadata
and parent IDs. Each group of three input bins yields two output bins,
each taking half the middle count. The reference uses
``Lightcurve.rebin(f=1.5)`` with floating-point counts and separately
reports any truncation in the integer path. Independent one-sigma
Garwood intervals and overlap-weighted quadrature allow relative
error 2 × 10⁻¹⁴ for quantile evaluation and summation. The count
and time arrays must agree exactly.

RXTE correlation peaks
~~~~~~~~~~~~~~~~~~~~~~~

Open the M82 Darwin project from ``scripts/project_platform_fixture.py``.
In **Cross Correlation**, choose ``a`` then ``b``, 0.125 s bins,
full mode and no normalization. Store as ``rxte_unique``. Expect
1,583 lags and −11.875 s. Switch to two bands of ``a``, using PI
[25, 26) and [26, 27), 24 s bins and the same mode and normalization.
Store as ``rxte_tied``. The four complete bins contain [10, 10, 7, 7]
and [5, 3, 10, 5] photons. Verify a warning and no shift indicator.

Use **Save As** and run ``python -m tests.test_rxte_correlation PROJECT``
from ``python-backend``. The checker verifies the original TDB samples,
GTI, source IDs, selections and lag axis in seconds. Require exact
agreement with ``stingray.CrossCorrelation`` on the arrays. Allow
absolute error 10⁻¹¹ counts² plus relative error 10⁻¹³ for direct
overlapping dot products with a different summation order. The tied
maxima both reach 5.25 counts² at ±48 s. Stingray reports the first,
−48 s. Explorer leaves the shift unset. This checks peak selection,
without inferring an astrophysical delay.

Reopen that project in a new session. Under **General I/O → Stored
results**, choose ``rxte_tied``, confirm both PI ranges and the warning,
then select ``rxte_unique``. Confirm both source IDs, 1,583 lags and
the shift. Use **Export selected result**, match the source ID, select
JSON and choose a new destination. Save a separate project snapshot.
Repeat the checker on the original project with
``--history SECOND_PROJECT --export JSON_PATH``. Match its digest to
the export receipt. Both stored records must be unchanged, and the
exported columns, units, shift, warnings and provenance must belong
to the earlier result.

To check display precision, start again with the unmodified M82 project.
On **Cross Correlation**, check that **Compute** requires both lists.
Select ``a`` and ``b``. In both sets of photon filters enter the time
interval ``503797855.03125, 503797855.0625`` in TDB seconds. Use
``0.000030517578125`` s (32 PCA ticks), same mode, no normalization,
and store as ``fine_shift``. Expect 1,024 lags and −0.000030517578125 s.
The two and one selected photons test display precision only.

Clear both time filters. Check that the earlier result indicates a
change of inputs. Use 32 s bins and variance normalization, and store
as ``undefined_shift``. Check for a warning about negative variance and
no shift. Switch to two bands of ``a``, 0.125 s bins and no normalization.
With [0.5, 3) and [2, 10) keV check the shared-photon warning. Change
the first upper bound to 2 keV. Check that the warning clears and
the previews show 28 and 844 events. Store as ``energy_shift`` and
expect 792 lags at a peak shift of zero.

Save a new project and run
``python -m tests.test_rxte_fine_shift PROJECT --controls``.
The checker verifies source identities, time intervals, units and exact
lag axes against Stingray. Allow absolute differences of 2 × 10⁻¹⁵
and 10⁻¹² counts² for the fine and energy-selected direct sums,
respectively, to accommodate summation order. The variance example
must preserve all three lag coordinates with undefined values.

RXTE bands with one exposure per row
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

From ``python-backend``, run
``python -m tests.test_rxte_rate_bands DIRECTORY/m82bands.lc``.
This bins the first 50 s of the common M82 GTI at 0.5 s in TDB.
The first bin keeps its first 15/16 and bin 10 its first half.
These are time selections in both bands. In **Data Ingestion → Light
Curve**, load **BANDS**, Band 1 (PHA ≥ 64) as ``m82bands``. Then select
**HARD** and load it as ``m82hard``. Keep the 0.9 exposure threshold.
Save as ``bands.srproj`` and run
``python -m tests.test_rxte_rate_bands DIRECTORY/m82bands.lc --project DIRECTORY/bands.srproj``.

The checker matches the two distinct results to the input digest
and to ``stingray.io.lcurve_from_fits`` on the equivalent scalar
**REFERENCE** extension. Require exact agreement on times, GTIs,
counts and the 99 accepted uncertainties. Count photons directly in
each selected interval and divide counts and their square roots by
the selected fraction. Of 817 photons, three fall in the rejected bin.
Stingray retains its raw error of √3 counts. Explorer flags that bin
and stores zero for both the measurement and its uncertainty.

To check import feedback, switch tables before choosing the second
name. The previous warning must disappear. Verify that trying to reuse
the first name fails and renaming clears that error. After loading
``m82hard``, change the exposure threshold to 0.5. The earlier warning
must disappear again. Load as ``m82half`` and save a new project.
Repeat the check with ``--capture DIRECTORY/imports.json`` and a new
output path to record the selections and warnings for renderer tests.
The three photons in bin 10 now contribute six corrected counts,
giving 820 over all 100 bins.

RXTE live fractions, background and baseline
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Continue with the same M82 observation in an empty session. From the
repository root, run
``python e2e/create_workspace_fixture.py DIRECTORY --corrections``
in an empty output directory. The two tables use pulse heights below
64 and at least 64. Both sample the first 32 whole seconds after
shifting MJDREF by 5830.99365234375 days to 55183.994348917826,
TDB, SOLARSYSTEM, JPL-DE430. Photon times include the half-tick
correction. Both source GTIs cover the selected interval. Keep the
first 15/16, 13/16 and 1/2 second in bins 0, 7 and 15 respectively
and the entire second in all other bins. These are selection cuts.
The control band tests arithmetic only. It cannot determine the
physical sky background or detector live time.

#. Load ``raw_signal.fits`` and ``raw_sky.fits`` through **Data Ingestion
   → Light Curve** with minimum exposure 0.75. Keep the suggested names.
   Each should report one excluded bin. Check that zero disables loading.
#. In **QuickLook Analysis → Light Curve**, view ``raw_signal``.
   **Correct exposure** with minimum 0.8 should yield ``clean`` with
   31 bins and a gap from 15 to 16 s. Check that 1.1 disables submission.
#. View ``clean`` and use **Subtract background → Separate light curve**.
   The same curve cannot be used twice. Choose ``raw_sky``, scale 0.25
   and output ``net``. View it and **Subtract baseline** with smoothing
   250, asymmetry 0.04 and six iterations. Check that 5.5 disables
   submission. View ``residual`` and change the draft to eight iterations
   without recalculating. Save as ``corrections.srproj``.
#. Run ``python e2e/check_workspace_products.py DIRECTORY --correction-project DIRECTORY/corrections.srproj``.
   Repeat the project option to check later saves.

The checker counts photons from both bands independently, then uses
`lcurve_from_fits <https://docs.stingray.science/en/stable/api.html#stingray.io.lcurve_from_fits>`_
on the same measurements with the ``RATE_ERR`` label changed in memory
to ``ERROR``. Accepted errors match exactly. Explorer zeros the rejected
error. Stingray leaves it unscaled. For the retained bins the net error
is the quadrature sum of the two scaled standard errors. Compare
`baseline_als <https://docs.stingray.science/en/stable/api.html#stingray.utils.baseline_als>`_
with offset correction disabled and a separate dense solve on each
side of the gap. Allow 10⁻¹⁰ relative and 10⁻⁹ counts absolute for
solver differences and cancellation near zero. Reported errors omit
baseline fit uncertainty and detrending correlations.

Reopen the project and view ``raw_signal``. Expect 32 rows, 31 accepted
bins, a break at 15.5 s and an accepted mean of 16.70 counts/s. Under
**Segment variability** use 8 s and store as ``rxte_runs``. Save a new
project and run
``python e2e/check_workspace_products.py DIRECTORY --segment-project PROJECT.srproj``.
The three complete segments start at 0, 16 and 24 s. The reader rejects
one low-exposure bin, and seven trailing bins precede the gap.

Compare `Stingray excess_variance <https://docs.stingray.science/en/stable/api.html#stingray.utils.excess_variance>`_
with ``normalization="none"`` and the same one-second bins and errors.
It uses divisor N for the scatter of the counts. The desktop uses
N − 1 for the sample variance of rates. For these bins add the sum
of squared deviations divided by 56 to the Stingray value. Leave
the noise term unchanged. Check all three signed results and their
axes and units. The last is negative, so its intrinsic rms and
fractional variability are undefined. Allow 10⁻¹³ relative and absolute
error for summation and subtraction.

Logarithmic power spectrum bins
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Start a separate workspace with the same unfiltered RXTE event list
``xte_gx_test`` to keep these object names distinct from the example above.

#. In **Power Spectrum**, set the time bin to 2 s and use Leahy
   normalization. Store as ``m82_power``. Expect 24 frequencies at
   1/98 Hz spacing. Rebin logarithmically with fraction 0.15 as
   ``m82_log``. Convert to fractional rms normalization and store
   as ``m82_log_frac``. Both derived results should show 11 frequencies
   with variable bin widths.
#. In **Avg Power Spectrum**, choose the event list with 0.125 s bins,
   8 s segments and Leahy normalization. Store as ``m82_avg``. Expect 31
   frequencies at 0.125 Hz spacing from 12 complete segments. Rebin
   logarithmically with fraction 0.2 as ``m82_avg_log``. Expect 11
   variable bins and 12 segments. Export this result as ECSV.
#. Save the project. From ``python-backend`` run
   ``python -m tests.check_rxte_widths PROJECT.srproj m82_avg_log.ecsv``.
   The checker compares all five spectra to Stingray and independently
   sums the discrete Fourier transform of 3,377 photons in the first
   98 s and 3,311 photons in the first 96 s. It checks geometric bin
   membership, mean powers and errors propagated in quadrature, using
   the same roundoff tolerances as above. In ECSV, multiply ``df`` by
   ``rebin_count`` to recover each displayed width in Hz.

For the cross-spectrum extension, reopen this project in an empty
backend. Confirm both power pages show the original IDs and disable
further rebinning. In **Cross Spectrum** and **Avg Cross Spectrum**
use **Two bands of one event list** with PI [0, 64) followed by
[64, 256), 0.125 s bins and Leahy normalization. Use 8 s segments
for the average. Store the originals as ``m82_single`` and ``m82_cross``.
Rebin each with log fraction 0.2 into ``m82_single_log`` and
``m82_cross_log``. Expect 25 and 11 frequencies, respectively.
Check that each page allows the first rebin and explains why another
would lose frequency weights. Export the averaged log result as ECSV
and save a new project. Run the same command with the new project,
the original power export and ``--cross-export m82_cross_log.ecsv``.
The checker verifies complex powers, component errors, phases, units,
weights and the previously saved power spectra. Small numbers of
averages limit statistical interpretation of the reported errors.

Two-band timing with the same observation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Continue with the reopened M82 project, following the
`Stingray cross spectra guide <https://docs.stingray.science/en/stable/notebooks/Crossspectrum/Crossspectrum_tutorial.html>`_.
In **Avg Cross Spectrum** choose **Two bands of one event list**.
For ``xte_gx_test`` select PI channels [0, 64) and [64, 256) in that
order. Use 0.125 s bins, 8 s segments and Leahy normalization.
Save as ``m82_cross``. There are 31 positive frequencies across 12
complete segments.

For the complex delay fit use 0 to 4 Hz. With the default 0.5 s limit
the maximum projection is negative throughout the interval, so the fit
should report that no positive amplitude is resolved. Repeat with a 4 s
limit and save as ``m82_delay``. This wider search illustrates the
effect of the search interval. More than 93 percent of the measured
power remains in the residuals. Do not interpret the fit as a detection.

Use **Send to** on the same averaged spectrum twice, once for **Time Lags**
and once for **Coherence**. Keep the inherited settings, leave iterative
intrinsic bias correction off and save as ``m82_lags`` and
``m82_coherence``. Save a new project and export each of the three named
analysis results to ECSV using its default filename in a new directory.
From ``python-backend``, run
``python -m tests.check_rxte_cross PROJECT.srproj --exports DIRECTORY``.
The checker compares the measured powers, phases, times, coherence and
uncertainties to Stingray and independent Fourier sums. It also checks
the fit with a separate Cartesian optimizer to 10⁻⁷ in delay and magnitude
to account for finite-difference precision. Expect only 11 finite lag
uncertainties and no defined intrinsic coherence. Twelve segments give
poor Gaussian statistics. Retain the low-count and low-segment warnings.

To check the rounded-window handoff, repeat the same two-band selection
with 0.0625 s bins, a requested 8.01 s segment and fractional
normalization. The saved result uses 12 complete 8 s windows and 63
positive frequencies. It records both requested and effective durations.
Both timing destinations inherit 0.0625 s bins and 8 s segments when opened
from this result. The request of 8.01 s remains in the original result's
provenance. The measured source, exact time window, complex powers and
error arrays can be checked independently by running
``python -m tests.test_rxte_cross_handoff`` from ``python-backend``.

Single cross spectrum and time lags
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Repeat the two PI selections in **Cross Spectrum** with the same bin
width and Leahy normalization. Save as ``m82_single`` and send it to
**Time Lags**. Keep the inherited single spectrum and save as
``m82_single_lags``. Check both time and phase views. Export both results
to ECSV with their default filenames and save a new project. Reopen
it and confirm that the incomplete-bin and unavailable uncertainty
warnings are still visible once each. From ``python-backend``, run
``python -m tests.check_rxte_single PROJECT.srproj DIRECTORY --renderer``
with the desktop dependencies installed.

The last 0.00435471534729 s cannot fill a bin. Use exactly the first
99 s of the common interval in the direct Stingray comparison. Passing
the entire interval to Stingray 2.3.2 changes the histogram edges while
retaining the nominal frequency spacing. Expect 1,781 and 1,634 photons
in 792 bins. Check all 395 positive frequencies below Nyquist and the
phase of the conjugate of the first transform times the second. Divide
phase by 2π times frequency for the delay in seconds. A single spectrum
does not supply averaged lag errors.

For a live warning check in **Coherence**, select the same bands and
bin width, 8 s segments and no iterative bias adjustment. Run as a
background job named ``m82_coherence``, export to ECSV and save a new
project. Add ``--coherence`` to the single-spectrum check. The raw
coherence and all masks must agree exactly. For its uncertainty, the
compatibility calculation evaluates √(g² m) in one step and Stingray
2.3.2 uses √(g²) times √m. Allow up to three units in the last place
for those two square roots and their product. The separate Fourier
check uses the same 10⁻¹² tolerances as above.

Two-band timing with NICER and NuSTAR
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The same Stingray cross spectra guide can be followed with the original
NICER observation 2300020114 (κ¹ Cet) and NuSTAR FPMA observation
30001023002 (4U 0142+61). Load the cleaned event files and retain their
recorded TT local clocks. Choose **Two bands of one event list** and
the following PI ranges and time selections on both channels:

* NICER, ``ni2300020114_0mpu7_cl.evt.gz``: PI [20, 100) and [100, 1500),
  ``187470884, 187470948`` in **Time intervals (s)**, dt 0.0625 s.
  With 16 s segments and Leahy normalization, expect four averaged
  segments and 127 positive Fourier frequencies. There are 717 and 240
  measured photons in the two bands.
* NuSTAR, ``nu30001023002A01_cl.evt.gz``: PI [35, 135) and [135, 1950),
  dt 0.25 s. Use ``133623621, 133623685; 133624255, 133624319`` as the
  time intervals in **Avg Cross Spectrum**. With 16 s segments and
  Leahy normalization, expect eight segments across the two GTIs and
  31 positive frequencies. The measured counts are 82 and 67 in the
  two bands. Keep the full cleaned detector aperture and the original
  spacecraft clock (``CLOCKAPP=False``).

For **Cross Spectrum**, use the first 64 s interval in each observation.
The single spectra have 511 and 127 frequencies, respectively. Use
**Send to → Time Lags** from each result. The averaged spectra can also
be sent to **Coherence**. Leave iterative intrinsic bias correction off.
Expect undefined averaged lag errors at frequencies with zero or invalid
coherence. The few averages limit statistical interpretation; retain the
reported warnings.

Run the measured reference checks from the repository root using the
development Python runtime:

.. code-block:: console

   python -m pytest python-backend/tests/test_mission_cross_reference.py -q

The checks verify the mission files' SHA-256 digests and FITS checksums,
the actual photon selections and Fourier grids, direct Stingray complex
powers and uncertainties, independent Fourier sums and noise-corrected
raw coherence. With Stingray 2.3.2, the intrinsic coherence masks and
any finite estimates and errors also agree. The optional NuSTAR case uses the
checksummed official HEASARC FPMA event file when installed in the
repository's mission fixtures or the configured observation archive.

PRESTO time series and read-only re-import
-------------------------------------------

Follow the `Stingray light curve example <https://docs.stingray.science/en/stable/notebooks/Lightcurve/Lightcurve%20tutorial.html>`_
and `event energy filter <https://docs.stingray.science/en/stable/api.html#stingray.events.EventList.filter_energy_range>`_
using the RXTE PCA M82 GoodXenon file identified above. Load it as
``m82``. In **QuickLook Analysis → Light Curve** create ``test`` with
0.125 s bins, energies from 2 inclusive to 8 exclusive in keV and
no other cuts. Keep the 99 complete seconds from the common GTI
starting at 503797844.7161176 s. The clock is TDB at the solar system
barycentre. No further correction is needed.

#. In **Utilities → I/O Functionality → Export / conversion** select
   ``test`` and PRESTO. Enter ``M82_ULX``, right ascension 148.958375°,
   declination +69.679444°, 2 and 8 keV, and diameter 3600 arcsec.
   Save the ZIP to a fresh path. These fields describe the selection.
#. Extract ``source.json`` in a new directory. Select **Use checksum for
   extracted source.json** and import the file as ``M82_readback``.
   Check the preview for 792 rows, with first counts 0, 0 and 9.
   Use **Save As** to preserve the project. Export the imported result
   to a new JSON file. Its SHA-256 must equal the original source receipt.
#. From ``python-backend`` run

   .. code-block:: console

      python -m tests.check_rxte_presto PROJECT.srproj M82-presto.zip M82_readback.json

The checker compares all 792 times in seconds and all 687 counts
exactly with ``EventList.to_lc`` and a separate count of FITS PHA
channels 5 through 18. The first bin starts at the reported MJD to
within half the last printed decimal place (5 × 10⁻¹⁷ d). The check
uses the stored clock precision. The saved curve supplies the Poisson
errors. Compare them exactly with Stingray and within 2 × 10⁻¹⁴
relative error for independent chi-square quantiles and subtraction.
The PRESTO count stream carries no error column. Reading the archive
here does not test a PRESTO installation.

XMM-Newton time filters
-----------------------

Use the local EPIC-pn timing light curve of GX 349+2,
``PN_source_lightcurve_raw.lc``. The
`ESA observation list <https://xmm-tools.cosmos.esa.int/external/xmm_mission_plan/odf_pps/catstrip_1501_1600.shtml>`_
identifies observation 0506110101 on 19 March 2008. The local reduction
has no FITS checksums. The checker pins its SHA-256 digest. The file is
not distributed here.

#. In **Data Ingestion → Light Curve** select HDU 1, RATE, all 226 bins
   of 100 s, minimum exposure 0.9. Keep TT, LOCAL and MJDREF 50814.
   Store as ``gx349_epn``. Check the warning about short GTIs.
#. Save as ``gx349.srproj`` in the same directory as the input. Reopen
   in an empty session. In **Utilities → I/O Functionality** export the
   stored light curve as ``gx349_epn.fits``. Save the reopened project
   as ``gx349-reopened.srproj``.
#. From ``python-backend``, run
   ``python -m tests.check_xmm_lightcurve DIRECTORY``. The checker follows
   the `FITS TIME filter <https://heasarc.gsfc.nasa.gov/docs/journal/axaf7.html>`_
   and calls `Stingray lcurve_from_fits <https://docs.stingray.science/en/stable/api.html#stingray.io.lcurve_from_fits>`_
   with ``gtistring="STDGTI04"``. It compares the timestamps and the
   RATE and ERROR columns multiplied by 100 s exactly. It checks all
   9,731 GTIs in each project and both copies in the export, including
   units, identity, warnings and FITS checksums. It also reads the
   export back through the light curve importer and requires the same
   per-bin errors, counts, time axis, clock and intervals.
#. In another empty session, load ``gx349_epn.fits`` as ``gx349_check``.
   The older export has no telescope or instrument on the DATA header.
   The importer recovers these labels from its metadata. Save as
   ``gx349-check.srproj``. Export that curve as ``gx349_check.fits``
   and check that the receipt shows 226 verified rows. Preview this
   second export and confirm XMM / EPN. Save a final snapshot as
   ``gx349-verified.srproj``.
#. Add ``--readback`` to the checker command. It checks all four
   projects and both exports, including exact array equality, a new
   result ID and the original export's SHA-256 as the new input.

The GTIs span 10,181.67374241352 s in total. This differs from the
9,958.76593266509 s header exposure. Neither is the duration of a
continuous observation. The longest GTI is under ten seconds, so no
single interval contains a complete 100 s bin.

RXTE PCA binned light curves
----------------------------

Follow the `Stingray light curve tutorial <https://docs.stingray.science/en/stable/notebooks/Lightcurve/Lightcurve%20tutorial.html>`_
with the Cyg X-2 Standard 1 and 2 tables if available locally. These
SAEXTRCT files are separate observations. Their headers omit the observation
ID. The comparison script identifies them by date and SHA-256 digest and
verifies all FITS checksums.

In **Data Ingestion → Light Curve**, load ``std1_ao9_01_01.lc`` from
2005-05-21 as ``cyg_std1`` and ``std2_ao9_01_00.lc`` from 2005-05-20 as
``cyg_std2``. Keep the RATE table and minimum exposure 0.9. Check for
timestamp shifts of +0.5 s and +8 s. The clock is TT, LOCAL, with MJDREF
49353.000696574074 and zero TIMEZERO. Save a new project. From
``python-backend`` run
``python -m tests.check_rxte_cyg DIRECTORY --project PROJECT.srproj``.
Without the project option the checker exercises the file reader. Add
``--explicit`` to exercise the reference-epoch override.

Stingray 2.3.2 returns the leading edges in these files. Apply the
`RXTE bin-center correction <https://heasarc.gsfc.nasa.gov/docs/xte/abc/time.html>`_
before constructing the reference light curve. Check exact equality
with centers independently reconstructed from all three STDGTI rows of
each file. Expect 3,434, 3,540 and 3,477 one-second bins, then 217
sixteen-second bins in each interval of the second observation. Compare
the recorded errors and rates in counts per second after multiplying
both by the bin width. The squared errors recover counts to a relative
tolerance of 5 × 10⁻¹⁵ for floating-point rounding in the source files.

For a time-domain fit, use **Fit a light curve in the time domain**
on the modeling page. Choose ``cyg_std2`` and **Gaussian process (OU)**.
Use a fixed stationary rms of 100 counts/s and a correlation time of
64 s. Store as ``cyg_ou``, export to ECSV and save a new project.
Run ``python -m tests.check_rxte_ou DIRECTORY PROJECT.srproj cyg_ou.ecsv``.
The checker uses the original observation and a dense covariance matrix
with independent measurement variances on its diagonal. It keeps both
gaps in elapsed time. The expected mean rate is 2412.38278 ± 10.94933
counts/s for this choice of kernel. The uncertainty is conditional on
the fixed kernel parameters. The independent Cholesky solution and
the recursive implementation must agree within absolute and relative
tolerances of 10⁻¹² for double-precision summation. The saved columns
and their ECSV copies must agree exactly.

Multitaper comparison
---------------------

Follow the `Stingray multitaper example <https://docs.stingray.science/en/stable/notebooks/Multitaper/multitaper_example.html>`_
using the full-band RXTE curve above. Send ``m82_lc`` to **Power spectrum**
and select **abs**. In **Multitaper spectrum**, keep NW at 4 and turn on
**Use adaptive weights**. Store as ``m82_adaptive``. Expect seven tapers
and a smoothing half-width of 4/99 Hz. Use **Export result** to write
ECSV, then save a new project. From ``python-backend``, run
``python -m tests.check_rxte_multitaper PROJECT.srproj m82_adaptive.ecsv``.
The checker compares the input photons, bin centres, GTIs, counts, errors,
all 395 spectral rows, taper concentrations, units and provenance. It
also evaluates direct sine and cosine sums with iterative weights and
leave-one-out estimates. The separate short-grid regression in
``tests/test_multitaper.py`` constructs the tapers independently from
the concentration matrix.

In a fresh profile reopen the project. Verify that the original ID,
the two plots and the settings survive without starting another job.
Reusing the same output name must be refused. Turn adaptive weighting
off, store as ``m82_fixed``, save both products to a new project and
export the fixed-weight ECSV. Recheck the adaptive export against this
second project and run
``python -m tests.check_rxte_multitaper BOTH.srproj m82_fixed.ecsv --fixed``.
The products must have distinct IDs and the same input curve ID.

For the rebinning example, enable adaptive weights with NW 4 and
absolute normalization. Set **Multitaper rebin factor** to 7, store as
``m82_rebin``, export ECSV and save a new project. Run
``python -m tests.check_rxte_multitaper PROJECT.srproj m82_rebin.ecsv --rebinned``.
Expect 56 rows, three omitted frequencies and seven tapers. The checker
compares each row to ``Multitaper.rebin(f=7, method="mean")`` exactly
and to independent grouped trigonometric sums with absolute and relative
tolerances of 1e-12 for differing summation order. The short-grid tests
also check 98 and 100 measured time bins. Stingray 2.3.2 on Apple silicon
produced 13 groups instead of 12 for factor 4 and six instead of seven
for factor 7, respectively. Require complete groups in both cases.

Bayesian blocks comparison
--------------------------

Use the full-band RXTE curve above. On **Light Curve**, expand
**Bayesian blocks**, leave the penalty at 4 and store as ``m82_blocks``.
Expect nine blocks with 3,415 photons across 99 seconds. The first
block spans the first two bins, has no counts and has a positive
upper rate limit. Export the named result to ECSV, save a new project
and reopen it. Check the source ID, plot and penalty before running
``python -m tests.check_rxte_blocks PROJECT.srproj m82_blocks.ecsv``
from ``python-backend``.

The checker uses Stingray for event reading and binning. For this
observation all eight interior change points agree with
`Astropy Bayesian blocks <https://docs.astropy.org/en/stable/api/astropy.stats.bayesian_blocks.html>`_
using event fitness and the same penalty. The measured bin edges extend
the two outer boundaries by 0.0625 s each. See :doc:`science` for the
exposure convention. Check the time axes and counts exactly. The
independent chi-square limits allow a relative tolerance of 10⁻¹²
for quantile evaluation. The short-interval regression separately
compares every partition of twelve observed bins.

PSD simulation comparison
-------------------------

Start from the full-band RXTE M82 curve above (792 bins at 0.125 s).
Store the single Leahy spectrum as ``m82_psd`` and its 8 s segment
average as ``m82_average``. Use the original ungrouped bins. Fit a
constant to the average over 0.5 through 3 Hz, starting at 2 with
bounds 0.001 and 100. Store the fit as ``m82_fit``.

In **Simulator → Simulate from PSD**, use fractional rms 0.4 and seed
1909 throughout. Save the following results and export each to ECSV.

* Use **Stored PSD fit** on the average with ``m82_fit`` and store
  ``m82_tk``. Expect 64 samples with mean 4.31120 counts per bin.
* Use **Measured powers** on the single spectrum for ``m82_measured``,
  then **Power law** with index 1 for ``m82_powerlaw``. Each has 792
  samples with mean 4.31187 counts per bin.

Save a new project. From ``python-backend``, run the three comparisons.

.. code-block:: console

   python -m tests.check_rxte_psd_simulation PROJECT.srproj m82_tk.ecsv
   python -m tests.check_rxte_psd_simulation PROJECT.srproj m82_measured.ecsv --name m82_measured
   python -m tests.check_rxte_psd_simulation PROJECT.srproj m82_powerlaw.ecsv --name m82_powerlaw

Follow the array-input method in the
`Stingray Simulator tutorial <https://docs.stingray.science/en/stable/notebooks/Simulator/Simulator%20Tutorial.html>`_.
Use one segment, no red-noise extension, zero power at Nyquist and no
additional Poisson draw. Require exact time and count arrays for the
same software versions and seed. The checker independently bins photons,
reconstructs the Leahy powers and verifies the constant against the mean
of the fitted powers (relative tolerance 10⁻⁶ for optimization). Explicit
sine and cosine sums allow 10⁻¹¹ count absolute error for rounding across
hundreds of terms. Check the relative time in seconds, frequencies in Hz,
dimensionless shape, masked padding and source identities. These are
model draws conditional on the measured spectrum or sampling. They
have no per-bin measurement uncertainties.

Variable energy, QDP and XSPEC comparison
------------------------------------------

Open the RXTE PCA M82 GoodXenon observation described above as
``m82``. Keep both GTIs intersected as recorded, with no photon cuts.
On **QuickLook Analysis → Variable Energy Spectrum**, set the time
bin to 0.0625 s, the segment to 8 s, and the frequency range to
0.1–1 Hz. Select seven logarithmic bands from 0.5 to 80 keV.
Leave both reference fields blank. Store as ``m82_bands`` and compute.

The seven counts are 0, 27, 268, 489, 554, 923 and 904. The count
spectrum uses all selected good times. The 12 complete Fourier
segments cover 96 s of that interval, with 3,311 of the 3,415
good-time photons before energy filtering. The first two bands have
insufficient counts for rms. The first lag and three lag uncertainties
are missing. Retain the finite lags even when their errors are absent.
In the XSPEC fitting files exclude channels marked ``QUALITY=1``.
The original values remain available in ``source.json``.

Use **Export result** to save an XSPEC ZIP. Switch to QDP, confirm
that the destination is cleared and save to a new file. Save the project
under a fresh name. From ``python-backend`` run

.. code-block:: console

   python -m tests.check_rxte_bands PROJECT.srproj m82_bands.qdp m82_bands.zip

The checker compares the common selection and clock to the original
RXTE input. It applies the GTI to the direct reference before calling
`CountSpectrum, RmsSpectrum and LagSpectrum <https://docs.stingray.science/en/stable/_modules/stingray/varenergyspectrum.html>`_.
It compares the energy axes exactly and all measurements and errors
with relative and absolute tolerances of 2 × 10⁻¹³. The independent
histogram and FFT check uses frequencies 1/8 through 7/8 Hz, the
full-band reference and magnitude-weighted mean frequency. Allow
2 × 10⁻¹² relative and 2 × 10⁻¹⁴ absolute for differences in summation
and noise subtraction. Match missing values exactly. QDP and JSON
must recover the original numbers. Allow 10⁻⁷ relative error for
single-precision FITS values. This checks the response and spectra
on disk. Loading the bundle in XSPEC remains a separate release check.

Native energy forms and missing measurements
---------------------------------------------

Load the original RXTE PCA M82 event file as ``m82`` with OGIP/FITS.
Leave all photon selections empty. Follow the
`Stingray energy spectrum methods <https://docs.stingray.science/en/stable/_modules/stingray/varenergyspectrum.html>`_
with five linear bands over 0.5–10 keV, 8 s segments and 0.1–1 Hz.

#. In **RMS Energy Spectrum** use 0.1 s bins and fractional normalization.
   Store as ``rms run``. Expect four finite points and a low-count warning.
   Submit the same name again. Check the original ID and plot remain
   visible when Explorer refuses the second request.
#. In **Lag-Energy Spectrum** use 0.01 s bins. Store as ``lag_default``
   with no reference limits. Enter 2 keV for the lower limit alone.
   Check **Compute** is disabled. Enter 4 keV for the upper limit
   and store as ``lag_reference``. Expect five lags in seconds with
   three missing uncertainties.
#. In **Variable Energy Spectrum** use 0.1 s bins and leave both
   reference limits empty. Store the default result as ``bands_default``.
   Change the energy limits to 106–110 keV and store as ``bands_sparse``.
   Expect counts of 3, 0, 9, 0 and 6, one finite lag and no finite rms.
   Store a 0.5–1.1 keV result as ``bands_empty``. Check all five zero
   counts remain visible and both missing panels have explanations.
#. Save a new project. From ``python-backend``, run the following check.

.. code-block:: console

   python -m tests.check_rxte_energy_forms PROJECT.srproj

Compare the six records and three visible results to the original
photons, direct Stingray results and independent histograms and FFTs.
Require matching identities, axes, units, selections and missing values.
Use the Fourier tolerances above. The full GTI contributes 3,415 photons
to the count spectrum before energy cuts. The twelve complete segments
use 3,311 of those photons before per-band filtering. See :doc:`analysis`
for the low-count rule and the version differences in lag uncertainties.

RMS and covariance amplitude units
----------------------------------

With the same unfiltered M82 observation named ``m82``, use three
**linear** bands from 0.5 to 80 keV. Keep 0.0625 s bins and 0.1–1 Hz
with the reference band blank. On **Avg Covariance Spectrum** store
the 8 s absolute result as ``m82_avg``. On **Covariance Spectrum**
store the single-segment absolute result as ``m82_cov``. On **RMS
Energy Spectrum**, use 8 s segments and store absolute and fractional
results as ``m82_rms`` and ``m82_fractional``. Check that editing the
normalization marks the earlier result as changed until you compute.

Save a new project. Run ``python -m tests.test_rxte_energy_units PROJECT``
from ``python-backend``. For an older input project with a matching
absolute averaged covariance named ``legacy_avg``, export that earlier
result to JSON and add ``--legacy ORIGINAL JSON`` to the check.
Compare the digest to the receipt. The earlier saved record must stay
unchanged. Its exported measurement and uncertainty should both carry
``ct / s``. Fractional rms and its error are dimensionless.

The checker matches the original event clock, good times and identity,
then compares the axes and both columns with
`Stingray RMS and covariance <https://docs.stingray.science/en/stable/_modules/stingray/varenergyspectrum.html>`_.
Use absolute and relative tolerances of 2 × 10⁻¹³. Independent NumPy
FFTs use 12 segments of 8 s with seven frequencies each or one segment
of 99 s with 89 frequencies. Allow 2 × 10⁻¹² relative and 2 × 10⁻¹⁴
absolute for summation and noise subtraction. The upstream cross-spectrum
calculation can warn about a square root in the unused phase error.
All three covariance amplitudes and their own errors are finite here.

Energy-resolved excess variance comparison
-------------------------------------------

With the original RXTE M82 events, use **Photon selection → More
filters → Extra GTIs** on both **Light Curve** and **Excess Variance
Spectrum**. Enter these four intervals in mission seconds. Use a
time bin of 0.125 s on both pages.

.. code-block:: text

   503797844.716117620, 503797844.747367620
   503797844.762992620, 503797844.778617620
   503797844.809867620, 503797844.825492620
   503797844.841117620, 503797864.841117620

Generate ``m82_short``. Expect 744 photons over 160 complete bins and
37.20 counts/s. The first three intervals contain no complete bins.
Compute ``m82_xs`` with two linear bands from 1 to 27 keV and
normalization ``none``. At 7.5 keV expect 2.292916 ± 0.590897 counts
squared. At 20.5 keV expect −1.234165 counts squared and an undefined
uncertainty. Change the draft to ``fvar`` and confirm the signed result
keeps its axis, units and ID. Export it to ECSV and save a new project.
From ``python-backend`` run the following command.

.. code-block:: console

   python -m tests.check_rxte_variance PROJECT.srproj m82_xs.ecsv

The checker uses the band light curves from
`Stingray ExcessVarianceSpectrum <https://docs.stingray.science/en/stable/_modules/stingray/varenergyspectrum.html#ExcessVarianceSpectrum>`_
and calls ``excess_variance`` on the complete bins. In 2.3.2 the
constructor discards the spectrum returned by its calculation, which
also includes unobserved bins. Compare the selected counts and times
exactly. Allow relative error of 10⁻¹² and absolute error of 10⁻¹⁴
for the independent Poisson confidence limits and propagated errors.

Bayesian excess variance comparison
-----------------------------------

On the same RXTE M82 curve at 0.125 s, expand **Bayesian excess
variance** and store as ``m82_variance``. Expect all 792 bins, a
median near 0.01956 dex and a central 80% interval near 0.01136 to
0.04129 dex. Check the warnings about independent bins, missing
background measurements and the prior boundary. Save a fresh project
and export the posterior as ECSV. From ``python-backend`` run
``python -m tests.check_rxte_bexvar PROJECT.srproj m82_variance.ecsv``.

The checker verifies the original photons, the 15 distinct count
likelihoods against Stingray and direct Poisson probabilities, and
the saved arrays, units and provenance against the export. It uses
Gauss–Legendre integration for the mean and Simpson integration on a
finer log-scatter grid. Require absolute CDF differences below 0.005
and relative percentile differences within 0.5% to allow for grid
discretization. See :doc:`science` for the difference between this
deterministic posterior and samples from the Stingray tutorial.

Harmonic waveform comparison
-----------------------------

Follow the `Stingray power spectrum tutorial <https://docs.stingray.science/en/stable/notebooks/Powerspectrum/Powerspectrum_tutorial.html>`_
with the RXTE M82 curve above and fractional rms normalization.
Use 3,415 photons in the first 792 complete 0.125 s bins. In
**QuickLook → Light Curve**, view ``m82_lc`` and open **Harmonic
waveform**. Check that bin 198 disables computation. Choose bin 8,
keep 64 phase samples and store as ``m82_wave``. Expect frequencies
8/99 and 16/99 Hz and a mean rate of 34.4949 counts/s. Export ECSV,
save a fresh project and run the following from ``python-backend``.

.. code-block:: console

   python -m tests.check_rxte_waveform PROJECT.srproj m82_wave.ecsv

The checker compares the saved view, result and ECSV, including units
and the selected GTI. The rms of each harmonic equals the square root
of its fractional power times the Fourier resolution. Direct complex
sums and a time-bin calculation of the rate and its uncertainty must
agree to relative and absolute tolerances of 1e-12 for roundoff.

The checker also prints the phases from Stingray 2.3.2
``spectroscopy.get_parameters``. Its nearest-frequency search assumes a
sorted array, but the negative FFT frequencies follow the positive
ones. On this observation it reports −0.268990 rad twice from index
791. Explorer uses positive indices 8 and 16 directly. Their phases
are −0.419123 and −2.705062 rad. See :doc:`science` for the conversion
to Stingray's waveform convention.

Streamed segment comparison
----------------------------

Use the RXTE M82 event list ``xte_gx_test`` with both original GTI
tables and no additional selection. In **Avg Power Spectrum** choose
0.125 s bins, 8 s segments and Leahy normalization. Store the ordinary
result as ``m82_full``. Enable **Stream segments** and the cancellable
job option. Use ``m82_stream`` for the new name. Cancel while running,
verify that the previous spectrum retains its ID, then retry. Check
that a running job shows no failure notice. After completion, export
the streamed result to ECSV and save a separate project. Run this
from ``python-backend``.

.. code-block:: console

   python -m tests.check_rxte_stream PROJECT.srproj m82_stream.ecsv

Expect 3,311 photons in 12 complete segments, 31 frequencies at
0.125 Hz spacing and distinct result IDs. Require exact agreement with
Stingray's averaged power from the same binned photons. Compare powers
and uncertainties with an explicit complex sum to absolute and relative
tolerances of 1e-12 for numerical roundoff. The check includes the
renderer, source clock and GTIs, plus all six ECSV columns and units.
This comparison exercises loaded events. Large-file performance and
memory during file reading require separate measurements.

RXTE colour and fractional rms
------------------------------

Use the bundled RXTE M82 observation and the GTI and TDB conventions
described above. Follow **Try the bundled event list** in the data guide.
Keep the names ``example``, ``demo`` and ``demo_power`` and export
``demo_power.ecsv``. Use the same unfiltered event list for both steps below.

#. In **Colour Diagrams** turn off **Colour 2**. Use keV, soft band
   [1, 5), hard band [5, 80), intensity [1, 80) and 8 s segments.
   Store as ``m82_color``. Check that the diagram and accessibility
   value both identify Colour 1. Toggle Colour 2 on and off and confirm
   that the preferred second colour returns only while enabled. Check
   again after reopening the project. Expect 12 segments covering 96 s.
   These settings follow the Stingray
   `EventList colour and intensity methods <https://docs.stingray.science/en/stable/api.html#stingray.events.EventList.get_color_evolution>`_.
   Set ``dt=0`` on the detached reference photons for time-based
   segmentation. Keep the original frame time on the observation.
#. Follow the fractional rms step in the
   `spectral timing example <https://docs.stingray.science/en/stable/notebooks/Spectral%20Timing/Spectral%20Timing%20Exploration.html>`_,
   adapting the grid to this short observation. In **RMS Energy Spectrum**
   use 0.125 s bins, 8 s segments, [0.125, 3.5) Hz, two linear bands
   from 1 to 80 keV and fractional normalization. Store as ``m82_rms``.
   Expect energy centres at 20.75 and 60.25 keV.
#. Save a fresh project containing all four results. Export the two
   analyses as ``m82_color.ecsv`` and ``m82_rms.ecsv`` alongside the
   power spectrum. From ``python-backend`` run
   ``python -m tests.check_rxte_walkthrough PROJECT.srproj DIRECTORY``.
   Repeat on a second project saved after export to confirm the same IDs.

The checker requires exact agreement with direct Stingray arrays and errors,
the renderer payloads and ECSV measurements. It checks the source IDs,
units and count histogram. The independent hardness calculation uses
Stingray's linear sum of relative Poisson errors, allowing 2 × 10⁻¹⁵
relative rounding error. Fractional rms uses a direct Fourier sum over
harmonics 1 through 27 with the same absolute noise residual and uncertainty
formula as Stingray 2.3.2. The relative tolerance of 2 × 10⁻¹² allows for
summation order and noise subtraction. The Leahy comparison uses 10⁻¹²
absolute and relative tolerance for Fourier bins near zero.

Event join and clock mismatch
-----------------------------

Follow the Stingray
`EventList.join API <https://docs.stingray.science/en/stable/api.html#stingray.events.EventList.join>`_
using the RXTE M82 observation and interval conventions above. In
``python-backend``, run the following command with a new directory name.

.. code-block:: console

   python -m tests.check_mission_join /path/to/observations --prepare

The input project contains all RXTE photons split by PI into ``low``
[0, 64) and ``later`` [64, 256). The second band uses
``change_mjdref`` to express the same times relative to an epoch 0.125 days
later. The third input is the 1,000-row AstroSat LAXPC Crab excerpt
``laxpc_file_read.fits`` in Stingray 2.3.2, observation
``C07_014T01_9000005314`` from 2022-08-25. This UTC excerpt has no GTI
table. In this join check, use it for clock rejection and preservation
of the input.

#. On a fresh desktop, choose **Home → Load Data**. Open
   ``join-inputs.srproj`` from the File menu. Check that the catalog shows
   1,828, 1,690 and 1,000 events without a manual refresh.
#. In **Derive event lists → Join**, choose ``low`` and ``crab``, leave GTI
   handling at **Infer** and request ``combined``. Expect a TIMESYS error
   and no new product. Deselect ``crab`` and select ``later``. The error
   must disappear before submitting again. Keep the output name.
#. Create the event list. Check the success message, both parent names,
   3,518 events and one GTI. Export ``combined`` as ``combined.ecsv`` in
   **Utilities → I/O Functionality**. Save a fresh project as
   ``joined.srproj`` in the same directory and run the check.

.. code-block:: console

   python -m tests.check_mission_join /path/to/observations --snapshot joined.srproj --export combined.ecsv

Expect exact equality to the original rows and to a direct Stingray
join after aligning both reference epochs. The shift is exactly 10,800 s.
Stingray 2.3.2 can treat these different epochs as close enough to skip the
shift when joining directly. The check compares seconds, keV, PI, detector
IDs, GTI, clock metadata, parent identities and lineage. No binning,
normalization or uncertainty estimate applies to this operation.

Pulsed fraction with energy units
---------------------------------

Use the RXTE M82 observation and GTIs described above. Follow the
`Stingray folding API <https://docs.stingray.science/en/stable/api.html#stingray.pulse.fold_events>`_
and `phase exposure API <https://docs.stingray.science/en/stable/api.html#stingray.pulse.phase_exposure>`_.
In ``python-backend``, prepare a fresh project containing the original
observation and the same measured photon energies expressed in eV.

.. code-block:: console

   python -m tests.check_rxte_pulse_bands pulse-input.srproj --prepare

#. Open the project. In **Pulsar → Phase Folding** select ``m82_eV``.
   Leave the epoch blank (first GTI start), use 1 Hz with zero derivatives
   and eight phase bins. This is a timing comparison only.
#. Open **Pulsed fraction by band**. Use **Energy (keV)** with edges
   ``3, 10, 31``. Leave the model confirmation unchecked. Store as
   ``m82_bands`` and choose **Measure pulsed fractions**.
#. Expect 726 and 1,072 photons and fractions of 15.897% and 17.647%.
   There are 103 arrivals outside the GTI and 1,617 good-time arrivals
   outside these two bands. Check the quantization warning and unavailable
   bounds. Export ECSV, save a new project and run the comparison.

.. code-block:: console

   python -m tests.check_rxte_pulse_bands pulse-results.srproj m82_bands.ecsv

The checker compares all arrival times, measured energies, GTIs, phase
centres and profile counts exactly. Use uncorrected Stingray histograms
and verify their square-root count errors separately. Explorer records
counts and phase exposures in seconds. Use the complete GTI, including
the photon-free tail, for both exposure calculations. Normalize by
the maximum only to compare with Stingray's relative exposure.
Allow 10⁻¹⁴ relative error for normalization and rate ratios. The
quantized input gives no pulsed-fraction confidence limits.

Window edges and apparent acceleration
---------------------------------------

Use the RXTE M82 observation and TDB conventions above. Follow the
`Stingray pulsar search guide <https://docs.stingray.science/en/stable/notebooks/Pulsar/Pulsar%20search%20with%20epoch%20folding%20and%20Z%20squared.html>`_
for the harmonic statistic. Use unbinned ``pulse_phase`` and ``z_n_events``
with two harmonics. In ``python-backend`` run

.. code-block:: console

   python -m tests.check_rxte_scan scan-input.srproj --prepare

#. Open the input and select **Pulsar → Period Search**. Choose
   ``m82_phase``, leave the epoch blank, and set 7.95–8.05 Hz,
   five frequency samples and two harmonics. Open **Acceleration and
   transient searches**. Use **Constant acceleration** from
   −37474.05725 to 74948.1145 m/s² with seven trials. Store as
   ``m82_acceleration`` and choose **Search pulsation grid**.
#. Expect a maximum near 175.408 at 8 Hz and 37474.05725 m/s².
   **Fold acceleration candidate** should carry the 44-photon source,
   first GTI epoch and −0.001 Hz/s into Phase Folding. These photons were
   selected within 0.01 cycles of phase 0.125 using this timing solution
   over the first 64 seconds. This checks coherence and the derivative
   sign only. No astrophysical significance follows from this selection.
#. Return to Period Search and switch to ``m82_window``. The old
   candidate should be disabled. Choose **Transient pulsations**, use
   0.3 seconds per window and retain the frequency and harmonic settings.
   Store as ``m82_transient`` and run. The GTI ends at the 21st
   recorded photon, which is excluded. Its start is 0.9 seconds earlier,
   rounded to native precision. The three windows must contain 13, 0
   and 7 photons. The middle row should have five missing powers.
#. Export this second result to ECSV and save both in a separate project.
   Verify the archive and export from ``python-backend``.

.. code-block:: console

   python -m tests.check_rxte_scan scan-results.srproj m82_transient.ecsv

Check both frequency axes and every populated statistic against Stingray
2.3.2 exactly. Allow 10⁻⁹ absolute error for independent complex sums
because their trigonometric arguments include whole cycles. Inspect
the acceleration and derivative units, the exact window boundaries
in seconds from MJDREF and the ECSV missing values. Add ``--catalog``
with a new JSON path to regenerate the renderer comparison inputs.

Refine and fold a measured peak
--------------------------------

Use the two-harmonic grid from the
`Stingray search guide <https://docs.stingray.science/en/stable/notebooks/Pulsar/Pulsar%20search%20with%20epoch%20folding%20and%20Z%20squared.html>`_
with the measured RXTE M82 input and the frequency limits below.
The guide uses ``z_n_search`` with binned phases. The desktop uses
``pulse_phase`` and ``z_n_events`` on individual photons. Compare
like-for-like with that unbinned statistic. This check assesses a
selected maximum and its conditional error. It establishes no detection.

From ``python-backend``, use new paths for every output.

.. code-block:: console

   python -m tests.check_rxte_refinement refine.srproj --prepare

#. Open the project and choose **Pulsar → Period Search**. Select
   ``m82_gap``. Of the 3,518 original photons, 720 fall in the two
   selected intervals [0, 9) and [14, 25) s after the original GTI start.
   Leave the epoch blank to use that TDB start. Leave both derivatives
   zero and calibration off.
#. Set 1.96–2.04 Hz with 21 samples. Choose **Z²ₙ (unbinned)**,
   two harmonics, 16 bins and **Refine strongest peak**. Store as
   ``refined`` and run **Search periods**. Expect a grid maximum at
   2.024 Hz, a fit at 2.022310934 Hz and a conditional error near
   0.002401224 Hz. Export this result as ``refined.ecsv``.
#. Return to Period Search and use **Fold refined peak**. Check the
   transferred frequency and epoch 503797844.7161176204681396484375 s
   after MJDREF. Run **Fold events** as ``pulsar_fold``. Export to
   ``pulsar_fold.ecsv`` and save both results as ``paired.srproj``.
#. Compare every grid ordinate, phase profile, exposure and source ID.

.. code-block:: console

   python -m tests.check_rxte_refinement paired.srproj refined.ecsv --fold pulsar_fold.ecsv

The check refits the local maximum by direct complex sums, omitting one
photon at a time for the jackknife. Allow 10⁻⁹ Hz for optimizer convergence
and 1.5% for the difference between the finite jackknife and first-order
influence estimates. Use raw ``fold_events`` counts with square-root errors.
Scale Stingray's relative ``phase_exposure`` over the two full GTIs to
20 seconds. Compare with direct cycle intersections to 10⁻¹³ s, allowing
for summing partial cycles. Check rates and errors in counts per second
to 10⁻¹³ relative.

Pulse recovery with recorded photons
-------------------------------------

Reopen the original RXTE M82 project from the pulsed-fraction example.
Follow the Rayleigh statistic in the
`Stingray pulsar search guide <https://docs.stingray.science/en/stable/notebooks/Pulsar/Pulsar%20search%20with%20epoch%20folding%20and%20Z%20squared.html>`_.
Use `z_n_events <https://docs.stingray.science/en/stable/api.html#stingray.pulse.z_n_events>`_
with one harmonic for the direct comparison. The guide's accelerated
binned search uses a different phase approximation. Use all 3,415
good-time arrivals, with the original TDB clock and first GTI start.

#. In **Simulator → Pulse recovery**, select **m82**. Check that amplitude
   1.1 blocks the action. Restore 0.25 and choose 1.25 Hz, step 0.0025 Hz,
   16 steps per side, peak phase 0.125 cycles, 32 trials and seed 1909.
#. Store as ``m82_recovery``, run and inspect both plots. Expect 11 of
   32 peaks at 1.25 Hz and the other 21 at 1.2525 Hz. The control has
   zero central peaks. The conditional 95% intervals are 20.41–51.69%
   and 0–10.72%. Each pair uses 2,695–2,781 recorded photons.
#. Export the 33 rows to ECSV. Save a separate project and run from
   ``python-backend`` with Stingray 2.3.2.

.. code-block:: console

   python -m tests.check_rxte_pulse_recovery recovery-results.srproj m82_recovery.ecsv

Check archived times and GTIs, source identity, frequency in Hz, observed
powers, trial means, sample deviations, peak counts and metadata. Compare
with direct Stingray phases and powers and independently sum complex
phasors from time offsets. Allow absolute error 10⁻¹⁰ for differences in
trigonometric argument reduction, relative error 10⁻¹⁴ for sample scatter
and absolute error 10⁻¹⁴ for Wilson bounds. ECSV arrays should agree
exactly with their archived values.

Independent detector dead-time comparison
------------------------------------------

Open the original ``join-inputs.srproj`` from the preceding example.
Use all 1,000 Crab arrivals in their recorded order, UTC seconds at
MJDREF 55197. See ``tests/mission_astrosat.py`` for the file digest.
There are 453 photons from detector 1 and 547 from detector 2.
The excerpt has no exposure table or FITS checksums. Compare individual
arrivals only. The duration here is an illustrative setting.

#. In **Data Ingestion → Derive event lists → Dead time** select
   ``crab``, leave 0.0025 s, and enable **Independent window per detector ID**.
   Enter ``crab`` as the new name and confirm creation is disabled.
   Change it to ``crab_dead`` and create the product. Expect 236 events.
#. Use the same input with **Paralyzable detector** enabled. Store as
   ``crab_par``. Expect 79 events. For comparison, one shared clock
   would retain 191 and 58 events respectively.
#. Export both results as ASCII ECSV from their catalog entries. Save
   a new project as ``crab-results.srproj``. Reopen it in a fresh session
   and check both switches, parent, duration, labels and counts.
   From ``python-backend``, run the checks with the saved paths.

.. code-block:: console

   python -m tests.check_crab_deadtime crab-results.srproj crab_dead.ecsv
   python -m tests.check_crab_deadtime crab-results.srproj crab_par.ecsv --paralyzable

For each ID separately, follow the
`Stingray EventList.apply_deadtime example <https://docs.stingray.science/en/stable/api.html#stingray.events.EventList.apply_deadtime>`_
with the measured times and the same duration and model. Require
exact agreement with the saved rows and an independent elapsed-time
check using one last-trigger timestamp per ID. Check seconds, keV,
detector order, missing GTIs, source lineage and export identities.
There is no binning, normalization or uncertainty estimate. The
1 µs regression also checks the tied pair at indices 987 and 988.

NuSTAR response and cross-mission refusal
-----------------------------------------

Follow the Stingray
`read_rmf <https://docs.stingray.science/en/stable/api.html#stingray.io.read_rmf>`_
and
`pi_to_energy <https://docs.stingray.science/en/stable/api.html#stingray.io.pi_to_energy>`_
API examples using the NuSTAR response in Stingray 2.3.2 at
``stingray/tests/data/test.rmf``. The FITS filename card identifies Caltech's
``nuAdet3_20100101v002.rmf``, dated 2012-07-09. The response is a calibration
file with no observation ID. It cannot establish the calibration of an
individual exposure.

#. Open the input project from the event join walkthrough above. In
   **Utilities → I/O Functionality → RMF utilities**, choose the response.
   Set **PI channel** to 64 and inspect. Look for NuSTAR, FPMA, DET3,
   channel type PI, 4,096 channels from 0 to 4,095 and one match at
   approximately 4.18 keV.
#. Choose the RXTE **low** event list as the source. Try saving a calibrated
   copy under an unused name. Expect a mission mismatch with no new event
   list. Even full numerical channel coverage cannot validate this pairing.
#. Run ``python -m pytest -q tests/test_mission_response.py`` from
   ``python-backend``. The check validates all three FITS checksums and data
   sums, the file digest, all PI channels, both energy bounds and all
   midpoints. It covers the utility and FITS, ECSV and HDF5 imports.

The independent midpoint calculation promotes both bounds to float64
before addition. Require exact agreement with that result. For the direct
Stingray comparison, allow half a float32 machine epsilon relative and
no absolute tolerance because 2.3.2 adds float32 bounds before division.
This comparison has no time axis, GTI, binning or statistical uncertainty.

RXTE mixed and partial imports
------------------------------

Use the M82 observation, Stingray event list guide and GTI conventions
from the RXTE desktop comparison. From ``python-backend``, run
``python -m tests.check_rxte_batch prepare PATH`` with a new directory.
The exports use the observed energies in eV, masking energies for PI ≥ 64.

#. In an empty workspace, select ``channels.ecsv`` and then the original
   ``xte_gx_test.evt.gz``. Clear **Apply same settings to all files**.
   Open settings for the second file and enter the note
   ``RXTE PCA M82_ULX GoodXenon_2s``. Select **Partial loading**,
   **Event Count**, start index 100 and count 256.
#. Remove the ECSV entry. Verify the remaining settings still show
   OGIP, the note and both numbers. Collapse the panel and load.
   Keep the default name ``xte_gx_test``.
#. Add ``channels.hdf5``, enable shared settings and add the original
   FITS file. Name the FITS list ``m82_full``. Load both with the HDF5
   format displayed and save a new project.
#. Run ``python -m tests.check_rxte_batch check PROJECT.srproj``.
   Require three distinct IDs, the exact note, event indices 100 through
   355 and two full sets of 3,518 rows. Check time in seconds, channels
   and detector IDs against the FITS columns and direct Stingray. Compare
   clock metadata, GTIs, masks and valid keV energies exactly. Only the
   HDF5 list should have 1,690 missing energies. There is no binning,
   normalization or statistical uncertainty for these event records.

For the column-entry regression, start a new workspace with the ECSV
and original FITS files in that order. Use individual settings. In the
FITS **Additional Columns** field type ``TIME``, press the comma key,
then type a space and ``ANODEID``. Check that the comma remains. Enable
**Partial loading** by time from 2 to 10 seconds after the GTI start and
**Scan all photon times**. Keep the default names. Load both files and
check **Full preview → Metadata** for ``anodeid``, TDB and SOLARSYSTEM.

Reselect the original FITS file. Choose the NuSTAR response described
above, a distinct name and a partial time range from 0 to 10 seconds.
The mismatch must leave the two loaded lists intact. Save a new project
and run ``python -m tests.check_rxte_batch columns PROJECT.srproj``.
Expect 3,518 ECSV rows and 257 OGIP events. Require exact agreement with
the centered FITS times, anodes, direct Stingray arrays and clipped GTIs.


RXTE and AstroSat file preview and rates
-----------------------------------------

Follow the Stingray event list guide cited above. Use the same M82
GoodXenon observation and the pinned AstroSat Crab excerpt described
in the mission join walkthrough. In a fresh profile use the native
OGIP picker and leave response and additional columns blank.

#. For M82 enable **Partial loading** then **Get File Metadata**.
   Require 3,518 rows, XTE, one common GTI and a 102.00 s header span.
   Load 91 events starting at index 37. In Event List Details, Full
   Preview and QuickLook Event List, check that the source GTI warning
   appears with the rates.
#. For Crab verify 1,000 rows, ASTROSAT and zero GTIs. The 7,260.72 s
   header span describes the parent observation. Disable partial loading.
   Load all rows. Event List Details should identify the stored energy
   column, missing GTIs and 0.669100 s photon span.
#. Save with both default event names. Run
   ``python -m tests.check_rxte_batch inspection PROJECT.srproj`` from
   ``python-backend``. Require two distinct identities and exact agreement
   with Stingray 2.3.2 for seconds, keV, detector IDs and clocks, plus
   RXTE PHA and the intersection of its explicit GTI tables. For M82,
   divide 91 by the 1.7279319167137146 s photon span and separately by
   99.00435471534729 s of source GTIs. Expect 52.664112 and 0.919151
   counts/s within half a unit of the last displayed digit. These are
   descriptive ratios of selected counts. Neither establishes the source
   rate. There is no binning, normalization or uncertainty calculation.


Linear Fourier groups and a constant noise fit
-----------------------------------------------

Use the RXTE PCA M82 observation described above and Stingray's
`power spectrum <https://docs.stingray.science/en/stable/notebooks/Powerspectrum/Powerspectrum_tutorial.html>`_,
`cross spectrum <https://docs.stingray.science/en/stable/notebooks/Crossspectrum/Crossspectrum_tutorial.html>`_
and `modeling <https://docs.stingray.science/en/stable/notebooks/Modeling/ModelingExamples.html>`_
examples. From ``python-backend``, create a fresh input file.

.. code-block:: console

   python -m tests.check_rxte_linear linear-input.srproj --prepare

#. Open the project. In **Avg Power Spectrum** choose ``m82``. In
   **Avg Cross Spectrum** use ``soft`` (PI 0–63) first and ``hard``
   (PI 64–255) second. For each page use 0.125 s bins, 4.75 s segments,
   Leahy normalization and the original intersected GTIs. Keep streaming
   off. Store the originals as ``m82_avg`` and ``m82_cross``.
#. On each page turn off **Logarithmic** and apply factor 2. Store as
   ``m82_pairs`` and ``m82_cross_pairs``, respectively. Check the warnings
   about rounding and the small number of temporal averages. Export
   each grouped spectrum to ECSV using its default name.
#. In **Modeling → MLE Fitting** choose ``m82_pairs``. Verify fitting is
   disabled until **Use grouped Gamma likelihood** is checked. Keep the
   entire frequency range and the free constant noise preset, starting
   at 2 with bounds 1e-12 to 1e12. Store as ``m82_constant``. Export
   the fit as ECSV. Save a new project alongside the three exports.

.. code-block:: console

   python -m tests.check_rxte_linear linear-results.srproj

Expect 3,268 photons (1,703 soft and 1,565 hard) in 20 complete
segments. The 18 positive frequencies below Nyquist give nine pairs.
Stingray 2.3.2 drops the final pair through floating-point rounding in
Hz. Explorer groups on bin indices when needed. The checker compares
all common frequencies and powers directly, then checks every pair
against complex sums over the binned photons. Separate quadrature for
real and imaginary errors assumes independent frequency bins. Direct
complex squaring in this Stingray version mixes the two components.
Treat errors with caution given the small sample.

Each pair contributes 40 powers to the Gamma fit. Expect a constant of
2.24615803 with a local standard error of 0.11838292. The checker uses
the normalized SciPy Gamma density for the absolute likelihood.
For averaged powers Stingray 2.3.2 uses a factor of twice the number
of averages and omits a model-independent constant. Its
``PSDLogLikelihood`` gain from 2 to the optimum is 5.04358641,
twice the normalized gain. The optimum is unchanged. Check the saved
views, axes, units, parameters and uncertainties to absolute and
relative tolerances of 1e-12 for roundoff on this small grid.


Toolbar quit and unsaved RXTE work
-----------------------------------

Reopen ``linear-results.srproj`` in a fresh source desktop. Note the
main Electron process ID and wait for **Backend Ready**. Confirm that
**MLE Fitting** restores the same fit ID and nine groups. Start the
observer from ``python-backend`` with the actual PID and a destination
that does not exist.

.. code-block:: console

   python -m tests.check_rxte_quit PID linear-results.srproj linear-quit.srproj

After the ready message change **Store fit as** to
``m82_constant_followup`` without running another fit. Click **Quit
application** on the right toolbar and cancel. Check the draft, result
ID and noise estimate. Repeat with **Close Window** and cancel. Use
the toolbar again, choose **Save project and continue**, and save to
the new destination within three minutes. The observer checks that
Electron and its children exit within 30 seconds of publication, the
original file is byte-identical, and the draft, photons, parent,
fit and provenance survive. Verify exit code zero in the launcher.
On macOS, closing the last clean window should keep the application
and its backend running until explicitly quit.

RXTE posterior and conditional QPO assessment
---------------------------------------------

Follow the likelihood, fitting and outlier sections of the
`Stingray modeling examples <https://docs.stingray.science/en/stable/notebooks/Modeling/ModelingExamples.html>`_
with the checksum-verified RXTE PCA M82 observation used above.
The file lacks an observation ID. Identify the exposure by
``GX_1e075750-1e0757b6_bary`` and SHA-256
``34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d``.
Use TDB seconds relative to MJD 49353.000696574074, photon centering
at half a detector tick and the explicit GTI
[503797844.7161176, 503797943.72047234). Keep all channels and detectors.

From ``python-backend``, prepare the input in a new directory.
Use the same directory for the three JSON exports and result project.

.. code-block:: console

   python -m tests.check_rxte_assessment qpo-input.srproj --prepare

The input contains the photon list, twelve 8 s Leahy segments at
0.125 s resolution (3311 photons), and two fits to the same 23 bins
from 0.25 to 3 Hz. Both fix the power law at zero amplitude and index
one, and fit constant noise starting at 2 within [0.01, 100]. The
alternative adds a Lorentzian with initial amplitude 0.5, centroid
1.5 Hz and FWHM 0.5 Hz, bounded by [0, 10], [0.5, 2.75] Hz and
[0.25, 2] Hz. Use three starts with up to 1000 iterations.

#. Open the input on the desktop. Under **MCMC Fitting** choose
   ``null_fit`` and a log-uniform noise prior from 0.1 to 10. Run
   eight walkers with 200 warmup steps, 2000 retained steps per
   walker, 32 predictive draws and seed 123. Export ``psd_posterior``.
#. Under **Model Comparison** select ``null_fit``, ``alternative_fit``
   and ``psd_posterior``. Run 32 trials with seed 200, three starts and
   500 iterations. Export ``psd_assessment``. Expand **Compare fits on
   identical bins**, keep the same order and export ``m82_comparison``.
#. Save as ``qpo-results.srproj``. Reopen in a fresh desktop profile.
   Check result IDs, both statistics, parameter warnings, trial counts
   and posterior summaries against the exports. Replay the saved data.

.. code-block:: console

   python -m tests.check_rxte_assessment qpo-results.srproj

The replay compares Stingray arrays exactly, checks Fourier sums and
Leahy errors to absolute precision 1e-12 and uses SciPy Gamma densities
for the physical likelihood. For these averaged powers Stingray 2.3.2
uses twice the model-dependent log likelihood. Center both series and
halve the Stingray differences before comparing all 16,000 draws
(absolute tolerance 1e-11 for floating-point cancellation). The fit
gain is 3.32604. The assessment refits both models and reports twice
the refit gain, 6.65208 here. The maximum outlier is 38.6394 at 0.25 Hz.
Explorer includes the averaging factor of twelve in this statistic.
Multiply the direct ``PSDParEst`` ratio by twelve and allow 1e-6 relative
error for independent numerical optimization.

Check the truncated inverse-Gamma posterior using 20 batches of 100
steps and six estimated Monte Carlo standard errors plus one draw
of discretization. For the predictive powers use the beta-prime
mixture (excluded prior mass below 1e-12) and five binomial standard
errors plus 0.015 for finite quantile interpolation. The analytic
95% predictive-to-mean width ratio is 4.86 for these bins. Verify all
trial rows, including fitted parameters, tail counts and exact binomial
intervals. With only 32 trials and a parameter near a bound, the
two likelihood and fourteen outlier exceedances are a conditional
workflow check. They cannot establish a QPO detection.

Two time-domain fits and recovery of the earlier result
-------------------------------------------------------

Use the Cyg X-2 Standard 2 directory and the bundled M82 observation
described above. Keep the projects and exports together in a fresh
directory. From ``python-backend``, prepare the light curves with
``python -m tests.check_rxte_rates DIRECTORY rates-input.srproj --prepare``.
Open this project in a fresh desktop profile.

#. In **MLE Fitting** expand **Fit a light curve in the time domain**.
   Select ``m82_lc`` and **Constant Poisson rate**. Store as ``m82_rate``.
   Record the ID. Use **Export result** to write ``m82_rate.ecsv``.
#. Select ``cyg_std2``. Check that the M82 result shows a changed-input
   warning. Use **Gaussian process (OU)** with rms 100 counts/s and
   correlation time 64 s, store as ``cyg_ou`` and export ``cyg_ou.ecsv``.
   The previous export path must clear. Save as ``rates-results.srproj``.
#. Reopen in another profile. Verify the restored OU selection, settings,
   read-only result and ID. From **Utilities → I/O Functionality** choose
   ``m82_rate``. Check its original ID, choose ECSV and write
   ``m82_recovered.ecsv``. Quit and save to ``rates-recovered.srproj``.

.. code-block:: console

   python -m tests.check_rxte_rates DIRECTORY rates-results.srproj
   python -m tests.check_rxte_rates DIRECTORY rates-recovered.srproj --recovered

For M82, compare all 792 complete 0.125 s bins with the direct Stingray
light curve and an independent histogram. Use
`PoissonLogLikelihood <https://docs.stingray.science/en/stable/api.html#stingray.modeling.PoissonLogLikelihood>`_
with a constant mean in **counts per bin**. The 3415 photons in 99 s
give 34.49494949 ± 0.59028284 counts/s (large-count approximation) and
log likelihood −1711.28048520. Allow 1e-12 absolute error for summation
and the signed deviance residuals. Use the independent OU calculation
above for Cyg X-2. Check exact equality of the earlier result's
re-exported arrays, units, data types and metadata values. The order
of ECSV metadata keys can change when a project reopens.

Native build launcher
---------------------

Run ``node scripts/check_package_runner.mjs`` on each build host. This
uses the packager's native npm command offline and checks the available
scripts against the project manifest. On Windows the packager invokes
the npm CLI through Node when available, or runs the installed batch
file through the command interpreter. Record the platform, architecture,
Node version and renderer command. The renderer build and installed
application still need separate qualification.

Project paths and local history
--------------------------------

Use a measured M82 platform exchange from
``scripts/project_platform_fixture.py``. Run
``node scripts/check_project_paths.mjs DIRECTORY/Darwin.srproj`` with
Node 24.19 or 26 on each host. The script checks the producer digest,
creates twelve temporary copies with spaces and uppercase extensions,
and tests the desktop's argument parser and path hints. Three separate
Node processes use an isolated Web Storage file to check ordering,
the ten-entry limit and clearing. All project digests must match
afterward. The script removes its temporary directory. Verify installed
file associations and native picker grants separately.

Array exchange without a desktop runtime
----------------------------------------

For a separate check of the project array reader and writer, start with
the four files from ``scripts/project_platform_fixture.py write DIRECTORY``
on the Mac. Use the same files on each host. Run the following in a
checkout with NumPy and psutil, using new filenames for each writer.

.. code-block:: console

   python scripts/check_project_codec.py DIRECTORY/Darwin.srproj --write mac.zip
   python scripts/check_project_codec.py DIRECTORY/Darwin.srproj --read mac.zip

Run the read step on the destination. Exchange a fresh ZIP in the
opposite direction by reversing the hosts. The ZIP carries measured
arrays only. Keep the two original projects and their JSON and NPZ
references for verification. The checker verifies both project digests,
array members and the producer's reference values. It promotes measured
real and complex values to the host's extended types without changing
their values, then requires exact equality on the receiver. This
isolates differences in floating-point representation. Qualify full
project reopening, desktop startup and installation separately.

Power Colors after a platform exchange
--------------------------------------

Use the RXTE PCA M82_ULX project written by
``python scripts/project_platform_fixture.py write DIRECTORY`` on the source
platform. Open its main project on the destination platform. Check that the
saved and current Stingray versions agree with the reopening message when
they differ. Leave the source archive unchanged.

#. In **QuickLook Analysis → Power Colors**, select **a** (PI below 64,
   1,828 photons). Keep the original intersection of both GTIs and the
   barycentric TDB clock. Set 0.015625 s bins and 16 s segments. Use the
   contiguous band edges 0.0625, 0.125, 0.25, 2 and 16 Hz.
#. Store as ``M82 colours``. Expect six segments with 0.0625 Hz resolution
   and no valid colour pairs. Check that the variance plot and warnings
   remain visible. Choose **Export result** and export JSON to a new file.
   Use **Save As** for a separate project.
#. From ``python-backend``, run
   ``python -m tests.check_rxte_power_colors PROJECT EXPORT`` on the new
   project and JSON file. Check 20 columns, including dimensionless band
   variances and errors, time in seconds, count rates, noise densities,
   nullable ratios and hue, and the original source and result identities.

Follow the event-list calculation in
`Dynamical Power Spectra on real data <https://docs.stingray.science/en/stable/notebooks/DynamicalPowerspectrum/DynamicalPowerspectrum_tutorial_%5Breal_data%5D.html>`_
with the M82 excerpt and fractional rms normalization. Compare each band
against ``stingray.fourier.integrate_power_in_frequency_range`` with the
segment's Poisson density and one periodogram. Independently histogram the
photons in half-open bins. Expect 367, 269, 242, 277, 286 and 283 counts.
Use a real FFT excluding DC and Nyquist, normalized by the squared common
mean. The first and last ordinates of each band contribute half their
width. Count shared edges once for the total rms uncertainty. Allow
2e-13 relative and 2e-15 absolute error for FFT and summation order,
including near-zero estimates after noise subtraction. Verify the time
and frequency grids exactly. Five segments have positive summed variance.
These data check the rejection rule. They cannot establish a detected hue.

Mission clocks in the desktop FFT workflows
-------------------------------------------

From ``python-backend``, use an empty private directory for this check.
Keep both projects in it and retain the input filename.

.. code-block:: console

   python -m tests.check_mission_fft --prepare /path/to/fft-input.srproj

Open the project in Explorer. It contains measured LAXPC counters from
AstroSat Crab C07_014T01_9000005314 and RXTE PCA M82 GoodXenon selections.
The Crab excerpt has no GTI table. The overlapping arrival window checks
software behaviour only. The additional dead time below is a calculation
parameter and does not establish a detector calibration.

#. In **Dead Time Corrections**, try FAD with ``soft_pcu2`` and
   ``hard_pcu2``, dt 0.001953125 s and 2 s segments. Expect a warning
   identifying PCU 2 and no result. Choose ``laxpc_1`` then ``laxpc_2``,
   dt 0.000199999995 s, segment 0.00479999988 s, fractional normalization
   and Gaussian sigma 3 bins. Store as ``crab_fad``. Expect 34 segments
   and a failed scatter diagnostic. Keep that warning.
#. On the same page use ``laxpc_2`` with the same grid, dead time
   0.000039999999 s, zero background and 12 terms. Store as
   ``crab_model``. Expect 537 photons in 39 segments.
#. Follow the
   `Stingray cross-spectrum example <https://docs.stingray.science/en/stable/notebooks/Crossspectrum/Crossspectrum_tutorial.html>`_
   using the two LAXPC lists in that order. On **Avg Cross Spectrum** use
   the same 24-bin segments and Leahy normalization. Store as
   ``crab_cross``. Use **Send to** for **Time lags** and **Coherence**
   in turn. Keep all frequencies and default bias settings. Store as
   ``crab_lags`` and ``crab_coh``. Expect seven missing lag uncertainties
   and eleven undefined intrinsic coherence measurements.
#. On **Variable Energy Spectrum** and **Avg Covariance Spectrum**, use
   ``m82_96s`` with 0.0005 s bins, 2.4 s segments, 0.1 to 4 Hz, two
   linear bands from 0.5 to 50.5 keV and a blank reference. Store as
   ``m82_energy`` and ``m82_avgcov`` respectively. Use absolute covariance.
   Expect 40 segments and counts of 1569 and 950.
#. Save as a new project. Compare the saved arrays, errors, identities,
   clock origins and source rows with direct Stingray and independent
   histogram and FFT calculations. The tolerance is 2e-12 relative and
   2e-14 absolute for floating-point summation and noise subtraction.

.. code-block:: console

   python -m tests.check_mission_fft --check /path/to/fft-combined.srproj

Reopen ``fft-combined.srproj`` in a fresh desktop profile. Confirm the
original model, FAD and energy plots are read-only snapshots. Keep the
same settings and recompute under ``crab_model_units``, ``crab_fad_units``
and ``m82_energy_rechecked``. Expect the overlap explanation for the two
unavailable lag errors. Save as ``fft-units.srproj``. Use **Export result**
for the new FAD result and choose ECSV in General I/O. Export alongside
the projects as ``crab_fad_units.ecsv``. Verify the original records,
new identities, exact values and exported units.

.. code-block:: console

   python -m tests.check_mission_fft --reopened /path/to/fft-units.srproj

Masked weights on RXTE PCA events
---------------------------------

Follow the weighted sum example in
`Stingray EventList.to_binned_timeseries <https://docs.stingray.science/en/stable/api.html#stingray.events.EventList.to_binned_timeseries>`_.
Use the checksum-verified M82 excerpt described above. The weight is a
dimensionless contrast, (PI − 32) / 4, with PI ≥ 64 excluded. This is a
derived selection for checking signed sums and missing values. It has
no interpretation as a calibrated source probability.

From ``python-backend``, give the command an empty directory.

.. code-block:: console

   python -m tests.check_rxte_weights --prepare /path/to/directory

#. In **Data Ingestion**, browse to ``weighted.ecsv``. Keep the name
   ``weighted``, choose **ASCII ECSV** and load all 3,518 events.
#. Open **QuickLook Analysis → Light Curve**. Select ``weighted``.
   Set **Event weight column** to ``pi_contrast`` and **Time bin dt**
   to 0.25 s. Generate with all photons. Check for a masked-row error
   and confirm no light curve was published.
#. Select **PI**, enter 0 and 64 as the lower and upper bounds and
   check the preview shows 1,828 photons. Generate again with the same
   output name, ``weighted_lc``. Save the project as ``weights.srproj``.
#. Rebin by a factor of two. Confirm the label still names
   ``pi_contrast`` and shows a sum of weights per 0.5 s bin. Use
   **Save As** to save ``weight-rebin.srproj`` separately.
#. Run the check below. It verifies the original TDB clock, source ID,
   mask and weight digest. Only arrivals in complete bins inside the
   common GTI enter either reference. Compare the 396 bin centres in
   seconds and the weighted counts exactly against Stingray and NumPy.
   Compare the square roots of summed squared weights to 2e-14 relative
   tolerance for floating-point rounding. Zero errors must match exactly.
   Check the 198 adjacent pairs, parent identity and saved plot arrays.
   To capture both validated views for the renderer regression, add
   ``--capture`` and the path of a new JSON file.

.. code-block:: console

   python -m tests.check_rxte_weights --check /path/to/weights.srproj --rebinned /path/to/weight-rebin.srproj

Open a saved result during desktop startup
-------------------------------------------

Use the two RXTE projects from the previous check. Record their hashes
and result IDs before starting. Use a fresh desktop profile.

#. While the status reads **Starting…**, choose **File → Save**. Expect
   an instruction to save again when ready. No save dialog should appear
   later without another explicit save request.
#. During startup choose **File → Open Project** twice. Expect a notice
   about waiting for the backend. Once ready, expect a single native
   picker. If startup finished before the commands, repeat on a cold
   launch. Leave the startup check open until actually observed.
#. Choose ``weight-rebin.srproj`` in the picker. Verify the read-only
   198-bin view, the original rebinned ID and the weighted axis. Reselect
   the original 396-bin curve and click **View**. Check its ID and
   weighted axis. Attempt to open ``weights.srproj`` and cancel the
   unsaved-work prompt. The selected curve and both file hashes must
   still match. Check that the normal ready-state command can be used
   again and that cancelling a native picker keeps the current workspace.

Generic FITS event readback
---------------------------

Use the RXTE PCA M82 observation and photon clock described above.
From ``python-backend``, write to a new file in an empty directory.

.. code-block:: console

   python -m tests.check_rxte_generic --prepare /path/to/m82.fits

#. In **Data Ingestion**, open ``m82.fits`` with **FITS (generic)** and
   the name ``m82``. Load the whole file. Expect 3,518 photons and one GTI,
   with 103 photons outside it.
#. Follow the
   `Stingray light curve tutorial <https://docs.stingray.science/en/stable/notebooks/Lightcurve/Lightcurve%20tutorial.html>`_.
   In **Light Curve**, select ``m82`` without further cuts, leave the
   weight blank, enter 0.125 s and store as ``fits_counts``. Generate
   the curve and save a new project beside the FITS file.

.. code-block:: console

   python -m tests.check_rxte_generic --check /path/to/generic-counts.srproj

Compare the input and output file hashes with the run log. The checker
verifies the export history, new dataset ID, clock and detector columns.
Direct Stingray generic FITS reading recovers the photon columns alone.
Explorer also reads the separate GTI and the time resolution. The reference
uses ``EventList.to_lc`` with the original intersection. Stingray retains
the full interval. Explorer records that interval in the selection and
assigns 99 complete seconds to the curve, excluding the last 0.004354715 s.
Require exact agreement on 792 centres, 3,415 counts and the Stingray
errors. Independent one-sigma Poisson limits use gamma quantiles with
relative tolerance 2 × 10⁻¹⁴ for quantile rounding.

Repeat from a fresh workspace using the same export. In **Advanced Options**,
select **Partial loading**, **Load by Time Range** and **First GTI start**.
Enter 2 and 18 seconds and leave the full scan off. Generate the same
0.125 s curve and save under a different project name.

.. code-block:: console

   python -m tests.check_rxte_generic --check-partial /path/to/window.srproj

The half-open interval selects rows 102 through 685 on the original
photon clock. Require 584 photons, 128 complete bins, a mean of
36.5 counts/s and no unbinned remainder. Also verify the selected
time origin, absolute boundaries, source history and new dataset ID.
