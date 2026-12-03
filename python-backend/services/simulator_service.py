"""Bounded observation generation and identity-bound empirical recovery jobs."""

from copy import deepcopy
import warnings

import numpy as np

from models.simulator import (
    QpoRecoveryRequest,
    SimulateObservationRequest,
    SimulationRecipe,
)
from services.base_service import BaseService


def _warnings(value):
    return (
        [item for item in value if isinstance(item, str)]
        if isinstance(value, list)
        else []
    )


def compute_simulated_observation(payload, emit=None):
    """Generate once, derive the real PSD, and prepare one atomic native bundle."""
    from stingray import EventList, Lightcurve

    from services.simulator_math import compute_observation_psd, simulate_observation
    from services.simulator_products import (
        attach_native_observation_identities,
        build_simulated_observation_record,
    )

    request = payload["request"]
    try:
        result = simulate_observation(
            request["recipe"], seed=request["seed"], stream_key=(0,), emit=emit
        )
        spectrum = None
        try:
            snapshot, spectrum = compute_observation_psd(result, return_object=True)
            psd_result = {
                "status": "available",
                "data": snapshot,
                "reason": None,
                "diagnostics": {},
            }
        except Exception as error:
            # Valid generated counts remain a scientific observation even if
            # its window/count realization cannot supply a valid original PSD.
            psd_result = {
                "status": "unavailable",
                "data": None,
                "reason": f"{type(error).__name__}: {error}",
                "diagnostics": deepcopy(getattr(error, "diagnostics", {})),
            }
        mask = np.asarray(result["observed_mask"], dtype=bool)
        effective = result["recipe"]["effective"]
        with warnings.catch_warnings(record=True) as native_warnings:
            warnings.simplefilter("always")
            lightcurve = Lightcurve(
                np.asarray(result["time"])[mask].copy(),
                np.asarray(result["counts"])[mask].copy(),
                dt=float(effective["dt"]),
                gti=np.array(result["gti"], copy=True),
                input_counts=True,
                err_dist="poisson",
            )
            events = (
                EventList(
                    time=np.array(result["events"], copy=True),
                    gti=np.array(result["gti"], copy=True),
                    dt=0.0,
                )
                if result["events"] is not None
                else None
            )
        result["warnings"] = list(
            dict.fromkeys(
                [
                    *_warnings(result.get("warnings")),
                    *(str(item.message) for item in native_warnings),
                ]
            )
        )
        record = build_simulated_observation_record(
            name=request["output_name"],
            backend_session_id=payload["session_id"],
            request_dict=request,
            math_result=result,
            psd_result=psd_result,
        )
        attach_native_observation_identities(
            record, lightcurve, events=events, spectrum=spectrum
        )
        if emit is not None:
            emit(
                "progress",
                (0.99, "Preparing the atomic generated observation and native outputs"),
            )
        return {
            "success": True,
            "record": record,
            "lightcurve": lightcurve,
            "events": events,
            "spectrum": spectrum,
        }
    except Exception as error:
        return {
            "success": False,
            "data": None,
            "message": f"Observation generation failed; no products were stored. {error}",
            "error": str(error),
            "warnings": [],
        }


def compute_qpo_recovery(payload, emit=None):
    """Apply the declared paired-fit rule to independent empirical trial groups."""
    from services.recovery_math import recover_qpo
    from services.simulator_products import build_qpo_recovery_record

    request = payload["request"]
    parent = payload["parent_observation"]
    try:
        result = recover_qpo(
            parent["recipe"]["requested"],
            payload["fit_protocol"],
            injection_rms=request["injection_rms"],
            calibration_trials=request["calibration_trials"],
            null_trials=request["null_trials"],
            injection_trials=request["injection_trials"],
            alpha=request["alpha"],
            localization_tolerance_hz=payload["localization_tolerance_hz"],
            seed=request["seed"],
            max_iterations=request["max_iterations"],
            starts=request["starts"],
            emit=emit,
        )
        record = build_qpo_recovery_record(
            name=request["output_name"],
            backend_session_id=payload["session_id"],
            parent_observation=parent,
            request_dict=request,
            math_result=result,
        )
        return {"success": True, "record": record}
    except Exception as error:
        return {
            "success": False,
            "data": None,
            "message": f"QPO recovery failed; no product was stored. {error}",
            "error": str(error),
            "warnings": _warnings(parent.get("warnings")),
        }


class SimulatorService(BaseService):
    def configuration(self):
        from services.recovery_math import RECOVERY_LIMITS
        from services.simulator_math import SIMULATION_LIMITS

        return self.create_result(
            True,
            {
                "family": "log_gaussian_cox_v1",
                "defaults": {
                    "recipe": SimulationRecipe().model_dump(),
                    "recovery": {
                        "calibration_trials": 64,
                        "null_trials": 32,
                        "injection_trials": 32,
                        "injection_rms": [0.1, 0.25],
                        "alpha": 0.05,
                        "localization_tolerance_hz": None,
                        "max_iterations": 500,
                        "starts": 3,
                    },
                },
                "limits": {
                    "simulation": deepcopy(SIMULATION_LIMITS),
                    "recovery": deepcopy(RECOVERY_LIMITS),
                },
            },
            "Declared simulator family, defaults and admission limits",
        )

    def _ensure_names_available(self, names):
        for name in names:
            if any(
                (
                    self.state.has_analysis_result(name),
                    self.state.has_lightcurve_data(name),
                    self.state.has_event_data(name),
                    self.state.has_spectrum_data(name),
                )
            ):
                raise ValueError(
                    f"A scientific product already uses '{name}'; choose a new output name"
                )

    def _prepare_generation(self, request):
        from services.simulator_math import validate_simulation_recipe
        from services.simulator_products import (
            validate_simulator_generation_storage_budget,
        )

        request = (
            request
            if isinstance(request, SimulateObservationRequest)
            else SimulateObservationRequest.model_validate(request)
        )
        recipe = request.recipe.model_dump()
        validate_simulation_recipe(recipe)
        validate_simulator_generation_storage_budget(recipe, recipe["generate_events"])
        names = [
            request.output_name,
            f"{request.output_name}_lc",
            f"{request.output_name}_psd",
        ]
        if recipe["generate_events"]:
            names.append(f"{request.output_name}_events")
        with self.state._lock:
            self._ensure_names_available(names)
            return {
                "session_id": self.state.session_id,
                "request": request.model_dump(exclude={"background"}),
            }

    def _prepare_recovery(self, request):
        from services.recovery_math import validate_recovery_inputs
        from services.simulator_products import validate_recovery_storage_budget

        request = (
            request
            if isinstance(request, QpoRecoveryRequest)
            else QpoRecoveryRequest.model_validate(request)
        )
        values = request.model_dump(exclude={"background"})
        fit_protocol = {
            key: deepcopy(values[key]) for key in ("min_freq", "max_freq", "parameters")
        }
        with self.state._lock:
            self._ensure_names_available([request.output_name])
            parent = self.state.get_analysis_result(request.observation_name)
            if (
                not isinstance(parent, dict)
                or parent.get("schema") != "stingray-explorer.simulated-observation.v1"
                or parent.get("result_id") != request.expected_observation_id
            ):
                raise ValueError(
                    "The selected full simulated observation is no longer available under its captured identity"
                )
            tolerance = request.localization_tolerance_hz
            if tolerance is None:
                tolerance = float(parent["recipe"]["effective"]["qpo_fwhm"])
            effective = validate_recovery_inputs(
                parent["recipe"]["requested"],
                fit_protocol,
                injection_rms=request.injection_rms,
                calibration_trials=request.calibration_trials,
                null_trials=request.null_trials,
                injection_trials=request.injection_trials,
                alpha=request.alpha,
                localization_tolerance_hz=tolerance,
                max_iterations=request.max_iterations,
                starts=request.starts,
            )
            validate_recovery_storage_budget(parent, effective)
            captured = self.state.copy_simulated_observation(
                request.observation_name, request.expected_observation_id
            )
            if captured is None:
                raise ValueError(
                    "The selected simulated observation is no longer available"
                )
            return {
                "session_id": self.state.session_id,
                "request": values,
                "fit_protocol": fit_protocol,
                "effective_protocol": effective,
                "localization_tolerance_hz": tolerance,
                "parent_observation": captured,
            }

    def _publish_generation(self, payload, outcome):
        from services.simulator_products import simulated_observation_projection

        if not outcome.get("success"):
            raise ValueError(outcome.get("message") or "Observation generation failed")
        record = outcome["record"]
        view = simulated_observation_projection(record)
        if not self.state.publish_simulated_observation_if_session_current(
            record["name"],
            record,
            payload["session_id"],
            outcome["lightcurve"],
            events=outcome["events"],
            spectrum=outcome["spectrum"],
        ):
            raise ValueError(
                "A scientific product already uses one of the reserved output names"
            )
        return self.create_result(
            True,
            view,
            "Simulated observation and native products stored",
            warnings=view.get("warnings", []),
        )

    def _publish_recovery(self, payload, outcome):
        from services.simulator_products import qpo_recovery_projection

        if not outcome.get("success"):
            raise ValueError(outcome.get("message") or "QPO recovery failed")
        record = outcome["record"]
        view = qpo_recovery_projection(record)
        request = payload["request"]
        if not self.state.publish_qpo_recovery_if_parent_current(
            request["output_name"],
            record,
            request["observation_name"],
            request["expected_observation_id"],
            payload["session_id"],
        ):
            raise ValueError(
                "A scientific product already uses that name; choose a new name"
            )
        return self.create_result(
            True,
            view,
            "Empirical QPO recovery completed; review threshold and failure qualifications",
            warnings=view.get("warnings", []),
        )

    def _error(self, error, context, request, payload=None):
        response = self.handle_error(error, context)
        response["warnings"] = []
        if payload is not None and isinstance(payload.get("parent_observation"), dict):
            response["warnings"] = _warnings(
                payload["parent_observation"].get("warnings")
            )
        else:
            values = (
                request.model_dump()
                if isinstance(request, QpoRecoveryRequest)
                else request
            )
            if isinstance(values, dict) and isinstance(
                values.get("observation_name"), str
            ):
                record = self.state.get_analysis_result(values["observation_name"])
                if isinstance(record, dict) and record.get("result_id") == values.get(
                    "expected_observation_id"
                ):
                    response["warnings"] = _warnings(record.get("warnings"))
        return response

    def generate(self, request):
        payload = None
        try:
            payload = self._prepare_generation(request)
            outcome = compute_simulated_observation(payload)
            return (
                self._publish_generation(payload, outcome)
                if outcome.get("success")
                else outcome
            )
        except Exception as error:
            return self._error(
                error, "Generating the simulated observation", request, payload
            )

    def recover(self, request):
        payload = None
        try:
            payload = self._prepare_recovery(request)
            outcome = compute_qpo_recovery(payload)
            return (
                self._publish_recovery(payload, outcome)
                if outcome.get("success")
                else outcome
            )
        except Exception as error:
            return self._error(
                error, "Running empirical QPO recovery", request, payload
            )

    def _submit(self, request, manager, *, generation):
        payload = None
        try:
            payload = (
                self._prepare_generation(request)
                if generation
                else self._prepare_recovery(request)
            )

            def publish(outcome):
                response = (
                    self._publish_generation(payload, outcome)
                    if generation
                    else self._publish_recovery(payload, outcome)
                )
                view = response["data"]
                return {
                    "name": view["name"],
                    "kind": "simulated_observation" if generation else "qpo_recovery",
                    "result_id": view["result_id"],
                }, response

            job = manager.submit_analysis_job(
                target="services.analysis_jobs:simulator_observation"
                if generation
                else "services.analysis_jobs:simulator_recovery",
                payload=payload,
                display_name="Time-domain observation simulation"
                if generation
                else "Empirical QPO injection recovery",
                publish=publish,
            )
            return self.create_result(
                True,
                {"job_id": job.id},
                "Simulation job started"
                if generation
                else "Recovery experiment started",
            )
        except Exception as error:
            return self._error(
                error,
                "Starting observation simulation"
                if generation
                else "Starting QPO recovery",
                request,
                payload,
            )

    def submit_generation(self, request, job_manager):
        return self._submit(request, job_manager, generation=True)

    def submit_recovery(self, request, job_manager):
        return self._submit(request, job_manager, generation=False)

    def list_observations(self):
        entries = []
        with self.state._lock:
            for name, record in self.state.get_analysis_result():
                if (
                    not isinstance(record, dict)
                    or record.get("schema")
                    != "stingray-explorer.simulated-observation.v1"
                ):
                    continue
                entry = {
                    key: deepcopy(record.get(key))
                    for key in (
                        "name",
                        "result_id",
                        "backend_session_id",
                        "created_at",
                        "recipe",
                        "native_outputs",
                    )
                }
                psd = record.get("psd", {})
                data = psd.get("data") if isinstance(psd, dict) else None
                entry["psd"] = {
                    "status": psd.get("status")
                    if isinstance(psd, dict)
                    else "unavailable",
                    "reason": psd.get("reason")
                    if isinstance(psd, dict)
                    else "Invalid stored PSD summary",
                    **{
                        key: deepcopy(data.get(key)) if isinstance(data, dict) else None
                        for key in ("m", "df", "norm", "segments_used")
                    },
                    "n_bins": len(data.get("freq", ()))
                    if isinstance(data, dict)
                    else 0,
                }
                entry.update(
                    warnings=_warnings(record.get("warnings")),
                    eligible=False,
                    reason=None,
                )
                try:
                    self.state.copy_simulated_observation(name, record.get("result_id"))
                    entry["eligible"] = True
                except (ValueError, TypeError, AttributeError, IndexError) as error:
                    entry["reason"] = str(error)
                entries.append(entry)
        return self.create_result(True, entries, "Stored simulated observation recipes")

    def list_recoveries(self):
        entries = [
            {
                key: deepcopy(record.get(key))
                for key in (
                    "name",
                    "result_id",
                    "backend_session_id",
                    "created_at",
                    "parent_observation",
                    "status",
                    "threshold",
                    "metrics",
                )
            }
            for _, record in self.state.get_analysis_result()
            if isinstance(record, dict)
            and record.get("schema") == "stingray-explorer.qpo-recovery.v1"
        ]
        return self.create_result(
            True, entries, "Stored empirical QPO recovery experiments"
        )

    def get_observation(self, name, expected_result_id):
        from services.simulator_products import simulated_observation_projection

        try:
            record = self.state.copy_simulated_observation(name, expected_result_id)
            if record is None:
                raise ValueError(
                    "The selected simulated observation is no longer available"
                )
            return self.create_result(
                True,
                simulated_observation_projection(record),
                "Stored simulated observation",
            )
        except Exception as error:
            return self.handle_error(error, "Reading the simulated observation")

    def get_recovery(self, name, expected_result_id):
        from services.simulator_products import qpo_recovery_projection

        try:
            record = self.state.copy_qpo_recovery(name, expected_result_id)
            if record is None:
                raise ValueError(
                    "The selected QPO recovery experiment is no longer available"
                )
            return self.create_result(
                True, qpo_recovery_projection(record), "Stored empirical QPO recovery"
            )
        except Exception as error:
            return self.handle_error(error, "Reading the QPO recovery experiment")
