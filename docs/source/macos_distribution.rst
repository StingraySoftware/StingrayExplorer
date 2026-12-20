:orphan:

macOS arm64 ZIP distribution
============================

Package 10 starts from the independently audited Package 9 candidate. Keep
its application, ZIP, manifest, audit and named-workflow evidence in their
original locations. Use a new work directory for each distribution attempt.
A rehearsal uses the Package 9 ad-hoc signature and establishes local
packaging and runtime results. A public release uses a Developer ID
Application signature, Apple notarization and clean-machine acceptance on
the exact distribution ZIP.

Release scope
-------------

The first download is a single Apple Silicon ZIP containing
``Stingray Explorer.app``. The app bundles its own Python and scientific
dependencies. Advertise the oldest macOS version that passed clean-host
acceptance and record the versions actually tested. The Package 9 app
declares a minimum of macOS 13.0. That value is a deployment target in the
bundle metadata. First-launch and workflow evidence establishes the support
claim.

Review the bundled dependency inventory and sample-data permissions before
staging a public download. A source or dependency metadata license label is
useful for review. The published distribution must carry the notices
required by the actual bundled code and data. Confirm the canonical
distribution repository before creating a tag or release. The source
installation instructions and the package metadata currently name
different GitHub repositories.

Distribution sequence
---------------------

1. Verify the original Package 9 files and prepare a separate working copy.
   Compare the application inventory, wrapper and bundled backend receipt to
   Package 9. Record the hashes before making any authorized change to that
   copy.
2. Review the bundled Mach-O inventory and entitlements by executable.
   Electron and its helpers, the frozen backend, and the bundled native
   libraries form one distribution. Sign nested code before the enclosing
   bundle. Use the explicit Developer ID Application identity and team,
   secure timestamps and hardened runtime for executables. Confirm the
   required runtime permissions through scientific-worker and renderer
   acceptance. Signing requires permission to use the installed identity.
3. Build a transport ZIP from the signed app and submit it to Apple's notary
   service only with separate upload authorization. Retain the submission ID,
   response and notary log. An accepted submission and review of its log are
   required before stapling the ticket.
4. Staple the ticket to the app, validate it, and create a fresh distribution
   ZIP with ``ditto``. The ticket belongs to the app inside a ZIP. Re-extract
   the final archive and verify the ticket, signer, code signatures, executable
   and directory modes, links and byte identity. Use the final ZIP hash for
   all later checks.
5. Run frozen backend, named native workflow and portable-startup verification
   against the final payload. Preserve failed attempts and actual exit and
   cleanup evidence. Use the clean-Mac checklist below for the separate
   Gatekeeper and installed-app check.
6. Reconcile the signed-artifact and clean-host results with hosted CI evidence
   from the intended release revision. Review the release notes and public
   evidence before staging or publishing. Git operations, CI dispatch, staging
   uploads and publication require their own authorization.

The tag-triggered release workflow can run steps 2 to 4 on a hosted runner
with repository secrets (see :doc:`packaging`). The local sequence below
remains the reference and covers the steps a runner cannot.

Use a Keychain signing identity and a separately configured named
``notarytool`` Keychain profile. Keep private keys and account secrets in
Keychain or their approved credential store. Local rehearsal requires no
credential selection. Apple provides the
`distribution signing procedure
<https://developer.apple.com/documentation/xcode/creating-distribution-signed-code-for-the-mac>`_
and the `notarization workflow
<https://developer.apple.com/documentation/security/customizing-the-notarization-workflow>`_.

Local rehearsal
---------------

From the checkout, set ``baseline_manifest`` and ``baseline_audit`` to the
original Package 9 files, and set the SHA-256 values from the recorded
handoff. Use a new directory outside the checkout. The named-native harness
needs a graphical session, Node.js, Playwright 1.65.1 and the scientific
development interpreter used to generate fixtures and verify exports.

.. code-block:: bash

   work=$(mktemp -d "${TMPDIR:-/tmp}/stingray-distribution.XXXXXX")
   python="$PWD/.pixi/envs/dev/bin/python"
   node=$(command -v node)
   baseline_args=(
     --baseline-manifest "$baseline_manifest"
     --baseline-audit "$baseline_audit"
     --manifest-sha256 "$baseline_manifest_sha256"
     --audit-sha256 "$baseline_audit_sha256"
   )

   "$python" scripts/macos_release.py prepare \
     "${baseline_args[@]}" --output "$work/rehearsal"
   "$python" scripts/macos_release.py verify --stage "$work/rehearsal"
   "$python" scripts/macos_release.py qualify --stage "$work/rehearsal" \
     --python "$python" --node "$node" --tools-dir "$playwright_dir"
   "$python" scripts/macos_distribution_summary.py --stage "$work/rehearsal" \
     --output "$work/rehearsal-summary.json"

The stage report records the new app and archive paths. Use its app path
for the redistribution inventory. ``runtime_prefix`` is the verified
scientific runtime used for the reference build, and ``node_modules`` is
the installed lock-matching desktop dependency directory.

.. code-block:: bash

   "$python" scripts/macos_distribution_inventory.py --app "$rehearsal_app" \
     --output "$work/rehearsal-inventory.json" --notices-dir "$work/notices" \
     --runtime-prefix "$runtime_prefix" --node "$node" \
     --node-modules "$node_modules"

Treat the generated inventory and copied notices as review evidence.
``scripts/stage_notices.py`` runs in every packaged and qualification build.
It runs with the same locked runtime that the backend is frozen from, and it
copies these notices into ``Contents/Resources/licenses``:

* the Electron license and Chromium's ``LICENSES.chromium.html``;
* the CPython license and the license files of every conda package in the
  runtime, including the native libraries;
* the notices of each production renderer dependency in the lockfile;
* the upstream Stingray project license alongside the copied sample data.

``THIRD_PARTY_NOTICES.md`` indexes each component with its version and
declared license. ``NOTICE_PROVENANCE.md`` identifies the additional verified
notice material, its source, and components that still require review.
``SUPPLEMENTARY_NOTICE_SOURCES.md`` records the source descriptions and
checksums for the supplementary license texts. The notice staging check
reports unresolved components separately, including applicable GCC runtime
source obligations and FreeType attribution terms. Verify the review against
the locked candidate before distribution.

The nine bundled samples match the installed Stingray 2.3.2 test fixtures by
SHA-256. The upstream MIT license is staged next to the other notices.
``files/data/DATA_README.txt`` identifies each byte-for-byte copy and its
available provenance, including which examples are test fixtures. Confirm
per-file redistribution permissions and attribution before the first public
release; if the payload changes, qualify the resulting artifact.

The summary generator verifies the local gate evidence and emits only
selected hashes, counts and status fields. A rehearsal summary records an
ad-hoc signature. A distribution summary records signed-artifact local
acceptance. Clean-machine, hosted and publication evidence remain separate.

Authorized signing and notarization
-----------------------------------

The following commands document the separately authorized release steps.
Complete the distribution notice and sample-data review before carrying the
payload forward. If resolving a review item changes bundled files, qualify
the revised app and use that verified payload as the release reference.
``baseline_app`` is the original app referenced by the verified Package 9
manifest. ``baseline_app_tree_sha256`` is its recorded application manifest
digest. Set ``identity`` to the public Developer ID Application identity name
and ``team_id`` to the approved Team ID. ``notary_profile`` is the name of
the preconfigured Keychain profile.

.. code-block:: bash

   "$python" scripts/macos_distribution_signing.py plan \
     --app "$baseline_app" --report "$work/signing-plan.json"

   # After separate signing authorization.
   signed_app="$work/signed/Stingray Explorer.app"
   mkdir "$work/signed"
   "$python" scripts/macos_distribution_signing.py sign \
     --source-app "$baseline_app" --source-tree-sha256 "$baseline_app_tree_sha256" \
     --output-app "$signed_app" --report "$work/signing.json" \
     --team-id "$team_id" --identity "$identity" --authorize-credential-use

   submission_zip="$work/notary-submission.zip"
   ditto -c -k --sequesterRsrc --keepParent "$signed_app" "$submission_zip"

   # After separate notary service and artifact-upload authorization.
   "$python" scripts/macos_distribution_signing.py notarize-submit \
     --app "$signed_app" --archive "$submission_zip" --team-id "$team_id" \
     --keychain-profile "$notary_profile" --receipt "$work/notary.json" \
     --authorize-credential-use --authorize-upload

   # Review the notary log and authorize the Apple ticket request.
   stapled_app="$work/stapled/Stingray Explorer.app"
   mkdir "$work/stapled"
   "$python" scripts/macos_distribution_signing.py staple \
     --app "$signed_app" --output-app "$stapled_app" \
     --notary-receipt "$work/notary.json" --team-id "$team_id" \
     --report "$work/staple.json" --authorize-apple-request

   "$python" scripts/macos_release.py package-signed "${baseline_args[@]}" \
     --signed-app "$stapled_app" --team-id "$team_id" \
     --signing-report "$work/signing.json" --notary-receipt "$work/notary.json" \
     --notary-archive "$submission_zip" --staple-report "$work/staple.json" \
     --output "$work/distribution"
   "$python" scripts/macos_release.py verify --stage "$work/distribution"
   "$python" scripts/macos_release.py qualify --stage "$work/distribution" \
     --python "$python" --node "$node" --tools-dir "$playwright_dir"
   "$python" scripts/macos_distribution_summary.py --stage "$work/distribution" \
     --output "$work/distribution-summary.json"

Retain both archive hashes. The submission ZIP binds the notary result to
the signed app. The final ZIP contains the stapled copy and supplies the hash
for Gatekeeper acceptance, public checksums and publication approval.

Clean-Mac acceptance
--------------------

Repeat the following on a clean Apple Silicon Mac or a fresh macOS VM with a
graphical session. Use a stock user profile with Gatekeeper enabled and no prior
Stingray Explorer installation, source checkout or installed scientific
runtime. Use a separate fresh snapshot for each OS version and for any
offline first-launch check.

.. list-table::
   :header-rows: 1
   :widths: 22 53 25

   * - Check
     - Procedure
     - Evidence
   * - Host and download
     - Record the macOS version, build and Apple Silicon architecture.
       Download the approved ZIP using Safari or another browser that marks
       downloads with quarantine. Compare the downloaded SHA-256 to the
       distribution manifest.
     - OS and architecture, download SHA-256, quarantine present.
   * - Install and first launch
     - Extract in Finder and move the app to **Applications** as a normal
       user. Confirm the extracted app retains quarantine before opening it.
       Open the app from Finder with standard Gatekeeper settings. Confirm
       the main window and bundled backend become ready.
     - Finder and Gatekeeper result, exact artifact hash, readiness outcome.
   * - Scientific workflow
     - Use a bundled or approved fixture to load an event list and create a
       spectrum. Run a background calculation, cancel a second one, and
       confirm the completed result remains available. Save a project and
       export a scientific result.
     - Fixture identifier, product and export formats, actual completed and
       cancelled outcomes.
   * - Upgrade and repeat launch
     - Quit normally, reopen the app, then open a pre-release ``.srproj``
       copy with stored results and an unsent draft. Check that the restored
       result and draft are intact. Use **Save As** with a new filename and
       verify the original project hash.
     - Original and final project hash, restored views, old and new filenames
       recorded using public-safe labels.
   * - Quit and cleanup
     - Quit from the app menu and confirm the owned backend and scientific
       processes leave. Exercise the unsaved-changes prompt before a
       separate quit.
     - Quit result and owned-process inventory.

For a staple/offline check, use a fresh snapshot, download normally, then
disconnect the machine before the first launch. Record that network state
in the result. A run with a previously launched copy can reuse trust state.
On macOS 14 and later, ``syspolicy_check distribution`` is useful for
diagnosis. Keep the actual Finder install and launch as the acceptance test.
See Apple's `packaging and distribution guide
<https://developer.apple.com/documentation/xcode/packaging-mac-software-for-distribution>`_
and `clean-host test procedure
<https://developer.apple.com/forums/topics/code-signing-topic/code-signing-topic-code-signing>`_.

Retain a separate clean-host result for each OS. Record the ZIP SHA-256, test
date, OS version and build, quarantine and offline status, test outcome and
any failures. Use sanitized evidence for the public release copy. The
:doc:`macos_release_notes` draft is intended for the approved download.
