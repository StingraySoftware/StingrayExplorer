"""Phase lags and intrinsic coherence on measured independent photon streams.

RXTE 4U 1636−53 PCUs 2 and 4 provide independent, coobserved arrivals.
An explicit circular clock translation within each measured segment checks
Stingray's lag sign without adding photons. The verified NICER tutorial
observation exercises both finite intrinsic-coherence estimates and masked
noise-dominated frequencies.
"""

import json

import httpx
import numpy as np
import pytest
from packaging.version import Version
from stingray import AveragedCrossspectrum

from services import scientific_compatibility
from services.timing_service import TimingService
from tests.mission_rxte_timing import timing_window
from tests.mission_session import grant, grant_session as grant_session

DT = 1 / 32
LENGTH = 512.0
SEGMENT = 8.0
DELAY_BINS = 2
BAND = (0.25, 3.0)


def _measured_pair():
    return [timing_window(detector=detector) for detector in (2, 4)]


def _populate_state(state):
    for name, stream in zip(("subject", "reference"), _measured_pair(), strict=True):
        state.add_event_data(name, stream)
    return state


@pytest.fixture()
def coherent_state(state_manager):
    return _populate_state(state_manager)


def _values(items):
    return np.array([np.nan if value is None else value for value in items], float)


def test_averaged_phase_lags_recover_known_translation_of_measured_arrivals(
    coherent_state,
):
    service = TimingService(coherent_state)
    result = service.calculate_time_lags(
        "subject", "reference", dt=DT, segment_size=SEGMENT, freq_range=BAND
    )
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]
    freq = np.asarray(data["freq"])
    phase = _values(data["phase_lags"])
    phase_err = _values(data["phase_lags_err"])

    first, second = [coherent_state.get_event_data(n) for n in ("subject", "reference")]
    cross = AveragedCrossspectrum.from_events(
        first, second, dt=DT, segment_size=SEGMENT, norm="leahy", silent=True,
    )
    direct = cross.phase_lag()[0]
    selected = (cross.freq >= BAND[0]) & (cross.freq <= BAND[1])
    np.testing.assert_allclose(phase, direct[selected], atol=2e-12)
    # Circularly translate each measured segment by exactly two bins. This
    # preserves every photon and the noise in each independent detector.
    shifted = second.apply_mask(np.arange(len(second.time)))
    segment_start = np.floor(shifted.time / SEGMENT) * SEGMENT
    shifted.time = segment_start + np.mod(shifted.time - segment_start + DELAY_BINS * DT, SEGMENT)
    shifted = shifted.apply_mask(np.argsort(shifted.time))
    shifted.gti = second.gti.copy()
    coherent_state.add_event_data("shifted", shifted)
    moved = service.calculate_time_lags("subject", "shifted", dt=DT, segment_size=SEGMENT, freq_range=BAND)
    assert moved["success"], moved
    edges = np.arange(round(LENGTH / DT) + 1) * DT
    counts = [np.diff(np.searchsorted(stream.time, edges)).reshape(-1, round(SEGMENT / DT)) for stream in (second, shifted)]
    np.testing.assert_array_equal(counts[1], np.roll(counts[0], DELAY_BINS, axis=1))
    expected = phase - 2 * np.pi * freq * DELAY_BINS * DT
    difference = np.angle(np.exp(1j * (_values(moved["data"]["phase_lags"]) - expected)))
    np.testing.assert_allclose(difference, 0, atol=2e-12)
    assert np.isfinite(phase_err).any()
    np.testing.assert_allclose(_values(data["time_lags"]) * 2 * np.pi * freq, phase, rtol=1e-10)
    np.testing.assert_allclose(_values(data["time_lags_err"]) * 2 * np.pi * freq, phase_err, rtol=1e-10)
    assert data["spectrum_type"] == "averaged"
    assert data["n_segments"] == int(LENGTH / SEGMENT)
    assert data["metadata"]["units"]["phase_lags"] == "rad"
    assert data["metadata"]["units"]["phase_lags_err"] == "rad"
    assert "Bendat & Piersol" in data["lag_error_method"]
    assert data["provenance"]["lag_error_method"] == data["lag_error_method"]
    assert data["provenance"]["parameters"]["spectrum_type"] == "averaged"


def test_phase_lag_errors_follow_bendat_piersol_from_the_raw_coherence(
    coherent_state,
):
    """sigma_phi = sqrt((1 - g^2) / (2 g^2 m)), g^2 Stingray's raw coherence."""
    result = TimingService(coherent_state).calculate_time_lags(
        "subject", "reference", dt=DT, segment_size=SEGMENT
    )
    data = result["data"]
    events = [coherent_state.get_event_data(n) for n in ("subject", "reference")]
    cross = AveragedCrossspectrum.from_events(
        *events, dt=DT, segment_size=SEGMENT, norm="leahy", silent=True
    )
    p1, p2 = cross.pds1.unnorm_power, cross.pds2.unnorm_power
    n1, n2 = cross.nphots1, cross.nphots2
    bias = (p1 * p2 - (p1 - n1) * (p2 - n2)) / cross.m
    numerator = np.abs(cross.unnorm_power) ** 2 - bias
    gsq = np.where(numerator < 0, 0, numerator) / (p1 * p2)
    with np.errstate(divide="ignore", invalid="ignore"):
        expected = np.sqrt((1 - gsq) / (2 * gsq * cross.m))
    finite = np.isfinite(expected)
    np.testing.assert_allclose(
        _values(data["phase_lags_err"])[finite], expected[finite], rtol=1e-8
    )
    assert all(value is None for value in np.array(data["phase_lags_err"])[~finite])
    if (~finite).any():
        assert any("lag uncertainties are undefined" in w for w in data["warnings"])


def test_single_cross_spectrum_lags_match_numpy_and_report_no_errors(
    coherent_state,
):
    result = TimingService(coherent_state).calculate_time_lags(
        "subject", "reference", dt=DT, segment_size=None, spectrum_type="single"
    )
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]
    assert data["time_lags_err"] is None
    assert data["phase_lags_err"] is None
    assert data["spectrum_type"] == "single"
    assert data["segment_size"] is None
    assert data["n_segments"] == 1
    assert "phase_lags_err" not in data["metadata"]["units"]
    assert "time_lags_err" not in data["metadata"]["units"]
    assert any("unavailable for a single" in w for w in data["warnings"])
    assert data["lag_error_method"] == "unavailable for a single cross spectrum"

    # Independent reference: bin the events and take arg(conj(F1) F2).
    edges = np.arange(0, LENGTH + DT / 2, DT)
    counts = [
        np.histogram(coherent_state.get_event_data(n).time, edges)[0]
        for n in ("subject", "reference")
    ]
    first, second = (np.fft.rfft(c - c.mean()) for c in counts)
    reference_freq = np.fft.rfftfreq(edges.size - 1, DT)
    freq = np.asarray(data["freq"])
    index = np.searchsorted(reference_freq, freq)
    np.testing.assert_allclose(reference_freq[index], freq, rtol=1e-12)
    expected = np.angle(np.conj(first[index]) * second[index])
    phase = _values(data["phase_lags"])
    difference = np.angle(np.exp(1j * (phase - expected)))
    assert np.max(np.abs(difference)) < 1e-6
    np.testing.assert_allclose(_values(data["time_lags"]) * 2 * np.pi * freq, phase)


def test_single_cross_spectrum_needs_one_common_good_time_interval(
    state_manager,
):
    first, second = _measured_pair()
    gapped = np.array([[0.0, 200.0], [300.0, LENGTH]])
    for name, events in (("a", first), ("b", second)):
        keep = (events.time < 200.0) | (events.time >= 300.0)
        selected = events.apply_mask(keep)
        selected.gti = gapped.copy()
        state_manager.add_event_data(name, selected)
    service = TimingService(state_manager)
    result = service.calculate_time_lags(
        "a", "b", dt=DT, segment_size=None, spectrum_type="single"
    )
    assert not result["success"]
    assert "one continuous common good-time interval" in result["message"]
    # Averaged spectra still use both intervals.
    assert service.calculate_time_lags("a", "b", dt=DT, segment_size=SEGMENT)["success"]


def test_averaged_lags_require_a_segment_size(coherent_state):
    result = TimingService(coherent_state).calculate_time_lags(
        "subject", "reference", dt=DT, segment_size=None
    )
    assert not result["success"]
    assert "segment size" in result["message"]


def _vaughan_nowak(cross, adjust=False):
    """Independent NumPy evaluation of VN97 / Ingram (2019) sec. 5."""
    c2 = np.abs(cross.unnorm_power) ** 2
    p1, p2 = cross.pds1.unnorm_power, cross.pds2.unnorm_power
    n1, n2, m = cross.nphots1, cross.nphots2, cross.m
    s1, s2 = p1 - n1, p2 - n2
    low = (s1 <= 3 * n1 / np.sqrt(m)) | (s2 <= 3 * n2 / np.sqrt(m))
    result = np.full(c2.shape, np.nan)
    for i in np.flatnonzero(~low):
        gamma = 1.0
        for _ in range(40 if adjust else 1):
            bias = 0.0 if m > 500 else (p1[i] * p2[i] - gamma * s1[i] * s2[i]) / m
            numerator = c2[i] - bias
            if numerator <= 0 if adjust else numerator < 0:
                new = 0.0
                break
            new = numerator / (s1[i] * s2[i])
            if abs(new - gamma) < 0.01:
                break
            gamma = new
        result[i] = new
    return result


@pytest.mark.parametrize("adjust", [False, True])
def test_intrinsic_coherence_matches_vaughan_nowak_for_noise_dominated_measurements(
    coherent_state, adjust
):
    if scientific_compatibility._release() < Version("2.3.0"):
        pytest.skip("Intrinsic coherence needs Stingray 2.3.0 or newer")
    result = TimingService(coherent_state).calculate_coherence(
        "subject",
        "reference",
        dt=DT,
        segment_size=SEGMENT,
        intrinsic_adjust_bias=adjust,
    )
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]
    events = [coherent_state.get_event_data(n) for n in ("subject", "reference")]
    cross = AveragedCrossspectrum.from_events(
        *events, dt=DT, segment_size=SEGMENT, norm="leahy", silent=True
    )
    intrinsic = _values(data["intrinsic_coherence"])
    expected = _vaughan_nowak(cross, adjust=adjust)
    np.testing.assert_array_equal(np.isnan(intrinsic), np.isnan(expected))
    np.testing.assert_allclose(intrinsic, expected, rtol=1e-8, equal_nan=True)

    # These independent measured PCUs are noise-dominated on this exact grid;
    # the estimator correctly refuses to assign intrinsic coherence there.
    error = _values(data["intrinsic_coherence_err"])
    assert np.isnan(intrinsic).all() and np.isnan(error).all()
    assert np.any(_values(data["coherence"]) == 0)
    assert any("within 3 sigma of its Poisson level" in w for w in data["warnings"])
    assert data["intrinsic_coherence_unavailable"] is None
    assert data["intrinsic_adjust_bias"] is adjust
    assert data["metadata"]["units"]["intrinsic_coherence"] == "1"
    assert data["provenance"]["parameters"]["intrinsic_adjust_bias"] is adjust


@pytest.mark.parametrize("adjust", [False, True])
def test_intrinsic_coherence_on_independent_nicer_detectors(state_manager, adjust):
    if scientific_compatibility._release() < Version("2.3.0"):
        pytest.skip("Intrinsic coherence requires Stingray 2.3.0 or newer")
    from tests.mission_rxte_timing import nicer_tutorial_pair

    streams = nicer_tutorial_pair()
    for name, stream in zip(("subject", "reference"), streams, strict=True):
        state_manager.add_event_data(name, stream)
    dt, segment = 1 / 16, 16
    response = TimingService(state_manager).calculate_coherence(
        "subject", "reference", dt=dt, segment_size=segment, intrinsic_adjust_bias=adjust,
    )
    assert response["success"], response
    data = response["data"]
    cross = AveragedCrossspectrum.from_events(*streams, dt=dt, segment_size=segment, norm="leahy", silent=True)
    edges = np.arange(round(256 / dt) + 1) * dt
    counts = [np.diff(np.searchsorted(stream.time, edges)).reshape(16, 256) for stream in streams]
    first, second = [np.fft.rfft(row, axis=1)[:, 1:-1] for row in counts]
    np.testing.assert_allclose(cross.unnorm_power, np.mean(first.conj() * second, axis=0), rtol=2e-12, atol=1e-8)
    np.testing.assert_allclose(cross.pds1.unnorm_power, np.mean(abs(first)**2, axis=0), rtol=2e-12)
    np.testing.assert_allclose(cross.pds2.unnorm_power, np.mean(abs(second)**2, axis=0), rtol=2e-12)
    expected = _vaughan_nowak(cross, adjust=adjust)
    np.testing.assert_allclose(_values(data["intrinsic_coherence"]), expected, rtol=1e-8, equal_nan=True)
    # The independent detectors observe the same variable target. On this
    # particular measured interval the median is within 5% of unity. This is
    # an observation-method comparison, not a significance claim.
    assert np.isfinite(expected).all()
    assert abs(np.median(expected) - 1) < 0.05
    assert np.all(_values(data["intrinsic_coherence_err"]) > 0)
    if scientific_compatibility._release() >= Version("2.3.1"):
        direct, error = cross.intrinsic_coherence(adjust_bias=adjust)
        np.testing.assert_allclose(_values(data["intrinsic_coherence"]), direct, rtol=1e-12)
        np.testing.assert_allclose(_values(data["intrinsic_coherence_err"]), error, rtol=1e-12)


def test_intrinsic_coherence_warns_about_few_averages(coherent_state):
    if scientific_compatibility._release() < Version("2.3.0"):
        pytest.skip("Intrinsic coherence needs Stingray 2.3.0 or newer")
    result = TimingService(coherent_state).calculate_coherence(
        "subject", "reference", dt=DT, segment_size=32.0
    )
    assert result["success"], result
    assert any(
        "at least 50 averaged segments; only 16" in w
        for w in result["data"]["warnings"]
    )


def test_intrinsic_coherence_is_unavailable_before_stingray_2_3(coherent_state):
    if scientific_compatibility._release() >= Version("2.3.0"):
        pytest.skip("Run this case on an actual Stingray release before 2.3")
    result = TimingService(coherent_state).calculate_coherence(
        "subject", "reference", dt=DT, segment_size=SEGMENT, output_name="coh"
    )
    assert result["success"], result
    data = result["data"]
    assert data["intrinsic_coherence"] is None
    assert data["intrinsic_coherence_err"] is None
    assert "Stingray 2.3.0 or newer" in data["intrinsic_coherence_unavailable"]
    assert data["intrinsic_coherence_unavailable"] in data["warnings"]
    assert "intrinsic_coherence" not in data["metadata"]["units"]
    assert data["provenance"]["parameters"]["intrinsic_coherence_estimator"] is None
    # The raw coherence is unaffected.
    assert len(data["coherence"]) == len(data["freq"])


@pytest.mark.parametrize("adjust", [False, True])
def test_intrinsic_coherence_installed_release_matches_independent_math(coherent_state, adjust):
    if scientific_compatibility._release() < Version("2.3.0"):
        pytest.skip("Intrinsic coherence requires Stingray 2.3.0 or newer")
    first, second = [coherent_state.get_event_data(n) for n in ("subject", "reference")]
    cross = AveragedCrossspectrum.from_events(first, second, dt=DT, segment_size=SEGMENT, norm="leahy", silent=True)
    value, error = scientific_compatibility.averaged_intrinsic_coherence(cross, adjust)
    np.testing.assert_allclose(value, _vaughan_nowak(cross, adjust=adjust), rtol=1e-8, equal_nan=True)
    if scientific_compatibility._release() >= Version("2.3.1"):
        direct, direct_error = cross.intrinsic_coherence(adjust_bias=adjust)
        np.testing.assert_allclose(value, direct, equal_nan=True)
        np.testing.assert_allclose(error, direct_error, equal_nan=True)


def test_lag_error_method_is_the_same_on_every_release():
    method = scientific_compatibility.averaged_lag_error_method()
    assert method == scientific_compatibility.AVERAGED_LAG_ERROR_METHOD
    assert "error_on_averaged_cross_spectrum" in method


def test_lag_errors_before_2_3_use_the_stingray_2_3_estimator(coherent_state):
    """Use the actually installed release's legacy or native estimator path."""
    events = [coherent_state.get_event_data(n) for n in ("subject", "reference")]
    cross = AveragedCrossspectrum.from_events(*events, dt=DT, segment_size=SEGMENT, norm="leahy", silent=True)
    p1, p2 = cross.pds1.unnorm_power, cross.pds2.unnorm_power
    bias = (p1 * p2 - (p1 - cross.nphots1) * (p2 - cross.nphots2)) / cross.m
    numerator = np.abs(cross.unnorm_power) ** 2 - bias
    gsq = np.where(numerator < 0, 0, numerator) / (p1 * p2)
    with np.errstate(divide="ignore", invalid="ignore"):
        expected = np.sqrt((1 - gsq) / (2 * gsq * cross.m))
    if scientific_compatibility._release() < Version("2.3.0"):
        np.testing.assert_allclose(scientific_compatibility.averaged_phase_lag_errors(cross), expected, rtol=1e-12)
    else:
        assert scientific_compatibility.averaged_phase_lag_errors(cross) is None
    result = TimingService(coherent_state).calculate_time_lags("subject", "reference", dt=DT, segment_size=SEGMENT)["data"]
    freq = np.asarray(result["freq"], dtype=float)
    finite = np.isfinite(expected)
    np.testing.assert_allclose(_values(result["phase_lags_err"])[finite], expected[finite], rtol=1e-12)
    np.testing.assert_allclose(_values(result["time_lags_err"]), _values(result["phase_lags_err"]) / (2 * np.pi * freq), rtol=1e-12)
    assert result["lag_error_method"] == scientific_compatibility.AVERAGED_LAG_ERROR_METHOD


def test_new_lag_and_coherence_fields_survive_project_save_and_reopen(tmp_path, grant_session):
    grant_session.submit(_round_trip_measured_lag_coherence, tmp_path).result(timeout=120)


def _round_trip_measured_lag_coherence(tmp_path):
    from services.project_service import ProjectService
    from services.result_registry import kind_of
    from services.state_manager import StateManager
    coherent_state = _populate_state(StateManager())
    service = TimingService(coherent_state)
    assert service.calculate_time_lags(
        "subject", "reference", dt=DT, segment_size=SEGMENT, output_name="lags"
    )["success"]
    assert service.calculate_time_lags(
        "subject",
        "reference",
        dt=DT,
        segment_size=None,
        spectrum_type="single",
        freq_range=(0.1, 1.0),
        output_name="single lags",
    )["success"]
    assert service.calculate_coherence(
        "subject",
        "reference",
        dt=DT,
        segment_size=SEGMENT,
        intrinsic_adjust_bias=True,
        output_name="coh",
    )["success"]
    names = ("lags", "single lags", "coh")
    originals = {n: coherent_state.get_analysis_result(n) for n in names}
    path = tmp_path / "lags.srproj"
    saved = ProjectService(state_manager=coherent_state).save(
        str(path), grant(path, "write"), {}, None
    )
    assert saved["success"], saved
    reopened = StateManager()
    opened = ProjectService(state_manager=reopened).reopen(
        str(path), grant(path, "read")
    )
    assert opened["success"], opened
    for name in names:
        restored = reopened.get_analysis_result(name)
        assert json.dumps(restored, sort_keys=True) == json.dumps(
            originals[name], sort_keys=True
        )
    assert reopened.get_analysis_result("lags")["phase_lags_err"] is not None
    assert reopened.get_analysis_result("single lags")["phase_lags_err"] is None
    assert reopened.get_analysis_result("coh")["intrinsic_adjust_bias"] is True
    assert kind_of("analysis_results", reopened.get_analysis_result("lags")).key == (
        "time_lags"
    )
    assert kind_of("analysis_results", reopened.get_analysis_result("coh")).key == (
        "coherence"
    )


def test_stored_lag_and_coherence_records_export_as_tables(coherent_state):
    from services.io_utility_service import (
        _analysis_table as build_analysis_result_table,
    )

    service = TimingService(coherent_state)
    service.calculate_time_lags(
        "subject", "reference", dt=DT, segment_size=SEGMENT, output_name="lags"
    )
    service.calculate_coherence(
        "subject", "reference", dt=DT, segment_size=SEGMENT, output_name="coh"
    )
    lags = build_analysis_result_table(coherent_state.get_analysis_result("lags"))
    assert str(lags["phase_lags"].unit) == "rad"
    assert str(lags["phase_lags_err"].unit) == "rad"
    record = coherent_state.get_analysis_result("coh")
    coherence = build_analysis_result_table(record)
    if scientific_compatibility._release() < Version("2.3.0"):
        # Older releases have no intrinsic coherence; the record says so.
        assert "intrinsic_coherence" not in coherence.colnames
        assert record["intrinsic_coherence_unavailable"] == (
            scientific_compatibility.INTRINSIC_COHERENCE_UNAVAILABLE
        )
        return
    assert "intrinsic_coherence" in coherence.colnames
    assert "intrinsic_coherence_err" in coherence.colnames


@pytest.mark.asyncio
async def test_time_lag_route_accepts_a_single_spectrum_without_segment_size(
    coherent_state,
):
    from main import create_app
    from tests.backend_auth import (
        TEST_BACKEND_AUTH_HEADERS,
        TEST_BACKEND_SESSION_SECRET,
    )

    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    app.state.state_manager = coherent_state
    app.state.performance_monitor = None
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers=TEST_BACKEND_AUTH_HEADERS,
    ) as client:
        single = await client.post(
            "/api/timing/time-lags",
            json={
                "event_list_1_name": "subject",
                "event_list_2_name": "reference",
                "dt": DT,
                "spectrum_type": "single",
                "freq_range": [0.1, 1.0],
            },
        )
        coherence = await client.post(
            "/api/timing/coherence",
            json={
                "event_list_1_name": "subject",
                "event_list_2_name": "reference",
                "dt": DT,
                "segment_size": SEGMENT,
                "intrinsic_adjust_bias": True,
            },
        )
        invalid = await client.post(
            "/api/timing/time-lags",
            json={
                "event_list_1_name": "subject",
                "event_list_2_name": "reference",
                "dt": DT,
                "spectrum_type": "segments",
            },
        )
    assert single.status_code == 200
    body = single.json()
    assert body["success"], body
    assert body["data"]["spectrum_type"] == "single"
    assert body["data"]["phase_lags_err"] is None
    assert coherence.json()["data"]["intrinsic_adjust_bias"] is True
    assert invalid.status_code == 422
