"""Worker targets for long analyses run by services.process_jobs.

Each target rebuilds a private StateManager holding the caller's dataset
under its original identity and backend session, then runs the same
service method the direct endpoint uses, so background results are
identical to direct ones. Previews are published as partial results.
"""

import numpy as np

PREVIEW_SEGMENTS = 16
PREVIEW_MAX_FREQUENCIES = 512


def _preview(events, dt, segment_size, norm):
    """A dynamical power spectrum of the first segments only, for early display."""
    from stingray import DynamicalPowerspectrum
    from stingray.gti import cross_two_gtis

    from services.analysis_helpers import event_gtis
    from services.display_projection import dynamical_projection
    from services.scientific_compatibility import align_dynamical_windows, compatible_event_lightcurve

    gti = event_gtis(events)
    window = np.array([[gti[0, 0], gti[0, 0] + PREVIEW_SEGMENTS * segment_size]])
    preview_gti = cross_two_gtis(gti, window)
    # Restrict photons and exposure before histogramming. Building the full
    # observation's light curve and slicing it afterward makes preview latency
    # and memory scale with the final observation instead of this small window.
    times = np.asarray(events.time)
    keep = np.zeros(times.size, dtype=bool)
    for start, stop in preview_gti:
        keep |= (times >= start) & (times < stop)
    preview_events = events.apply_mask(keep, inplace=False)
    preview_events.gti = preview_gti
    lightcurve = compatible_event_lightcurve(preview_events, dt)
    preview = DynamicalPowerspectrum(lightcurve, segment_size=segment_size, norm=norm)
    align_dynamical_windows(preview, lightcurve, segment_size)
    return {
        **dynamical_projection(
            preview,
            max_frequency_bins=PREVIEW_MAX_FREQUENCIES,
            max_time_bins=PREVIEW_SEGMENTS,
        ),
        "preview": True,
        "n_segments": int(len(preview.time)),
        "norm": norm,
    }


def dynamical_power_spectrum(payload, emit):
    """Run SpectrumService.create_dynamical_power_spectrum in a worker."""
    import warnings

    from models.event_selection import EventSelection
    from services.spectrum_service import SpectrumService
    from services.state_manager import StateManager

    name = payload["event_list_name"]
    params = payload["params"]
    selection = (
        EventSelection(**payload["selection"]) if payload.get("selection") else None
    )
    emit("progress", (0.05, "Preparing the event list"))
    state = StateManager()
    state.session_id = payload["session_id"]
    state.add_event_data_with_identity(name, payload["events"], payload["dataset_id"])

    events, _ = state.copy_event_data_with_identity(name, selection)
    emit("progress", (0.15, "Computing a preview of the first segments"))
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            emit(
                "partial",
                _preview(events, params["dt"], params["segment_size"], params["norm"]),
            )
    except Exception as error:  # a preview must never stop the analysis
        emit("partial", {"preview": True, "n_segments": 0, "error": str(error)})

    emit("progress", (0.3, "Computing the dynamical power spectrum"))
    result = SpectrumService(state).create_dynamical_power_spectrum(
        name,
        params["dt"],
        params["segment_size"],
        norm=params["norm"],
        output_name=params.get("output_name"),
        selection=selection,
    )
    emit("progress", (0.95, "Returning the result"))
    stored_name = (result.get("data") or {}).get("name")
    stored = (
        state.get_spectrum_data(stored_name)
        if result.get("success") and stored_name
        else None
    )
    return {"response": result, "stored": stored}


def spectrum_analysis(payload, emit):
    """Run a single or averaged power/cross spectrum on the captured sources."""
    from models.event_selection import EventSelection
    from services.spectrum_service import SpectrumService
    from services.state_manager import StateManager

    emit("progress", (0.05, "Preparing spectrum inputs"))
    state = StateManager()
    state.session_id = payload["session_id"]
    for name, (events, dataset_id) in payload["events"].items():
        state.add_event_data_with_identity(name, events, dataset_id)
    for name, (curve, result_id) in payload["curves"].items():
        state.add_lightcurve_data_with_identity(name, curve, result_id)
    params = dict(payload["params"])
    for key in ("selection", "selection_1", "selection_2"):
        if params.get(key) is not None:
            params[key] = EventSelection(**params[key])
    service = SpectrumService(state)
    methods = {
        "power_spectrum": service.create_power_spectrum,
        "averaged_power_spectrum": service.create_averaged_power_spectrum,
        "cross_spectrum": service.create_cross_spectrum,
        "averaged_cross_spectrum": service.create_averaged_cross_spectrum,
    }
    emit("progress", (0.25, "Computing spectrum"))
    response = methods[payload["operation"]](**params)
    emit("progress", (0.95, "Returning spectrum"))
    name = params.get("output_name")
    stored = state.get_spectrum_data(name) if name and response["success"] else None
    return {"response": response, "stored": stored}


def submit_event_job(service, job_manager, method, params):
    """Capture immutable event inputs and admit the job to the shared budget."""
    from .stored_results import STORED_OPERATIONS, output_name_error, stored_identity

    labels = {
        "create_bispectrum": "Bispectrum",
        "calculate_power_colors": "Power colors",
        "calculate_time_lags": "Time lags",
        "calculate_coherence": "Coherence",
    }
    try:
        descriptor = STORED_OPERATIONS.get(method)
        label = descriptor[1] if descriptor else labels[method]
        name = params.get("output_name")
        problem = output_name_error(service.state, name)
        if problem:
            return service.create_result(False, message=problem)
        session = service.state.session_id
        captured = {}
        expected_pair = params.get("expected_dataset_ids") or (None, None)
        for key, expected in (
            ("event_list_name", params.get("expected_dataset_id")),
            ("event_list_1_name", expected_pair[0]),
            ("event_list_2_name", expected_pair[1]),
        ):
            source = params.get(key)
            if source is None:
                continue
            if source in captured:
                # A single observation can supply both bands. Both requested
                # IDs must agree with the snapshot even when names are equal.
                if expected is not None and captured[source][1] != expected:
                    raise ValueError("The original event list was replaced. Reselect both inputs.")
                continue
            snapshot = service.state.copy_event_data_with_identity(source, expected_dataset_id=expected)
            if snapshot is None:
                return service.create_result(
                    False, message=f"EventList '{source}' not found"
                )
            captured[source] = snapshot
        sources = {key: value[1] for key, value in captured.items()}

        def publish(worker_result):
            response = worker_result["response"]
            if not response["success"]:
                raise ValueError(response["message"] or "Timing analysis failed")
            record = worker_result["stored"]
            identity = response.get("stored_result", {})
            if name is not None and (
                record is None
                or not identity.get("result_id")
                or identity != stored_identity(name, record)
                or identity.get("backend_session_id") != session
                # These records keep names in the stored copy only. Timing
                # products also identify their name on the display projection.
                or (descriptor is None and response["data"].get("name") != name)
                or (descriptor is not None and (
                    not isinstance(record, dict)
                    or record.get("name") != name
                    or record["provenance"]["operation"] != method
                    or identity.get("kind") != descriptor[0]
                ))
            ):
                raise ValueError(
                    "The timing result did not match the submitted request"
                )
            service.state.publish_timing_job(name, record, session, sources)
            return {
                "name": name or "",
                "kind": identity.get("kind", descriptor[0] if descriptor else method),
                "result_id": identity.get("result_id", ""),
            }, response

        job = job_manager.submit_analysis_job(
            target="services.analysis_jobs:timing_analysis",
            payload={
                "method": method,
                "params": params,
                "session_id": session,
                "sources": captured,
            },
            display_name=label,
            publish=publish,
        )
        return service.create_result(
            True, {"job_id": job.id}, f"{label} started in the background"
        )
    except Exception as error:
        return service.handle_error(error, "Starting timing analysis")


def _event_method(state, method):
    """Import only the service needed for this worker's fixed operation."""
    if method.startswith("varenergy_"):
        from services.varenergy_service import VarEnergyService

        energy = VarEnergyService(state)
        return {
            "varenergy_rms_spectrum": energy.rms_spectrum,
            "varenergy_lag_spectrum": energy.lag_spectrum,
            "varenergy_excess_variance_spectrum": energy.excess_variance_spectrum,
            "varenergy_variable_energy_spectrum": energy.variable_energy_spectrum,
            "varenergy_covariance_spectrum": energy.covariance_spectrum,
            "varenergy_averaged_covariance_spectrum": energy.avg_covariance_spectrum,
        }[method]
    if method.startswith("correlation_"):
        from services.correlation_service import CorrelationService

        correlation = CorrelationService(state)
        return {
            "correlation_auto": correlation.auto_correlation,
            "correlation_cross": correlation.cross_correlation,
        }[method]
    if method.startswith("deadtime_"):
        from services.deadtime_service import DeadtimeService

        deadtime = DeadtimeService(state)
        return {
            "deadtime_pds_correction": deadtime.calculate_pds_correction,
            "deadtime_fad_correction": deadtime.calculate_fad_correction,
        }[method]
    if method == "color_evolution":
        from services.color_service import ColorService

        return ColorService(state).color_evolution

    from services.timing_service import TimingService

    service = TimingService(state)
    return {
        "create_bispectrum": service.create_bispectrum,
        "calculate_power_colors": service.calculate_power_colors,
        "calculate_time_lags": service.calculate_time_lags,
        "calculate_coherence": service.calculate_coherence,
    }[method]


def timing_analysis(payload, emit):
    """Run the same event service against detached observations in a worker."""
    from models.event_selection import EventSelection
    from services.state_manager import StateManager

    emit("progress", (0.05, "Preparing event lists"))
    state = StateManager()
    state.session_id = payload["session_id"]
    for source, (events, dataset_id) in payload["sources"].items():
        state.add_event_data_with_identity(source, events, dataset_id)
    params = dict(payload["params"])
    for key in ("selection", "selection_1", "selection_2"):
        if params.get(key) is not None:
            params[key] = EventSelection(**params[key])
    emit("progress", (0.25, "Computing timing products"))
    response = _event_method(state, payload["method"])(**params)
    emit("progress", (0.95, "Returning timing products"))
    name = params.get("output_name")
    stored = state.get_analysis_result(name) if name and response["success"] else None
    return {"response": response, "stored": stored}


def psd_fit(payload, emit):
    """Fit detached, identity-bound PSD inputs in an admitted worker."""
    from services.modeling_service import compute_psd_fit

    emit("progress", (0.05, "Preparing the captured PSD bins"))
    return compute_psd_fit(payload, emit)


def psd_posterior(payload, emit):
    """Sample detached, identity-bound PSD fit inputs in an admitted worker."""
    from services.posterior_service import compute_psd_posterior

    return compute_psd_posterior(payload, emit)


def psd_assessment(payload, emit):
    """Assess detached PSD fits and their verified continuum posterior."""
    from services.assessment_service import compute_psd_assessment

    return compute_psd_assessment(payload, emit)


def simulator_observation(payload, emit):
    """Generate one detached scientific observation and its native products."""
    from services.simulator_service import compute_simulated_observation

    return compute_simulated_observation(payload, emit)


def simulator_recovery(payload, emit):
    """Run independent calibration, held-out null and injection trial groups."""
    from services.simulator_service import compute_qpo_recovery

    return compute_qpo_recovery(payload, emit)


def pulsar_timing(payload, emit):
    """Run one captured, constant-frequency Pulsar timing analysis."""
    from services.pulsar_service import compute_pulsar

    return compute_pulsar(payload, emit)
