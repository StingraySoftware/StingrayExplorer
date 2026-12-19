"""Captured-parent PSD comparisons and conditional QPO candidate assessments."""

from copy import deepcopy

import numpy as np

from models.assessment import PsdAssessmentRequest
from services.base_service import BaseService
from services.posterior_service import PosteriorService


def _warning_strings(value):
    return (
        [item for item in value if isinstance(item, str)]
        if isinstance(value, list)
        else []
    )


def _parent_warnings(payload):
    return list(
        dict.fromkeys(
            warning
            for key in ("null_fit", "alternative_fit", "null_posterior")
            for warning in _warning_strings(payload[key].get("warnings"))
        )
    )


def compute_psd_assessment(payload, emit=None):
    """Compute detached numerical inputs in either the direct or real worker path."""
    from services.assessment_products import build_psd_assessment_record
    from services.psd_assessment_math import assess_psd

    request = payload["request"]
    if emit is not None:
        emit("progress", (0.01, "Preparing the captured PSD assessment protocol"))
    try:
        result = assess_psd(
            payload["null_fit"],
            payload["alternative_fit"],
            payload["null_posterior"],
            simulations=request["simulations"],
            seed=request["seed"],
            max_iterations=request["max_iterations"],
            starts=request["starts"],
            emit=emit,
        )
        record = build_psd_assessment_record(
            name=request["output_name"],
            backend_session_id=payload["session_id"],
            null_fit=payload["null_fit"],
            alternative_fit=payload["alternative_fit"],
            null_posterior=payload["null_posterior"],
            request_dict=request,
            math_result=result,
        )
        if emit is not None:
            emit("progress", (0.99, "Preparing the immutable PSD assessment product"))
        return {"success": True, "record": record}
    except Exception as error:
        return {
            "success": False,
            "data": None,
            "message": f"PSD assessment failed; no product was stored. {error}",
            "error": str(error),
            "warnings": _parent_warnings(payload),
        }


class AssessmentService(BaseService):
    def _capture_fit(self, name, expected_result_id):
        fit = self.state.copy_psd_fit(name, expected_result_id)
        if fit is None:
            raise ValueError("The selected PSD fit is no longer available")
        if "grouping" in fit:
            raise ValueError("Assessment requires original, ungrouped Fourier bins")
        PosteriorService(self.state)._validate_fit_source(fit)
        return fit

    def _capture_posterior(self, name, expected_result_id, null_fit=None):
        from services.posterior_products import validate_posterior_fit_input
        from services.psd_assessment_math import MAX_ASSESSMENT_BINS

        stored = self.state.get_analysis_result(name)
        if (
            not isinstance(stored, dict)
            or stored.get("schema") != "stingray-explorer.psd-posterior.v1"
        ):
            raise ValueError(
                "Choose a full stored PSD posterior; a historical display preview cannot authorize assessment"
            )
        if len(stored.get("freq", ())) > MAX_ASSESSMENT_BINS:
            raise ValueError(
                f"Assessment supports at most {MAX_ASSESSMENT_BINS} fitted bins; create a matching continuum fit and posterior over a smaller declared band"
            )
        posterior = self.state.copy_psd_posterior(name, expected_result_id)
        if posterior is None:
            raise ValueError("The selected full PSD posterior is no longer available")
        if "grouping" in posterior:
            raise ValueError("Assessment requires original, ungrouped Fourier bins")
        if posterior["model"] != "power_law_constant":
            raise ValueError(
                "Choose a posterior from a power-law plus constant continuum"
            )
        if (
            posterior["diagnostics"]["status"] != "adequate"
            or posterior["diagnostics"]["reliable"] is not True
        ):
            raise ValueError(
                "Choose a full continuum posterior with verified adequate sampling diagnostics"
            )
        parent = posterior["parent_fit"]
        fit = (
            null_fit
            if null_fit is not None
            else self._capture_fit(parent["name"], parent["result_id"])
        )
        validate_posterior_fit_input(posterior, fit)
        for parameter in fit["parameters"]:
            if parameter["fixed"]:
                continue
            prior = posterior["priors"][parameter["name"]]
            if (
                prior["lower"] < parameter["lower"]
                or prior["upper"] > parameter["upper"]
            ):
                raise ValueError(
                    "Assessment requires the entire continuum prior support inside its fitted bounds; "
                    "create a matching fit and posterior rather than truncating the saved chain"
                )
        return posterior

    def list_inputs(self):
        try:
            with self.state._lock:
                return self._list_inputs()
        except Exception as error:
            return self.handle_error(error, "Reading PSD assessment inputs")

    def _list_inputs(self):
        """Explain individual eligibility; exact pair compatibility is checked at admission."""
        from services.psd_assessment_math import MAX_ASSESSMENT_BINS

        fit_response = PosteriorService(self.state).list_fits()
        if not fit_response.get("success"):
            return fit_response
        fits = fit_response["data"]
        for entry in fits:
            if entry.get("group_range") is not None:
                entry.update(
                    eligible=False,
                    reason="Assessment requires original, ungrouped Fourier bins",
                )
                continue
            if entry["model"] not in {
                "power_law_constant",
                "power_law_lorentzian_constant",
            }:
                entry.update(
                    eligible=False,
                    reason="Choose a continuum or continuum-plus-Lorentzian PSD fit",
                )
                continue
            if not entry["eligible"]:
                continue
            if entry["n_bins"] > MAX_ASSESSMENT_BINS:
                entry.update(
                    eligible=False,
                    reason=f"Assessment supports at most {MAX_ASSESSMENT_BINS} fitted bins; create a fit over a smaller declared band",
                )
                continue
            if entry["model"] == "power_law_lorentzian_constant":
                parameters = {row["name"]: row for row in entry["parameters"]}
                amplitude = parameters["lorentzian_amplitude"]
                centroid = parameters["lorentzian_frequency"]
                width = parameters["lorentzian_fwhm"]
                if amplitude["fixed"]:
                    entry.update(
                        eligible=False,
                        reason="The candidate assessment requires a free Lorentzian amplitude",
                    )
                elif amplitude["lower"] != 0 or amplitude["upper"] <= 0:
                    entry.update(
                        eligible=False,
                        reason="The Lorentzian amplitude bounds must include zero and positive powers",
                    )
                elif (
                    centroid["value"] < entry["frequency_range"][0]
                    or centroid["value"] > entry["frequency_range"][1]
                    if centroid["fixed"]
                    else centroid["lower"] < entry["frequency_range"][0]
                    or centroid["upper"] > entry["frequency_range"][1]
                ):
                    entry.update(
                        eligible=False,
                        reason="The centroid search or fixed template must lie inside the fitted frequency band",
                    )
                else:
                    fit = self.state.copy_psd_fit(entry["name"], entry["result_id"])
                    resolution = float(np.median(np.diff(fit["freq"])))
                    minimum_width = width["value"] if width["fixed"] else width["lower"]
                    if minimum_width < resolution and not np.isclose(
                        minimum_width, resolution, rtol=1e-12, atol=0
                    ):
                        entry.update(
                            eligible=False,
                            reason="The Lorentzian search or fixed-template width must be at least the original frequency resolution",
                        )
        posteriors = []
        with self.state._lock:
            for name, record in self.state.get_analysis_result():
                if (
                    not isinstance(record, dict)
                    or record.get("schema") != "stingray-explorer.psd-posterior.v1"
                ):
                    continue
                entry = {
                    key: deepcopy(record.get(key))
                    for key in (
                        "name",
                        "result_id",
                        "backend_session_id",
                        "parent_fit",
                        "source_spectrum",
                        "model",
                        "diagnostics",
                        "warnings",
                        "created_at",
                    )
                }
                entry["warnings"] = _warning_strings(record.get("warnings"))
                entry.update(eligible=False, reason=None)
                try:
                    self._capture_posterior(name, record.get("result_id"))
                    entry["eligible"] = True
                except (ValueError, TypeError, AttributeError, IndexError) as error:
                    entry["reason"] = str(error)
                posteriors.append(entry)
        return self.create_result(
            True,
            {"fits": fits, "posteriors": posteriors},
            "Stored PSD fits and full continuum posteriors for candidate assessment",
        )

    def _prepare(self, request):
        from services.assessment_products import validate_assessment_storage_budget
        from services.psd_assessment_math import (
            validate_assessment_budget,
            validate_assessment_inputs,
        )

        request = (
            request
            if isinstance(request, PsdAssessmentRequest)
            else PsdAssessmentRequest.model_validate(request)
        )
        with self.state._lock:
            if self.state.get_analysis_result(request.output_name) is not None:
                raise ValueError(
                    "An analysis already uses that name; choose a new name"
                )
            originals = {}
            for key, name, expected_id, schema in (
                (
                    "null_fit",
                    request.null_fit_name,
                    request.expected_null_fit_id,
                    "stingray-explorer.psd-fit.v1",
                ),
                (
                    "alternative_fit",
                    request.alternative_fit_name,
                    request.expected_alternative_fit_id,
                    "stingray-explorer.psd-fit.v1",
                ),
                (
                    "null_posterior",
                    request.posterior_name,
                    request.expected_posterior_id,
                    "stingray-explorer.psd-posterior.v1",
                ),
            ):
                original = self.state.get_analysis_result(name)
                if (
                    not isinstance(original, dict)
                    or original.get("schema") != schema
                    or original.get("result_id") != expected_id
                ):
                    raise ValueError(
                        "The selected full PSD fit or posterior is no longer available under its captured identity"
                    )
                originals[key] = original
            # Bound both inherited metadata and experiment work before detached
            # scientific records (including a full posterior chain) are copied.
            validate_assessment_budget(
                request.simulations,
                len(originals["null_fit"]["freq"]),
                request.max_iterations,
                request.starts,
            )
            validate_assessment_storage_budget(
                originals["null_fit"],
                originals["alternative_fit"],
                originals["null_posterior"],
                request.simulations,
                request.starts,
            )
            null_fit = self._capture_fit(
                request.null_fit_name, request.expected_null_fit_id
            )
            alternative = self._capture_fit(
                request.alternative_fit_name, request.expected_alternative_fit_id
            )
            posterior = self._capture_posterior(
                request.posterior_name, request.expected_posterior_id, null_fit
            )
            validate_assessment_inputs(null_fit, alternative, posterior)
            centroid = next(
                parameter
                for parameter in alternative["parameters"]
                if parameter["name"] == "lorentzian_frequency"
            )
            if not centroid["fixed"] and request.starts < 2:
                raise ValueError(
                    "A free-centroid search requires at least two starting attempts"
                )
            return {
                "session_id": self.state.session_id,
                "request": request.model_dump(exclude={"background"}),
                "null_fit": null_fit,
                "alternative_fit": alternative,
                "null_posterior": posterior,
            }

    def _publish(self, payload, outcome):
        from services.assessment_products import psd_assessment_projection

        if not outcome.get("success"):
            message = outcome.get("message") or "PSD candidate assessment failed"
            if outcome.get("warnings"):
                message += " Scientific warnings: " + "; ".join(outcome["warnings"])
            raise ValueError(message)
        record = outcome["record"]
        request = payload["request"]
        projection = psd_assessment_projection(record)
        with self.state._lock:
            if self.state.session_id != payload["session_id"]:
                raise ValueError("The backend session changed during PSD assessment")
            # Recheck numerical source contents as well as identity. A mutable
            # spectrum cannot change behind a captured fit's unchanged ID.
            self._capture_fit(request["null_fit_name"], request["expected_null_fit_id"])
            self._capture_fit(
                request["alternative_fit_name"], request["expected_alternative_fit_id"]
            )
            source = payload["null_fit"]["parent"]
            if not self.state.publish_psd_assessment_if_parents_current(
                request["output_name"],
                record,
                request["null_fit_name"],
                request["expected_null_fit_id"],
                request["alternative_fit_name"],
                request["expected_alternative_fit_id"],
                request["posterior_name"],
                request["expected_posterior_id"],
                source["name"],
                source["result_id"],
                payload["session_id"],
            ):
                raise ValueError(
                    "An analysis already uses that name; choose a new name"
                )
        return self.create_result(
            True,
            projection,
            "PSD assessment completed; review its simulation uncertainty and qualifications",
            warnings=projection.get("warnings", []),
        )

    def _assessment_error(self, error, context, request, payload):
        response = self.handle_error(error, context)
        if payload is not None:
            response["warnings"] = _parent_warnings(payload)
            return response
        values = (
            request.model_dump()
            if isinstance(request, PsdAssessmentRequest)
            else request
        )
        warnings = []
        if isinstance(values, dict):
            with self.state._lock:
                for name_key, id_key in (
                    ("null_fit_name", "expected_null_fit_id"),
                    ("alternative_fit_name", "expected_alternative_fit_id"),
                    ("posterior_name", "expected_posterior_id"),
                ):
                    if not isinstance(values.get(name_key), str):
                        continue
                    record = self.state.get_analysis_result(values[name_key])
                    if isinstance(record, dict) and record.get(
                        "result_id"
                    ) == values.get(id_key):
                        warnings.extend(_warning_strings(record.get("warnings")))
        response["warnings"] = list(dict.fromkeys(warnings))
        return response

    def assess(self, request):
        payload = None
        try:
            payload = self._prepare(request)
            outcome = compute_psd_assessment(payload)
            return (
                self._publish(payload, outcome) if outcome.get("success") else outcome
            )
        except Exception as error:
            return self._assessment_error(
                error, "Assessing the PSD candidate", request, payload
            )

    def submit_assessment(self, request, job_manager):
        payload = None
        try:
            payload = self._prepare(request)

            def publish(outcome):
                response = self._publish(payload, outcome)
                data = response["data"]
                return {
                    "name": data["name"],
                    "kind": "psd_assessment",
                    "result_id": data["result_id"],
                }, response

            job = job_manager.submit_analysis_job(
                target="services.analysis_jobs:psd_assessment",
                payload=payload,
                display_name="PSD model comparison and candidate assessment",
                publish=publish,
            )
            return self.create_result(
                True,
                {"job_id": job.id},
                "PSD assessment started as a background job",
            )
        except Exception as error:
            return self._assessment_error(
                error, "Starting the PSD assessment", request, payload
            )

    def list_assessments(self):
        entries = [
            {
                key: deepcopy(record.get(key))
                for key in (
                    "name",
                    "result_id",
                    "backend_session_id",
                    "null_fit",
                    "alternative_fit",
                    "null_posterior",
                    "source_spectrum",
                    "created_at",
                    "status",
                )
            }
            for _, record in self.state.get_analysis_result()
            if isinstance(record, dict)
            and record.get("schema") == "stingray-explorer.psd-assessment.v1"
        ]
        return self.create_result(True, entries, "Stored PSD candidate assessments")

    def get_assessment(self, name, expected_result_id):
        from services.assessment_products import psd_assessment_projection

        try:
            record = self.state.copy_psd_assessment(name, expected_result_id)
            if record is None:
                raise ValueError("The selected PSD assessment is no longer available")
            return self.create_result(
                True,
                psd_assessment_projection(record),
                "Stored PSD candidate assessment",
            )
        except Exception as error:
            return self.handle_error(error, "Reading the PSD candidate assessment")
