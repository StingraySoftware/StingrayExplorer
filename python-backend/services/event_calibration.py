"""Report only the active energy mapping, retaining older steps as history."""

import re
from collections.abc import Mapping


def mark_import(events, details):
    if getattr(events, "energy", None) is not None:
        events.energy_origin = (
            "file_energy" if details.get("energy_column") else "reader_derived"
        )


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
