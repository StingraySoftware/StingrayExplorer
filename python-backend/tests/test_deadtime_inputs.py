"""Preserve clock alignment, effective FFT windows and physical model parameters."""

import math
import sys
import warnings

import numpy as np
import pytest
from pydantic import ValidationError
from scipy.ndimage import gaussian_filter1d
from stingray.deadtime.fad import FAD

from routes.deadtime_routes import FadCorrectionRequest, PdsCorrectionRequest
from services.deadtime_service import DeadtimeService
from services.state_manager import StateManager
from tests.mission_astrosat import detector_pair
from tests.test_deadtime_mission_clock import _relative


def counters():
    state = StateManager()
    a, b = detector_pair()
    state.add_event_data("left", a)
    state.add_event_data("right", b)
    return state, a, b


@pytest.mark.parametrize(
    "ticks,bins,sigma,expected", [(20, 26, 6, 32), (250, 24, None, 3)]
)
def test_fad_segments_match_histogram_grid(ticks, bins, sigma, expected):
    state, a, b = counters()
    dt = float(ticks * a.dt)
    segment = bins * dt
    requested = (bins + 0.32) * dt
    response = DeadtimeService(state).calculate_fad_correction(
        "left",
        "right",
        dt=dt,
        segment_size=requested,
        norm="none",
        smoothing_length=sigma,
        output_name="aligned",
    )
    assert response["success"], response
    data = response["data"]
    assert data["n_segments"] == expected
    assert (
        data["segment_size"] == segment and data["requested_segment_size"] == requested
    )
    assert any("rounded" in message for message in data["warnings"])
    assert not any("no smoothing" in message for message in data["warnings"])
    provenance = state.get_analysis_result("aligned")["provenance"]["parameters"]
    assert provenance["requested_segment_size"] == requested
    assert provenance["segment_size"] == segment
    width = sigma if sigma is not None else segment * 3
    assert data["smoothing_length"] == width
    np.testing.assert_allclose(
        data["freq"], np.arange(1, bins // 2) / segment, rtol=2e-15
    )
    start, stop = a.gti[0]
    edges = np.arange(int((stop - start) // segment) * bins + 1) * dt
    first, second = [
        np.diff(np.searchsorted(stream.time - start, edges)).reshape(-1, bins)
        for stream in (a, b)
    ]
    keep = (first.sum(axis=1) >= 2) & (second.sum(axis=1) >= 2)
    assert keep.sum() == expected
    first, second = first[keep], second[keep]
    f, g = [np.fft.rfft(counts, axis=1)[:, 1:-1] for counts in (first, second)]
    diff = f * np.sqrt(2 / first.sum(axis=1, keepdims=True)) - g * np.sqrt(
        2 / second.sum(axis=1, keepdims=True)
    )
    weight = 2 / gaussian_filter1d(diff.real**2, width, axis=1)
    np.testing.assert_allclose(
        data["pds1"], np.mean(weight * abs(f) ** 2, axis=0), rtol=1e-12
    )
    np.testing.assert_allclose(
        data["cs_real"],
        np.mean(weight * (f.conj() * g).real, axis=0),
        rtol=1e-12,
        atol=1e-12,
    )


def test_fad_incompatible_second_clock():
    state, first, second = counters()
    # Coarsen only the second detector to three native ticks.
    second.dt *= 3
    start = second.gti[0, 0]
    second.time = (
        start + (np.floor((second.time - start) / second.dt) + 0.5) * second.dt
    )
    dt = float(20 * first.dt)
    response = DeadtimeService(state).calculate_fad_correction(
        "left", "right", dt=dt, segment_size=24 * dt
    )
    assert not response["success"] and "multiple" in response["message"]


def test_fad_default_on_short_segments_has_no_smoothing():
    state, a, b = counters()
    dt = float(20 * a.dt)
    duration = 24 * dt
    origin = a.gti[0, 0]
    direct = FAD(
        _relative(a, origin),
        _relative(b, origin),
        duration,
        dt=dt,
        norm="frac",
        strict=False,
    )
    response = DeadtimeService(state).calculate_fad_correction(
        "left", "right", dt, duration, output_name="short"
    )
    assert response["success"], response
    data = response["data"]
    assert data["smoothing_length"] == duration * 3
    # At this width SciPy's 4-sigma Gaussian has radius zero.
    measured = np.asarray(direct["freq"])
    np.testing.assert_array_equal(gaussian_filter1d(measured, duration * 3), measured)
    for field in ("pds1", "pds2", "ptot"):
        actual = np.asarray(data[field], float)
        reference = np.asarray(direct[field], float)
        finite = np.isfinite(reference)
        # The unsmoothed measured Fourier differences can be singular.
        # JSON publishes every upstream nonfinite value as null, retaining
        # all finite bins and the genuine numerical diagnostics.
        assert finite.any()
        np.testing.assert_array_equal(np.isfinite(actual), finite)
        np.testing.assert_allclose(actual[finite], reference[finite], rtol=2e-12)
        assert all(value is None for value, valid in zip(data[field], finite, strict=True) if not valid)
        if not finite.all():
            assert any("divide by zero" in message or "invalid value" in message for message in data["warnings"])
    (warning,) = (w for w in data["warnings"] if "no smoothing" in w)
    assert "frequency bin" in warning
    assert warning in state.get_analysis_result("short")["warnings"]
    assert warning in response["warnings"]


def test_fad_smoothing_float_boundary_matches_scipy_without_spurious_underflow():
    state, a, b = counters()
    dt = float(20 * a.dt)
    duration = 24 * dt
    service = DeadtimeService(state)

    # The ideal lower limit and the next two binary64 widths actually yield
    # an infinite Gaussian coefficient after SciPy rounds sigma * sigma.
    widths = [math.sqrt(0.5 / sys.float_info.max)]
    for _ in range(3):
        widths.append(math.nextafter(widths[-1], math.inf))
    assert all(not math.isfinite(0.5 / (width * width)) for width in widths[:-1])
    first_finite = widths[-1]
    assert math.isfinite(0.5 / (first_finite * first_finite))

    # Use the measured detector pair and the warning policy that Stingray's
    # posterior module activates. Do not mask actual SciPy/FAD diagnostics.
    with np.errstate(under="warn"), warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always")
        for index, width in enumerate(widths[:-1]):
            name = f"invalid_{index}"
            response = service.calculate_fad_correction(
                "left", "right", dt, duration, smoothing_length=width, output_name=name
            )
            assert not response["success"]
            assert "too small for a finite Gaussian kernel" in response["message"]
            assert state.get_analysis_result(name) is None

        reference = service.calculate_fad_correction(
            "left", "right", dt, duration, smoothing_length=0.1
        )
        accepted = service.calculate_fad_correction(
            "left",
            "right",
            dt,
            duration,
            smoothing_length=first_finite,
            output_name="finite_boundary",
        )

    assert not any(
        item.category is RuntimeWarning
        and "underflow encountered in scalar divide" in str(item.message)
        and item.filename.endswith("deadtime_service.py")
        for item in captured
    )
    assert reference["success"] and accepted["success"], (reference, accepted)
    expected, actual = reference["data"], accepted["data"]
    assert actual["smoothing_length"] == first_finite
    assert actual["n_segments"] == expected["n_segments"] == 34
    origin = a.gti[0, 0]
    direct = FAD(
        _relative(a, origin),
        _relative(b, origin),
        duration,
        dt=dt,
        norm="frac",
        smoothing_length=first_finite,
        strict=False,
    )
    for field in ("freq", "pds1", "pds2", "ptot", "cs", "cs_real"):
        # Both widths give SciPy the same one-point Gaussian kernel. On x87,
        # the measured pair has one exact zero Fourier difference at this
        # grid, so validate the null mask and every finite value against
        # direct Stingray rather than assuming every power is finite.
        assert actual[field] == expected[field]
        if field == "cs_real":
            reference_values = np.asarray(direct["cs"].real)
        elif field == "cs":
            reference_values = np.abs(direct["cs"])
        else:
            reference_values = np.asarray(direct[field])
        finite = np.isfinite(reference_values)
        assert finite.any()
        np.testing.assert_array_equal(
            [value is None for value in actual[field]], ~finite
        )
        np.testing.assert_allclose(
            np.asarray(actual[field], dtype=float)[finite],
            reference_values[finite],
            rtol=2e-12,
            atol=2e-15,
        )
    direct_delta = float(direct.meta["fad_delta"])
    if math.isfinite(direct_delta):
        np.testing.assert_allclose(actual["fad_delta"], direct_delta, rtol=2e-12)
    else:
        assert actual["fad_delta"] is None
        assert any("could not be computed" in warning for warning in actual["warnings"])
        assert any("divide by zero" in warning for warning in actual["warnings"])
    measured = np.asarray(a.energy)
    assert np.all(np.isfinite(measured))
    np.testing.assert_array_equal(gaussian_filter1d(measured, first_finite), measured)
    for result in (reference, accepted):
        assert any(
            "no smoothing occurs" in warning for warning in result["data"]["warnings"]
        )
    record = state.get_analysis_result("finite_boundary")
    assert any("no smoothing occurs" in warning for warning in record["warnings"])


@pytest.mark.parametrize(
    "width,reason", [(1e308, "memory budget"), (1e-250, "too small")]
)
def test_unrepresentable_fad_smoothing_is_rejected_before_publication(width, reason):
    state, a, _ = counters()
    dt = float(20 * a.dt)
    response = DeadtimeService(state).calculate_fad_correction(
        "left", "right", dt, 24 * dt, smoothing_length=width, output_name="unsafe"
    )
    assert not response["success"]
    assert "smoothing" in response["message"] and reason in response["message"]
    assert state.get_analysis_result("unsafe") is None


@pytest.mark.parametrize("option", [dict(limit_k=0), dict(background_rate=-1)])
def test_invalid_model_parameters(option):
    state, _, _ = counters()
    result = DeadtimeService(state).calculate_pds_correction(
        "left",
        dt=0.001,
        segment_size=1,
        dead_time=0.0025,
        limit_k=option.get("limit_k", 5),
        background_rate=option.get("background_rate", 0),
        output_name="invalid",
    )
    assert not result["success"]
    assert state.get_analysis_result("invalid") is None


@pytest.mark.parametrize(
    "option",
    [
        dict(limit_k=False),
        dict(background_rate=-1),
        dict(limit_k=-1),
        dict(background="false"),
    ],
)
def test_bad_model_request(option):
    with pytest.raises(ValidationError):
        PdsCorrectionRequest(
            event_list_name="left", dt=0.001, segment_size=2, dead_time=0.002, **option
        )


@pytest.mark.parametrize(
    "option",
    [dict(norm="cos"), dict(smoothing_length=-1), dict(smoothing_length=float("inf"))],
)
def test_bad_fad_request(option):
    with pytest.raises(ValidationError):
        FadCorrectionRequest(
            event_list_1_name="left",
            event_list_2_name="right",
            dt=0.01,
            segment_size=2,
            **option,
        )
