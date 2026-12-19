:orphan:

Stingray Explorer 2.0.0-alpha.1 for Apple Silicon
==================================================

.. note::

   First public preview release notes draft. The distribution date, download
   location and supported macOS versions depend on acceptance of the signed
   and notarized ZIP. The application reports version 2.0.0-alpha.1. Finder
   shows the numeric macOS bundle version 2.0.0.

Stingray Explorer brings X-ray spectral-timing analysis to a desktop
application. The Apple Silicon ZIP includes the scientific runtime. Installing
the app requires no separate Python, Stingray, Node.js or Pixi installation.

What's in 2.0.0-alpha.1
------------------------

* Analyze event lists and light curves with power spectra, cross spectra,
  lags, coherence and related timing tools. Results retain scientific settings,
  input provenance and warnings. See :doc:`analysis` and :doc:`science`.
* Fit power spectra with maximum likelihood, sample a posterior with explicit
  priors, and use posterior-predictive simulations to assess a model. See
  :doc:`modeling`, :doc:`posterior` and :doc:`assessment`.
* Simulate observations and evaluate injection recovery across a defined
  experiment. See :doc:`simulator`.
* Carry a candidate frequency, reference epoch and source from constant-
  frequency period search to folding and phaseogram. See :doc:`pulsar`.
* Reopen saved results and drafts through ``.srproj`` files and export full
  scientific products where the workflow supports them. Plot previews may
  display a bounded view of the saved data. See :doc:`projects`.

Install the ZIP
---------------

1. Download the Apple Silicon ZIP and its SHA-256 checksum from the approved
   release page.
2. Verify the downloaded file's SHA-256 from Terminal. Use the filename
   shown on the release page.

   .. code-block:: bash

      shasum -a 256 ~/Downloads/stingray-explorer-2.0.0-alpha.1-mac-arm64.zip

3. Open the ZIP in Finder. Move **Stingray Explorer.app** to **Applications**
   and open it from Finder. Leave Gatekeeper enabled. If macOS blocks the
   application after you have verified the checksum, report the message and
   the ZIP hash through the support link on the release page.
4. Try a sample event list or light curve using :doc:`data`.

Upgrade from an earlier build
-----------------------------

Quit the previous app and retain a backup of important ``.srproj`` files.
Replace the old application in **Applications** with the new one. Open a
copy of an existing project and check the restored products, warnings and
unsent form edits. Use **File → Save As** to create a new snapshot under a
new name. See :doc:`projects` for compatibility and precision limits.

Scientific interpretation
-------------------------

Read the warnings recorded beside each result. Posterior-predictive and
injection-recovery results apply to their declared models and experiment
settings. Pulsar searches and folding use constant frequency in the supplied
event clock. Apply any required barycentric, binary-orbit or time-system
corrections before analysis. A per-frequency probability requires a separate
multiple-trial interpretation after a frequency search. Compatibility with
older ``.srproj`` files also depends on the precision of the saved arrays and
the receiving runtime. See :doc:`science`, :doc:`assessment`,
:doc:`simulator`, :doc:`pulsar` and :doc:`projects`.
