"""Run a reusable QuickLook layout in one cancellable analysis process."""

from datetime import datetime, timezone
import json
from uuid import uuid4

from models.dashboard import DashboardRun
from .analysis_helpers import event_gtis
from .base_service import BaseService
from .event_selection import apply_event_selection
from .lightcurve_service import LightcurveService
from .scientific_compatibility import compatible_event_dt
from .spectrum_service import SpectrumService
from .state_manager import StateManager

# Reports keep full-resolution panel values, including the original frequency grid.
# Bound the grid before binning and the encoded report before returning it.
MAX_BINS = 16384
MAX_REPORT_BYTES = 6 * 1024**2
STALE = "The selected observation was deleted or replaced. Select it again."


def _panel(state, item, settings, panel):
    common = dict(
        event_list_name=item.name, expected_dataset_id=item.dataset_id, dt=settings.dt
    )
    if panel == "lightcurve":
        return LightcurveService(state).create_lightcurve_from_event_list(
            **common, output_name="dashboard_curve", max_points=None
        )
    service = SpectrumService(state)
    if panel == "power":
        return service.create_power_spectrum(**common, norm=settings.norm)
    return service.create_averaged_power_spectrum(
        **common, norm=settings.norm, segment_size=settings.segment_size
    )


def _observation(events, session, item, config, progress):
    if events is None:
        return {"error": STALE}
    settings = config.analysis
    try:
        selected = apply_event_selection(events, settings.selection)
        intervals = event_gtis(selected)
        span = intervals[-1, 1] - intervals[0, 0]
        # Admission uses the detector grid. Keep the requested width for
        # each service so its warnings and provenance still describe rounding.
        width = compatible_event_dt(selected, settings.dt, warn=False)
        if span / width > MAX_BINS:
            raise ValueError(
                f"Dashboard limit is {MAX_BINS} time bins including gaps. "
                "Increase dt or select a shorter interval."
            )
    except ValueError as exc:
        return {"error": str(exc)}

    # Isolate all intermediate storage. A run must never claim or replace a
    # catalogue name, even if it is cancelled between panels.
    state = StateManager()
    state.session_id = session
    state.add_event_data_with_identity(item.name, selected, item.dataset_id)
    results = {}
    for index, panel in enumerate(config.panels):
        progress(index, panel)
        if panel == "power" and len(intervals) > 1:
            results[panel] = {
                "error": "Single power needs continuous exposure. Select one GTI or use averaged power."
            }
            continue
        if panel == "averaged_power" and settings.segment_size > span:
            results[panel] = {"error": "Segment size exceeds the selected observation."}
            continue
        outcome = _panel(state, item, settings, panel)
        if outcome["success"]:
            results[panel] = {"data": outcome["data"]}
        else:
            results[panel] = {
                "error": outcome["message"] or "Analysis failed",
                "warnings": outcome.get("warnings") or [],
            }
    return {"panels": results}


def dashboard_analysis(payload, emit):
    run = DashboardRun.model_validate(payload["request"])
    session = payload["session_id"]
    rows = []
    total = len(run.observations) * len(run.config.panels)
    for position, item in enumerate(run.observations):

        def progress(index, panel):
            completed = position * len(run.config.panels) + index
            emit("progress", (completed / total, f"{item.name} · {panel}"))

        result = _observation(
            payload["events"].get(item.name), session, item, run.config, progress
        )
        rows.append({**item.model_dump(), **result})
    report = {
        "result_id": str(uuid4()),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "backend_session_id": session,
        "config": run.config.model_dump(mode="json", exclude_none=True),
        "observations": rows,
    }
    if len(json.dumps(report, allow_nan=False).encode()) > MAX_REPORT_BYTES:
        raise ValueError(
            "Dashboard exceeds 6 MiB. Choose fewer panels or observations."
        )
    return report


class DashboardService(BaseService):
    def submit(self, manager, run):
        session = self.state.session_id
        events = {}
        for item in run.observations:
            captured = self.state.copy_event_data_with_identity(item.name)
            if captured is not None and captured[1] == item.dataset_id:
                events[item.name] = captured[0]

        def publish(report):
            if report["backend_session_id"] != session or report[
                "config"
            ] != run.config.model_dump(mode="json", exclude_none=True):
                raise ValueError("Dashboard request changed")
            failures = 0
            with self.state._lock:
                if session != self.state.session_id:
                    raise ValueError("Backend changed during the dashboard run")
                for item, row in zip(
                    run.observations, report["observations"], strict=True
                ):
                    if row["name"] != item.name or row["dataset_id"] != item.dataset_id:
                        raise ValueError("Dashboard observation identity changed")
                    if self.state.get_event_identity(item.name) != item.dataset_id:
                        row.clear()
                        row.update(item.model_dump(), error=STALE)
                    if "error" in row:
                        failures += len(run.config.panels)
                        continue
                    if list(row["panels"]) != run.config.panels:
                        raise ValueError("Dashboard panel order changed")
                    for panel in row["panels"].values():
                        if "error" in panel:
                            failures += 1
                            continue
                        data = panel["data"]
                        (source,) = data["inputs"]
                        if (
                            source["dataset_id"] != item.dataset_id
                            or source["name"] != item.name
                            or data["backend_session_id"] != session
                        ):
                            raise ValueError("Dashboard panel input changed")
            report["failures"] = failures
            message = (
                "Dashboard complete"
                if not failures
                else f"{failures} dashboard panels failed"
            )
            return {
                "kind": "dashboard",
                "result_id": report["result_id"],
            }, self.create_result(True, report, message)

        try:
            job = manager.submit_analysis_job(
                target="services.dashboard_service:dashboard_analysis",
                payload={
                    "session_id": session,
                    "request": run.model_dump(),
                    "events": events,
                },
                display_name="QuickLook dashboard",
                publish=publish,
            )
            return self.create_result(True, {"job_id": job.id}, "Dashboard started")
        except Exception as exc:
            return self.handle_error(exc, "Starting dashboard")
