"""Integer missing values are defined on stored FITS codes, before scaling."""

import numpy as np
from astropy.io import fits


def missing_codes(hdu, name, rows, cancellation_check, *, required=None):
    """Return a mask only when needed, or reject an absent coordinate."""
    columns = hdu.data.columns if "data" in vars(hdu) else hdu.columns
    column = columns[name]
    if column.null is None or not isinstance(hdu, fits.BinTableHDU):
        return None
    stored = np.asarray(hdu.data)[column.name][rows]
    if stored.dtype.kind not in "iu":
        return None
    missing = None
    for first in range(0, len(stored), 65536):
        if cancellation_check is not None and cancellation_check():
            raise InterruptedError("The data operation was cancelled")
        invalid = stored[first : first + 65536] == column.null
        if invalid.any():
            if required is not None:
                raise required
            if missing is None:
                missing = np.zeros(stored.shape, dtype=bool)
            missing[first : first + len(invalid)] = invalid
    return missing


def check_gti_boundaries(hdu, error_type, cancellation_check=None):
    """A missing endpoint cannot supply a valid exposure interval."""
    for name in ("START", "STOP"):
        missing_codes(
            hdu,
            name,
            slice(None),
            cancellation_check,
            required=error_type(
                f"The FITS GTI table contains a missing {name} boundary."
            ),
        )
        # FITS floating-point nulls use nonfinite values, not TNULL codes.
        # Inspect physical values (including any column scale) before a
        # reader interprets, intersects or attempts to preview the intervals.
        values = np.asarray(hdu.data[name])
        if values.dtype.kind not in "iuf":
            raise error_type(f"The FITS GTI table contains a nonnumeric {name} boundary.")
        if values.dtype.kind == "f":
            for first in range(0, len(values), 65536):
                if cancellation_check is not None and cancellation_check():
                    raise InterruptedError("The data operation was cancelled")
                if not np.isfinite(values[first : first + 65536]).all():
                    raise error_type(f"The FITS GTI table contains a non-finite {name} boundary.")
