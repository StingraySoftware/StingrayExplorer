"""Offline dashboard reproduction from a user-selected project snapshot."""

from hashlib import sha256
import json
from uuid import uuid4
from zipfile import ZipFile

import numpy as np
from stingray import EventList

from models.dashboard import DashboardReport, DashboardRun
from .dashboard_service import dashboard_analysis
from .project_archive import ArrayReader, verify
from .project_compatibility import compatibility, migrate_defaults
from .project_service import CLASSES, decode


def fingerprint(report: DashboardReport):
    """Only this hexadecimal digest enters the exported Python source."""
    raw = json.dumps(
        report.model_dump(mode="json", exclude_none=True),
        sort_keys=True,
        allow_nan=False,
        separators=(",", ":"),
    )
    return sha256(raw.encode()).hexdigest()


def _read_inputs(project, digest):
    with ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        policy = compatibility(manifest.get("stingray_version"))
        reader = ArrayReader(archive, manifest)
        record = manifest["renderer"]["$dict"].get("QuickLook dashboard")
        if record is None:
            raise ValueError("This project has no QuickLook dashboard")
        report = DashboardReport.model_validate(decode(record, arrays=reader)["result"])
        if fingerprint(report) != digest:
            raise ValueError(
                "The project does not contain the exported dashboard report"
            )
        available = manifest["state"]["$dict"]["event_data"]["$dict"]
        events = {}
        for row in report.observations:
            if row.error:
                continue
            if (
                manifest["event_ids"].get(row.name) != row.dataset_id
                or row.name not in available
            ):
                raise ValueError(
                    f"Original observation missing or replaced: {row.name}"
                )
            data = decode(available[row.name], arrays=reader)
            if not isinstance(data, EventList):
                raise ValueError("Expected saved photon events")
            events[row.name] = data
        migrate_defaults(events, policy, CLASSES)
    return report, events


def replay(project, digest):
    """Recompute every available panel and fail on a numerical discrepancy."""
    report, events = _read_inputs(project, digest)
    if not events:
        raise ValueError("No observations were available in the original run")
    request = DashboardRun(
        config=report.config,
        observations=[
            {"name": row.name, "dataset_id": row.dataset_id}
            for row in report.observations
            if not row.error
        ],
    )
    rerun = dashboard_analysis(
        {"events": events, "request": request.model_dump(), "session_id": str(uuid4())},
        lambda _, progress: print(progress[1]),
    )
    actual = {item["dataset_id"]: item for item in rerun["observations"]}
    checked = 0
    for row in report.observations:
        if row.error:
            print(f"Unavailable in original run: {row.name} ({row.error})")
            continue
        result = actual[row.dataset_id]
        if "error" in result:
            raise ValueError(result["error"])
        for panel, original in row.panels.items():
            current = result["panels"][panel]
            if "error" in original:
                print(
                    f"Unavailable in original run: {row.name} {panel} ({original['error']})"
                )
                continue
            if "error" in current:
                raise ValueError(current["error"])
            before, after = original["data"], current["data"]
            columns = ("time", "counts") if panel == "lightcurve" else ("freq", "power")
            for key in ("dt", "n_segments", "segment_size", "norm"):
                if before.get(key) != after.get(key):
                    raise ValueError(f"{row.name} {panel} changed {key}")
            units = (before.get("metadata") or {}).get("units")
            if units is not None and units != (after.get("metadata") or {}).get(
                "units"
            ):
                raise ValueError(f"{row.name} {panel} changed units")
            for key in columns:
                expected = np.asarray(before[key], dtype=float)
                computed = np.asarray(after[key], dtype=float)
                if expected.shape != computed.shape:
                    raise ValueError(f"{row.name} {panel} changed {key} shape")
                if key == "power":
                    np.testing.assert_allclose(
                        computed, expected, rtol=1e-12, atol=1e-12
                    )
                else:
                    np.testing.assert_array_equal(computed, expected)
            checked += 1
    if not checked:
        raise ValueError("The original dashboard contained no successful panels")
    print(f"Reproduced {checked} panels. Originally unavailable: {report.failures}")
    return rerun
