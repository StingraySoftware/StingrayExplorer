"""Independent readers for exports of extended-precision (longdouble) values.

Exports write a value wider than float64 as the column itself (the value
rounded to float64) followed by ``<name>_residual1``, ``<name>_residual2``...;
metadata keeps float64 in place and lists residuals by path under
``metadata.extended_precision``.  Adding the parts at longdouble precision
rebuilds the source exactly.  These helpers follow that documented layout
without using the application's own code.
"""

from __future__ import annotations

from typing import Any

import numpy as np
from astropy.table import Table


def rebuild_column(values: Any, name: str) -> np.ndarray:
    names = values.colnames if isinstance(values, Table) else values
    total = np.asarray(values[name], dtype=np.longdouble)
    index = 1
    while f"{name}_residual{index}" in names:
        total = total + np.asarray(
            values[f"{name}_residual{index}"], dtype=np.longdouble
        )
        index += 1
    return total


def rebuild_metadata(metadata: Any, *path: str | int) -> np.ndarray:
    value = metadata
    for key in path:
        value = value[key]
    total = np.asarray(value, dtype=np.longdouble)
    for record in metadata.get("extended_precision", {}).get("metadata", []):
        if list(record["path"]) == list(path):
            for residual in record["residuals"]:
                total = total + np.asarray(residual, dtype=np.longdouble)
    return total
