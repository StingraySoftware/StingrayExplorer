"""Non-destructive geometric delay corrections for explicit timing references."""

from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .analysis_helpers import _reference_value, event_gtis
from .base_service import BaseService
from .derived_events import make_lineage, parent_record
from .pulsar_clock import masked_pulsar_column
from .scientific_compatibility import stored_gti
from .spacecraft_orbit import OrbitFile, positions, read_orbit
from .spectrum_products import _decimal
from .utility_helpers import (
    MAX_STATE_SNAPSHOT_BYTES,
    MAX_STATE_SNAPSHOT_CELLS,
    validate_derived_name,
)


class DelayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    event_list_name: str = Field(min_length=1, max_length=256)
    expected_dataset_id: str = Field(min_length=1, max_length=128)
    output_name: str = Field(min_length=1, max_length=64)
    method: Literal["geocentric", "spacecraft", "binary"]
    orbit: OrbitFile | None = Field(default=None, exclude=True, repr=False)
    max_gap_s: float | None = Field(default=None, gt=0)
    ra_deg: float | None = Field(default=None, ge=0, lt=360)
    dec_deg: float | None = Field(default=None, ge=-90, le=90)
    axis_light_s: float | None = Field(default=None, gt=0)
    period_s: float | None = Field(default=None, gt=0)
    periastron_s: str | None = Field(default=None, max_length=128)
    eccentricity: float | None = Field(default=None, ge=0, lt=1)
    omega_deg: float | None = Field(default=None, ge=0, lt=360)
    background: bool = False

    @model_validator(mode="after")
    def parameters(self):
        from .pulsar_math import _epoch

        if issue := validate_derived_name(self.output_name):
            raise ValueError(issue)
        for field in (
            "ra_deg",
            "dec_deg",
            "axis_light_s",
            "period_s",
            "periastron_s",
            "eccentricity",
            "omega_deg",
        ):
            needed = (self.method != "binary") == (field in {"ra_deg", "dec_deg"})
            if needed != (getattr(self, field) is not None):
                raise ValueError(f"Incorrect {field} for the selected correction")
        if (self.method == "spacecraft") != (self.max_gap_s is not None):
            raise ValueError(
                "Specify a maximum orbit gap only for spacecraft corrections"
            )
        if self.orbit is not None and self.method != "spacecraft":
            raise ValueError("Only spacecraft corrections accept orbit files")
        if self.method == "binary":
            _epoch(self.periastron_s)
            if 2 * np.pi * self.axis_light_s / self.period_s >= 1 - self.eccentricity:
                raise ValueError(
                    "The binary solution does not guarantee a monotonic arrival clock"
                )
        return self


def _check_clock(events, method):
    epoch = _reference_value(events, "mjdref")
    if epoch is None or epoch <= 0:
        raise ValueError("A positive declared MJD reference is required")
    frame = _reference_value(events, "timeref")
    scale = _reference_value(events, "timesys")
    if method == "spacecraft" and (frame != "local" or scale != "tt"):
        raise ValueError(
            "Spacecraft correction requires clock-corrected TT LOCAL input"
        )
    if method == "geocentric" and (frame != "geocenter" or scale != "tt"):
        raise ValueError(
            "Earth-centre correction requires geocentric TT. Spacecraft and observatories need their own position history."
        )
    if method == "binary" and (frame != "solarsystem" or scale != "tdb"):
        raise ValueError(
            "Binary correction requires Solar System barycentric TDB input"
        )
    return epoch


def _geocentric(time, request, epoch, orbit=None):
    import erfa
    from astropy.time import Time
    from astropy.constants import au, c

    day = int(epoch)
    offset = epoch - day + time / 86400
    if np.any((day + offset < 15020) | (day + offset > 88069)):
        raise ValueError("Outside the supported Earth ephemeris interval")
    tt = Time(day, offset, format="mjd", scale="tt")
    tdb = tt.tdb
    _, earth = erfa.epv00(tdb.jd1, tdb.jd2)
    ra, dec = np.deg2rad([request.ra_deg, request.dec_deg])
    direction = np.array(
        [np.cos(dec) * np.cos(ra), np.cos(dec) * np.sin(ra), np.sin(dec)]
    )
    geometric = (earth["p"] @ direction) * (au.value / c.value)
    if request.method == "spacecraft":
        # At first order the local TDB offset adds r_sat · v_Earth / c².
        # The geometric projection includes the spacecraft displacement.
        position = positions(orbit, time)
        velocity = earth["v"] * (au.value / 86400)
        geometric += position @ direction / c.value
        local = np.einsum("ij,ij->i", position, velocity) / c.value**2
        return time + (tt.delta_tdb_tt + geometric + local)
    return time + (tt.delta_tdb_tt + geometric)


def _binary(time, request):
    from .pulsar_math import _offsets

    e = request.eccentricity
    angle = np.deg2rad(request.omega_deg)
    a = request.axis_light_s * np.sin(angle)
    b = request.axis_light_s * np.sqrt(1 - e * e) * np.cos(angle)
    relative = _offsets(time, request.periastron_s)
    cycles = relative / request.period_s
    if (
        not np.all(np.isfinite(cycles))
        or np.max(np.abs(cycles)) * np.finfo(float).eps > 1e-10
    ):
        raise ValueError(
            "Choose a nearer periastron to preserve orbital phase precision"
        )
    mean = 2 * np.pi * (cycles - np.rint(cycles))

    def delay(anomaly):
        return a * (np.cos(anomaly) - e) + b * np.sin(anomaly)

    # Solve Kepler and the projected arrival delay together in emission phase.
    # The validated derivative bound ensures one root in mean +/- 4 radians.
    lo, hi = mean - 4, mean + 4
    for _ in range(56):
        x = (lo + hi) / 2
        before = x - e * np.sin(x) + 2 * np.pi * (delay(x) / request.period_s) < mean
        lo, hi = np.where(before, x, lo), np.where(before, hi, x)
    return time - delay((lo + hi) / 2)


def _clock_digest(events):
    """Fingerprint the actual timing inputs, independent of the output mapping."""
    from .pulsar_products import _snapshot_digest

    intervals = stored_gti(events)
    if (
        intervals is None
        or masked_pulsar_column(intervals)
        or masked_pulsar_column(events.time)
    ):
        raise ValueError("Use unmasked photon times and explicit good times")
    return _snapshot_digest(
        {
            "times": np.asarray(events.time),
            "gti": np.asarray(intervals),
            **{
                key: getattr(events, key, None)
                for key in ("mjdref", "timesys", "timeref", "ephem", "dt")
            },
        }
    )


def correct(payload, emit=None):
    request = DelayRequest.model_validate(payload["request"])
    events = payload["events"]
    epoch = _check_clock(events, request.method)
    intervals = stored_gti(events)
    if (
        intervals is None
        or masked_pulsar_column(intervals)
        or masked_pulsar_column(events.time)
    ):
        raise ValueError("Use unmasked photon times and explicit good times")
    event_gtis(events)
    parent = parent_record(request.event_list_name, events, request.expected_dataset_id)
    # Map every distinct timestamp exactly once, including all GTI endpoints.
    # Duplicated and unsorted photons retain their original aligned columns.
    source = np.asarray(events.time)
    times, inverse = np.unique(
        np.concatenate(
            [
                source.astype(np.longdouble),
                np.asarray(intervals, dtype=np.longdouble).ravel(),
            ]
        ),
        return_inverse=True,
    )
    mapped = np.empty_like(times)
    earth = request.method != "binary"
    for start in range(0, len(times), 16384):
        if emit:
            emit("progress", (start / len(times), "Mapping photon and GTI clocks"))
        section = slice(start, start + 16384)
        mapped[section] = (
            _geocentric(times[section], request, epoch, payload.get("orbit"))
            if earth
            else _binary(times[section], request)
        )
    if not np.isfinite(mapped).all() or np.any(np.diff(mapped) <= 0):
        raise ValueError("The transformed clock cannot preserve all distinct times")
    warning = (
        "Geocentric TT to barycentric TDB uses ERFA EPV00 and a fixed ICRS direction. Geometric light time only, without gravitational propagation delays or proper motion."
        if earth
        else "Keplerian geometric delay only. Source emission times omit relativistic delays, secular evolution and timing-model uncertainty."
    )
    parameters = dict(
        source_digest=payload["source_digest"],
        request=request.model_dump(exclude={"background"}, exclude_none=True),
        input_clock={
            key: getattr(events, key, None) for key in ("timesys", "timeref", "ephem")
        },
        mjdref=_decimal(epoch),
        warnings=[warning],
        minimum_delta_s=float(np.min(mapped - times)),
        maximum_delta_s=float(np.max(mapped - times)),
    )
    if request.method == "spacecraft":
        parameters["orbit_summary"] = payload["orbit"]["summary"]
        parameters["warnings"] = [
            "TT LOCAL to TDB uses a linearly interpolated GCRS orbit, ERFA EPV00, fixed ICRS direction and first-order position-dependent clock term. Supply clock-corrected input. No mission clock offsets, gravitational propagation delays or proper motion are applied."
        ]
    events.time = mapped[inverse[: len(source)]]
    events.gti = mapped[inverse[len(source) :]].reshape(np.shape(intervals))
    events.timesys = "tdb"
    events.timeref = "solarsystem" if earth else "source"
    if earth:
        events.ephem = "erfa-epv00"
    events.event_lineage = make_lineage(
        "pulsar_" + request.method, [parent], parameters
    )
    return events


class DelayService(BaseService):
    def run(self, request, manager=None):
        try:
            session = self.state.session_id
            source, identity, output = (
                request.event_list_name,
                request.expected_dataset_id,
                request.output_name,
            )
            if self.state.has_event_data(output):
                raise ValueError("An event list with this name already exists")
            events = self.state.copy_event_data(
                source,
                expected_dataset_id=identity,
                max_events=1_000_000,
                max_cells=MAX_STATE_SNAPSHOT_CELLS,
                max_bytes=MAX_STATE_SNAPSHOT_BYTES,
            )
            if events is None:
                raise ValueError("The selected source no longer exists")
            _check_clock(events, request.method)
            count = len(events.time)
            digest = _clock_digest(events)
            payload = dict(
                request=request.model_dump(), events=events, source_digest=digest
            )

            if request.method == "spacecraft":
                payload["orbit"] = read_orbit(request.orbit, events, request.max_gap_s)

            def publish(product):
                lineage = product.event_lineage
                (parent,) = lineage["parents"]
                params = lineage["parameters"]
                if (
                    params["source_digest"] != digest
                    or params.get("orbit_summary")
                    != payload.get("orbit", {}).get("summary")
                    or lineage["operation"] != "pulsar_" + request.method
                    or params["request"]
                    != request.model_dump(exclude={"background"}, exclude_none=True)
                    or (parent["name"], parent["dataset_id"], len(product.time))
                    != (source, identity, count)
                ):
                    raise ValueError(
                        "The timing result does not match the captured request"
                    )
                with self.state.guard_event_source(source, identity):
                    if _clock_digest(self.state.get_event_data(source)) != digest:
                        raise ValueError(
                            "Photon times, good times or the input clock changed during correction"
                        )
                    if (
                        session != self.state.session_id
                        or not self.state.add_event_data_if_absent(output, product)
                    ):
                        raise ValueError(
                            "The workspace or output name changed during correction"
                        )
                    dataset_id = self.state.get_event_identity(output)
                data = dict(
                    name=output,
                    dataset_id=dataset_id,
                    n_events=count,
                    source_dataset_id=identity,
                    timesys=product.timesys,
                    timeref=product.timeref,
                    **params,
                )
                return dict(
                    kind="event_list", name=output, dataset_id=dataset_id
                ), self.create_result(
                    True, data, "Timing correction stored", warnings=params["warnings"]
                )

            if not request.background:
                return publish(correct(payload))[1]
            job = manager.submit_analysis_job(
                target="services.pulsar_delays:correct",
                payload=payload,
                display_name="Correct photon arrival times",
                publish=publish,
            )
            return self.create_result(
                True, {"job_id": job.id}, "Timing correction submitted"
            )
        except Exception as exc:
            return self.handle_error(exc, "Correcting photon arrival times")
