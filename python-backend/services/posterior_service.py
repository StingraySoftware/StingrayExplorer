"""Identity-bound Bayesian sampling of immutable stored PSD fits."""

from copy import deepcopy

import numpy as np

from models.posterior import PsdSampleRequest
from services.base_service import BaseService
from services.modeling_service import eligible_psd, frequency_grid_encoding, power_evaluation_encoding
from services import psd_groups

MAX_TOTAL_DRAWS = 250_000
MAX_RETAINED_DRAWS = 200_000
MAX_CHAIN_CELLS = 4_000_000
MAX_LIKELIHOOD_CELLS = 1_000_000_000


def _warning_strings(value):
    return (
        [item for item in value if isinstance(item, str)]
        if isinstance(value, list)
        else []
    )


def _validate_sampling_budget(request, fit):
    free = [row for row in fit["parameters"] if not row["fixed"]]
    if not free:
        raise ValueError("Choose a fit with at least one free parameter to sample")
    if set(request.priors) != {row["name"] for row in free}:
        raise ValueError("Declare one explicit prior for every free fit parameter")
    if request.walkers < 2 * len(free):
        raise ValueError("Use at least two walkers for every free parameter")
    for row in free:
        prior = request.priors[row["name"]]
        if not prior.lower <= row["value"] <= prior.upper:
            raise ValueError(
                f"The fitted {row['name']} value must lie inside its declared prior"
            )
    total_draws = request.walkers * (request.warmup_steps + request.sample_steps)
    retained_draws = request.walkers * request.sample_steps
    cells = total_draws * (len(free) + 3)
    work = total_draws * len(fit["freq"])
    if total_draws > MAX_TOTAL_DRAWS:
        raise ValueError(
            f"Sampling is limited to {MAX_TOTAL_DRAWS} total walker draws, including warmup"
        )
    if retained_draws > MAX_RETAINED_DRAWS:
        raise ValueError(
            f"Sampling is limited to {MAX_RETAINED_DRAWS} retained walker draws"
        )
    if cells > MAX_CHAIN_CELLS:
        raise ValueError(
            f"Sampling is limited to {MAX_CHAIN_CELLS} parameter and density cells"
        )
    if work > MAX_LIKELIHOOD_CELLS:
        raise ValueError(
            "The requested fit bins and walker steps exceed the sampling work limit; "
            "reduce the sampling controls or create a fit over a smaller frequency band"
        )


def compute_psd_posterior(payload, emit=None):
    """Compute from a detached fit in the direct path or actual spawned worker."""
    from services.posterior_products import build_psd_posterior_record
    from services.psd_posterior_math import sample_psd_posterior

    fit = payload["parent_fit"]
    request = payload["request"]
    if emit is not None:
        emit("progress", (0.02, "Preparing the captured fit and explicit priors"))
    try:
        result = sample_psd_posterior(
            fit["freq"],
            fit["power"],
            fit["m"],
            fit["model"],
            fit["parameters"],
            request["priors"],
            grouping=fit.get("grouping"),
            walkers=request["walkers"],
            warmup_steps=request["warmup_steps"],
            sample_steps=request["sample_steps"],
            seed=request["seed"],
            predictive_draws=request["predictive_draws"],
            emit=emit,
        )
        record = build_psd_posterior_record(
            name=request["output_name"],
            backend_session_id=payload["session_id"],
            parent_fit=fit,
            request_dict=request,
            math_result=result,
        )
        if emit is not None:
            emit("progress", (0.98, "Preparing the immutable posterior product"))
        return {"success": True, "record": record}
    except Exception as error:
        return {
            "success": False,
            "data": None,
            "message": f"Posterior sampling failed; no product was stored. {error}",
            "error": str(error),
            "warnings": list(fit.get("warnings", [])),
        }


class PosteriorService(BaseService):
    def _capture_fit(self, name, expected_fit_id):
        fit = self.state.copy_psd_fit(name, expected_fit_id)
        if fit is None:
            raise ValueError("The selected fit is no longer available")
        self._validate_fit_source(fit)
        return fit

    def _validate_fit_source(self, fit):
        if not fit["convergence"]["success"]:
            raise ValueError("Choose a successfully optimized stored fit")
        parent = fit["parent"]
        spectrum = self.state.copy_spectrum_for_analysis(
            parent["name"], parent["result_id"]
        )
        if spectrum is None:
            raise ValueError("The fit's original power spectrum is no longer available")
        if "grouping" in fit:
            original = fit["settings"]["requested"]["grouped_parent_id"]
            identity, frequencies, powers, averages, counts, resolution, _, group_proof = (
                psd_groups.verify_source(self.state, spectrum, original, with_power_encoding=True)
            )
        else:
            identity, frequencies, powers, averages = eligible_psd(spectrum)
        if identity["backend_session_id"] != parent["backend_session_id"]:
            raise ValueError("The fit's original power spectrum identity changed")
        indices = np.asarray(fit["input_snapshot"]["frequency_indices"])
        if (
            np.any(indices < 0)
            or np.any(indices >= len(frequencies))
            or frequency_grid_encoding(spectrum.freq, frequencies, grouped="grouping" in fit)
            != fit.get("frequency_grid_encoding")
            or (
                psd_groups.group_power_evaluation_encoding(spectrum, group_proof, indices)
                if "grouping" in fit else power_evaluation_encoding(spectrum, selected=indices)
            ) != fit.get("power_evaluation_encoding")
            or not np.array_equal(frequencies[indices], fit["freq"])
            or not np.array_equal(powers[indices], fit["power"])
            or averages != fit["m"]
            or spectrum.norm != fit["norm"]
        ):
            raise ValueError("The saved fit inputs disagree with its original spectrum")
        if "grouping" in fit and fit["grouping"] != psd_groups.geometry(
            frequencies[indices], averages, counts[indices], resolution
        ):
            raise ValueError("The saved fit's Fourier group membership changed")

    def list_fits(self):
        entries = []
        with self.state._lock:
            for name, record in self.state.get_analysis_result():
                if (
                    not isinstance(record, dict)
                    or record.get("schema") != "stingray-explorer.psd-fit.v1"
                ):
                    continue
                entry = {
                    "name": name,
                    "result_id": record.get("result_id"),
                    "backend_session_id": record.get("backend_session_id"),
                    "parent": deepcopy(record["parent"])
                    if isinstance(record.get("parent"), dict)
                    else None,
                    "model": record.get("model"),
                    "norm": record.get("norm"),
                    "created_at": record.get("created_at"),
                    "parameters": [],
                    "n_bins": 0,
                    "m": None,
                    "frequency_range": None,
                    "uncertainty_status": None,
                    "eligible": False,
                    "reason": None,
                    "warnings": _warning_strings(record.get("warnings")),
                }
                try:
                    fit = self.state.copy_psd_fit(name, record.get("result_id"))
                    if fit is None:
                        raise ValueError("The selected fit is no longer available")
                    entry.update(
                        parameters=deepcopy(fit["parameters"]),
                        n_bins=len(fit["freq"]),
                        m=fit["m"],
                        frequency_range=[float(fit["freq"][0]), float(fit["freq"][-1])],
                        uncertainty_status=fit["uncertainty"]["status"],
                    )
                    self._validate_fit_source(fit)
                    if "grouping" in fit:
                        counts = fit["grouping"]["bin_counts"]
                        entry["group_range"] = [min(counts), max(counts)]
                        entry["fourier_resolution"] = fit["grouping"]["fourier_resolution"]
                    if not any(not row["fixed"] for row in fit["parameters"]):
                        raise ValueError(
                            "All parameters are fixed; choose a fit with a free parameter"
                        )
                    entry["eligible"] = True
                except (ValueError, TypeError, AttributeError, IndexError) as error:
                    entry["reason"] = str(error)
                entries.append(entry)
        return self.create_result(
            True, entries, "Stored PSD fits for posterior sampling"
        )

    def _prepare(self, request):
        request = (
            request
            if isinstance(request, PsdSampleRequest)
            else PsdSampleRequest.model_validate(request)
        )
        with self.state._lock:
            if self.state.get_analysis_result(request.output_name) is not None:
                raise ValueError(
                    "A posterior, fit or analysis already uses that name; choose a new name"
                )
            fit = self._capture_fit(request.fit_name, request.expected_fit_id)
            _validate_sampling_budget(request, fit)
            return {
                "session_id": self.state.session_id,
                "request": request.model_dump(exclude={"background"}),
                "parent_fit": fit,
            }

    def _publish(self, payload, outcome):
        from services.posterior_products import psd_posterior_projection

        if not outcome.get("success"):
            message = outcome.get("message") or "Posterior sampling failed"
            if outcome.get("warnings"):
                message += " Scientific warnings: " + "; ".join(outcome["warnings"])
            raise ValueError(message)
        record = outcome["record"]
        fit = payload["parent_fit"]
        request = payload["request"]
        projection = psd_posterior_projection(record)
        if (
            record["settings"]["requested"] != request
            or record["priors"] != request["priors"]
        ):
            raise ValueError(
                "The posterior disagrees with the captured sampling request"
            )
        if not self.state.publish_psd_posterior_if_parents_current(
            request["output_name"],
            record,
            request["fit_name"],
            request["expected_fit_id"],
            fit["parent"]["name"],
            fit["parent"]["result_id"],
            payload["session_id"],
        ):
            raise ValueError("An analysis already uses that name; choose a new name")
        return self.create_result(
            True,
            projection,
            "Posterior sampling completed; review its sampling diagnostics",
            warnings=projection.get("warnings", []),
        )

    def sample(self, request):
        payload = None
        try:
            payload = self._prepare(request)
            outcome = compute_psd_posterior(payload)
            return (
                self._publish(payload, outcome) if outcome.get("success") else outcome
            )
        except Exception as error:
            return self._sampling_error(
                error, "Sampling the PSD posterior", request, payload
            )

    def _sampling_error(self, error, context, request, payload):
        response = self.handle_error(error, context)
        if payload is not None:
            response["warnings"] = _warning_strings(
                payload["parent_fit"].get("warnings")
            )
        else:
            # A preflight refusal still belongs to the selected historical fit;
            # use its warnings only if the immutable identity actually matches.
            values = (
                request.model_dump()
                if isinstance(request, PsdSampleRequest)
                else request
            )
            if isinstance(values, dict) and isinstance(values.get("fit_name"), str):
                fit = self.state.get_analysis_result(values["fit_name"])
                if isinstance(fit, dict) and fit.get("result_id") == values.get(
                    "expected_fit_id"
                ):
                    response["warnings"] = _warning_strings(fit.get("warnings"))
        return response

    def submit_sample(self, request, job_manager):
        payload = None
        try:
            payload = self._prepare(request)

            def publish(outcome):
                response = self._publish(payload, outcome)
                record = response["data"]
                return {
                    "name": record["name"],
                    "kind": "psd_posterior",
                    "result_id": record["result_id"],
                }, response

            job = job_manager.submit_analysis_job(
                target="services.analysis_jobs:psd_posterior",
                payload=payload,
                display_name="PSD posterior sampling",
                publish=publish,
            )
            return self.create_result(
                True,
                {"job_id": job.id},
                "Posterior sampling started as a background job",
            )
        except Exception as error:
            return self._sampling_error(
                error, "Starting PSD posterior sampling", request, payload
            )

    def list_posteriors(self):
        entries = [
            {
                key: deepcopy(record.get(key))
                for key in (
                    "name",
                    "result_id",
                    "parent_fit",
                    "source_spectrum",
                    "created_at",
                    "model",
                    "diagnostics",
                )
            }
            for _, record in self.state.get_analysis_result()
            if isinstance(record, dict)
            and record.get("schema") == "stingray-explorer.psd-posterior.v1"
        ]
        return self.create_result(True, entries, "Stored PSD posterior products")

    def get_posterior(self, name, expected_result_id):
        from services.posterior_products import psd_posterior_projection

        try:
            record = self.state.copy_psd_posterior(name, expected_result_id)
            if record is None:
                raise ValueError("The selected posterior is no longer available")
            return self.create_result(
                True, psd_posterior_projection(record), "Stored PSD posterior"
            )
        except Exception as error:
            return self.handle_error(error, "Reading the PSD posterior")
