Utilities
=========

The **Utilities** section collects Stingray's general-purpose tools.

Statistical Functions
   Convert a tail probability to an equivalent Gaussian significance, apply a
   trial correction, and evaluate probabilities and detection levels for power
   spectra, Z\ :sup:`2`\ :sub:`n` searches, epoch folding and phase dispersion
   minimisation. Probabilities too small for a floating-point number are kept
   as natural logarithms, so the significance is not lost.

   *Confidence & limits* follows Vaughan et al. (1994). *Confidence limits*
   gives the central interval a measured power falls in for a known signal
   power. *Upper limits* gives the largest signal power consistent with a
   measured one and, with the number of counts, the matching amplitude and
   pulsed fraction; the FFT bin response and Nyquist corrections are optional.
   Both accept powers summed over n (harmonics, adjacent bins, Z\ :sup:`2`\
   :sub:`n`) or averaged over n spectra. *Convert modulation* converts between
   amplitude, pulsed fraction and signal power.

GTI Functionality
   Check, merge, cross and append GTI lists; find bad time intervals and large
   gaps; build GTI masks; split GTIs by exposure; and turn GTIs into time
   intervals. Manual GTI inputs use 64-bit floating point on every platform, so
   results do not depend on the machine's extended precision.

   In *Mask & save*, preview the requested intervals against the selected
   observation before saving a filtered copy. The preview and save use the
   same observation ID. If an observation is replaced under its old name,
   select it again and preview the mask again. The copy records its parent,
   requested intervals and retained exposure. A good interval with no
   photons still contributes exposure. Masking follows Stingray's bin-edge
   rule using the stored time resolution, or point timestamps if absent.

   *Conditions & tables* accepts a stored light curve of up to one million
   bins. Choose counts per bin or counts divided by bin width, then supply
   either or both thresholds. The lower bound is inclusive and the upper
   bound exclusive. Only complete bins within the stored GTIs and with full
   fractional exposure qualify. Gaps interrupt a run. With no stored GTIs,
   only sampled windows are used. Each run starts and stops at bin edges.
   Start and stop trims apply before minimum-duration filtering. You can
   also apply those three filters to entered or inspected intervals.

   *Export GTI CSV* writes the displayed table to a new file. Its first line
   is a comment with the clock, any stored condition and a checksum. The
   next line is ``START,STOP`` followed by decimal seconds. Import accepts
   this format or a plain two-column UTF-8 CSV with that header. For a plain
   file, explicitly select the time reference. Both formats are limited to
   10,000 rows and 1 MiB. Verify the epoch and clock before copying rows to
   a different observation. Copying to manual input transfers the numbers
   and the absolute or relative time basis without converting epochs.

I/O Functionality
   *File inspector* reads a file's structure and header. *RMF utilities* reads
   a response matrix and converts PI channels to energies. *Export /
   conversion* writes stored products to files (see below). *Analysis
   projects* saves and reopens ``.srproj`` projects (see :doc:`projects`).

   The file inspector accepts native FITS-family products and FITS products
   compressed with gzip, bzip2, xz or UNIX compress (with the optional
   uncompresspy runtime), for example ``.evt.gz``, ``.fits.bz2``,
   ``.rmf.xz`` and ``.fits.Z``. The compressed and decoded streams each obey the
   8 GiB scientific input cap. Compressed products are decoded into temporary
   storage before reading the headers;
   scientific table and image arrays are not materialized. The displayed
   file size describes the selected archive.

   Under **RMF utilities**, choose a local response and leave **Lookup
   value (optional)** empty to inspect the first 500 rows. Select **PI
   channel** to find an exact channel, or **Energy (keV)** for all channels
   whose lower bound includes the value and whose upper bound exceeds it.
   Click **Inspect RMF**. Lookup searches the full EBOUNDS table, reports
   the number of matches and displays up to 500. Overlaps can yield multiple
   channels. Missing energy units disable energy lookup and conversion.
   RMF inspection, energy conversion and event import accept the same
   compression types. Both the selected response archive and the decoded
   response must fit within the 512 MiB RMF limit.

   Select a **Source EventList** to compare its recorded response with the
   inspected one. The SHA-256 fingerprint covers the integer channel numbers
   and their energy bounds in keV, ordered by channel. Matching fingerprints
   establish equal channel bounds. The inspector shows mission, instrument,
   detector and channel type from EBOUNDS or the primary header. Applying
   an RMF to an event list rejects conflicting missions and instruments
   recognized by Stingray's mission database. If identification is incomplete,
   review the warnings. Check the detector, calibration epoch and response
   redistribution separately. A list of pasted PI values has no mission
   identity to check. The app does not download or select a calibration
   file for you.

Mission Specific I/O
   Read a mission's information and apply its event interpretation and rough
   PI-to-energy conversion.

Misc
   Helpers from ``stingray.utils``: linear and logarithmic rebinning, window
   functions, ALS baselines, equal-count energy ranges, optimal bin times,
   rounding a segment to whole samples, the nearest power of two, Poisson
   symmetrical errors and standard errors.

Exporting results
-----------------

General I/O exports event lists, light curves and spectra as ECSV, JSON,
FITS, CSV and, where available, HDF5. The export button beside a loaded
event list in Data Ingestion uses the same service for ECSV and HDF5.
Exports are limited to 2 million rows, 1,024 columns, 20 million cells and
an estimated 512 MiB.

* The app asks for a destination through the native save dialog and refuses
  to overwrite an existing file.
* It checks the selected dataset or result ID when available. If an event
  list was replaced under the same name, refresh and select it again.
* It verifies the file in its own format before publishing it.

In **Stored results**, open an auto- or cross-correlation by its result
ID. The plot uses the saved arrays, even when the input names have since
changed. Check the original source IDs, PI or energy limits, detector
selections, time cuts, additional GTIs and recorded interval before using
**Export selected result**. For long lists the view shows the first
12 detectors and three intervals per filter. Choose JSON for the complete
lists. Older auto-correlations can include a partial trailing bin in the
recorded interval even though the calculation uses complete bins only.
Lag is in seconds. Unnormalized
correlation is in counts squared (``ct2``), and variance-normalized
correlation is dimensionless. A tied maximum has no unique time shift.
For an older record that stored the first tied maximum, the preview
omits the shift and warns about the tie. Export preserves the original
recorded value.

For raw event lists, the export receipt identifies the source dataset.
For identified spectra, ECSV, JSON, FITS and HDF5 carry the result's
identity and calculation record.
CSV keeps the numeric columns and says explicitly that the metadata is lost.
Complex spectra are exported with real and imaginary parts as well as
magnitude and phase, and keep frequency bin widths and averaging information.
Dynamical spectra export the complete frequency-by-time matrix as a table with
frequency and time indices, physical axes, and the original cell powers.
Metadata records the full shape and row ordering, so the matrix can be
reconstructed. Export uses the stored scientific matrix, independently of any
averaging used to draw its heatmap. The normal row, cell and byte limits still
apply; an oversized export is refused rather than replaced by display data.

On Linux and Intel Macs, Stingray keeps times and values derived from them in
extended precision (80-bit on x86-64, 128-bit on ARM Linux), which no export
format stores portably. Every format writes such a column as ordinary 64-bit floats:

* the column itself holds the value rounded to 64 bits, so any reader gets the
  usual double-precision value;
* ``<name>_residual1`` (and ``<name>_residual2`` for 128-bit sources) follow
  it and hold the exact remainder. Adding the parts in order at extended
  precision gives back the original value bit for bit;
* metadata values such as GTIs and ``mjdref`` keep the 64-bit value in place,
  and their remainders are listed by path under
  ``metadata.extended_precision``, which also records every split column. The
  FITS GTI extension adds ``START_residual1`` and ``STOP_residual1`` columns.

Values that 64 bits already hold exactly are written as plain 64-bit columns
with no residuals. A value that cannot be split exactly, such as one beyond
the 64-bit range, stops the export with an explanation instead of being
rounded. On Apple Silicon Macs and Windows, extended precision is only 64 bits,
so exports there are unchanged.

Verifying and importing a JSON export
-------------------------------------

For a General I/O JSON export of up to 8 MiB, keep the SHA-256 shown on
the export receipt. On **Import table**, enter this checksum and choose
the matching file using the native picker. You can also select **Use
this checksum for import** on a current receipt. An older tabular v1
file needs a trusted SHA-256 recorded separately. A checksum detects
changes since the receipt was made. It cannot establish authorship.

Choose a new result name and press **Verify and import**. The app checks
the digest, column lengths, units mapping and array shapes. The limits
are 256 columns and 500,000 scalar values, counting every element of
array-valued rows. The export receipt checks these limits for JSON
and for the ``source.json`` in PRESTO and XSPEC archives. If a table
cannot be imported, the receipt explains why. Keep the export for
external analysis. A two-column light curve with 262,144 rows has
524,288 scalar values even when the file is smaller than 8 MiB.
Use a shorter interval for read-only import.

Inspect the first values and metadata preview.
The result is a read-only table with a new ID. It preserves the exact
file, including original units, nulls and calculation metadata. It
does not reconstruct a live scientific object or recover information
already omitted by the original export. Save a project to retain live
inputs and continue an analysis.

Use **Stored results** to select the imported table by ID after reopening
a project. **Export selected result** writes an identical JSON copy to
a new destination. The import identity belongs to the project and
receipt. The copied file keeps its original identity.

Plotting a spectrum in QDP
---------------------------

Choose an identified one-dimensional power, cross or energy spectrum in
**Export / conversion**. Select **QDP** and a new ``.qdp`` destination.
QDP is available for 1 to 32,768 bins. The app uses Astropy to read back
the vectors and check the values, masks and uncertainties.

The first vector gives the frequency in Hz or the energy in keV.
Its symmetric error is the bin half width. For cross spectra, the next
two vectors are real and imaginary power. The real vector is the
cospectrum. For the variable-energy overview, the vectors are counts,
fractional rms and lag, in that order. ``READ SERR`` pairs the values
with their recorded uncertainties. ``NO`` denotes missing data.

Concatenate the text following ``! META64`` and its trailing space in file order and decode
it as base64 JSON to obtain the original column order, units, calculation
record and auxiliary columns. These comments are limited to 4 MiB.
Use JSON for read-only re-import.

Exchanging spectra with XSPEC
-----------------------------

Choose **XSPEC** for an identified power, cross or energy spectrum with
1 to 32,768 contiguous bins. Save to a fresh ZIP destination. Extract
the archive into a new directory. From that directory, the XSPEC command
``data power.pha`` selects a power spectrum. Use ``power_real.pha`` for the
cospectrum or ``power_imag.pha`` for its imaginary counterpart. Energy
measurements use ``spectrum.pha`` or separate counts, rms and lag files.

Each `OGIP Type I spectrum <https://heasarc.gsfc.nasa.gov/docs/heasarc/ofwg/docs/spectra/ogip_92_007.pdf>`_
references the same `diagonal response <https://heasarc.gsfc.nasa.gov/docs/heasarc/caldb/docs/memos/cal_gen_92_002/cal_gen_92_002.html>`_.
It maps each input bin to its own channel with unit weight. No instrument
calibration is applied. For Fourier data, read the numerical keV axis
as Hz. Rates and errors equal the input values and uncertainties times
the original bin widths, with nominal exposure of one second. FITS real
columns use single precision. Use the original measurement units and
an appropriate likelihood for the statistic being fitted. The rates
are fitting coordinates and do not imply Poisson counting statistics.

Exclude channels with ``QUALITY=1``. Their zeros stand for missing values
or missing or zero uncertainties. Each fully usable component includes
a four-column `ftflx2xsp <https://heasarc.gsfc.nasa.gov/docs/software/lheasoft/help/ftflx2xsp.html>`_
text file with matching edges, integrated values and integrated errors.
The app checks the FITS files and numerical contents before publication.
Loading in XSPEC still awaits qualification.

Keep the SHA-256 from the receipt to re-import the extracted
``source.json`` as a read-only table. This file preserves the original
tabular precision, units, identities and missing values. Its size limit
is 8 MiB. The checksum applies only to this file.

Exchanging tables with pandas
-----------------------------

In **General I/O → Import table**, select **Save Python adapter**.
Keep the suggested name ``explorer_tables.py``. This standalone module
contains the same JSON checks as the app and carries no project data.
The module receipt identifies the Python file. Use the separate
**JSON export receipt** for the data.

In a trusted Python project with pandas installed, place the module
on your import path. For example, to work with a power spectrum::

   import explorer_tables as et

   table = et.read("power.json", receipt_sha256)
   frame = et.to_pandas(table)
   print(frame.attrs["stingray_explorer"]["table"]["column_units"])
   print(frame[["freq", "power"]].head())
   assert et.from_pandas(frame) == table

The adapter keeps fixed-size array cells as lists and uses object
columns for nullable integers and mixed types. This avoids rounding
large detector identifiers. Keep any extended-precision residual
columns with the main values. A DataFrame index is separate from the
scientific columns. Use ``reset_index()`` if you need to keep an index.

To import an edited table, give it a new name, describe the operation
and supply units for every output column. This example adds a frequency
column without changing the original power or frequency::

   frame["freq_mhz"] = frame["freq"] * 1000
   units = {**table["column_units"], "freq_mhz": "mHz"}
   edited = et.from_pandas(frame, name="power_mhz", units=units,
                           operation="Add frequency in millihertz")
   raw, digest = et.encode(edited)
   with open("power_mhz.json", "xb") as stream:
       stream.write(raw)
   print(digest)

Select the new JSON file in **Import table** and use its new digest.
The read-only result keeps the original metadata under ``source``.
The adapter refuses silent edits to the source identity. Checksums
detect accidental changes but cannot establish who authored a result.

The same Python module has an optional, in-memory
`xarray Dataset <https://docs.xarray.dev/en/stable/generated/xarray.Dataset.html>`_
adapter. With xarray installed, use ``dataset = et.to_xarray(table)`` and
``et.from_xarray(dataset)``. Data variables share a row dimension. Extra
dimensions represent the elements of fixed-size array cells. Keep rows
first and convert additional coordinates to columns before importing.
For edited data supply the same three arguments as for pandas and
match each variable's ``units`` attribute. The in-memory exchange was
verified on a table of measured RXTE M82 arrivals with xarray 2026.12.0,
NumPy 2.5.4 and pandas 3.1.0, including missing cells, signed offsets,
units, unchanged identity, and a separately identified edited table.
Install xarray in the independent Python environment used for the exchange.

Viewing timed curves in Python
------------------------------

For a stored light curve with an explicit time standard and positive
MJDREF, use ``series = et.to_timeseries(table)`` with Astropy. It adds
elapsed SI seconds to the reference epoch using a two-part time
coordinate. This retains fine sampling and respects UTC leap seconds
using local Astropy data. It performs no barycentric or orbital correction.
Inspect the reference frame and ephemeris in the source metadata.

The flux column holds counts per bin. For exposure-corrected Poisson
counts C and live fraction f, the standard error is ``sqrt(C / f)``.
With full exposure this reduces to ``sqrt(C)``. Gaussian errors
come from the input. Correct rejected or partially exposed bins and
exclude bins outside good times before conversion. Time coordinates,
bin widths and good-time boundaries must be in seconds. Exposure
fractions must be dimensionless. The adapter rejects overlapping bins,
Boolean measurements and integers outside the exact float64 range.
Keep the original table for data requiring extended-precision residuals.

``et.from_timeseries(series)`` recovers the source after validating its
digest and comparing time, counts, errors and units. To import changes
use the explicit pandas procedure above. The corresponding optional
`Lightkurve <https://lightkurve.github.io/lightkurve/reference/api/lightkurve.LightCurve.html>`_
functions are ``et.to_lightkurve(table)`` and ``et.from_lightkurve(curve)``.
The measured RXTE M82 partially exposed light-curve table was round-tripped
with Lightkurve 2.6.0, Astropy 8.0.3, NumPy 2.5.5 and pandas 2.3.3 in a
separate Python 3.14 environment. The original TDB time coordinate, counts,
uncertainties, units and table identity survived exactly. Lightkurve 2.6.0
requires pandas below 3.0; use a separate environment for it because the
desktop uses pandas 3.1 or later.

Exchanging an X-ray count stream with PRESTO
--------------------------------------------

In **Export / conversion** select an identified Poisson light curve and
**PRESTO**. Enter the target name, J2000 coordinates in degrees, energy
bounds in keV and field diameter in arcseconds. The fields describe the
existing selection. They do not apply a new energy filter. Check the
band against the original observation. The app supplies the recorded
mission and instrument. Editing any field clears the destination.

Use an even number of bins from 2 to 131,072, with a uniform grid and
full exposure inside good times. Split at gaps and trim explicitly.
Each nonnegative integer count must fit exactly in a float32 value.
The first bin's left edge sets the start epoch. TT at the local observatory
sets the barycentric flag to zero. TDB with a solar system barycentre
reference sets it to one. The exporter requires a positive reference MJD
and applies no timing correction.

Extract the ZIP into a fresh directory. Keep the little-endian binary
``curve.dat`` and its `PRESTO observation file <https://github.com/scottransom/presto/blob/master/src/ioinf.c>`_
``curve.inf`` together. The first file contains one count per bin.
``observation.json`` records the supplied fields, clock, label and source
digest. Re-import the extracted ``source.json`` using the JSON receipt
if needed. Its size limit is 8 MiB. The app verifies the observation
fields, original JSON and complete count stream. Loading in PRESTO
itself remains unqualified.

Exchanging events and light curves through ECSV
-----------------------------------------------

Use **General I/O → Export / conversion → ECSV** for the Astropy table
path in `HENDRICS <https://github.com/StingraySoftware/HENDRICS/blob/main/hendrics/io.py>`_.
Keep the ``.ecsv`` extension. For individual photons, use the event reader.
For binned counts, use the light-curve reader. Avoid pickle.

For the RXTE example in :doc:`qualification`, export the original event
list and the full-band 0.125 s curve with their IDs. From the repository
root, use an interpreter with HENDRICS installed to run
``python python-backend/tests/check_rxte_hendrics.py EVENTS.ecsv CURVE.ecsv``.
HENDRICS 8.5.1 with Stingray 2.3.2 read the event times, detector IDs,
PI, energies, light-curve times, counts, errors and both sets of GTIs
exactly. The event reader retained the clock and export history.
The light-curve reader warned about unrecognized keywords. Read
``timesys``, ``timeref``, ``ephem`` and ``result_identity`` from the
ECSV metadata before combining that curve with another observation.

Keep the original ECSV file. Some light-curve readers discard the clock
or other attributes while reconstructing a live object. Inspect the
original metadata with ``astropy.table.Table.read(path, format="ascii.ecsv").meta``.
Check the time scale, reference, epoch, good times and exposure flags
before using the counts. Correct rejected bins before exporting. A
consumer that reads only the main time column can lose precision when
the source includes split residuals.

To load an ECSV event table, choose **Data Ingestion → Local File**.
The app reads all columns, converts time to seconds and energy to keV,
and honours separate units for good times and time resolution. Missing
units use the original seconds and keV conventions. If time is labelled,
an unlabelled resolution or GTI inherits the time unit. Masked photon times
or detector IDs, conflicting units and binned light curves are refused on
this input path. Explorer's split precision records are validated and
reassembled when the local platform can represent all original values
exactly. Otherwise use the original project on a compatible numerical
platform. A fresh dataset ID is assigned on import. Identified
exports retain prior IDs under ``event_export_history``. Treat that history
as source metadata. Use a separate trusted JSON digest for integrity
checks on read-only tables.
