"""Report only the active energy mapping, retaining older steps as history."""

import re
from collections.abc import Mapping

import numpy as np


def channel_range(column, selection=None):
    """Bounds of the measured values, with bounded space for a selection."""
    if column is None or not len(column):
        return None
    values = np.asarray(column)
    mask = np.ma.getmask(column)
    if mask is np.ma.nomask and selection is None:
        return [values.min(), values.max()]
    if mask is not np.ma.nomask:
        mask = np.broadcast_to(mask, values.shape)
    bounds = None
    for start in range(0, len(values), 65536):
        part = slice(start, start + 65536)
        valid = values[part]
        if mask is not np.ma.nomask:
            keep = ~mask[part]
            if selection is not None:
                keep &= selection[part]
            valid = valid[keep]
        elif selection is not None:
            valid = valid[selection[part]]
        if valid.size:
            low, high = valid.min(), valid.max()
            if bounds is not None:
                low = np.minimum(low, bounds[0])
                high = np.maximum(high, bounds[1])
            bounds = [low, high]
    return bounds


def mark_import(events, details):
    if getattr(events, "energy", None) is not None:
        # Mission-specific HDUs can differ from the generic header match.
        # Prefer the column identified by the actual reader when available.
        column = getattr(events, "energy_column", details.get("energy_column"))
        events.energy_origin = "file_energy" if column else "reader_derived"


def calibration_status(events):
    if getattr(events, "energy", None) is None:
        return {"method": "no_energy"}
    origin = getattr(events, "energy_origin", None)
    if isinstance(origin, str) and origin in {
        "file_energy",
        "reader_derived",
        "rough_approximate",
        "joined",
        "point_table",
    }:
        return {"method": origin}
    record = getattr(events, "rmf_conversion_provenance", None)
    rough = getattr(events, "mission_io_provenance_json", None)
    if origin is None:
        # Legacy projects have no explicit marker for the last conversion.
        # Avoid asserting priority when both conversion histories are present.
        if isinstance(rough, str) and rough and record is None:
            return {"method": "rough_approximate"}
        if rough is not None:
            return {"method": "unverified"}
    if (
        isinstance(record, Mapping)
        and record.get("calibrated") is True
        and record.get("energy_unit") == "keV"
        and record.get("operation")
        in ("rmf_event_list_pi_to_energy", "import_rmf_pi_to_energy")
        and isinstance(record.get("parameters"), Mapping)
    ):
        digest = record["parameters"].get("ebounds_sha256")
        if isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest):
            return {"method": "rmf", "ebounds_sha256": digest}
        return {"method": "legacy_rmf"}
    return {"method": "unverified"}


class IncompatibleResponse(ValueError):
    """The event list and EBOUNDS identify incompatible hardware."""


def response_identity(header, primary):
    """Keep only short instrument identifiers, never arbitrary header text."""
    result = {}
    for key, card in (
        ("mission", "TELESCOP"),
        ("instrument", "INSTRUME"),
        ("detector", "DETNAM"),
        ("channel_type", "CHANTYPE"),
    ):
        value = header.get(card) or primary.get(card)
        if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9 +._()-]{0,67}", value.strip()):
            result[key] = value.strip()
    return result


def check_response_identity(events, identity, messages):
    """Reject established conflicts, allowing legacy files with unknown labels."""
    from stingray.mission_support import read_mission_info
    from .mission_io_service import MISSION_NAME_ALIASES

    def normalized(value):
        return value.strip().casefold() if isinstance(value, str) else ""

    def mission(value):
        key = normalized(value)
        # Both the pre-launch and flight names can occur in xselect.
        aliases = {**MISSION_NAME_ALIASES, "astro-e2": "suzaku", "astro-h": "hitomi"}
        return aliases.get(key, key)

    source = mission(getattr(events, "mission", None))
    response = mission(identity.get("mission"))
    database = {mission(key): info for key, info in read_mission_info().items()}
    if source not in database or response not in database:
        messages.append("Unverified RMF mission. Check the telescope and instrument before using these energies.")
        return
    if source != response:
        raise IncompatibleResponse("RMF mission does not match the event list. Select a response for this observation.")

    instrument = normalized(getattr(events, "instr", None))
    target = normalized(identity.get("instrument"))
    labels = database[source].get("instruments", [])
    known = {normalized(label) for label in (labels if isinstance(labels, list) else [labels])}
    if instrument and instrument == target:
        return
    if instrument and target and {instrument, target} <= known:
        raise IncompatibleResponse("RMF instrument does not match the event list. Select a response for this instrument.")
    messages.append("Unverified RMF instrument. Check the instrument and detector before using these energies.")
