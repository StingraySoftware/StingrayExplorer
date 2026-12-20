Saved analysis projects
=======================

A project (``.srproj``) saves a whole workspace so that it can be reopened in a
later session or on another machine.

Saving
------

Save from **Utilities → I/O Functionality → Analysis projects**, or with the
*Save analysis project* button in the header, which also records the current
page so that reopening returns to it. The native **File → Save** and
**File → Save As** commands use the same snapshot operation. Both ask for a
new filename and refuse to overwrite an existing file.

On macOS and Linux, the destination filesystem must support hard links.
Some network shares let you write data but refuse the final link that
publishes the verified file without overwriting an existing name. If this
happens, choose a different volume. You can reopen a project from a
readable share even if that share cannot be used for saving.

A project contains:

* the loaded event lists and light curves, the spectra, and other stored
  analysis objects, including var-energy spectra, correlations, dead-time
  corrections and colour diagrams stored under an output name (saved as plain values, so they
  reopen unchanged with their provenance);
* the latest successful QuickLook result of each analysis, with the settings it
  was run with and its original record;
* successful white-noise, band-rms, significance and upper-limit diagnostics,
  including their submitted settings, warnings and matching plot annotations;
* selected inputs, unsent form edits (including incomplete values), tabs, plot
  scales and zoom ranges, theme and layout.

Native file grants and credentials are never saved.

Saving never overwrites an existing file. New projects are versioned ZIP64
archives: scientific arrays are stored losslessly as NumPy arrays with SHA-256
checksums, so they are not limited in size or expanded into base64 text. No
pickle or other executable format is used.

The project stores missing-value masks separately from numeric data.
Event spectra reject masked timestamps and incomplete good-time intervals.
If you select by PI, energy or detector, supply that column without masked
rows. A full-band spectrum can use photons with missing channel values.
Its input record reports how many values are masked and gives the range
of available measurements.

For an Astropy quantity or a column with an attached unit, the project
keeps its unit with the array. Only units that Astropy can reconstruct
exactly are accepted. Earlier readers may refuse the new unit record.
Older projects remain readable. If a previous save discarded a mask or
unit, reload the original observation to recover that information.

A save acknowledges only the renderer edits and scientific state included in
that snapshot. Work that changes while saving remains unsaved. Running
calculations also remain pending until their final results have been accepted.

If the application stops during a save, check the selected destination.
On macOS and Linux the final name appears only after the archive has been
written and verified. If it exists, reopen it to check the snapshot before
making another copy. If it is absent, save again. Use a new name if another
file already occupies the destination.

An interruption can leave a private directory named
``.stingray-export-…`` beside the destination. It may contain incomplete
data. A cleanup warning after a successful save means the project was
published but the app could not safely remove staging files. The app
never deletes old directories by name. Check ownership and contents before
removing anything, and leave directories alone while saves are in progress.

Reopening recent projects
-------------------------

**File → Open Recent** lists up to ten successfully saved or reopened
project paths. Select a path, then confirm the file in the native picker.
On systems where the installed application is associated with ``.srproj``,
opening a project from the desktop also suggests a path in that picker.
Only the file you confirm receives a new read grant. **Clear recent projects**
removes the local history and leaves your files intact.

Protecting unsaved work
-----------------------

Restarting the backend, closing the window, quitting and reloading offer
**Save project and continue**, **Discard changes and continue**, and **Cancel**
when there is unsaved or pending work. Cancelling the save picker, a failed
save, or a rejected desktop action keeps the workspace and its unsaved status.
An approved restart or shutdown blocks further input until it completes.

Opening a project also asks before replacing the current renderer presentation.
If new work arrives while the file picker is open, opening stops so that the
new work can be reviewed. Scientific objects are merged under the rules below.

Reopening
---------

The reader checks the array headers and compares the total uncompressed
array size with 75% of currently available memory. This includes portable
copies in the archive. If the project fits, the reader verifies all array
checksums and checks available memory again before allocating scientific
arrays. The Python service also accepts a stricter archive limit in bytes
through the optional ``archive_budget_bytes`` argument to ``reopen``.

The project is added in one step, and conflicting object names are refused. To reopen a project into an
empty workspace, restart the backend first.

Reopened results keep their original scientific IDs and records. They are
shown read-only: new calculations use the current Stingray, and may differ from
the saved ones. Saved diagnostics stay attached to the same immutable parent
result and remain visible without making new diagnostic requests. An older
project without a recorded parent ID cannot use its snapshot to request a
backend calculation by name alone. To use a saved light curve in a new
analysis, select it under **Stored light curves** and click **View**.
This retrieves the original curve without repeating the calculation.

The native **File → Open Project** command opens the same workflow. To export a
stored scientific object after reopening, choose **File → Export**, select the
object and format, check the result ID against the saved analysis and
choose a fresh destination. The export panel reports
whether the written file passed its semantic round-trip check.

Older projects
--------------

Projects from every supported Stingray release can be reopened, and older v1
JSON projects remain readable. Unknown, pre-release, development and locally
modified Stingray versions are refused before anything is decoded.

When a project comes from a different Stingray release, reopening keeps the
saved arrays, identities and records exactly as they were. Defaults that the
older release did not record are added without recomputing or replacing any
saved value, and a compatibility receipt reports both versions. The migration
history survives saving the project again. Merging projects keeps the
receipts from each import in order. Long histories are stored in groups of
up to 1,000 receipts within the project metadata limit. If an earlier
release refused to reopen a project because its compatibility history was
too long, try opening the original file here and saving to a new name.
The reader can recover the earlier flat list of versioned receipts.

Extended-precision arrays keep their original numerical bits and
floating-point format. For Intel 80-bit numbers the writer zeroes unused
padding bytes in each real and imaginary component.
A portable 64-bit copy is stored as well, when every value fits exactly in 64
bits. A reader with the same format restores the original type; other readers
use the exact copy. If a value needs precision the reader does not have, it
fails clearly before importing anything.

This includes reference epochs (``MJDREF``) and authoritative Fourier
frequency grids. For example, a genuine RXTE workspace saved on an Intel
Linux backend used an extended-precision MJD reference that would shift
by about 160 ns if converted to binary64. Its spectral frequencies and
frequency spacing also needed the original precision. Opening that
workspace on a binary64-only backend is refused. Reopen it with a backend
whose numerical format can restore the original arrays. Projects for which
all extended arrays have exact 64-bit copies remain portable. The reader
keeps observation clocks, saved time selections, and Fourier grids in their
original frames and precision when reopening a project.

PSD assessments created with the current application bind their full null posterior
to a fingerprint of its numerical values, independent of unused Intel 80-bit
storage padding. An older fingerprint containing those discarded padding bytes
may be impossible to verify after a project has been saved. Such a project
continues to fail the scientific parent-integrity check. Older fingerprints
that still match their original parent are accepted unchanged.

Projects saved before this floating-point record existed keep their original
reading behaviour, but moving their extended-precision arrays to a machine
with a different number format is not certified. Re-save such a project with
the current application on its original machine before moving it.

If an object has an attribute that cannot be saved, saving fails with an
explanation rather than leaving the attribute out.
