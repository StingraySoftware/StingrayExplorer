Packaged beta
=============

The first packaged-beta target is macOS arm64. Each package must be built on
its native platform and architecture because its Python extensions and
scientific libraries are native binaries. Cross-platform and cross-architecture
build requests are refused.

Build a local application
--------------------------

For a new release candidate with an evidence manifest and an independently
rechecked archive, follow :doc:`qualification`. The direct build below is useful
for development packaging.

Install the source-checkout requirements in :doc:`installation`, then run:

.. code-block:: bash

   pixi run --locked npm run package:mac -- --dir

The command freezes the locked Pixi scientific runtime, builds the renderer and
Electron processes, and packages the application. The macOS arm64 application
is written to ``release/mac-arm64/Stingray Explorer.app``. Omitting ``--dir``
also requests the configured distribution archives.

The Python backend can be built separately:

.. code-block:: bash

   pixi run --locked npm run python:build

Build tools are pinned in ``python-backend/requirements-build.txt`` and installed
in a separate tooling directory. They do not replace the scientific runtime.
The frozen backend is an onedir bundle containing an executable and its
``_internal`` libraries. Electron copies both into
``Contents/Resources/python-backend`` outside its ASAR archive.

A build receipt records source and bundle digests, architecture, scientific
versions and build-tool versions. Cache reuse validates the supporting runtime
as well as the launcher. Changes during freezing invalidate the receipt and
require another build. A packaged application always uses the bundled renderer
and backend, even when launched from a development shell; a missing bundled
backend fails clearly instead of falling back to system Python.

Only the documented public sample files are copied from ``files/``. Local
downloads, added observations and configuration files are excluded from that
resource set. Optional native plugins are probed against the source runtime;
plugins already unavailable there are omitted and recorded in the receipt.
Available scientific capabilities and Numba JIT remain enabled.

For native Linux, select the architecture matching the host and locked Pixi
runtime:

.. code-block:: bash

   # On Linux x86-64
   pixi run --locked npm run package:linux -- --arch=x64 --dir
   # On Linux ARM64
   pixi run --locked npm run package:linux -- --arch=arm64 --dir

Omit ``--dir`` to request the configured AppImage, DEB and RPM packages.

Linux packaged applications require Chromium's process sandbox. The installed
DEB and RPM include an application-specific AppArmor profile for hosts where
AppArmor restricts unprivileged user namespaces. The AppImage launcher checks
whether it can create a mapped user namespace. On hosts that restrict this
operation, the application refuses an unsafe launch before starting the
scientific backend or rendering the workspace.

On Ubuntu 24.04 and later, an administrator can use the native DEB package or
configure AppArmor for a verified AppImage extracted into a stable,
administrator-controlled location. For example, after extracting to
``/opt/stingray-explorer-appimage``, the profiles for those exact two executables
can follow `Ubuntu's application-specific profile guidance
<https://documentation.ubuntu.com/release-notes/24.04/#unprivileged-user-namespace-restrictions>`_:

.. code-block:: text

   abi <abi/4.0>,
   include <tunables/global>
   profile stingray-appimage-run /opt/stingray-explorer-appimage/AppRun flags=(unconfined) {
     userns,
   }
   profile stingray-appimage-bin /opt/stingray-explorer-appimage/stingray-explorer flags=(unconfined) {
     userns,
   }

Load these profiles using the system AppArmor administration tools, then run
``/opt/stingray-explorer-appimage/AppRun``. Both paths must point to the verified
executables. This enables namespace creation for the specific launcher and
Chromium sandbox while retaining the host's default restriction for other
programs. A temporary qualification profile can be unloaded after the tested
application exits.

On Windows x86-64, use the same locked native runtime to build private
unsigned NSIS and portable candidates:

.. code-block:: powershell

   pixi run --locked npm run package:win -- --arch=x64 --unsigned

The Windows AMD64 candidates also run under Windows ARM emulation, which can
verify Windows operating-system controls and AMD64 application behavior in
that guest. Native Windows ARM64 qualification requires ARM64 Electron and
scientific dependencies. Physical Windows x86-64 acceptance remains a
separate gate.

For a native Windows ARM64 candidate, use native Pixi, the Microsoft C++
ARM64 build tools and Windows 11 SDK from an initialized ARM64 Visual Studio
developer command prompt. Run these commands from the project directory:

.. code-block:: bat

   pixi install --manifest-path platforms/windows-arm64/pixi.toml --locked --no-config
   pixi run --manifest-path platforms/windows-arm64/pixi.toml --locked --no-config python "%CD%\scripts\setup_windows_arm64.py"
   pixi run --manifest-path platforms/windows-arm64/pixi.toml --locked --no-config python "%CD%\scripts\setup_windows_arm64.py" verify
   pixi run --manifest-path platforms/windows-arm64/pixi.toml --locked --no-config npm --prefix "%CD%" ci
   pixi run --manifest-path platforms/windows-arm64/pixi.toml --locked --no-config node "%CD%\scripts\package.mjs" win --unsigned

The dedicated workspace contains locked native Python and Node and the exact
native scientific wheel and source hashes. The setup builds the missing
PyERFA and PyTables wheels from their official releases with native HDF5 and
compression libraries, preserves upstream notices, and seals the actual
installed runtime and native freeze tools. Use the same setup command with
``prepare``, ``pyerfa``, ``hdf5``, ``tables``, ``repair``, ``notices`` and
``complete`` to resume individual stages in order after an interrupted build.
Keep verified wheels and source/toolchain receipts; do not rebuild completed
stages unless their verification fails. Once the official dependency caches
and Pixi environment are present, add ``--offline`` to the Pixi run commands
for offline reuse. Source development uses the same workspace with
``npm --prefix "%CD%" run dev``.

For source qualification, use an independent virtual environment based on the
verified native interpreter. Install the exact development and independent
scientific oracle wheels into that virtual environment, preserving the sealed
scientific runtime used by the package:

.. code-block:: bat

   pixi run --manifest-path platforms/windows-arm64/pixi.toml --locked --no-config python -m venv --system-site-packages "%CD%\test-results\windows-arm64-source-python"
   pixi run --manifest-path platforms/windows-arm64/pixi.toml --locked --no-config "%CD%\test-results\windows-arm64-source-python\Scripts\python.exe" -m pip --isolated install --index-url https://pypi.org/simple --only-binary=:all: --require-hashes --no-deps -r "%CD%\platforms\windows-arm64\requirements-dev.lock" -r "%CD%\platforms\windows-arm64\requirements-qualification.lock"
   pixi run --manifest-path platforms/windows-arm64/pixi.toml --locked --no-config "%CD%\test-results\windows-arm64-source-python\Scripts\python.exe" -m pip check

The qualification lock provides independent numerical reference dependencies
for source tests. It does not change the frozen runtime. Use the same real
mission fixture root when running backend and renderer source qualification.

The native candidate must still pass actual Windows ARM64 desktop scientific
workflows, native installer and portable lifecycles, saved project reopening,
exports, cancellation and permission checks before the platform is qualified.

Intel macOS release qualification is deferred. For future native Intel
verification, use the retained ``osx-64`` environment on an actual Intel Mac
and pass ``--arch=x64`` to the macOS command above. The existing
``pixi run --locked npm run package:all`` alias builds all configured
distribution formats for the current native operating system and architecture.
Each platform uses the same pipeline to freeze its matching scientific
backend first. Build commands, CI configuration and emulated application runs do not establish
native desktop or release acceptance; see :doc:`qualification`.

Worker startup
--------------

``python-backend/frozen_main.py`` calls ``multiprocessing.freeze_support`` before
importing the application or parsing the service port. This lets frozen worker
and resource-tracker invocations enter their intended process rather than
starting another HTTP service. The background calculation uses the same
scientific service as the foreground path.

The frozen headless backend defaults to Matplotlib's bundled fonts through its
documented ``MPL_IGNORE_SYSTEM_FONTS`` setting. It does not need to run host font
discovery during cold startup. The renderer's own web fonts are unaffected.

PyInstaller's `multiprocessing guidance
<https://pyinstaller.org/en/stable/common-issues-and-pitfalls.html#multi-processing>`_
explains this early diversion. Its `symlink guidance
<https://pyinstaller.org/en/stable/common-issues-and-pitfalls.html#requirements-imposed-by-symbolic-links-in-frozen-application>`_
also applies: preserve symlinks when copying or archiving the backend bundle.

Acceptance and release status
-----------------------------

The packaged workflow harness in ``e2e/`` launches the actual application from
an unrelated working directory, with a restricted executable search path and
conflicting development settings. It uses production ``file://`` renderer
assets and the bundled scientific executable. Native file-picker selections
are automated; IPC, signed grants, HTTP, frozen workers, scientific products,
project archives and verified exports remain real.

This checks runtime isolation on a development machine. It is not a test of a
fresh macOS installation or of every system-library version.

Acceptance includes a completed frozen background calculation, cancellation,
save/reopen/export, backend replacement and owned-process cleanup. The
performance sampler records the Electron process tree as well as the backend.
Reproduction commands and the precise measurement boundaries are in
``e2e/README.md`` and in the dated validation records, which are archived
outside the repository.

``.github/workflows/packaged-beta.yml`` provides a manually dispatched native
macOS arm64 build with Linux x64 opt-in. It runs the real frozen-backend checks
and retains the build, archive and frozen evidence. Named desktop workflow
acceptance requires a native GUI run. A workflow lint result records only the
configuration check. Its artifacts are kept for seven days.

Tagged releases
---------------

Pushing a tag made of ``v`` and the ``package.json`` version, for example
``v2.0.0-alpha.1``, starts ``.github/workflows/release.yml``. It refuses a tag that
differs from ``package.json`` (``scripts/release_tag.mjs``) or that points to a
commit outside ``main``. It then builds and checks the packages with the
packaged-beta workflow and attaches them to a draft GitHub release with a
``SHA256SUMS.txt`` file. Release assets do not expire.

.. code-block:: bash

   git tag -a v2.0.0-alpha.1 -m "Stingray Explorer 2.0.0-alpha.1"
   git push origin v2.0.0-alpha.1

The workflow never publishes. It also refuses to change a release that has
already been published. Running it again for the same tag replaces the assets
of the draft. The publishing job runs in the ``release`` environment, where
required reviewers can be added to approve each upload. A version with a
pre-release part is marked as a pre-release. For the first preview, the
application, backend and release archive use ``2.0.0-alpha.1``. Apple's
numeric bundle version fields use ``2.0.0``; the app's complete version also
appears in its packaged metadata and release evidence.

Signing in the release workflow
-------------------------------

The release workflow asks the macOS build to be signed, notarized and stapled.
It does so only when all six repository secrets below are set. Without them it
attaches the ad-hoc candidate, warns in the run, and says so in the draft
notes. Manually dispatched beta builds are never signed.

``MACOS_CERTIFICATE_P12``
   The Developer ID Application certificate and its private key, exported
   from Keychain Access as a ``.p12`` file and encoded with
   ``base64 -i certificate.p12``.
``MACOS_CERTIFICATE_PASSWORD``
   The password chosen for that export.
``APPLE_API_KEY_P8``, ``APPLE_API_KEY_ID``, ``APPLE_API_ISSUER_ID``
   An App Store Connect API key with the Developer role: the contents of its
   ``.p8`` file, its key ID and the issuer ID shown with it.
``APPLE_TEAM_ID``
   The ten-character Apple Team ID.

``scripts/ci_sign_macos.sh`` signs only after the frozen checks pass. It
imports the certificate and the notary credentials into a temporary keychain
that is deleted when the step ends, then runs the same signing, notarization
and stapling commands as a local distribution (:doc:`macos_distribution`).
Those commands refuse a signed copy whose payload differs from the qualified
candidate, an Apple result for another archive, and any change other than the
ticket when stapling. The step then extracts the final ZIP and checks the
signature, the stapled ticket and Gatekeeper's assessment of that copy. Its
reports are uploaded as ``signing-evidence-mac-arm64``.

This automates signing and notarization. It does not replace acceptance on a
clean Mac before the draft is published.

The local macOS beta uses ad-hoc signatures and is not notarized or published.
It does not establish Gatekeeper acceptance on another Mac. Developer signing,
notarization, fresh-machine acceptance and publication remain release steps;
see Electron's `distribution overview
<https://www.electronjs.org/docs/latest/tutorial/distribution-overview>`_.
