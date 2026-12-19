Loading and selecting data
==========================

Data Ingestion
--------------

The **Data Ingestion** page loads data into the current workspace. Its tabs
offer four sources:

Local File
   Choose **OGIP/FITS** for mission event products. Choose **FITS (generic)**
   for an event list exported as FITS from General I/O. Batch mode loads
   several files at once. **Reselect Last Files** shows the earlier paths
   and asks you to choose the files again to renew access.

   For Explorer exports and plain event tables, choose the whole file
   or select a time range or event count under **Advanced Options**.
   The generic reader expects one binary table with a TIME column.
   Plain tables may carry telescope and instrument labels in the event
   extension or primary header. Those descriptive labels are preserved
   through full and partial imports. The generic reader converts times
   to seconds and energies to keV. A separate GTI or STDGTI table must use the same time
   reference. If there is no exposure table, verify exposure before using
   a rate. Explorer exports keep the original dataset ID as history and
   receive a new ID on import. The reader checks available FITS checksums
   and compares exposure with the saved metadata. Use the original project
   for generic FITS split precision values or metadata records larger than
   1 MiB.

   Shared options apply to the entire batch. When the selection mixes
   recognized FITS event files, HDF5 and ECSV, the reader detects each
   format by extension. The selected format still applies to unknown
   extensions and to batches with a single recognized format. To edit
   each input separately, clear **Apply same settings to all files** and
   open the settings for that file. Removing other files keeps those
   individual choices, including the row selection and notes.

   **High precision timing** requests extended precision from readers
   that support it. On Apple silicon, NumPy's long double has the same
   precision as float64. Check the original time resolution and clock
   corrections. **Skip validation checks** applies only to optional
   checks in compatible readers. Stingray 2.3.2 uses the same FITS reader
   settings either way. Explorer still checks event order, GTIs and
   data quality.

   For FITS events, **Advanced Options** offers **Partial loading** by
   time range or by a starting index and event count. Indices start at zero.
   The reader works from a private snapshot of the entire decoded file.
   Only the selected rows enter the workspace. Allow temporary disk space
   for the decoded file and, for compressed inputs, the archive as well.
   FITS event inputs can use gzip, bzip2, xz, UNIX compress (with the optional
   uncompresspy runtime) or a ZIP archive containing one FITS file. Each
   compressed input and its decoded FITS file must fit within 8 GiB.
   The event file picker includes ZIP archives and ``.Z`` files. The response
   matrix picker supports UNIX-compressed ``.Z`` files when uncompresspy is
   available.
   When there are no GTIs, an index selection scans times in bounded chunks
   to determine the photon span. With GTIs an index selection retains
   the source intervals. The good-time rate divides the selected counts
   by the full duration of those intervals, even when only a few rows
   are loaded. For a source rate, select a time range and verify the
   exposure. Check the warnings in Event List Details or Full Preview.

   For a time range without a GTI table, use absolute times on the photon
   clock, even for values below 1,000 seconds. The loader scans the time
   column in chunks and keeps matching rows in file order, including
   coincident photons. The selected interval assumes continuous exposure
   within the observation bounds. Check for gaps and sort unordered
   events before timing analysis.

   **Get File Metadata** shows header bounds when available. An excerpt
   can retain the bounds of a longer parent observation. Compare them
   with the actual arrival times before interpreting a rate, especially
   when a file has no GTI table.

   The preview fills untouched time bounds and, when available, a
   recommended event count. Editing either time keeps both bounds on
   refresh. Editing the start index or count keeps the row selection.
   **Use suggested range** or **Use suggested count** reapplies a
   recommendation. **Cancel metadata preview** stops the scan without
   applying suggestions. Changing the files or format cancels it too.

   If the file lacks observation bounds, **Get File Metadata** estimates
   the span from the first and last photon rows. Other rows may fall
   outside that span. With no GTIs the suggested range covers up to
   100 seconds starting at the earlier sampled time. For shorter spans
   the end is just above the later photon time so that photon is included.
   The endpoint span cannot establish exposure, especially when both
   times coincide. Use an event count or load the full file if needed.

   Use **Time origin** to choose how to interpret the two bounds.
   This choice is available for shared and individual file settings.

   * **Automatic** keeps the convention used by older projects. With
     GTIs and both values below 1,000 s, the numbers are offsets from
     the first GTI start. Otherwise they are absolute event times.
   * **Absolute event times** uses the photon clock in seconds including
     ``TIMEZERO``, even for small or negative values. With GTIs the
     suggested interval starts at the first GTI and spans up to 100 s.
   * **First GTI start** adds both offsets to the beginning of each
     file's first GTI, even for offsets of 1,000 s or more. Files without
     GTIs cannot use this setting.

   Changing the origin retains edited numbers. Check their meaning
   before loading. For a first GTI starting at 12,345.25 s, offsets
   of 16 to 32 s select the same interval as absolute times
   12,361.25 to 12,377.25 s. The start is inclusive and the end is
   exclusive. A range spanning a gap retains the GTIs, so check those
   intervals before using the counts.

   With GTIs the fast range search assumes time-ordered input. The loader
   probes the file and checks every returned row. If it detects disorder,
   it scans the time column and preserves the matching rows in file order.
   The probes cannot rule out isolated out-of-order photons elsewhere in a
   large file. If the order is unknown, enable **Scan all photon times
   (for unsorted files)**. It checks every timestamp in chunks and reads
   the matching event rows in file order. This takes longer and scattered
   matches require extra space for row indices. Sort the selection before
   timing analysis. For a batch, choose this setting for all inputs or
   separately for each file.

   The OGIP loader converts photon times and good time intervals (GTIs)
   to seconds. For each of TIME, START and STOP, the column unit takes
   precedence over the table's ``TIMEUNIT``. Header values such as
   ``TIMEZERO`` and ``TIMEDEL`` use ``TIMEUNIT``. Supported units are
   s, sec, ms, us, ns, ks and d. A GTI table can specify its own
   ``TIMEZERO``, including zero. A missing GTI offset inherits the photon
   offset. The loader applies these offsets before intersecting intervals.
   When a file has detector-specific GTIs, **Get File Metadata** and the
   loader may scan detector IDs beyond the first 100 rows even for
   partial loads. They intersect selections for detectors present in
   the file. An unused detector's narrower window should have no effect.

   The import diagnostic counts events strictly outside the GTI boundaries.
   A photon exactly at a stop boundary can pass this check. Good-time
   rates and time-range selections use half-open intervals, so that
   photon contributes only if a new interval includes it.

   In **Additional Columns**, use the FITS column names, for example
   ``ANODEID`` for the RXTE PCA event excerpt. OGIP already reads
   ``TIME`` and available ``ENERGY`` values. Asking for them again keeps
   the corrected photon clock and energy units. If an earlier import
   listed either as an extra column, re-import under a new name and
   compare the timestamps and energies before using the older products.

   If the event table contains both calibrated ``ENERGY`` values and a
   scalar numeric ``PI`` column, OGIP imports retain the channel for each
   selected photon alongside its energy. This applies to full files,
   event counts and time ranges. If an older project lacks those channels,
   import the original observation under a new name to recover them.

   OGIP reads the integer null marker (``TNULLn``) before scaling a
   column or translating mission channel codes. A missing channel also
   masks the energy calculated from it. Independently stored ``ENERGY``
   and ``PI`` values retain their own masks. Check the validation counts
   after importing. Earlier versions could show a null code as a real
   measurement or interpret eV as keV with an older Stingray reader.
   Re-import affected files under a new name before recalculating.

   A missing photon time or detector ID in the selected rows prevents
   OGIP import. Check the original file if a GTI boundary is marked
   missing. The application cannot determine the exposure from that
   interval.

   If ``TSTART`` is missing, the loader checks for split keywords and
   otherwise uses the first photon time for the calibration epoch. Check
   that the photons are in time order and that this epoch is appropriate
   for your instrument. A partial selection uses the observation's first
   photon even if the selected range starts later.

   Check the warnings on the loaded event list. If the units are unknown
   or the reference epochs, time systems or reference positions disagree,
   the loader retains the original reader values. Verify the clocks and
   detector selection before using those values for analysis. The saved
   FITS header keeps its original units. Older projects retain their saved
   times and intervals. To apply a correction, import the original file
   again under a fresh name.

From URL
   A file downloaded from a URL you enter. Downloads go through a checked
   network boundary with redirect, time and size limits. Local and private
   network addresses are refused. Submission starts a background job. Check
   the sidebar for the outcome. You can type the next URL and name while
   waiting for submission to finish.

Browse HEASARC
   Search by source name, coordinates or exact observation ID. For name
   and coordinate searches, enter a radius greater than zero and at most
   10 degrees. **Max Results** accepts whole numbers from 1 to 1,000.
   The project keeps these settings when you switch tabs or reopen it.
   Exact **ObsID** lookups ignore the radius, result limit and filters.

   Select an observation and browse its files. Select one event
   file and click **Download** to save it. After the download completes, use
   **Local File** to open the saved file. Downloads can be up to 20 GiB.
   The event reader limits both input and decoded data to 8 GiB, including
   for partial loads. Changing missions clears the previous observation
   list. Close the file browser to cancel a pending file listing. If the
   listing fails, use **Retry** to request it again.

   **Cancel Download** requests cancellation. A completed file can remain
   if the final save happened before the cancellation reached the backend.
   If the app cannot confirm the outcome, check the destination before
   retrying. A retry will never overwrite a file.

Light Curve
   Choose a binned light curve from a NICER, Swift-XRT, RXTE or generic
   OGIP FITS file. The chooser reads table and band information from the
   headers. Select a table, then a rate column. If it contains multiple
   bands, select **Energy band**. Bands start at zero and the available
   range depends on the selected column.

   The loader respects ``TIMEZERO``, ``MJDREF``, ``TIMEUNIT``, GTI
   extensions, fractional exposure and error columns. Column names are
   case insensitive. For example, the generic FITS export's ``counts_err``
   column supplies the count uncertainties on re-import. Explorer also
   writes the light curve's active mission, instrument and error model
   as ``TELESCOP``, ``INSTRUME`` and ``ERR_DIST`` when available.
   Viewing Poisson intervals before export leaves the model unchanged.
   For mission tables, a supplied error column is retained even when
   all values are zero. Without a column the loader uses Poisson
   counting errors. Check whether zeros represent usable uncertainties
   before fitting.
   For older exports without ``ERR_DIST``, the importer checks these
   labels in a single v1 metadata record up to 1 MiB. Check the warning
   if labels cannot be recovered. The imported result receives a new
   identity and the SHA-256 digest of the selected file.

   A file in days without
   ``MJDREF`` loads with relative times. A file in seconds without ``MJDREF``
   asks you for the reference epoch. Each table keeps its own entry until
   you choose a different file.

   If a table's FITS time filter names a local GTI extension such as
   ``DSREF2=':STDGTI04'``, that extension takes precedence over a generic
   ``GTI`` or ``STDGTI``. The reference must identify one table with
   ordered, nonoverlapping intervals in seconds on the same clock, with
   zero GTI time offset. Explorer does not follow external references.
   If every interval is shorter than one bin, you can inspect and export
   the samples. Analyses requiring complete bins have no usable window.

   The time axis uses bin centers. For a table with ``TIMEPIXR``, the
   reader adds ``(0.5 - TIMEPIXR) × bin width`` to each timestamp,
   following the `RXTE timing convention <https://heasarc.gsfc.nasa.gov/docs/xte/abc/time.html>`_.
   The result records the original value and the shift in seconds.
   Explicit GTI boundaries stay fixed. If the keyword is absent, the
   reader assumes the times already mark centers. Older projects retain
   their original times. Reload a source file under a new name to
   compare it with a previously saved curve.

   Integer null markers in rate, count and exposure columns flag the
   affected bins on the original grid. Measured zeros remain valid.
   The reader keeps explicit GTIs and excludes flagged bins when
   inferring intervals. A missing time, GTI endpoint or uncertainty
   in an otherwise accepted bin prevents import.

   For tables with ``FRACEXP``, **Minimum FITS exposure fraction** defaults
   to 0.9. A single fraction per row, including a one-element FITS
   vector, applies to every band. For a vector of band fractions the
   reader uses the selected band's value. Bins exactly at the threshold
   are included. The reader divides
   counts and standard errors by the live fraction once and flags bins
   below the threshold as zeros on the original grid. Use **Correct exposure**
   on the Light Curve page to remove flagged bins and keep the gaps.
   QuickLook keeps the original bin count and marks rejected samples
   as gaps, including between downsampled points. The accepted mean
   uses every bin that passes the exposure and value checks. It is
   omitted when none pass. This display statistic does not apply
   additional good-time cuts. For a saved plot from an earlier version,
   select the stored curve again and click **View** to update the plot.

   In Explorer's generic count tables, ``exposure_accepted`` retains the
   original exclusions. The loader keeps raw ``frac_exp`` separate from
   previously applied ``input_frac_exp``. **Correct exposure** can apply
   a stricter threshold without dividing those counts and errors again.
   The same tables preserve background counts and scale factors. If a
   baseline or background has already been subtracted, its saved estimate
   prevents applying that correction a second time.

Check the energy origin in **View details** or **Full preview → Energy & PI**.
The app distinguishes energies read from a FITS file, reader estimates,
explicit approximate conversion and response-based calibration. Older
projects can lack the calibration record. Check each observation before
joining event lists. See :doc:`utilities` for local response lookup.

Partial FITS imports apply the selected response and read requested
additional columns for the retained rows. Older partial imports could
ignore both settings. Check the energy origin and the additional columns
before relying on a saved selection. Re-import the original file under
a new name if you need to repeat the calibration.

A selected RMF must cover every PI channel. Both energy bounds must have
energy units. Each bound is converted to keV before taking the midpoint.
FITS, ECSV and HDF5 event imports check the response against the
identified source. If mission or instrument information is missing,
verify the response manually before interpreting any energies.
For compatibility, the event importer also reads legacy tables where every
lower and upper bound is identical. These point values are flagged and
provide no channel widths.

Files are always chosen through the operating system's file dialog. The
renderer sends a short-lived grant for the file you chose. Opening a
project clears any previous file selections. Choose the event files
again at the same paths to recover saved per-file settings, including
unfinished time or row ranges. Check that the files still contain the
intended observations and review the clock choice for each range.
Choose any response files again before loading. Removing a file from
the selection also discards its draft.

After loading, the preview tabs show the event list's overview, time data,
energy and PI columns, GTIs, metadata, the FITS header and validation results.
Masked channels appear as **Missing** in their original rows. Ranges and
energy histograms use measured values only. Check the validation tab for
the number of missing measurements in the full list. Colour and variability
calculations that require a masked channel will ask you to use valid rows.

ECSV and HDF5 export keep the energy column and its unit metadata together.
On import, eV and MeV are converted to keV and the input unit is recorded.
Missing energy and PI values retain their row positions and masks. Check
the number of missing channels after import. A missing timestamp or
detector ID still prevents import of these tables. Applying a response requires
a measured PI for every photon.

When opening an Explorer HDF5 export, the reader checks the event-list
type, row count, column descriptions, units and mask information before
loading the photons. Give the reopened list its own name. Ordinary
Stingray HDF5 event lists remain supported.
Their recorded clock metadata determines the available precision.
Explorer ECSV and HDF5 event exports that contain extended-precision
residuals are reassembled exactly when every part can be represented
on the local numerical platform. If the platform cannot hold the full
value, the reader refuses the import and requires an exactly compatible
numerical platform and the original project.

To export events, select at most 2 million rows. The export must also fit
within 1,024 columns, 20 million cells and an estimated 512 MiB. For a larger
FITS observation, load a smaller event or time range before exporting.

Try the bundled event list
--------------------------

The file ``xte_gx_test.evt.gz`` contains RXTE PCA photons from M82 ULX
on 18 December 2009. In a source checkout, look under
``files/data``. In the macOS app, use **Show Package Contents** in Finder
and look under ``Contents/Resources/files/data``.

1. In **Data Ingestion → Local File**, choose ``xte_gx_test.evt.gz``, use
   OGIP format, name the event list ``example`` and click **Load Event List**.
   The file contains 3,518 events. Leave the photon selection unfiltered.
2. In **QuickLook → Light Curve**, choose ``example``, enter ``0.125`` for
   **Time bin dt (s)** and ``demo`` for **Store as**, then click **Generate**.
   The 792 complete bins span 99 seconds and contain 3,415 photons.
   The remaining 103 arrival times fall outside the good time interval.
3. In **QuickLook → Power Spectrum**, choose the event list ``example``,
   set the bin width to 0.125 seconds and use ``leahy`` normalization. Enter
   ``demo_power`` under **Store as (optional)** and click **Compute**.
   Expect 395 positive frequencies spaced by 1/99 Hz, excluding the Nyquist
   frequency. A peak on this plot alone does not establish a periodic signal.
4. Save a project under a new filename. To check the numerical spectrum,
   select ``demo_power`` in **Utilities → I/O Functionality → Export / conversion**,
   choose ECSV and export to a new file.

Photon selections
-----------------

Most analysis pages accept a *photon selection* for each input event list. A
selection can combine:

* an energy range in keV, or a PI channel range (one or the other);
* a list of detector IDs;
* time intervals;
* an extra GTI list, intersected with the file's own GTIs.

Ranges are half-open, ``[lo, hi)``, the same convention as Stingray's
``get_energy_mask``, so adjacent bands never share a photon.

The analysis copy converts attached energy units such as eV to keV
before previewing or selecting photons. Numeric energy arrays without
an attached unit retain Stingray's keV convention. This conversion
leaves the stored measurements and the calibration record unchanged.

The selection field offers band presets for NuSTAR, NICER, RXTE, XMM-Newton,
Chandra and Swift, a set of common bands, and bands you save yourself. A live
preview shows how many events the selection keeps before you run anything.
It lists the measured detector IDs contributing to those rows, or their
count if there are more than eight. Without a source GTI the preview
labels the interval inferred from the arrival times. Its duration cannot
establish the instrument's live exposure.

If a file has no GTI, a detector or channel filter, sort or dead-time
operation leaves the stored GTI absent. The selection record flags an
inferred duration with ``exposure_inferred``. An explicit time or GTI cut
retains the selected interval. Its upper limit excludes a photon exactly
at that limit. To include the final arrival, choose a later stop. Only
the inferred upper bound used for clipping advances by one representable
step beyond the last timestamp.

A selection is applied to a private copy of the event list; the loaded data is
never changed. The result's record stores the exact selection and the event
counts before and after it, and that record survives saving and reopening a
project.

Two-band analyses
~~~~~~~~~~~~~~~~~

Cross Spectrum, Averaged Cross Spectrum, Time Lags, Coherence and Cross
Correlation accept a separate selection for each band, and both bands may come
from the same event list. When the two bands share photons, the page warns you
and reports how many photons they share.

Where selections are restricted
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Power colours use a single band.
* The energy-resolved spectra (rms, lag, covariance, excess variance and
  variable-energy) set their own energy bins, so they accept detector, time and
  GTI cuts but refuse an energy cut. A new selection records the observation
  ID. If someone deletes the observation and loads another under the same
  name, select the intended observation again before computing. Results
  stored with **Store as** retain the original input ID. Older projects can
  still contain selections identified only by name.
* The Fourier Amplitude Difference (FAD) dead-time correction needs two
  independent detectors observing the same source simultaneously. Energy
  bands from one detector share its dead time, even when saved separately.
  Explorer refuses two selections of one list. It also checks separately
  named lists when both identify a single RXTE PCA counter (PCUID) or
  AstroSat counter (LAXPC_No.) and refuses a shared counter. For mixed
  lists, missing IDs or other instruments, check the detector provenance
  yourself. A passing FAD scatter check cannot establish independence.

Derived event lists
-------------------

A derived event list is made from loaded lists and stored next to them, marked
with a **Derived** chip and a record of its parents. The following operations
are available.

* **filter** keeps the photons a selection keeps.
* **join** merges lists into one time-ordered list, for example NuSTAR FPMA and
  FPMB. Match the time scale, reference position and ephemeris first. For
  TT, TAI, TDB, TCB, TCG and GPS, differing reference epochs are aligned to
  the first list's MJDREF. This shifts both photon times and GTIs. The
  lineage records the original and target epochs and the offset in seconds.
  For UTC, UT1 or an unspecified time scale, align the epochs before
  joining. Missing channel measurements stay masked through the merge.
* **sort** puts photons in time order, keeping every column aligned.
* **dead time** simulates detector dead time by removing photons that arrive
  inside a dead window. A photon exactly at the end of the window
  is live. In the paralyzable model, every arrival restarts the
  window. In the non-paralyzable model only accepted arrivals do.
  For fixed durations Explorer checks Stingray's mask against elapsed
  times. Adding a short delay to a mission timestamp can round the
  endpoint onto a photon that is still inside the window. If decisions
  change, ``boundary_corrections`` in the lineage counts affected rows.
  Times, GTIs and the original event list are preserved.
  All photons share one window by default. **Independent window per
  detector ID** uses a separate window for each distinct nonnegative
  integer ID, preserving input order even for simultaneous detections.
  This requires complete IDs, a fixed duration, at most 64 detectors
  and at most 2,000,000 photons. Use this option only when IDs uniquely
  identify independent readouts. See :doc:`simulator` for assumptions.
* **Split** groups photons by integer detector ID, stored GTI row or fixed
  duration. The detector method keeps all photons and the original GTIs.
  Time and GTI splits use the stored exposure and include each start but
  exclude each stop. Fixed windows begin at the first GTI start and keep
  the final partial window. Windows entirely in gaps produce no output.
  An exposed window containing no photons remains a valid observation.

To split, select a source and choose a prefix of up to 61 characters.
The resulting names end in ``_01``, ``_02`` and so on, in increasing
detector or time order. Up to 64 partitions are supported. Cancellation,
a replaced observation or a name conflict leaves the entire group unsaved.
The input snapshot is limited to two million cells and 256 MiB.
