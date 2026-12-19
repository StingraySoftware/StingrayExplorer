"""Binned peak-to-trough modulation with simultaneous conditional limits."""

from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from models.pulsar import PulsarRequest
from .base_service import BaseService
from .event_calibration import calibration_status
from .event_selection import analysis_energy_kev
from .pulsar_clock import clock_warnings, masked_pulsar_column
from .scientific_compatibility import stored_gti
from .spectrum_products import input_snapshot
from .stored_results import output_name_error, publish_record, stored_result_field
from .utility_helpers import MAX_STATE_SNAPSHOT_BYTES, MAX_STATE_SNAPSHOT_CELLS


class BandRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    event_list_name: str = Field(min_length=1, max_length=256)
    expected_event_list_id: str = Field(min_length=1, max_length=256)
    frequency: float = Field(ge=1e-12, le=1e6)
    reference_time: str | None = Field(default=None, max_length=128)
    fdot: float = 0
    fddot: float = 0
    spin_ephemeris: str | None = Field(default=None, min_length=1, max_length=2048)
    nbin: int = Field(ge=4, le=256)
    axis: Literal["energy", "pi"]
    edges: list[float] = Field(min_length=2, max_length=65)
    fixed_model: bool = False
    confidence: float = Field(default=0.95, ge=0.5, le=0.9999)
    output_name: str | None = None
    background: bool = False

    @model_validator(mode="after")
    def parameters(self):
        PulsarRequest.validate_reference_time(self.reference_time)
        if self.edges[0] < 0 or any(a >= b for a, b in zip(self.edges, self.edges[1:])):
            raise ValueError("Use increasing nonnegative band edges")
        if self.axis == "pi" and any(
            not x.is_integer() or x > 2**53 for x in self.edges
        ):
            raise ValueError("PI edges must be exactly representable integer channels")
        return self

    def timing(self):
        settings = dict(
            frequency=self.frequency, reference_time=self.reference_time, nbin=self.nbin
        )
        for key in ("fdot", "fddot"):
            if value := getattr(self, key):
                settings[key] = value
        return settings


def _fraction(low, high):
    # This ratio avoids overflowing the sum of rates at very small exposures.
    ratio = low / high
    return float((1 - ratio) / (1 + ratio))


def _limit(counts, exposure, tail):
    from scipy.special import betaincinv

    if np.min(counts) == 0:
        return 1.0
    # Conditional on N photons the marginal count in a phase bin is binomial.
    # Enclose every bin probability before selecting the extrema of the rates.
    n = counts.sum()
    lower = betaincinv(counts, n - counts + 1, tail) / exposure
    upper = betaincinv(counts + 1, n - counts, 1 - tail) / exposure
    if not np.all(np.isfinite([lower, upper])):
        raise ValueError("The count bounds are outside numerical precision")
    return _fraction(lower.min(), upper.max())


def _check_axis(events, request):
    channels = getattr(events, request.axis, None)
    if (
        events.time is None
        or not len(events.time)
        or channels is None
        or masked_pulsar_column(channels)
        or np.shape(channels) != np.shape(events.time)
        or np.asarray(channels).dtype.kind not in "iuf"
        or not np.isfinite(channels).all()
    ):
        raise ValueError(
            "Use a nonempty event list with a finite, aligned, unmasked band column"
        )
    if request.axis == "pi":
        if np.any(
            np.abs(np.asarray(channels, dtype=np.longdouble)) > 2**53
        ) or not np.all(channels == np.floor(channels)):
            raise ValueError("PI values must be exactly representable integer channels")
    return np.asarray(channels)


def calculate(payload, emit=None):
    from . import pulsar_math as timing
    from .pulsar_products import _decimal, _quantized_source
    from .spin_ephemeris import validate_solution

    request = BandRequest.model_validate(payload["request"])
    events = payload["events"]
    if request.axis == "energy":
        events = analysis_energy_kev(events)
    channels = _check_axis(events, request)
    metadata = {
        k: getattr(events, k, None) for k in ("ephem", "timeref", "timesys", "dt")
    }
    if request.spin_ephemeris:
        metadata["mjdref"] = _decimal(events.mjdref)
        validate_solution(
            dict(**request.timing(), spin_ephemeris=request.spin_ephemeris), metadata
        )
    data, settings = timing._start(
        "fold", events.time, stored_gti(events), request.timing()
    )
    if emit:
        emit("progress", (0.15, "Folding the observing window"))
    frequency, bins = request.frequency, request.nbin
    exposure = timing._window(data, frequency, bins)
    if not np.all(np.isfinite(exposure)) or np.any(exposure < 0):
        raise ValueError("Invalid phase exposure")
    # Match the timing kernel's stable sort, including ties and half-open GTIs.
    keep = np.searchsorted(data["gti"].ravel(), events.time, side="right") % 2 == 1
    order = np.flatnonzero(keep)[np.argsort(events.time[keep], kind="stable")]
    if not np.array_equal(events.time[order], data["times"]):
        raise ValueError("Photon alignment failed")
    band = np.searchsorted(request.edges, channels[order], side="right") - 1
    phases, near = timing._phases(data, frequency, bins)
    boundaries = np.linspace(0, 1, bins + 1)
    groups = len(request.edges) - 1
    tail = (1 - request.confidence) / (2 * bins * groups)
    complete = bool(np.all(exposure > 0))
    quantized = _quantized_source({"metadata": metadata})
    intervals = complete and request.fixed_model and not quantized
    warnings = [
        *data["warnings"],
        *clock_warnings(events),
        "Peak-to-trough modulation uses observed phase-bin rates including background. Noise and finer binning can inflate the estimate.",
    ]
    if request.axis == "energy" and calibration_status(events)["method"] not in {
        "file_energy",
        "rmf",
    }:
        warnings.append("Check the energy calibration before interpreting keV bands.")
    if not complete:
        warnings.append("Missing phase exposure prevents a full-cycle pulsed fraction.")
    if quantized:
        warnings.append(
            "Clock quantization can distort phase exposure. Limits are withheld."
        )
    if not request.fixed_model:
        warnings.append(
            "Limits require a prespecified timing solution and bands with independent Poisson photons."
        )
    if intervals:
        warnings.append(
            "Simultaneous Clopper-Pearson bounds cover observed bin rates conditional on each band total. They exclude timing uncertainty, dead time and selection on these data."
        )
    profiles, fractions, bounds = [], [], []
    for i in range(groups):
        if emit:
            emit(
                "progress",
                (0.5 + 0.45 * i / groups, "Measuring modulation in each band"),
            )
        take = band == i
        subset = {**data, "times": data["times"][take]}
        counts = timing._phase_counts(
            subset, frequency, phases[take], near[take], boundaries
        )
        if (
            counts.sum() != take.sum()
            or np.any(counts < 0)
            or np.any(counts[exposure == 0])
        ):
            raise ValueError("Inconsistent photon counts and phase exposure")
        profiles.append(counts.tolist())
        if not complete or counts.sum() == 0:
            fractions.append(None)
            bounds.append(None)
            continue
        rates = counts / exposure
        if not np.isfinite(rates).all():
            raise ValueError("Phase rates exceed numerical precision")
        fractions.append(_fraction(rates.min(), rates.max()))
        bounds.append(_limit(counts, exposure, tail) if intervals else None)
    totals = [sum(row) for row in profiles]
    excluded = len(order) - sum(totals)
    if excluded:
        warnings.append(
            f"Excluded {excluded} good-time photons outside the band edges."
        )
    return dict(
        dataset_id=request.expected_event_list_id,
        axis=request.axis,
        band_low=request.edges[:-1],
        band_high=request.edges[1:],
        photons=totals,
        pulsed_fraction=fractions,
        upper_bound=bounds,
        exposure=exposure.tolist(),
        profiles=profiles,
        reference_time=settings["reference_time"],
        confidence=request.confidence,
        warnings=warnings,
    )


def _parent(events, request):
    from .pulsar_products import _snapshot_digest

    if request.axis == "energy":
        events = analysis_energy_kev(events)
    values = _check_axis(events, request)
    gti = stored_gti(events)
    if gti is None or masked_pulsar_column(gti) or masked_pulsar_column(events.time):
        raise ValueError("Unmasked photon times and explicit GTIs are required")
    parent = input_snapshot(
        request.event_list_name, events, request.expected_event_list_id
    )
    parent["calibration"] = calibration_status(events)
    parent["source_digest"] = _snapshot_digest(
        {
            "observation": parent,
            "time": np.asarray(events.time),
            "gti": np.asarray(gti),
            request.axis: values,
        }
    )
    return parent


class BandService(BaseService):
    def run(self, request, manager=None):
        try:
            session = self.state.session_id
            name, identity = request.event_list_name, request.expected_event_list_id
            if issue := output_name_error(self.state, request.output_name):
                raise ValueError(issue)
            events = self.state.copy_event_data(
                name,
                expected_dataset_id=identity,
                max_events=1_000_000,
                max_cells=MAX_STATE_SNAPSHOT_CELLS,
                max_bytes=MAX_STATE_SNAPSHOT_BYTES,
            )
            if events is None:
                raise ValueError("The selected source no longer exists")
            parent = _parent(events, request)
            payload = dict(request=request.model_dump(), events=events)

            def publish(data):
                with self.state.guard_event_source(name, identity):
                    if (
                        session != self.state.session_id
                        or data["dataset_id"] != identity
                        or data["axis"] != request.axis
                        or data["band_low"] != request.edges[:-1]
                        or data["band_high"] != request.edges[1:]
                    ):
                        raise ValueError(
                            "Band result does not match the selected observation and edges"
                        )
                    current = _parent(self.state.get_event_data(name), request)
                    if current["source_digest"] != parent["source_digest"]:
                        raise ValueError(
                            "The selected photon times or band inputs changed during measurement"
                        )
                    unit = "keV" if request.axis == "energy" else ""
                    error = publish_record(
                        self.state,
                        request.output_name,
                        data,
                        operation="pulsed_fraction",
                        input_source=parent,
                        parameters={
                            **request.model_dump(exclude={"background", "output_name"}),
                            "effective_epoch_s": data["reference_time"],
                            "interval_method": "simultaneous_conditional_binomial_bonferroni",
                            "fraction_definition": "(max_rate-min_rate)/(max_rate+min_rate)",
                            "band_convention": "[low, high)",
                            "exposure_unit": "s",
                        },
                        units={
                            "band_low": unit,
                            "band_high": unit,
                            "photons": "ct",
                            "pulsed_fraction": "",
                            "upper_bound": "",
                        },
                        non_column_fields=["exposure", "profiles"],
                    )
                    if error:
                        raise ValueError(error)
                    stored = stored_result_field(self.state, request.output_name)
                return dict(
                    kind="pulsed_fraction",
                    name=request.output_name or "",
                    result_id=stored.get("stored_result", {}).get("result_id", ""),
                ), self.create_result(
                    True,
                    data,
                    "Pulsed fractions measured",
                    warnings=data["warnings"],
                    **stored,
                )

            if not request.background:
                return publish(calculate(payload))[1]
            job = manager.submit_analysis_job(
                target="services.pulsed_fraction:calculate",
                payload=payload,
                display_name="Measure pulsed fractions",
                publish=publish,
            )
            return self.create_result(
                True, {"job_id": job.id}, "Pulsed fractions submitted"
            )
        except Exception as exc:
            return self.handle_error(exc, "Measuring pulsed fractions")
