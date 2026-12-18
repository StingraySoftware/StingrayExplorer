"""Identity-bound, bounded phase-coherent Pulsar analyses and jobs."""

from copy import deepcopy

from models.pulsar import (
    EphemerisRequest,
    PulsarFoldRequest,
    PulsarPhaseogramRequest,
    PulsarSearchRequest,
)
from services.base_service import BaseService

PULSAR_REQUESTS = {
    "pulsar_fold": PulsarFoldRequest,
    "pulsar_phaseogram": PulsarPhaseogramRequest,
    "pulsar_search": PulsarSearchRequest,
}
PULSAR_TITLES = {
    "pulsar_fold": "Phase folding",
    "pulsar_phaseogram": "Phaseogram",
    "pulsar_search": "Pulsation search",
}


def _warnings(value):
    return (
        [item for item in value if isinstance(item, str)]
        if isinstance(value, list)
        else []
    )


def _settings(request):
    return {
        key: deepcopy(value)
        for key, value in request.items()
        if key
        not in {
            "event_list_name",
            "expected_event_list_id",
            "output_name",
            "background",
            "spin_ephemeris",
        }
    }


def compute_pulsar(payload, emit=None):
    """Compute from a detached source; publishing remains in the parent process."""
    from services.pulsar_math import (
        compute_pulsar_fold,
        compute_pulsar_phaseogram,
        compute_pulsar_search,
    )
    from services.pulsar_products import build_pulsar_record, pulsar_source_warnings

    source = payload["source_snapshot"]
    request = payload["request"]
    kind = payload["kind"]
    try:
        if kind not in PULSAR_REQUESTS:
            raise ValueError("Unknown Pulsar analysis kind")

        def progress(*values):
            if emit is not None:
                if len(values) == 1 and isinstance(values[0], (tuple, list)):
                    values = tuple(values[0])
                fraction = float(values[0]) if values else 0.0
                message = str(values[1]) if len(values) > 1 else PULSAR_TITLES[kind]
                emit("progress", (fraction, message))

        function = {
            "pulsar_fold": compute_pulsar_fold,
            "pulsar_phaseogram": compute_pulsar_phaseogram,
            "pulsar_search": compute_pulsar_search,
        }[kind]
        progress(0.02, "Preparing the captured event times and exposure")
        math_result = function(
            source["time"],
            source["gti"],
            _settings(request),
            progress_callback=progress,
        )
        record = build_pulsar_record(
            kind=kind,
            name=request["output_name"],
            backend_session_id=payload["session_id"],
            request_dict=request,
            math_result=math_result,
            source_snapshot=source,
        )
        progress(0.99, "Preparing the complete timing product")
        return {"success": True, "record": record}
    except Exception as error:
        return {
            "success": False,
            "data": None,
            "message": f"Pulsar analysis failed; no product was stored. {error}",
            "error": str(error),
            "warnings": list(
                dict.fromkeys(
                    [
                        *pulsar_source_warnings(source),
                        *_warnings(getattr(error, "warnings", [])),
                    ]
                )
            ),
        }


class PulsarService(BaseService):
    def configuration(self):
        from services.pulsar_math import PULSAR_LIMITS
        from services.pulsar_spin import MAX_CROSSINGS

        return self.create_result(
            True,
            {
                "family": "constant_frequency_event_timing_v1",
                "defaults": {
                    "fold": {
                        "reference_time": None,
                        "frequency": 1.0,
                        "nbin": 32,
                    },
                    "phaseogram": {
                        "reference_time": None,
                        "frequency": 1.0,
                        "nbin": 32,
                        "nt": 32,
                    },
                    "search": {
                        "reference_time": None,
                        "frequency_min": 0.9,
                        "frequency_max": 1.1,
                        "frequency_count": 257,
                        "method": "epoch_folding",
                        "nbin": 32,
                        "nharm": 2,
                    },
                },
                "limits": {
                    **deepcopy(PULSAR_LIMITS),
                    "max_spin_crossings": MAX_CROSSINGS,
                },
                "optional_derivatives": {"fdot": "Hz/s", "fddot": "Hz/s^2"},
                "methods": ["epoch_folding", "z2_n", "h_test"],
                "limitations": [
                    "Frequency and optional fixed derivatives apply at the declared epoch.",
                    "Reference epochs are decimal seconds relative to the input MJD reference.",
                    "Explicit source good-time intervals are required; exposure is not inferred from photon arrivals.",
                    "No barycentric or binary correction is performed.",
                    "Search-wide calibration requires a prespecified grid and a continuous homogeneous Poisson null.",
                ],
            },
            "Pulsar timing defaults, scientific scope and admission limits",
        )

    def inspect_ephemeris(self, request):
        from .pulsar_products import _decimal
        from .spin_ephemeris import resolve

        try:
            request = EphemerisRequest.model_validate(request)
            with self.state.guard_event_source(
                request.event_list_name, request.expected_event_list_id
            ):
                events = self.state.get_event_data(request.event_list_name)
                metadata = {
                    key: getattr(events, key, None)
                    for key in ("timesys", "timeref", "ephem")
                }
                metadata["mjdref"] = _decimal(getattr(events, "mjdref", None))
                solution = resolve(request.spin_ephemeris, metadata)
            return self.create_result(True, solution, "Spin ephemeris checked")
        except Exception as exc:
            return self.handle_error(exc, "Checking spin ephemeris")

    def _ensure_name_available(self, name):
        if any(
            (
                self.state.has_analysis_result(name),
                self.state.has_event_data(name),
                self.state.has_lightcurve_data(name),
                self.state.has_spectrum_data(name),
            )
        ):
            raise ValueError(
                f"A scientific product already uses '{name}'; choose a new output name"
            )

    def _prepare(self, request, kind):
        if kind not in PULSAR_REQUESTS:
            raise ValueError("Unknown Pulsar analysis kind")
        model = PULSAR_REQUESTS[kind]
        request = (
            request if isinstance(request, model) else model.model_validate(request)
        )
        values = request.model_dump(exclude={"background"})
        with self.state._lock:
            self._ensure_name_available(request.output_name)
            _, source = self.state.capture_pulsar_source(
                request.event_list_name,
                request.expected_event_list_id,
                kind=kind,
                settings=_settings(values),
            )
            if "spin_ephemeris" in values:
                from .spin_ephemeris import validate_solution

                validate_solution(values, source["metadata"])
            if "calibration" in values:
                from services.pulsar_products import _quantized_source

                if _quantized_source(source):
                    raise ValueError(
                        "Continuous calibration is unavailable for quantized event times"
                    )
            return {
                "session_id": self.state.session_id,
                "kind": kind,
                "request": values,
                "source_snapshot": source,
            }

    def _publish(self, payload, outcome):
        from services.pulsar_products import build_pulsar_view

        if not outcome.get("success"):
            raise ValueError(outcome.get("message") or "Pulsar analysis failed")
        record = outcome["record"]
        if record.get("kind") != payload["kind"]:
            raise ValueError("The completed timing product has the wrong analysis kind")
        if (
            record.get("name") != payload["request"]["output_name"]
            or record.get("source_event_list") != payload["source_snapshot"]["identity"]
            or record.get("input_snapshot", {}).get("source_digest")
            != payload["source_snapshot"]["source_digest"]
            or record.get("settings", {}).get("requested") != payload["request"]
        ):
            raise ValueError(
                "The completed timing product does not match its captured request and source"
            )
        view = build_pulsar_view(record)
        if not self.state.publish_pulsar_if_source_current(
            payload["request"]["output_name"], record, payload["session_id"]
        ):
            raise ValueError("A scientific product already uses that output name")
        return self.create_result(
            True,
            view,
            f"{PULSAR_TITLES[payload['kind']]} stored",
            warnings=_warnings(view.get("warnings")),
        )

    def _error(self, error, context, payload=None):
        from services.pulsar_products import pulsar_source_warnings

        response = self.handle_error(error, context)
        response["warnings"] = list(
            dict.fromkeys(
                [
                    *(
                        pulsar_source_warnings(payload["source_snapshot"])
                        if payload is not None
                        else []
                    ),
                    *_warnings(getattr(error, "warnings", [])),
                ]
            )
        )
        return response

    def _run(self, request, kind):
        payload = None
        try:
            payload = self._prepare(request, kind)
            outcome = compute_pulsar(payload)
            return (
                self._publish(payload, outcome) if outcome.get("success") else outcome
            )
        except Exception as error:
            return self._error(error, PULSAR_TITLES[kind], payload)

    def fold(self, request):
        return self._run(request, "pulsar_fold")

    def phaseogram(self, request):
        return self._run(request, "pulsar_phaseogram")

    def search(self, request):
        return self._run(request, "pulsar_search")

    def _submit(self, request, manager, kind):
        payload = None
        try:
            payload = self._prepare(request, kind)

            def publish(outcome):
                response = self._publish(payload, outcome)
                view = response["data"]
                return {
                    "name": view["name"],
                    "kind": kind,
                    "result_id": view["result_id"],
                }, response

            job = manager.submit_analysis_job(
                target="services.analysis_jobs:pulsar_timing",
                payload=payload,
                display_name=PULSAR_TITLES[kind],
                publish=publish,
            )
            return self.create_result(
                True, {"job_id": job.id}, f"{PULSAR_TITLES[kind]} job started"
            )
        except Exception as error:
            return self._error(error, f"Starting {PULSAR_TITLES[kind]}", payload)

    def submit_fold(self, request, job_manager):
        return self._submit(request, job_manager, "pulsar_fold")

    def submit_phaseogram(self, request, job_manager):
        return self._submit(request, job_manager, "pulsar_phaseogram")

    def submit_search(self, request, job_manager):
        return self._submit(request, job_manager, "pulsar_search")

    def list_results(self, kind=None):
        if kind is not None and kind not in PULSAR_REQUESTS:
            return self.handle_error(
                ValueError("Unknown Pulsar analysis kind"), "Listing Pulsar results"
            )
        entries = []
        with self.state._lock:
            for name, record in self.state.get_analysis_result():
                if (
                    not isinstance(record, dict)
                    or record.get("kind") not in PULSAR_REQUESTS
                ):
                    continue
                if kind is not None and record.get("kind") != kind:
                    continue
                entry = {
                    key: deepcopy(record.get(key))
                    for key in (
                        "name",
                        "kind",
                        "result_id",
                        "backend_session_id",
                        "created_at",
                        "source_event_list",
                        "settings",
                    )
                }
                entry.update(eligible=False, reason=None)
                try:
                    self.state.copy_pulsar_product(name, record.get("result_id"))
                    entry["eligible"] = True
                except (ValueError, TypeError, AttributeError, IndexError) as error:
                    entry["reason"] = str(error)
                entries.append(entry)
        return self.create_result(True, entries, "Stored Pulsar timing products")

    def get_result(self, name, expected_result_id):
        from services.pulsar_products import build_pulsar_view

        try:
            record = self.state.copy_pulsar_product(name, expected_result_id)
            if record is None:
                raise ValueError("The selected Pulsar result is no longer available")
            view = build_pulsar_view(record)
            return self.create_result(
                True,
                view,
                "Stored Pulsar timing product",
                warnings=_warnings(view.get("warnings")),
            )
        except Exception as error:
            return self._error(error, "Reading the Pulsar timing product")
