"""
State management for Stingray Explorer backend.

Manages loaded data including EventLists, Lightcurves, and analysis results.
"""

import copy
import gc
import logging
import sys
import threading
from contextlib import ExitStack, contextmanager
from itertools import chain
from typing import Any, Callable, Dict, List, Optional
from uuid import uuid4

import numpy as np
from astropy import units as u
from astropy.io.fits import Header
from astropy.table import Column
from astropy.utils.masked import Masked

from .result_registry import kind_of
from .scientific_compatibility import copy_stored_gti, stored_gti

logger = logging.getLogger(__name__)


def _same_input_value(a, b):
    """Compare stored fields, including attached units, masks and FITS card values."""
    if a is b:
        return True
    if a is None or b is None:
        return a is b
    if isinstance(a, dict) or isinstance(b, dict):
        return (
            isinstance(a, dict) and isinstance(b, dict)
            and a.keys() == b.keys() and all(_same_input_value(a[k], b[k]) for k in a)
        )
    if isinstance(a, (list, tuple)) or isinstance(b, (list, tuple)):
        return (
            type(a) is type(b) and len(a) == len(b)
            and all(_same_input_value(x, y) for x, y in zip(a, b))
        )
    if isinstance(a, Header) or isinstance(b, Header):
        # Array coercion retains only FITS keywords, losing card values.
        return isinstance(a, Header) and isinstance(b, Header) and a == b
    if getattr(a, "unit", None) != getattr(b, "unit", None):
        return False
    mask_a, mask_b = getattr(a, "mask", None), getattr(b, "mask", None)
    if mask_a is not mask_b and not np.array_equal(mask_a, mask_b):
        return False
    left, right = np.asarray(a), np.asarray(b)
    if left.dtype != right.dtype:
        return False
    return np.array_equal(left, right, equal_nan=left.dtype.kind == "f")


def _same_split_input(events, live):
    """Every stored column and metadata field can be copied into a partition."""
    if live is None or type(live) is not type(events):
        return False

    def fields(source):
        # The derived membership cache may be populated by incidental reads.
        # Array masks remain part of the corresponding column comparison.
        return {key: value for key, value in vars(source).items() if key != "_mask"}

    return _same_input_value(fields(events), fields(live))


def _same_lightcurve_input(curve, live, *, transformed=False):
    """Compare the analysis inputs while the source lock is held, without inferring GTIs."""
    if live is None:
        return False

    # Stingray may cache derived counts or uncertainties on first access.
    # Leave the actual workspace object untouched even for rate inputs.
    live = copy.copy(live)

    fields = (
        "time",
        "counts",
        "dt",
        "err_dist",
        "mjdref",
        "timesys",
        "timeref",
        "ephem",
        "mission",
        "instr",
        "result_identity",
        "gti_selection",
        "exposure_accepted",
        "frac_exp",
        "input_frac_exp",
        "bg_counts",
        "bg_ratio",
    )
    if transformed:
        # A transform copies aligned columns beyond those consumed by timing
        # analyses, including background data and previous corrections.
        columns = set(curve.array_attrs()) | set(live.array_attrs())
        fields += tuple(columns.difference(fields)) + ("notes", "header")
    if str(getattr(curve, "err_dist", "")).lower() == "gauss" or (
        transformed and any(
            getattr(source, key, None) is not None
            for source in (curve, live)
            for key in ("_counts_err", "_countrate_err")
        )
    ):
        fields += ("counts_err",)
    return _same_input_value(stored_gti(curve), stored_gti(live)) and all(
        _same_input_value(getattr(curve, key, None), getattr(live, key, None)) for key in fields
    )


def _bounded_utf8_size(value: str, limit: Optional[int]) -> int:
    """Count UTF-8 bytes without allocating an encoded copy of the full string."""
    if limit is not None and len(value) > limit:
        # Every Unicode code point occupies at least one UTF-8 byte.
        return limit + 1

    total = 0
    for offset in range(0, len(value), 4096):
        total += len(value[offset : offset + 4096].encode("utf-8"))
        if limit is not None and total > limit:
            return limit + 1
    return total


def _bounded_key_size(value: Any, limit: Optional[int]) -> int:
    """Estimate a mapping key without constructing an unbounded string form."""
    if isinstance(value, str):
        return _bounded_utf8_size(value, limit)
    if isinstance(value, (bytes, bytearray)):
        size = len(value)
        return min(size, limit + 1) if limit is not None else size
    size = max(32, int(sys.getsizeof(value)))
    return min(size, limit + 1) if limit is not None else size


def _object_payload_items(value: np.ndarray) -> Any:
    """Return referenced object values or reject opaque structured references."""
    if not value.dtype.hasobject:
        return ()
    if value.dtype.kind != "O":
        raise ValueError(
            "Stored state contains a structured dtype with object references and "
            "cannot be copied safely"
        )
    return enumerate(np.asarray(value).flat)


def _precopy_metrics(
    value: Any,
    *,
    max_rows: Optional[int],
    max_cells: Optional[int],
    max_bytes: Optional[int],
    active: Optional[set[int]] = None,
) -> tuple[int, int, int]:
    """Estimate rows, scalar cells, and bytes without copying nested state."""
    if active is None:
        active = set()
    if value is None or isinstance(value, (bool, float, np.number)):
        return 0, 1, 32
    if type(value) is int:
        bit_length = abs(value).bit_length()
        decimal_bytes = 1 + (bit_length * 30_103) // 100_000
        if value < 0:
            decimal_bytes += 1
        return 0, 1, max(32, int(sys.getsizeof(value)), decimal_bytes)
    if isinstance(value, str):
        return 0, 1, _bounded_utf8_size(value, max_bytes)
    if isinstance(value, (bytes, bytearray)):
        return 0, 1, len(value)
    if type(value) is np.ndarray and not value.dtype.hasobject:
        rows = int(value.shape[0]) if value.ndim else 0
        return rows, int(value.size), int(value.nbytes)

    identity = id(value)
    if identity in active:
        raise ValueError(
            "Stored state contains a cyclic value and cannot be copied safely"
        )
    active.add(identity)
    try:
        if isinstance(value, Masked):
            own_rows = int(value.shape[0]) if value.ndim else 0
            own_cells = int(value.size)
            own_bytes = int(value.nbytes) + int(np.asarray(value.mask).nbytes)
            unit = getattr(value, "unit", None)
            data_items = _object_payload_items(value)
            items = chain(
                data_items,
                (("unit", unit.to_string() if unit is not None else None),),
            )
        elif isinstance(value, u.Quantity):
            own_rows = int(value.shape[0]) if value.ndim else 0
            own_cells = int(value.size)
            own_bytes = int(value.nbytes)
            data_items = _object_payload_items(value)
            items = chain(data_items, (("unit", value.unit.to_string()),))
        elif isinstance(value, Column):
            own_rows = int(value.shape[0]) if value.ndim else 0
            own_cells = int(value.size)
            own_bytes = int(value.nbytes)
            column_items: list[tuple[Any, Any]] = [
                ("metadata", value.meta),
                ("description", value.description),
                ("format", value.format),
                (
                    "unit",
                    value.unit.to_string() if value.unit is not None else None,
                ),
            ]
            if isinstance(value, np.ma.MaskedArray):
                mask = np.ma.getmask(value)
                if mask is not np.ma.nomask:
                    own_bytes += int(np.asarray(mask).nbytes)
                column_items.append(("fill_value", value.fill_value))
            data_items = _object_payload_items(value)
            items = chain(data_items, column_items)
        elif type(value) is np.ndarray:
            own_rows = int(value.shape[0]) if value.ndim else 0
            own_cells = int(value.size)
            own_bytes = int(value.nbytes)
            if max_rows is not None and own_rows > max_rows:
                return own_rows, own_cells, own_bytes
            items = _object_payload_items(value)
        elif isinstance(value, np.ndarray):
            own_rows = int(value.shape[0]) if value.ndim else 0
            own_cells = int(value.size)
            own_bytes = int(value.nbytes)
            if max_rows is not None and own_rows > max_rows:
                return own_rows, own_cells, own_bytes
            data_items = _object_payload_items(value)
            items = chain(data_items, vars(value).items())
        elif isinstance(value, dict):
            items = value.items()
            own_rows = 0
            own_cells = 0
            own_bytes = 0
        elif isinstance(value, (list, tuple)):
            own_rows = len(value)
            own_cells = 0
            own_bytes = 0
            if max_rows is not None and own_rows > max_rows:
                return own_rows, own_cells, own_bytes
            items = enumerate(value)
        elif hasattr(value, "colnames") and hasattr(value, "meta"):
            own_rows = len(value)
            own_cells = 0
            own_bytes = 0
            if max_rows is not None and own_rows > max_rows:
                return own_rows, own_cells, own_bytes
            items = chain(
                ((name, value[name]) for name in value.colnames),
                (("metadata", value.meta),),
            )
        elif hasattr(value, "__dict__"):
            items = vars(value).items()
            own_rows = 0
            own_cells = 0
            own_bytes = 0
        else:
            # Avoid invoking an arbitrary, potentially huge ``__str__`` only to
            # estimate a value that will be rejected before deepcopy.
            return 0, 1, max(32, int(sys.getsizeof(value)))

        observed_rows = own_rows
        cells = own_cells
        estimated_bytes = own_bytes
        if max_rows is not None and observed_rows > max_rows:
            return observed_rows, cells, estimated_bytes
        if max_cells is not None and cells > max_cells:
            return observed_rows, cells, estimated_bytes
        if max_bytes is not None and estimated_bytes > max_bytes:
            return observed_rows, cells, estimated_bytes
        for key, item in items:
            remaining_bytes = (
                None if max_bytes is None else max(0, max_bytes - estimated_bytes)
            )
            key_bytes = _bounded_key_size(key, remaining_bytes)
            estimated_bytes += key_bytes
            if max_bytes is not None and estimated_bytes > max_bytes:
                return observed_rows, cells, estimated_bytes
            child_rows, child_cells, child_bytes = _precopy_metrics(
                item,
                max_rows=max_rows,
                max_cells=(None if max_cells is None else max(0, max_cells - cells)),
                max_bytes=(
                    None if max_bytes is None else max(0, max_bytes - estimated_bytes)
                ),
                active=active,
            )
            observed_rows = max(observed_rows, child_rows)
            cells += child_cells
            estimated_bytes += child_bytes
            if max_rows is not None and observed_rows > max_rows:
                return observed_rows, cells, estimated_bytes
            if max_cells is not None and cells > max_cells:
                return observed_rows, cells, estimated_bytes
            if max_bytes is not None and estimated_bytes > max_bytes:
                return observed_rows, cells, estimated_bytes
        return observed_rows, cells, estimated_bytes
    finally:
        active.remove(identity)


def _precopy_column_count(value: Any) -> int:
    """Count top-level tabular columns without constructing a Table."""
    if hasattr(value, "colnames"):
        return len(value.colnames)
    if isinstance(value, dict):
        reserved = {"warnings", "provenance", "parameters", "metadata"}
        metadata = value.get("metadata")
        if isinstance(metadata, dict):
            declared = metadata.get("non_column_fields", [])
            if isinstance(declared, (list, tuple)):
                reserved.update(name for name in declared if isinstance(name, str))
        count = 0
        for key, item in value.items():
            if key in reserved or isinstance(item, dict):
                continue
            # Do not call np.asarray here: a large Python sequence would be
            # duplicated before the row/cell cap has run.  One top-level
            # sequence is conservatively one candidate column; detailed shape
            # validation remains in the I/O service after the cap.
            if isinstance(item, (list, tuple)):
                count += 1
            elif isinstance(item, np.ndarray) and item.ndim == 1:
                count += 1
            elif getattr(item, "ndim", 0) == 1:
                count += 1
        return count
    if hasattr(value, "array_attrs") and hasattr(value, "main_array_attr"):
        main_name = str(value.main_array_attr)
        main_value = getattr(value, main_name, None)
        try:
            main_rows = len(main_value)
        except TypeError:
            main_rows = None
        names = {main_name} if main_rows is not None else set()
        # Stingray's array_attrs() calls np.asanyarray on every attribute.  A
        # user-supplied Python list could therefore be materialized before the
        # allocation cap.  Inspect stored values and lengths only here.
        for name, item in vars(value).items():
            if isinstance(item, (str, bytes, bytearray, dict)) or item is None:
                continue
            if isinstance(item, np.ndarray):
                aligned = item.ndim >= 1 and len(item) == main_rows
            elif isinstance(item, (list, tuple)):
                aligned = len(item) == main_rows
            else:
                aligned = getattr(item, "ndim", 0) == 1 and len(item) == main_rows
            if aligned:
                names.add(str(name))
        return len(names)
    return 0


def _enforce_precopy_caps(
    value: Any,
    label: str,
    *,
    max_rows: Optional[int],
    max_cells: Optional[int],
    max_bytes: Optional[int],
    max_columns: Optional[int] = None,
) -> None:
    if max_columns is not None:
        columns = _precopy_column_count(value)
        if columns > max_columns:
            raise ValueError(
                f"{label} has {columns:,} columns; the operation column cap is "
                f"{max_columns:,}"
            )
    rows, cells, estimated_bytes = _precopy_metrics(
        value,
        max_rows=max_rows,
        max_cells=max_cells,
        max_bytes=max_bytes,
    )
    if max_rows is not None and rows > max_rows:
        raise ValueError(
            f"{label} has {rows:,} rows; the operation cap is {max_rows:,}"
        )
    if max_cells is not None and cells > max_cells:
        raise ValueError(
            f"{label} has at least {cells:,} cells; the operation cell cap is "
            f"{max_cells:,}"
        )
    if max_bytes is not None and estimated_bytes > max_bytes:
        raise ValueError(
            f"{label} is estimated at least {estimated_bytes / 1024**2:.1f} MiB; "
            f"the operation size cap is {max_bytes / 1024**2:.1f} MiB"
        )


def _force_garbage_collection() -> int:
    """
    Force garbage collection across all generations.

    This is more thorough than a single gc.collect() call.
    See: https://docs.python.org/3/library/gc.html

    Returns:
        Total number of unreachable objects collected
    """
    collected = 0
    # Collect all generations (0, 1, 2) for thorough cleanup
    for generation in range(3):
        collected += gc.collect(generation)
    return collected


class StateManager:
    """
    Thread-safe state manager for Stingray Explorer.

    Manages the application state including loaded event lists,
    lightcurves, and analysis results.
    """

    def __init__(self):
        """Initialize the state manager."""
        self.session_id = str(uuid4())
        self._event_data: Dict[str, Any] = {}
        self._event_identities: Dict[str, str] = {}
        self._lightcurve_data: Dict[str, Any] = {}
        self._lightcurve_identities: Dict[str, str] = {}
        self._spectrum_data: Dict[str, Any] = {}
        self._analysis_results: Dict[str, Any] = {}
        self._project_compatibility_history: List[Dict[str, Any]] = []
        self._lock = threading.RLock()
        self._state_revision = 0

    def _workspace_changed_locked(self) -> int:
        """Advance the session-local revision while the state lock is held.

        Revisions describe published workspace mutations, not scientific IDs
        or provenance. A project import advances once for its atomic publish.
        They are intentionally not serialized or restored from an archive.
        """
        self._state_revision += 1
        return self._state_revision

    def workspace_status(self) -> Dict[str, Any]:
        """Return one coherent, non-sensitive snapshot for unsaved-work guards."""
        with self._lock:
            counts = self.get_summary()
            return {
                "backend_session_id": self.session_id,
                "state_revision": self._state_revision,
                "has_data": any(counts.values()),
                "counts": counts,
            }

    # Event data methods
    def add_event_data(self, name: str, event_list: Any) -> None:
        """
        Add an event list to state.

        Args:
            name: Unique name for the event list
            event_list: Stingray EventList object
        """
        kind_of("event_data", event_list)
        with self._lock:
            self._event_data[name] = event_list
            self._event_identities[name] = str(uuid4())
            self._workspace_changed_locked()

    def add_event_data_with_identity(
        self, name: str, event_list: Any, dataset_id: str
    ) -> None:
        """Store an EventList under an existing dataset identity.

        Analysis workers rebuild a private copy of the caller's dataset; using
        the caller's identity keeps their result records identical.
        """
        kind_of("event_data", event_list)
        with self._lock:
            self._event_data[name] = event_list
            self._event_identities[name] = dataset_id
            self._workspace_changed_locked()

    def add_event_data_if_absent(
        self,
        name: str,
        event_list: Any,
        *,
        cancellation_check: Callable[[], bool] | None = None,
    ) -> bool:
        """Atomically add an EventList without replacing an existing name."""
        kind_of("event_data", event_list)
        with self._lock:
            # The loader may have waited for a workspace snapshot to finish.
            if cancellation_check is not None and cancellation_check():
                raise InterruptedError("The data operation was cancelled")
            if name in self._event_data:
                return False
            self._event_data[name] = event_list
            self._event_identities[name] = str(uuid4())
            self._workspace_changed_locked()
            return True

    def publish_event_group(self, products, session, source_name, source_id, snapshot):
        """Check the parent and reserve all names before publishing a split."""
        if not products or not source_id:
            raise ValueError("An event split needs a source and at least one product")
        for product in products.values():
            kind_of("event_data", product)
        identities = {name: str(uuid4()) for name in products}
        with self._lock:
            if self.session_id != session or self._event_identities.get(source_name) != source_id:
                raise ValueError("The original event list was deleted or replaced during the split")
            if not _same_split_input(snapshot, self._event_data.get(source_name)):
                raise ValueError("The original event list changed during the split")
            if self._event_data.keys() & products.keys():
                raise ValueError("An output event list already exists. Choose a new prefix.")
            self._event_data.update(products)
            self._event_identities.update(identities)
            self._workspace_changed_locked()
        return identities

    def get_event_identity(self, name: str) -> Optional[str]:
        """Return the insertion identity; replacing a name creates a new dataset."""
        with self._lock:
            return self._event_identities.get(name)

    def event_catalog(self) -> tuple[list[tuple[str, Any]], dict[str, str]]:
        """Pair event references with their IDs under the same lock, without copying photons."""
        with self._lock:
            return list(self._event_data.items()), dict(self._event_identities)

    def copy_event_data_with_identity(
        self, name: str, selection: Any = None, *, expected_dataset_id: Optional[str] = None
    ) -> Any:
        """Atomically snapshot the exact photons and identity used by an analysis.

        A name may be replaced or deleted while a worker runs. Capturing both
        values under the same lock prevents an old calculation being attributed
        to the replacement dataset, or its arrays being cleared during analysis.
        """
        with self._lock:
            event_list = self._event_data.get(name)
            if event_list is None:
                return None
            if (
                expected_dataset_id is not None
                and self._event_identities[name] != expected_dataset_id
            ):
                raise ValueError(
                    "The original event list was replaced. Refresh and select the intended observation."
                )
            # Scientific transformations publish new arrays; stored photon
            # arrays are read-only inputs. A wrapper retains them even when a
            # delete clears the original object's attributes, without doubling
            # the memory cost of a large observation. Never change shared array
            # writeability flags. GTIs and selected metadata belong to the copy.
            detached = copy.copy(event_list)
            copy_stored_gti(event_list, detached)
            for field in (
                "mjdref",
                "timesys",
                "timeref",
                "ephem",
                "mission",
                "instr",
                "dt",
                "gti_selection",
                "event_selection",
                "event_lineage",
                "energy_origin",
                "rmf_conversion_provenance",
                "mission_io_provenance_json",
            ):
                if hasattr(event_list, field):
                    setattr(detached, field, copy.deepcopy(getattr(event_list, field)))
            dataset_id = self._event_identities[name]
        # Select photons outside the lock; the detached copy is private.
        from .event_selection import analysis_energy_kev, apply_event_selection

        return apply_event_selection(analysis_energy_kev(detached), selection), dataset_id

    def event_data_for_analysis(self, name: str, selection: Any = None) -> Any:
        """The stored EventList, or a selected private copy for a selection.

        Without a selection this is exactly ``get_event_data(name)``, so
        unselected analyses keep their established behaviour.
        """
        if selection is None or selection.is_empty():
            return self.get_event_data(name)
        source = self.copy_event_data_with_identity(name, selection)
        return None if source is None else source[0]

    def get_event_data(self, name: Optional[str] = None) -> Any:
        """
        Get event list(s) from state.

        Args:
            name: Name of specific event list, or None for all

        Returns:
            Single EventList if name provided, otherwise list of (name, event_list) tuples
        """
        with self._lock:
            if name is not None:
                return self._event_data.get(name)
            return list(self._event_data.items())

    def copy_event_data(
        self,
        name: str,
        max_events: Optional[int] = None,
        max_columns: Optional[int] = None,
        max_cells: Optional[int] = None,
        max_bytes: Optional[int] = None,
        *,
        expected_dataset_id: Optional[str] = None,
    ) -> Any:
        """Return a detached snapshot of an EventList, or ``None`` if absent.

        The copy is made while holding the state lock so a concurrent delete or
        clear cannot null the stored arrays halfway through the snapshot.  When
        ``max_events`` is supplied, the stored time-array length is checked
        before deepcopy allocates another full EventList.
        """
        with self._lock:
            event_list = self._event_data.get(name)
            if (
                expected_dataset_id is not None
                and self._event_identities.get(name) != expected_dataset_id
            ):
                raise ValueError(
                    "The original event list was removed or replaced. Refresh and select the intended observation."
                )
            if event_list is not None and any(
                limit is not None
                for limit in (max_events, max_columns, max_cells, max_bytes)
            ):
                _enforce_precopy_caps(
                    event_list,
                    f"EventList '{name}'",
                    max_rows=max_events,
                    max_columns=max_columns,
                    max_cells=max_cells,
                    max_bytes=max_bytes,
                )
            return copy.deepcopy(event_list) if event_list is not None else None

    def has_event_data(self, name: str) -> bool:
        """Check if an event list with given name exists."""
        with self._lock:
            return name in self._event_data

    def remove_event_data(self, name: str) -> bool:
        """
        Remove an event list from state and free memory.

        Args:
            name: Name of the event list to remove

        Returns:
            True if removed, False if not found
        """
        with self._lock:
            if name in self._event_data:
                # Pop the object from dict (removes reference from dict)
                event_list = self._event_data.pop(name)
                self._event_identities.pop(name, None)
                self._workspace_changed_locked()
                # Explicitly set internal arrays to None to help GC
                # This breaks any internal references
                if hasattr(event_list, "time"):
                    event_list.time = None
                if hasattr(event_list, "energy"):
                    event_list.energy = None
                if hasattr(event_list, "pi"):
                    event_list.pi = None
                if hasattr(event_list, "gti"):
                    event_list.gti = None
                # Delete the local reference
                del event_list
                # Force garbage collection
                collected = _force_garbage_collection()
                logger.debug(
                    f"Removed event list '{name}', collected {collected} objects"
                )
                return True
            return False

    def list_event_names(self) -> List[str]:
        """Get list of all event list names."""
        with self._lock:
            return list(self._event_data.keys())

    def clear_event_data(self) -> int:
        """
        Clear all event lists from state and free memory.

        Returns:
            Number of event lists cleared
        """
        with self._lock:
            count = len(self._event_data)
            if count:
                self._workspace_changed_locked()
            # Clear internal arrays for each event list to help GC
            for event_list in self._event_data.values():
                if hasattr(event_list, "time"):
                    event_list.time = None
                if hasattr(event_list, "energy"):
                    event_list.energy = None
                if hasattr(event_list, "pi"):
                    event_list.pi = None
                if hasattr(event_list, "gti"):
                    event_list.gti = None
            # Clear the dictionary
            self._event_data.clear()
            self._event_identities.clear()
            # Force garbage collection
            collected = _force_garbage_collection()
            logger.debug(f"Cleared {count} event lists, collected {collected} objects")
            return count

    # Lightcurve data methods
    def add_lightcurve_data(self, name: str, lightcurve: Any) -> None:
        """
        Add a lightcurve to state.

        Args:
            name: Unique name for the lightcurve
            lightcurve: Stingray Lightcurve object
        """
        kind_of("lightcurve_data", lightcurve)
        with self._lock:
            self._lightcurve_data[name] = lightcurve
            self._lightcurve_identities[name] = getattr(
                lightcurve, "result_identity", {}
            ).get("result_id") or str(uuid4())
            self._workspace_changed_locked()

    def add_lightcurve_data_with_identity(self, name, lightcurve, result_id):
        """Rehydrate a worker input, including legacy curves with no embedded ID."""
        kind_of("lightcurve_data", lightcurve)
        with self._lock:
            self._lightcurve_data[name] = lightcurve
            self._lightcurve_identities[name] = result_id
            self._workspace_changed_locked()

    def add_lightcurve_data_if_absent(self, name: str, lightcurve: Any) -> bool:
        """Atomically add a Lightcurve without replacing an existing name."""
        kind_of("lightcurve_data", lightcurve)
        with self._lock:
            if name in self._lightcurve_data:
                return False
            self._lightcurve_data[name] = lightcurve
            self._lightcurve_identities[name] = getattr(
                lightcurve, "result_identity", {}
            ).get("result_id") or str(uuid4())
            self._workspace_changed_locked()
            return True

    def publish_lightcurve_group(self, products, session, sources, snapshots):
        """Reserve all split/derived names together under the same source check."""
        identities = {}
        for name, curve in products.items():
            kind_of("lightcurve_data", curve)
            identities[name] = curve.result_identity["result_id"]
        if not identities or not all(identities.values()) or len(set(identities.values())) != len(identities):
            raise ValueError("Each output curve must have its own result ID")
        with self._lock:
            if self.session_id != session or any(
                self._lightcurve_identities.get(name) != expected
                for name, expected in sources.items()
            ):
                raise ValueError("An input light curve was deleted or replaced during analysis")
            if any(
                not _same_lightcurve_input(
                    snapshots[name], self._lightcurve_data[name], transformed=True
                )
                for name in sources
            ):
                raise ValueError("A selected light curve changed during the analysis")
            if self._lightcurve_data.keys() & products.keys():
                raise ValueError("An output light curve already exists. Choose a new name.")
            self._lightcurve_data.update(products)
            self._lightcurve_identities.update(identities)
            self._workspace_changed_locked()

    def get_lightcurve_identity(self, name: str) -> Optional[str]:
        with self._lock:
            return self._lightcurve_identities.get(name)

    def copy_lightcurve_data_with_identity(
        self, name: str, expected_result_id: Optional[str] = None, *, freeze_samples=False
    ) -> Any:
        """Capture an analysis wrapper and its exact insertion identity.

        Workers that recheck scientific inputs at publication must detach their
        samples too. Other callers retain the low-memory read-only wrapper.
        """
        with self._lock:
            lightcurve = self._lightcurve_data.get(name)
            if lightcurve is None:
                return None
            identity = self._lightcurve_identities[name]
            if expected_result_id is not None and identity != expected_result_id:
                raise ValueError(
                    "The selected light curve result is no longer available; refresh the object list"
                )
            if freeze_samples:
                return copy.deepcopy(lightcurve), identity
            detached = copy.copy(lightcurve)
            copy_stored_gti(lightcurve, detached)
            for field in (
                "result_identity",
                "gti_selection",
                "mjdref",
                "timesys",
                "timeref",
                "ephem",
            ):
                if hasattr(lightcurve, field):
                    setattr(detached, field, copy.deepcopy(getattr(lightcurve, field)))
            return detached, identity

    def snapshot_lightcurve_group(self, identities, *, max_each=None, max_total=None):
        """Check all identities and size limits before copying any sample arrays."""
        with self._lock:
            curves = {}
            total = 0
            for name, identity in identities.items():
                curve = self._lightcurve_data.get(name)
                if curve is None:
                    raise ValueError(f"Original light curve '{name}' was deleted")
                if self._lightcurve_identities[name] != identity:
                    raise ValueError(
                        "The selected light curve result is no longer available; refresh the object list"
                    )
                size = len(curve.time)
                if max_each is not None and size > max_each:
                    raise ValueError(f"Choose curves with at most {max_each:,} bins each")
                total += size
                if max_total is not None and total > max_total:
                    raise ValueError(
                        f"Choose observations with at most {max_total:,} bins in total"
                    )
                curves[name] = curve
            return copy.deepcopy(curves)

    @contextmanager
    def guard_lightcurve_group(self, identities, snapshots):
        """Keep every source locked until publication of the combined result."""
        with ExitStack() as stack:
            for name, identity in identities.items():
                stack.enter_context(
                    self.guard_lightcurve_source(name, identity, snapshot=snapshots[name])
                )
            yield

    def get_lightcurve_data(self, name: Optional[str] = None) -> Any:
        """
        Get lightcurve(s) from state.

        Args:
            name: Name of specific lightcurve, or None for all

        Returns:
            Single Lightcurve if name provided, otherwise list of (name, lightcurve) tuples
        """
        with self._lock:
            if name is not None:
                return self._lightcurve_data.get(name)
            return list(self._lightcurve_data.items())

    def copy_lightcurve_data(
        self,
        name: str,
        max_points: Optional[int] = None,
        max_columns: Optional[int] = None,
        max_cells: Optional[int] = None,
        max_bytes: Optional[int] = None,
        expected_result_id: Optional[str] = None,
    ) -> Any:
        """Return a detached Lightcurve snapshot after an optional pre-copy cap."""
        with self._lock:
            lightcurve = self._lightcurve_data.get(name)
            if (
                lightcurve is not None
                and expected_result_id is not None
                and self._lightcurve_identities.get(name) != expected_result_id
            ):
                raise ValueError(
                    "The selected light curve result is no longer available; refresh the object list"
                )
            if lightcurve is not None and any(
                limit is not None
                for limit in (max_points, max_columns, max_cells, max_bytes)
            ):
                _enforce_precopy_caps(
                    lightcurve,
                    f"Lightcurve '{name}'",
                    max_rows=max_points,
                    max_columns=max_columns,
                    max_cells=max_cells,
                    max_bytes=max_bytes,
                )
            return copy.deepcopy(lightcurve) if lightcurve is not None else None

    def has_lightcurve_data(self, name: str) -> bool:
        """Check if a lightcurve with given name exists."""
        with self._lock:
            return name in self._lightcurve_data

    def remove_lightcurve_data(self, name: str) -> bool:
        """Remove a lightcurve from state and free memory."""
        with self._lock:
            if name in self._lightcurve_data:
                lc = self._lightcurve_data.pop(name)
                self._lightcurve_identities.pop(name, None)
                self._workspace_changed_locked()
                # Clear numpy arrays
                if hasattr(lc, "time"):
                    lc.time = None
                if hasattr(lc, "counts"):
                    lc.counts = None
                if hasattr(lc, "count_err"):
                    lc.count_err = None
                del lc
                _force_garbage_collection()
                return True
            return False

    def list_lightcurve_names(self) -> List[str]:
        """Get list of all lightcurve names."""
        with self._lock:
            return list(self._lightcurve_data.keys())

    # Spectrum data methods
    def add_spectrum_data(self, name: str, spectrum: Any) -> None:
        """Add a spectrum to state."""
        kind_of("spectrum_data", spectrum)
        with self._lock:
            self._spectrum_data[name] = spectrum
            self._workspace_changed_locked()

    def add_spectrum_data_if_absent(self, name: str, spectrum: Any) -> bool:
        """Atomically add a spectrum without replacing an existing name."""
        kind_of("spectrum_data", spectrum)
        with self._lock:
            if name in self._spectrum_data:
                return False
            self._spectrum_data[name] = spectrum
            self._workspace_changed_locked()
            return True

    def publish_spectrum_job(
        self, name, spectrum, session_id, event_ids, lightcurve_ids=None
    ):
        """Check the worker's sources and claim its output name under one lock."""
        with self._lock:
            if self.session_id != session_id or any(
                self._event_identities.get(source) != identity
                for source, identity in event_ids.items()
            ):
                raise ValueError(
                    "The backend changed or a source event list was deleted or replaced. "
                    "No spectrum was published."
                )
            if any(
                self._lightcurve_identities.get(source) != identity
                for source, identity in (lightcurve_ids or {}).items()
            ):
                raise ValueError(
                    "A source light curve was deleted or replaced. No spectrum was published."
                )
            # Unnamed 1D calculations return the complete numerical projection
            # without a catalogue entry. They still require the same source checks.
            if name is None:
                return
            if not self.add_spectrum_data_if_absent(name, spectrum):
                raise ValueError(
                    f"Spectrum '{name}' already exists; choose a new name"
                )

    def get_spectrum_data(self, name: Optional[str] = None) -> Any:
        """Get spectrum(s) from state."""
        with self._lock:
            if name is not None:
                return self._spectrum_data.get(name)
            return list(self._spectrum_data.items())

    def copy_spectrum_data(
        self,
        name: str,
        max_rows: Optional[int] = None,
        max_columns: Optional[int] = None,
        max_cells: Optional[int] = None,
        max_bytes: Optional[int] = None,
        expected_result_id: Optional[str] = None,
    ) -> Any:
        """Copy a bounded spectrum only if its immutable result identity matches."""
        with self._lock:
            spectrum = self._spectrum_data.get(name)
            if spectrum is not None:
                identity = getattr(spectrum, "result_identity", {})
                if (
                    expected_result_id is not None
                    and identity.get("result_id") != expected_result_id
                ):
                    raise ValueError(
                        "The selected spectrum result is no longer available under this name; "
                        "refresh the object list and select the current result"
                    )
                if any(
                    limit is not None
                    for limit in (max_rows, max_columns, max_cells, max_bytes)
                ):
                    _enforce_precopy_caps(
                        spectrum,
                        f"Spectrum '{name}'",
                        max_rows=max_rows,
                        max_columns=max_columns,
                        max_cells=max_cells,
                        max_bytes=max_bytes,
                    )
            return copy.deepcopy(spectrum) if spectrum is not None else None

    def copy_spectrum_for_analysis(
        self, name: str, expected_result_id: Optional[str] = None
    ) -> Any:
        """Read/derive wrapper with a checked identity, retaining immutable arrays.

        Spectrum rebinners allocate new numeric arrays. Keeping the original
        arrays alive through this wrapper is sufficient for concurrent deletion
        or name replacement, without copying a potentially large FFT twice.
        Export uses the separate bounded deep-copy operation above.
        """
        with self._lock:
            spectrum = self._spectrum_data.get(name)
            if spectrum is None:
                return None
            identity = getattr(spectrum, "result_identity", {})
            if (
                expected_result_id is not None
                and identity.get("result_id") != expected_result_id
            ):
                raise ValueError(
                    "The selected spectrum result is no longer available; refresh the object list"
                )
            detached = copy.copy(spectrum)
            detached.result_identity = copy.deepcopy(identity)
            if getattr(spectrum, "gti", None) is not None:
                detached.gti = copy.deepcopy(spectrum.gti)
            return detached

    def has_spectrum_data(self, name: str) -> bool:
        """Check if a spectrum with given name exists."""
        with self._lock:
            return name in self._spectrum_data

    def remove_spectrum_data(self, name: str) -> bool:
        """Remove a spectrum from state and free memory."""
        with self._lock:
            if name in self._spectrum_data:
                spectrum = self._spectrum_data.pop(name)
                self._workspace_changed_locked()
                # Clear numpy arrays (Powerspectrum/Crossspectrum have freq, power, etc.)
                if hasattr(spectrum, "freq"):
                    spectrum.freq = None
                if hasattr(spectrum, "power"):
                    spectrum.power = None
                if hasattr(spectrum, "power_err"):
                    spectrum.power_err = None
                del spectrum
                _force_garbage_collection()
                return True
            return False

    def list_spectrum_names(self) -> List[str]:
        """Get list of all spectrum names."""
        with self._lock:
            return list(self._spectrum_data.keys())

    # Analysis results methods
    def add_analysis_result(self, name: str, result: Any) -> None:
        """Add an analysis result to state."""
        from .fit_products import claims_psd_fit
        from .posterior_products import claims_psd_posterior
        from .assessment_products import claims_psd_assessment
        from .simulator_products import claims_simulator_product
        from .pulsar_products import claims_pulsar_product
        from .stored_results import claims_stored_record

        kind_of("analysis_results", result)
        with self._lock:
            if name in self._analysis_results and (
                claims_psd_fit(result)
                or claims_psd_fit(self._analysis_results[name])
                or claims_psd_posterior(result)
                or claims_psd_posterior(self._analysis_results[name])
                or claims_psd_assessment(result)
                or claims_psd_assessment(self._analysis_results[name])
                or claims_simulator_product(result)
                or claims_simulator_product(self._analysis_results[name])
                or claims_pulsar_product(result)
                or claims_pulsar_product(self._analysis_results[name])
                or claims_stored_record(result)
                or claims_stored_record(self._analysis_results[name])
            ):
                raise ValueError(
                    "An existing identified scientific product cannot be replaced under the same analysis name; choose a new output name"
                )
            self._analysis_results[name] = result
            self._workspace_changed_locked()

    def add_analysis_result_if_absent(self, name: str, result: Any) -> bool:
        """Atomically add an analysis result without replacing a name."""
        kind_of("analysis_results", result)
        with self._lock:
            if name in self._analysis_results:
                return False
            self._analysis_results[name] = result
            self._workspace_changed_locked()
            return True

    @contextmanager
    def guard_lightcurve_source(self, name, expected_result_id, *, snapshot=None):
        """Check a selected curve and hold its identity through publication."""
        if expected_result_id is None:
            yield
            return
        with self._lock:
            if self._lightcurve_identities.get(name) != expected_result_id:
                raise ValueError("The original light curve was deleted or replaced during the analysis")
            if snapshot is not None and not _same_lightcurve_input(
                snapshot, self._lightcurve_data.get(name)
            ):
                raise ValueError("The selected light curve changed during the analysis")
            yield

    @contextmanager
    def guard_spectrum_source(self, name, expected_result_id):
        """Check only the selected parent, independent of its own ancestors."""
        if expected_result_id is None:
            yield
            return
        with self._lock:
            parent = self._spectrum_data.get(name)
            if getattr(parent, "result_identity", {}).get("result_id") != expected_result_id:
                raise ValueError("The original spectrum was deleted or replaced during the analysis")
            yield

    @contextmanager
    def guard_event_source(self, name, expected_dataset_id):
        """Keep a captured source current until its result has been published."""
        if expected_dataset_id is None:
            yield
            return
        with self._lock:
            if self._event_identities.get(name) != expected_dataset_id:
                raise ValueError("The original event list was deleted or replaced during the analysis")
            yield

    def publish_timing_job(self, name, record, session_id, sources):
        """Check source leases and reserve a timing result under one lock."""
        with self._lock:
            if self.session_id != session_id or any(
                self._event_identities.get(source) != identity
                for source, identity in sources.items()
            ):
                raise ValueError(
                    "A source event list was deleted or replaced during the analysis"
                )
            if name is not None and not self.add_analysis_result_if_absent(
                name, record
            ):
                raise ValueError(
                    f"Analysis result '{name}' already exists and cannot be replaced"
                )

    def get_analysis_result(self, name: Optional[str] = None) -> Any:
        """Get analysis result(s) from state."""
        with self._lock:
            if name is not None:
                return self._analysis_results.get(name)
            return list(self._analysis_results.items())

    def copy_analysis_result(
        self,
        name: str,
        max_rows: Optional[int] = None,
        max_columns: Optional[int] = None,
        max_cells: Optional[int] = None,
        max_bytes: Optional[int] = None,
        expected_result_id: Optional[str] = None,
    ) -> Any:
        """Return a detached analysis-result snapshot after an optional row cap."""
        with self._lock:
            result = self._analysis_results.get(name)
            if result is not None:
                from .fit_products import claims_psd_fit, validate_psd_fit
                from .posterior_products import (
                    claims_psd_posterior,
                    validate_psd_posterior,
                )
                from .assessment_products import (
                    claims_psd_assessment,
                    validate_psd_assessment,
                )
                from .simulator_products import (
                    _digest as simulator_digest,
                    claims_qpo_recovery,
                    claims_simulated_observation,
                    claims_simulator_product,
                    validate_qpo_recovery,
                    validate_simulated_observation,
                )
                from .pulsar_products import (
                    claims_pulsar_product,
                    validate_pulsar_product,
                    _snapshot_digest as pulsar_digest,
                )

                from .stored_results import stored_identity

                is_fit = claims_psd_fit(result)
                is_posterior = claims_psd_posterior(result)
                is_assessment = claims_psd_assessment(result)
                is_simulator = claims_simulator_product(result)
                is_pulsar = claims_pulsar_product(result)
                identified_product = (
                    is_fit or is_posterior or is_assessment or is_simulator or is_pulsar
                )
                # Name-only calls remain valid for legacy analysis APIs. Verify
                # any supplied catalogue ID inside the same lock as the copy.
                identity = (
                    result if identified_product else stored_identity(name, result)
                )
                if (identified_product and not expected_result_id) or (
                    expected_result_id is not None
                    and (
                        not expected_result_id
                        or not identity
                        or identity.get("result_id") != expected_result_id
                    )
                ):
                    raise ValueError(
                        "The selected identified scientific result is no longer available under this identity; refresh and select the current result"
                    )
            if result is not None and any(
                limit is not None
                for limit in (max_rows, max_columns, max_cells, max_bytes)
            ):
                _enforce_precopy_caps(
                    result,
                    f"Analysis result '{name}'",
                    max_rows=max_rows,
                    max_columns=max_columns,
                    max_cells=max_cells,
                    max_bytes=max_bytes,
                )
            if result is not None and is_fit:
                validate_psd_fit(result)
            if result is not None and is_posterior:
                validate_psd_posterior(result)
            if result is not None and is_assessment:
                validate_psd_assessment(result)
            if result is not None and is_pulsar:
                validate_pulsar_product(result)
                self._validate_available_pulsar_source_locked(result)
                digest = pulsar_digest(result)
                detached = copy.deepcopy(result)
                if pulsar_digest(result) != digest or pulsar_digest(detached) != digest:
                    raise ValueError(
                        "The pulsar product changed while its snapshot was copied"
                    )
                self._validate_available_pulsar_source_locked(result)
                return detached
            if result is not None and is_simulator:
                is_observation = claims_simulated_observation(result)
                if is_observation:
                    validate_simulated_observation(result)
                    self._validate_available_simulated_native_outputs_locked(result)
                elif claims_qpo_recovery(result):
                    validate_qpo_recovery(result)
                    self._validate_available_recovery_parent_locked(result)
                digest = simulator_digest(result)
                detached = copy.deepcopy(result)
                if (
                    simulator_digest(result) != digest
                    or simulator_digest(detached) != digest
                ):
                    raise ValueError(
                        "The simulator product changed while its snapshot was copied"
                    )
                if is_observation:
                    self._validate_available_simulated_native_outputs_locked(result)
                else:
                    self._validate_available_recovery_parent_locked(result)
                return detached
            return copy.deepcopy(result) if result is not None else None

    def _check_fit_bins(self, spectrum, fit):
        from .psd_groups import require_unmasked_spectrum

        # array_equal can compare the hidden backing values of masked bins.
        require_unmasked_spectrum(spectrum)
        indices = fit["input_snapshot"]["frequency_indices"]
        selected = slice(int(indices[0]), int(indices[-1]) + 1)
        averaging = spectrum.m
        if "grouping" in fit:
            from .psd_groups import verify_source

            parent_id = fit["settings"]["requested"]["grouped_parent_id"]
            _, _, _, averaging, counts, resolution, _ = verify_source(
                self, spectrum, parent_id
            )
            if (
                resolution != fit["grouping"]["fourier_resolution"]
                or counts[selected].tolist() != fit["grouping"]["bin_counts"]
            ):
                raise ValueError("The Fourier group membership changed during fitting")
        if (
            spectrum.norm != fit["norm"]
            or not np.array_equal(averaging, fit["m"])
            or not np.array_equal(spectrum.freq[selected], fit["freq"])
            or not np.array_equal(spectrum.power[selected], fit["power"])
        ):
            raise ValueError("The parent spectrum bins changed during analysis")

    def publish_psd_fit_if_parent_current(
        self,
        name: str,
        fit: Any,
        parent_name: str,
        expected_parent_id: str,
        expected_session_id: str,
    ) -> bool:
        """Publish one detached fit only while its captured scientific parent lives."""
        from .fit_products import validate_psd_fit

        validate_psd_fit(fit)
        with self._lock:
            parent = self._spectrum_data.get(parent_name)
            identity = getattr(parent, "result_identity", {})
            if (
                self.session_id != expected_session_id
                or identity.get("result_id") != expected_parent_id
            ):
                raise ValueError(
                    "The parent spectrum changed while fitting; the fit was not published"
                )
            if (
                fit["name"] != name
                or fit["backend_session_id"] != expected_session_id
                or fit["parent"]
                != {
                    "name": parent_name,
                    "result_id": expected_parent_id,
                    "backend_session_id": identity.get("backend_session_id"),
                }
            ):
                raise ValueError(
                    "The fit does not belong to the captured parent spectrum"
                )
            self._check_fit_bins(parent, fit)
            if name in self._analysis_results:
                return False
            self._analysis_results[name] = copy.deepcopy(fit)
            self._workspace_changed_locked()
            return True

    def copy_psd_fit(self, name: str, expected_result_id: str) -> Any:
        """Identity-checked detached access; names alone grant no fit authority."""
        from .fit_products import claims_psd_fit

        value = self.copy_analysis_result(name, expected_result_id=expected_result_id)
        if value is not None and not claims_psd_fit(value):
            raise ValueError("The selected analysis result is not a PSD fit")
        return value

    def publish_psd_posterior_if_parents_current(
        self,
        name: str,
        record: Any,
        fit_name: str,
        expected_fit_id: str,
        spectrum_name: str,
        expected_spectrum_id: str,
        session_id: str,
    ) -> bool:
        """Publish only while both immutable scientific parents remain current."""
        from .posterior_products import (
            validate_posterior_fit_input,
            validate_psd_posterior,
        )

        validate_psd_posterior(record)
        with self._lock:
            fit = self._analysis_results.get(fit_name)
            spectrum = self._spectrum_data.get(spectrum_name)
            identity = getattr(spectrum, "result_identity", {})
            if (
                self.session_id != session_id
                or not isinstance(fit, dict)
                or fit.get("result_id") != expected_fit_id
                or identity.get("result_id") != expected_spectrum_id
            ):
                raise ValueError(
                    "The parent fit or source spectrum changed while sampling; the posterior was not published"
                )
            fit_parent = {
                "name": fit_name,
                "result_id": expected_fit_id,
                "backend_session_id": fit.get("backend_session_id"),
            }
            source_parent = {
                "name": spectrum_name,
                "result_id": expected_spectrum_id,
                "backend_session_id": identity.get("backend_session_id"),
            }
            if (
                record["name"] != name
                or record["backend_session_id"] != session_id
                or record["parent_fit"] != fit_parent
                or record["source_spectrum"] != source_parent
                or fit.get("parent") != source_parent
            ):
                raise ValueError(
                    "The posterior does not belong to its captured fit and spectrum"
                )
            validate_posterior_fit_input(record, fit)
            self._check_fit_bins(spectrum, fit)
            if name in self._analysis_results:
                return False
            self._analysis_results[name] = copy.deepcopy(record)
            self._workspace_changed_locked()
            return True

    def copy_psd_posterior(self, name: str, expected_result_id: str) -> Any:
        """Return a detached full posterior only through its immutable identity."""
        from .posterior_products import claims_psd_posterior

        value = self.copy_analysis_result(name, expected_result_id=expected_result_id)
        if value is not None and not claims_psd_posterior(value):
            raise ValueError("The selected analysis result is not a PSD posterior")
        return value

    def publish_psd_assessment_if_parents_current(
        self,
        name,
        record,
        null_fit_name,
        expected_null_fit_id,
        alternative_fit_name,
        expected_alternative_fit_id,
        posterior_name,
        expected_posterior_id,
        source_name,
        expected_source_id,
        session_id,
    ):
        """Atomically bind the full trial record to all captured scientific inputs."""
        from .assessment_products import (
            validate_assessment_parent_inputs,
            validate_psd_assessment,
        )
        from .modeling_service import eligible_psd

        validate_psd_assessment(record)
        with self._lock:
            parents = [
                self._analysis_results.get(null_fit_name),
                self._analysis_results.get(alternative_fit_name),
                self._analysis_results.get(posterior_name),
            ]
            source = self._spectrum_data.get(source_name)
            identity = getattr(source, "result_identity", {})
            if (
                self.session_id != session_id
                or any(
                    not isinstance(parent, dict) or parent.get("result_id") != expected
                    for parent, expected in zip(
                        parents,
                        (
                            expected_null_fit_id,
                            expected_alternative_fit_id,
                            expected_posterior_id,
                        ),
                    )
                )
                or identity.get("result_id") != expected_source_id
            ):
                raise ValueError(
                    "An assessment parent or source changed while computing; no assessment was published"
                )
            expected_source = {
                "name": source_name,
                "result_id": expected_source_id,
                "backend_session_id": identity.get("backend_session_id"),
            }
            if (
                record["name"] != name
                or record["backend_session_id"] != session_id
                or record["source_spectrum"] != expected_source
            ):
                raise ValueError(
                    "The assessment does not belong to its captured source"
                )
            validate_assessment_parent_inputs(record, *parents)
            current_identity, frequency, power, averaging = eligible_psd(source)
            indices = np.asarray(parents[0]["input_snapshot"]["frequency_indices"])
            if (
                current_identity.get("backend_session_id")
                != expected_source["backend_session_id"]
                or np.any(indices < 0)
                or np.any(indices >= len(frequency))
                or not np.array_equal(frequency[indices], record["freq"])
                or not np.array_equal(power[indices], record["power"])
                or averaging != record["m"]
                or source.norm != record["norm"]
            ):
                raise ValueError(
                    "The assessment source numerical inputs changed while computing"
                )
            if name in self._analysis_results:
                return False
            self._analysis_results[name] = copy.deepcopy(record)
            self._workspace_changed_locked()
            return True

    def copy_psd_assessment(self, name: str, expected_result_id: str) -> Any:
        """Full assessment access requires its immutable identity, not its name."""
        from .assessment_products import claims_psd_assessment

        value = self.copy_analysis_result(name, expected_result_id=expected_result_id)
        if value is not None and not claims_psd_assessment(value):
            raise ValueError("The selected analysis result is not a PSD assessment")
        return value

    def _simulator_names_available_locked(self, names):
        return all(
            name not in store
            for name in names
            for store in (
                self._analysis_results,
                self._event_data,
                self._lightcurve_data,
                self._spectrum_data,
            )
        )

    def _validate_available_simulated_native_outputs_locked(self, record):
        """Bind every still-available matching native identity to its full record."""
        from .simulator_products import validate_simulated_native_outputs

        outputs = record["native_outputs"]
        lightcurve = events = spectrum = None
        event_dataset_id = None
        descriptor = outputs["lightcurve"]
        if (
            self._lightcurve_identities.get(descriptor["name"])
            == descriptor["result_id"]
        ):
            lightcurve = self._lightcurve_data.get(descriptor["name"])
        descriptor = outputs["events"]
        if (
            descriptor is not None
            and self._event_identities.get(descriptor["name"])
            == descriptor["result_id"]
        ):
            events = self._event_data.get(descriptor["name"])
            event_dataset_id = self._event_identities[descriptor["name"]]
        descriptor = outputs["spectrum"]
        if descriptor is not None:
            candidate = self._spectrum_data.get(descriptor["name"])
            identity = getattr(candidate, "result_identity", None)
            if (
                isinstance(identity, dict)
                and identity.get("result_id") == descriptor["result_id"]
            ):
                spectrum = candidate
        validate_simulated_native_outputs(
            record,
            lightcurve=lightcurve,
            events=events,
            spectrum=spectrum,
            available_only=True,
            event_dataset_id=event_dataset_id,
        )

    def _validate_available_recovery_parent_locked(self, record):
        """Check a matching available source without replacing historical inputs."""
        from .simulator_products import (
            OBSERVATION_SCHEMA,
            validate_recovery_parent_input,
        )

        identity = record["parent_observation"]
        parent = self._analysis_results.get(identity["name"])
        if (
            isinstance(parent, dict)
            and parent.get("result_id") == identity["result_id"]
        ):
            if parent.get("schema") != OBSERVATION_SCHEMA:
                raise ValueError(
                    "The recovery parent changed its scientific kind under the same identity"
                )
            validate_recovery_parent_input(record, parent)
            self._validate_available_simulated_native_outputs_locked(parent)

    def publish_simulated_observation_if_session_current(
        self, name, record, session_id, lightcurve, events=None, spectrum=None
    ):
        """Stage one full observation and every native output, then commit once."""
        from .simulator_products import (
            _digest,
            validate_simulated_native_outputs,
            validate_simulated_observation,
        )

        validate_simulated_observation(record)
        validate_simulated_native_outputs(record, lightcurve, events, spectrum)
        kind_of("lightcurve_data", lightcurve)
        if events is not None:
            kind_of("event_data", events)
        if spectrum is not None:
            kind_of("spectrum_data", spectrum)
        with self._lock:
            if (
                self.session_id != session_id
                or record["backend_session_id"] != session_id
                or record["name"] != name
            ):
                raise ValueError(
                    "The backend session changed while generating the observation; no products were published"
                )
            names = [name, name + "_lc", name + "_psd"]
            if record["recipe"]["requested"]["generate_events"]:
                names.append(name + "_events")
            if not self._simulator_names_available_locked(names):
                return False
            digest = _digest(record)
            staged, native_lc, native_events, native_spectrum = copy.deepcopy(
                (record, lightcurve, events, spectrum)
            )
            if _digest(record) != digest or _digest(staged) != digest:
                raise ValueError(
                    "The simulated observation changed while preparing its native outputs"
                )
            validate_simulated_observation(staged)
            validate_simulated_native_outputs(
                staged, native_lc, native_events, native_spectrum
            )
            if self.session_id != session_id:
                raise ValueError(
                    "The backend session changed while preparing the observation"
                )
            if not self._simulator_names_available_locked(names):
                return False
            outputs = staged["native_outputs"]
            self._analysis_results[name] = staged
            lc_name = outputs["lightcurve"]["name"]
            self._lightcurve_data[lc_name] = native_lc
            self._lightcurve_identities[lc_name] = outputs["lightcurve"]["result_id"]
            if native_events is not None:
                event_name = outputs["events"]["name"]
                self._event_data[event_name] = native_events
                self._event_identities[event_name] = outputs["events"]["result_id"]
            if native_spectrum is not None:
                self._spectrum_data[outputs["spectrum"]["name"]] = native_spectrum
            self._workspace_changed_locked()
            return True

    def copy_simulated_observation(self, name, expected_result_id):
        from .simulator_products import OBSERVATION_SCHEMA

        record = self.copy_analysis_result(name, expected_result_id=expected_result_id)
        if record is not None and record.get("schema") != OBSERVATION_SCHEMA:
            raise ValueError("The selected result is not a full simulated observation")
        return record

    def publish_qpo_recovery_if_parent_current(
        self, name, record, parent_name, expected_parent_id, session_id
    ):
        """Publish only while the captured recipe and complete parent data live."""
        from .simulator_products import (
            _digest,
            OBSERVATION_SCHEMA,
            validate_qpo_recovery,
            validate_recovery_parent_input,
        )

        validate_qpo_recovery(record)
        with self._lock:
            parent = self._analysis_results.get(parent_name)
            if (
                self.session_id != session_id
                or not isinstance(parent, dict)
                or parent.get("schema") != OBSERVATION_SCHEMA
                or parent.get("result_id") != expected_parent_id
                or record["name"] != name
                or record["backend_session_id"] != session_id
                or record["parent_observation"]
                != {
                    "name": parent_name,
                    "result_id": expected_parent_id,
                    "backend_session_id": parent.get("backend_session_id"),
                }
            ):
                raise ValueError(
                    "The parent observation or backend session changed during recovery; no product was published"
                )
            if not self._simulator_names_available_locked([name]):
                return False
            self._validate_available_simulated_native_outputs_locked(parent)
            digest = _digest(record)
            parent_digest = _digest(parent)
            staged = copy.deepcopy(record)
            if (
                _digest(record) != digest
                or _digest(staged) != digest
                or _digest(parent) != parent_digest
            ):
                raise ValueError(
                    "The recovery product or parent changed while its snapshot was copied"
                )
            validate_recovery_parent_input(staged, parent)
            self._validate_available_simulated_native_outputs_locked(parent)
            if self.session_id != session_id:
                raise ValueError("The backend session changed while preparing recovery")
            if not self._simulator_names_available_locked([name]):
                return False
            self._analysis_results[name] = staged
            self._workspace_changed_locked()
            return True

    def copy_qpo_recovery(self, name, expected_result_id):
        from .simulator_products import RECOVERY_SCHEMA

        record = self.copy_analysis_result(name, expected_result_id=expected_result_id)
        if record is not None and record.get("schema") != RECOVERY_SCHEMA:
            raise ValueError(
                "The selected result is not a full QPO recovery experiment"
            )
        return record

    def capture_pulsar_source(
        self, name, expected_result_id, *, kind=None, settings=None
    ):
        """Capture the exact native clock and dataset identity for one worker."""
        from .pulsar_products import (
            capture_pulsar_source_snapshot,
            SOURCE_METADATA_FIELDS,
        )

        with self._lock:
            source = self._event_data.get(name)
            if (
                source is None
                or not expected_result_id
                or self._event_identities.get(name) != expected_result_id
            ):
                raise ValueError(
                    "The selected pulsar event-list identity is no longer available"
                )
            if kind is not None:
                from .pulsar_math import (
                    validate_pulsar_settings,
                    validate_pulsar_request,
                )

                times = getattr(source, "time", None)
                gtis = stored_gti(source)
                validate_pulsar_settings(
                    kind,
                    settings,
                    n_events=0 if times is None else len(times),
                    n_gtis=0 if gtis is None else len(gtis),
                )
                validate_pulsar_request(kind, times, gtis, settings)
            identity = {
                "name": name,
                "result_id": expected_result_id,
                "backend_session_id": self.session_id,
            }
            snapshot = capture_pulsar_source_snapshot(source, identity)
            detached = copy.copy(source)
            detached.time = (
                np.empty(0, dtype=float)
                if source.time is None
                else np.array(source.time, copy=True)
            )
            copy_stored_gti(source, detached)
            for field in SOURCE_METADATA_FIELDS:
                if hasattr(source, field):
                    setattr(detached, field, copy.deepcopy(getattr(source, field)))
            after = capture_pulsar_source_snapshot(source, identity)
            copied = capture_pulsar_source_snapshot(detached, identity)
            if (
                snapshot["source_digest"] != after["source_digest"]
                or snapshot["source_digest"] != copied["source_digest"]
            ):
                raise ValueError(
                    "The pulsar source changed while its snapshot was captured"
                )
            return detached, snapshot

    def _validate_available_pulsar_source_locked(self, record):
        from .pulsar_products import validate_pulsar_source_input

        identity = record["source_event_list"]
        source = self._event_data.get(identity["name"])
        if (
            source is not None
            and self._event_identities.get(identity["name"]) == identity["result_id"]
        ):
            validate_pulsar_source_input(record, source, identity)

    def publish_pulsar_if_source_current(self, name, record, expected_session_id):
        """Publish only while the captured source values and session still live."""
        from .pulsar_products import validate_pulsar_product, _snapshot_digest

        validate_pulsar_product(record)
        with self._lock:
            identity = record["source_event_list"]
            if (
                self.session_id != expected_session_id
                or record["backend_session_id"] != expected_session_id
                or identity["backend_session_id"] != expected_session_id
                or record["name"] != name
                or self._event_identities.get(identity["name"]) != identity["result_id"]
                or identity["name"] not in self._event_data
            ):
                raise ValueError(
                    "The pulsar source or backend session changed; no result was published"
                )
            if not self._simulator_names_available_locked([name]):
                return False
            self._validate_available_pulsar_source_locked(record)
            digest = _snapshot_digest(record)
            detached = copy.deepcopy(record)
            if digest != _snapshot_digest(record) or digest != _snapshot_digest(
                detached
            ):
                raise ValueError(
                    "The pulsar product changed while its snapshot was copied"
                )
            self._validate_available_pulsar_source_locked(detached)
            if (
                self.session_id != expected_session_id
                or self._event_identities.get(identity["name"]) != identity["result_id"]
            ):
                raise ValueError(
                    "The pulsar source or backend session changed during publication"
                )
            if not self._simulator_names_available_locked([name]):
                return False
            self._analysis_results[name] = detached
            self._workspace_changed_locked()
            return True

    def copy_pulsar_product(self, name, expected_result_id):
        from .pulsar_products import SCHEMAS

        record = self.copy_analysis_result(name, expected_result_id=expected_result_id)
        if record is not None and record.get("schema") not in SCHEMAS.values():
            raise ValueError("The selected result is not a full pulsar product")
        return record

    def has_analysis_result(self, name: str) -> bool:
        """Check whether an analysis result name exists."""
        with self._lock:
            return name in self._analysis_results

    def list_analysis_result_names(self) -> List[str]:
        """Return all stored analysis-result names."""
        with self._lock:
            return list(self._analysis_results.keys())

    def remove_analysis_result(self, name: str) -> bool:
        """Remove an analysis result from state."""
        with self._lock:
            if name in self._analysis_results:
                del self._analysis_results[name]
                self._workspace_changed_locked()
                return True
            return False

    # Utility methods
    def clear_all(self) -> None:
        """Clear all state data and free memory."""
        with self._lock:
            if any(
                (
                    self._event_data,
                    self._lightcurve_data,
                    self._spectrum_data,
                    self._analysis_results,
                    self._project_compatibility_history,
                )
            ):
                self._workspace_changed_locked()
            # Clear internal arrays for all objects to help GC
            for event_list in self._event_data.values():
                for attr in ["time", "energy", "pi", "gti"]:
                    if hasattr(event_list, attr):
                        setattr(event_list, attr, None)

            for lc in self._lightcurve_data.values():
                for attr in ["time", "counts", "count_err"]:
                    if hasattr(lc, attr):
                        setattr(lc, attr, None)

            for spectrum in self._spectrum_data.values():
                for attr in ["freq", "power", "power_err"]:
                    if hasattr(spectrum, attr):
                        setattr(spectrum, attr, None)

            # Clear all dictionaries
            self._event_data.clear()
            self._event_identities.clear()
            self._lightcurve_data.clear()
            self._lightcurve_identities.clear()
            self._spectrum_data.clear()
            self._analysis_results.clear()
            self._project_compatibility_history.clear()

            # Force garbage collection
            collected = _force_garbage_collection()
            logger.debug(f"Cleared all state data, collected {collected} objects")

    def get_summary(self) -> Dict[str, int]:
        """Get a summary of stored data counts."""
        with self._lock:
            return {
                "event_lists": len(self._event_data),
                "lightcurves": len(self._lightcurve_data),
                "spectra": len(self._spectrum_data),
                "analysis_results": len(self._analysis_results),
            }
