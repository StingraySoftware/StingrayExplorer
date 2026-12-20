Development
===========

Repository layout
-----------------

.. code-block:: text

   electron/          Main process, preload bridge and backend lifecycle
   python-backend/    FastAPI service: main.py, routes/, services/, models/, tests/
   src/               React renderer: api/, pages/, components/, hooks/, utils/
   scripts/           Compatibility, platform and repository checks
   ci/                Pinned dependency sets for continuous integration
   files/data/        Small sample data (Git LFS)
   resources/         Application icons and packaging resources
   docs/              This documentation, plans and validation records

The renderer is organised as ``src/pages/<Section>/<Page>`` (Data Ingestion,
QuickLook, Utilities, Modeling, Pulsar), with typed API modules in ``src/api``
and shared components in ``src/components``.

How the parts talk
------------------

Electron starts the Python service on a free loopback port and passes it two
per-launch secrets: a session secret that every request must carry, and a key
for signing file grants. The renderer receives the selected native file path
and a short-lived signed grant. The backend verifies the grant for that path
and access mode. The per-launch secrets stay in Electron's main process and
the scientific backend.

After the locked setup in :doc:`installation`, start the application with
``pixi run --locked npm run dev``. Electron manages the backend process tree
and its shutdown. The existing ``pixi run dev`` and ``npm run dev`` commands
remain available; the Pixi convenience wrapper selects the explicit
Linux development sandbox override on Linux.

``npm run python:install`` and ``scripts/setup-python.sh`` are legacy tools for
standalone Python development environments. The Electron desktop app uses
its checkout's ``.pixi/envs/default`` interpreter, so use the locked Pixi
setup for desktop development and packaging.

For diagnosis,
``pixi run health-check PORT`` checks the port announced in the backend log.
If an orphaned development backend needs emergency cleanup, use
``pixi run kill-backend PID`` with its explicit process ID. The command
verifies that the process is running the source backend from this checkout
and requests a graceful shutdown. Normally, quit through the application so
the unsaved-work guard can run.

The renderer runs with ``sandbox: true`` and context isolation, and it reaches
Electron only through the preload bridge. Main-process handlers for dialogs,
the clipboard, window controls, DevTools and external links answer only the
application's own top-level document. A new privileged IPC channel should check
its sender in the same way. External links open only for ``https`` and
``mailto`` URLs. Packaged builds disable DevTools unless the application is
started with ``STINGRAY_EXPLORER_DEVTOOLS=1``.

Service errors follow three conventions:

* errors caused by the data, such as a selection that keeps no photons, return
  HTTP 422 through a dedicated exception and a global handler;
* other service errors return HTTP 200 with ``success: false`` and a message;
* malformed requests get HTTP 422 from request validation.

Backend access logs retain the HTTP method, request path and response status.
They omit query strings and routine ``/api/status`` polling to avoid recording
private selection parameters or flooding the console.

Adding an analysis
------------------

Every feature follows the same pattern:

1. A service method runs the scientific calculation, collects its warnings,
   and returns a result with an identity, a record of its inputs and its
   effective settings. Prefer established scientific implementations; document
   an independent adapter's conventions and justification when required.
2. A Pydantic request model validates the inputs and their ranges.
3. A route runs the work in a worker thread, or in the job runner when it can
   take minutes (``services/job_manager.py``).
4. A typed API module in ``src/api`` exposes the route to the renderer.
5. A page or panel provides defaults, stays disabled until its inputs are valid,
   and shows warnings inline.
6. The result kind is registered in ``services/result_registry.py``, which
   decides how it is stored, saved to and reopened from ``.srproj`` projects,
   exported, and plotted by default.
7. Backend tests use genuine mission observations and independent analytic,
   distributional or numerical references. Agreement with a direct
   library call verifies integration but does not establish the correctness
   of a shared likelihood or uncertainty convention. Verify scientific
   renderer workflows through the registered HTTP routes with genuine mission
   observations. Native acceptance exercises the actual scientific services,
   workers, project archives and verified export readers.

Every route that reads an event list must accept the optional photon selection,
or be listed as exempt, with a reason, in the every-route selection test.

The project format must stay backward compatible: the project-compatibility
tests and the pre-registry project fixture must keep passing.

Tests must check what the installed Stingray can actually do, through a
capability probe, rather than assume it.

Stingray parity
---------------

``parity_manifest.toml`` maps every public Stingray class, function and method
to a direct call, a related application workflow or a documented
disposition. Direct access uses ``page:``, ``panel:``, ``option:`` or
``export:`` followed by a renderer route.

Use ``workflow:<route>@services.<module>.<function>`` for a related
calculation that the app implements separately. For example, the
Coherence page computes raw coherence consistently across releases
with ``services.scientific_compatibility.averaged_raw_coherence``.
The app can support a narrower set of inputs than the library.
These entries describe user workflows and do not claim identical
Python APIs. Refer to :doc:`science` for the estimator and limits.

Use ``not-exposed:`` with a reason for internal routines, such as a
numerical kernel or a file reader used only within a validated import.
Keep proposed work as ``planned:phase-N``. Track older-only symbols in
``[older_releases]`` and upstream additions in ``[newer_releases]``
until a supported release includes them. Changing the classification
of an internal helper does not complete a scientific feature.

``python-backend/tests/test_parity_manifest.py`` checks installed
symbols, statuses, renderer routes and references to exposed methods.
It verifies the qualified service function for each independent workflow
and reports direct imports incorrectly marked as planned or independent.
It rejects stale entries on the target release. The backend scan skips
``tests``, ``dist`` and ``build`` so bundled copies cannot satisfy it.
The check establishes that references exist. Numerical comparisons and
desktop acceptance tests establish what each workflow does.

When you expose a symbol, change its entry in the same commit. To see a
summary, the lines to add after a Stingray upgrade, or the planned methods
whose names the backend calls:

.. code-block:: bash

   pixi run -e dev python scripts/parity_manifest.py
   pixi run -e dev python scripts/parity_manifest.py --suggest
   pixi run -e dev python scripts/parity_manifest.py --suggest-used

A method name alone does not show which class defines the method, so
``--suggest-used`` is for review and does not fail the check. For example,
``cs.time_lag()`` on an ``AveragedCrossspectrum`` runs that class's own
``time_lag``, not ``Crossspectrum.time_lag``.

Checks
------

Run all of these before committing:

.. code-block:: bash

   pixi run -e dev pytest python-backend/tests -q
   npx vitest run
   npm run typecheck
   npm run lint
   npx eslint electron
   pixi run -e dev ruff check python-backend scripts e2e
   npm run build

See :doc:`compatibility` for running the backend suite under other Stingray
releases, and :doc:`packaging` for native packaged-beta builds and their release
boundaries. Use :doc:`qualification` to run the same checks with source-bound
logs, exact skip records and a qualification manifest.

Large-observation measurements
------------------------------

Run the reproducible source-backend benchmark in a new output directory:

.. code-block:: bash

   pixi run -e dev python -X context_aware_warnings=1 scripts/benchmark_observation.py --output /tmp/stingray-observation-run

The default is the bundled RXTE PCA M82 GoodXenon observation. Its
3,518 photons exercise import and preview, background analysis,
cancellation, project reopen and full-resolution FITS export. Read
``benchmark.json`` in the new directory for the input checksum, clock,
GTI intersection, version, timings, memory samples and comparison.

The default Leahy dynamical spectrum uses 4 s segments at 1/8192 s per
bin. It compares all 16,383 frequencies and 24 time columns with direct
Stingray and an independent NumPy transform. The display has fewer rows.
The exported matrix and both axes must match the full result exactly.
Use this small input to validate data integrity and measure the cost of
a dense analysis. Large-file qualification still needs a measured
multi-GB observation. Historical generator options ``--events`` and
``--duration`` do not qualify for these checks.

The source sampler includes the benchmark process and its descendants,
including independent verification overhead. The native harness samples the
Electron application and its descendants. Both label summed RSS explicitly:
shared pages can be counted more than once. Overall USS is unavailable when
any required process sample is missing; a subset maximum is not a total-memory
peak. Sample intervals and gaps are recorded, so sampled peaks are not claimed
as exact instantaneous maxima.

These are single-observation measurements, with cache state and concurrent-load
limitations. The full-resolution JSON reference is serialized from the same
matrix after memory sampling; it is a payload-size comparison, not a measured
historical version of the whole app.

For partial FITS reads, supply an existing scratch directory. The script
pins the same M82 input with a fresh grant. It verifies 103 rows from
index 1022, the 30–48 s window from the start of good time and a
file-backed Leahy spectrum. The scan passes 71-row chunks through a
4096-byte mapping window. All 12 complete 8 s segments at 0.125 s
resolution must match in-memory Stingray. A separate photon histogram
and FFT check the powers and uncertainties.

.. code-block:: bash

   pixi run -e dev python scripts/benchmark_fits_slices.py --scratch /path/to/scratch
   pixi run -e dev python scripts/benchmark_fits_slices.py --scratch /path/to/scratch --microsecond-photons
   pixi run -e dev python scripts/benchmark_fits_slices.py --scratch /path/to/scratch --sparse-time-scan

``--independent-gti-clock`` selects good time from 0 to 36 and 42 to 96 s
and re-encodes the same arrivals and intervals with independent offsets.
``--microsecond-photons`` also uses microsecond arrival residuals.
The raw Stingray reader can warn about reversed GTI bounds because the
start column uses milliseconds and the stop column uses seconds.
The benchmark requires both restored intervals and compares all 15
complete 6 s segments with the original photons under that selection.
``--sparse-time-scan`` reverses whole records and checks the two photons
in the half-open interval from 30 to 30.125 s in file order. It can be
combined with either clock option.

The JSON lines report wall time including reference checks, process RSS
and logical snapshot bytes. Sampling every 100 ms can miss a whole
snapshot on small inputs. The spectrum record also states the exact
decoded file size. Record storage, system load and cache conditions.
The historical ``--segments`` generator is excluded from mission evidence.
The desktop's **Stream segments** control still needs an event list
in memory.

Workspace workflow acceptance
-----------------------------

``python-backend/tests/test_workspace_workflow.py`` exercises authenticated
import, independent selected-photon counts, real scientific calculations,
project save and fresh-session reopen, and independently read ECSV, JSON and
FITS exports. It also checks overwrite refusal and failure atomicity.

``e2e/workspace-workflow.mjs`` maps the historical workspace acceptance
options to actual mission renderer and service checks, plus applicable native
desktop checks. Use ``--plan`` to inspect the exact selected files and remaining
native assertions without running tests. Run with the project's Pixi development
environment active. Build first for desktop acceptance, then provide Playwright
from a temporary directory so no project dependency changes are needed:

.. code-block:: bash

   npm install --prefix /tmp/stingray-workflow-tools playwright
   npm run build
   node e2e/workspace-workflow.mjs --tools-dir /tmp/stingray-workflow-tools --output /tmp/stingray-workflow-run

The output directory must be new. Use ``--without-native`` to run lower-layer
checks only. macOS selects the actual measured NICER mission-I/O subset.
Opt in to the Linux measured M82 A/B project workflow with ``--private-xvfb``
inside a private Xvfb/D-Bus session with ``--tools-dir``. Both native drivers
use actual operating-system file choosers. Windows native workspace acceptance
remains pending. The qualification report records executed checks and unresolved
assertions. Exit status 1 means an executed check failed, while status 2 means
the selected checks finished but complete qualification remains outstanding.

``e2e/workspace-workflow.legacy-reference.txt`` preserves the original generated
observation and substituted-dialog harness as a historical assertion reference.
The option-level migration plan retains outstanding native chooser, recovery,
project reopening, export and diagnostics assertions until corresponding
real-data workflows are verified.

Result and guard lifetimes
--------------------------

``projectResults.ts`` owns successful analysis snapshots and pending request
tokens independently of mounted pages. ``diagnosticResults.ts`` records
completed diagnostics against their immutable parent IDs. Reopened snapshots
are read-only; names alone never grant authority over a backend result.

``workspaceChanges.ts`` tracks renderer edits separately from authoritative
backend session/revision receipts. A save acknowledges its actual snapshot,
not later edits or publications. ``projectCommands.ts`` coordinates all project
entry points and checks revisions across native pickers. Electron's
``WorkspaceActionGate`` validates trusted-main-frame approvals and blocks input
while an approved destructive action executes. Top-frame document replacement
invalidates the native bridge; same-document hash navigation keeps its
registered handlers available. Explicit replacement of a
stalled backend startup uses a fresh lifecycle owner; obsolete readiness
callbacks cannot publish into the replacement.

Version
-------

``package.json`` is the only place the application version is declared.
Electron reports it with ``app.getVersion()`` and passes it to the backend in
``STINGRAY_EXPLORER_VERSION``; this documentation reads it from
``package.json`` when it is built. ``pyproject.toml`` holds tool configuration
only, and ``pixi.toml`` declares the Python environment.

Repository rules
----------------

* ``files/data/*.evt`` and ``*.fits``, and ``assets/images/*.png``, are stored
  with Git LFS.
* ``AI_DOCS/`` and ``.claude/`` are local only. They are ignored, and CI fails
  if anything under them is tracked (``scripts/check_repository_hygiene.py``).

Building this documentation
---------------------------

.. code-block:: bash

   python -m pip install -r docs/requirements.txt
   sphinx-build -W -b html docs/source docs/build/html

History
-------

The original Panel web application was retired because it accepted
browser-controlled local paths, arbitrary download URLs and unsafe
serialisation formats. Its source is preserved at the ``panel-final`` tag.
