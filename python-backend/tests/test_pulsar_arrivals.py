"""RXTE PCA photon phases, independent Fourier estimates and propagated errors."""

from copy import deepcopy
from decimal import Decimal
import hashlib
import json

from astropy import units as u
import numpy as np
import pytest
from stingray.pulse.pulsar import fold_events, pulse_phase

from services.io_utility_service import IOUtilityService
from services.project_service import ProjectService
from services.pulsar_math import compute_pulsar_phaseogram
from services.pulsar_products import validate_pulsar_product, validate_pulsar_view
from services.pulsar_service import PulsarService
from services.state_manager import StateManager
from tests.mission_rxte import reference_events
from tests.mission_session import grant, grant_session as grant_session
from tests.pulsar_export_reference import _assert_complete_export, _read_export


def _measured_arrivals(frequency, conditional, *, selected_only=False):
    raw = reference_events()
    origin = raw.gti[0, 0]
    seconds = raw.time - origin
    # The second selection exercises two measured cycles across a gap.
    # This explicit phase cut cannot be used to claim a pulsation.
    keep = (
        ((seconds % 1 >= 0.125) & (seconds % 1 < 0.375)) if conditional else raw.pi < 64
    )
    windows = np.array([[0, 16], [32, 48]])
    if selected_only:
        # Match the actual native derived-event selection: only photons in
        # the two declared half-open observed intervals enter the source.
        keep &= np.logical_or.reduce(
            [(seconds >= start) & (seconds < stop) for start, stop in windows]
        )
    source = raw.apply_mask(keep, inplace=False)
    source.gti = origin + windows
    assert source.gti[-1, 1] < raw.gti[0, 1]
    state = StateManager()
    state.add_event_data("source", source)
    result = PulsarService(state).phaseogram(
        dict(
            event_list_name="source",
            expected_event_list_id=state.get_event_identity("source"),
            reference_time=str(Decimal.from_float(float(origin))),
            frequency=frequency,
            nt=3,
            nbin=16,
            output_name="arrivals",
            measure_arrivals=True,
        )
    )
    assert result["success"], result["message"]
    view = result["data"]
    rows = view["arrival_times"]
    assert rows[1] == {"status": "no_exposure"}

    def peak(values):
        return (-np.angle(np.fft.rfft(values)[1]) / (2 * np.pi) + 1 / 32) % 1

    record = state.get_analysis_result("arrivals")
    for start, stop in windows:
        i = start // 16
        selected = keep & (seconds >= start) & (seconds < stop)
        times = np.asarray(seconds[selected], dtype=float)
        phases = times * frequency % 1
        counts = np.bincount((phases * 16).astype(int), minlength=16)
        np.testing.assert_array_equal(pulse_phase(times, frequency), phases)
        _, folded, errors = fold_events(
            times,
            frequency,
            nbin=16,
            ref_time=0,
            expocorr=False,
            gti=np.array([[start, stop]]),
        )
        np.testing.assert_array_equal(folded, counts)
        np.testing.assert_allclose(errors, np.sqrt(counts))
        np.testing.assert_array_equal(record["arrays"]["counts_matrix"][i], counts)
        np.testing.assert_array_equal(
            record["arrays"]["exposure_matrix"][i], np.ones(16)
        )
        strength = abs(np.fft.rfft(counts)[1])
        if i == 2 and not conditional:
            assert strength < 3 * np.sqrt(counts.sum())
            assert rows[i] == {"status": "weak_fundamental"}
            continue
        assert strength >= 3 * np.sqrt(counts.sum())
        phase = peak(counts)
        derivative = [
            (peak(counts + step) - peak(counts - step)) / 0.002
            for step in np.eye(16) * 0.001
        ]
        sigma = np.sqrt(np.dot(counts, np.square(derivative)))
        cycle = round((start + 8) * frequency - phase)
        assert rows[i]["cycle"] == cycle
        assert rows[i]["time_offset"] == pytest.approx(
            (cycle + phase) / frequency, rel=0, abs=1e-14
        )
        assert rows[i]["time_error"] == pytest.approx(sigma / frequency, rel=1e-8)
        assert rows[i]["phase_error"] == pytest.approx(sigma, rel=1e-8)
        assert rows[i]["phase"] == pytest.approx(phase, rel=0, abs=1e-14)
    validate_pulsar_view(view, record)
    return state, view


@pytest.mark.parametrize("frequency,conditional", [(0.25, False), (1.0, True)])
def test_arrivals_use_recorded_epoch_and_skip_gap(frequency, conditional):
    state, view = _measured_arrivals(frequency, conditional)
    record = state.get_analysis_result("arrivals")
    for product, validate in [
        (record, validate_pulsar_product),
        (view, validate_pulsar_view),
    ]:
        altered = deepcopy(product)
        altered["arrival_times"][0]["time_offset"] += 1
        with pytest.raises(ValueError):
            validate(altered)


def _reopen_export(tmp_path, format_name):
    state, view = _measured_arrivals(1.0, True)
    project = tmp_path / "source.srproj"
    saved = ProjectService(state).save(str(project), grant(project, "write"), {})
    assert saved["success"], saved["message"]
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(project), grant(project, "read"))
    assert opened["success"], opened["message"]
    record = state.get_analysis_result("arrivals")
    validate_pulsar_view(view, restored.get_analysis_result("arrivals"))
    path = tmp_path / f"pulse_times.{format_name}"
    receipt = IOUtilityService(restored).export_object(
        "analysis_result",
        "arrivals",
        format_name,
        str(path),
        grant(path, "write"),
        expected_result_id=record["result_id"],
    )
    assert receipt["success"], receipt
    table, metadata = _read_export(path, format_name)
    _assert_complete_export(record, table, metadata)
    assert metadata["pulsar_product"]["arrival_times"] == record["arrival_times"]
    for column in ("time_offset", "time_error", "phase", "phase_error", "cycle"):
        values = np.ma.asarray(table["toa_" + column])
        np.testing.assert_array_equal(np.ma.getmaskarray(values), [False, True, False])
        np.testing.assert_array_equal(
            values.compressed(),
            [row[column] for row in record["arrival_times"] if column in row],
        )
    assert table["toa_time_error"].unit == table["toa_time_offset"].unit == u.s
    np.testing.assert_allclose(
        table["toa_time_offset"][[0, 2]],
        [8.25781646064282, 40.2451356244845],
        rtol=0,
        atol=1e-14,
    )


@pytest.mark.parametrize("format_name", ["ecsv", "json", "fits"])
def test_arrival_export_preserves_masked_rows_and_offsets(
    tmp_path, grant_session, format_name
):
    grant_session.submit(_reopen_export, tmp_path, format_name).result()


def _native_json_numbers(value):
    """Preserve actual JS Number values through the JSON wire representation.

    JSON.stringify writes integral finite Numbers as integer tokens, even
    when the backend originally returned a float (for example 1.0 or 0.0).
    Keep the observed scientific values, including the zero-exposure mask.
    """

    def number(token):
        value = float(token)
        return int(value) if value.is_integer() and abs(value) < 1e21 else value

    return json.loads(json.dumps(value, allow_nan=False), parse_float=number)


def test_complete_measured_arrival_product_accepts_integral_exposure_json():
    state, _ = _measured_arrivals(0.25, False)
    record = deepcopy(state.get_analysis_result("arrivals"))
    for key in ("exposure", "exposure_matrix"):
        wire = _native_json_numbers(np.asarray(record["arrays"][key]).tolist())
        assert np.asarray(wire).dtype.kind == "i"
        np.testing.assert_array_equal(wire, record["arrays"][key])
        record["arrays"][key] = wire
    validate_pulsar_product(record)


def _save_actual_integral_renderer(tmp_path):
    from tests.test_pulsar_independent_persistence import (
        _assert_fold_physics,
        _exact_tree,
        _renderer,
    )

    state, view = _measured_arrivals(0.25, False, selected_only=True)
    source_id = state.get_event_identity("source")
    source = state.get_event_data("source")
    settings = view["settings"]["effective"]
    assert len(source.time) == view["input_summary"]["selected_event_count"] == 609
    for name, frequency in (("integral_fold", 0.25), ("fractional_fold", 0.27)):
        answer = PulsarService(state).fold(
            dict(
                event_list_name="source",
                expected_event_list_id=source_id,
                reference_time=settings["reference_time"],
                frequency=frequency,
                nbin=16,
                output_name=name,
            )
        )
        assert answer["success"], answer
        _assert_fold_physics(state.get_analysis_result(name))

    names = ("arrivals", "integral_fold", "fractional_fold")
    originals = {name: deepcopy(state.get_analysis_result(name)) for name in names}
    renderer = _renderer(state, names)
    wire = _native_json_numbers(renderer)
    assert (
        np.asarray(wire["arrivals"]["result"]["arrays"]["exposure_matrix"]).dtype.kind
        == "i"
    )
    assert (
        np.asarray(wire["integral_fold"]["result"]["arrays"]["exposure"]).dtype.kind
        == "i"
    )
    assert (
        np.asarray(wire["fractional_fold"]["result"]["arrays"]["exposure"]).dtype.kind
        == "f"
    )
    assert wire == renderer
    workspace = {
        "version": 1,
        "fields": {"Pulsar:unsentName": "next_arrival"},
        "path": "/pulsar/phaseogram",
    }
    path = tmp_path / "actual-arrivals.srproj"
    saved = ProjectService(state).save(str(path), grant(path, "write"), wire, workspace)
    assert saved["success"], saved
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(path), grant(path, "read"))
    assert opened["success"], opened
    assert opened["data"]["renderer"] == wire
    assert opened["data"]["workspace"] == workspace
    assert restored.get_event_identity("source") == source_id
    for field in ("time", "pi", "gti"):
        np.testing.assert_array_equal(
            getattr(restored.get_event_data("source"), field), getattr(source, field)
        )
    for name in names:
        record = restored.get_analysis_result(name)
        _exact_tree(record, originals[name])
        validate_pulsar_view(wire[name]["result"], record)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest

    record = restored.get_analysis_result("arrivals")
    assert [row["status"] for row in record["arrival_times"]] == [
        "measured",
        "no_exposure",
        "weak_fundamental",
    ]
    destination = tmp_path / "actual-arrivals.ecsv"
    exported = IOUtilityService(restored).export_object(
        "analysis_result",
        "arrivals",
        "ecsv",
        str(destination),
        grant(destination, "write"),
        expected_result_id=record["result_id"],
    )
    assert exported["success"], exported
    table, metadata = _read_export(destination, "ecsv")
    _assert_complete_export(record, table, metadata)
    assert metadata["pulsar_product"]["arrival_times"] == record["arrival_times"]
    for column in ("time_offset", "time_error", "phase", "phase_error", "cycle"):
        actual = np.ma.asarray(table["toa_" + column])
        np.testing.assert_array_equal(np.ma.getmaskarray(actual), [False, True, True])
        np.testing.assert_array_equal(
            actual.compressed(), [record["arrival_times"][0][column]]
        )
    assert table["toa_time_error"].unit == table["toa_time_offset"].unit == u.s


def test_native_integral_exposure_renderer_saves_and_reopens_measured_arrivals_and_fold(
    tmp_path, grant_session
):
    grant_session.submit(_save_actual_integral_renderer, tmp_path).result(timeout=60)


def test_arrivals_follow_spin_derivatives_at_the_instantaneous_frequency():
    raw = reference_events()
    origin = raw.gti[0, 0]
    times = raw.time[raw.pi < 64]
    product = compute_pulsar_phaseogram(
        times,
        origin + np.array([[0, 16]]),
        dict(frequency=0.25, fdot=-1 / 512, nt=1, nbin=16, measure_arrivals=True),
    )
    selected = (times >= origin) & (times < origin + 16)
    seconds = times[selected] - origin
    phases = (seconds / 4 - seconds**2 / 1024) % 1
    counts = np.bincount((phases * 16).astype(int), minlength=16)
    np.testing.assert_array_equal(product["arrays"]["counts_matrix"][0], counts)
    row = product["arrival_times"][0]
    t = row["time_offset"]
    assert t / 4 - t**2 / 1024 == pytest.approx(row["cycle"] + row["phase"], abs=1e-13)
    assert row["phase_error"] == pytest.approx(row["time_error"] * (0.25 - t / 512))


def test_arrivals_withhold_sparse_flat_and_unexposed_phase_bins():
    raw = reference_events()
    for duration, reason in [
        (1, "sparse_profile"),
        (16, "weak_fundamental"),
        (0.5, "incomplete_phase"),
    ]:
        product = compute_pulsar_phaseogram(
            raw.time,
            raw.gti[0, 0] + np.array([[0, duration]]),
            dict(frequency=1, nt=1, nbin=16, measure_arrivals=True),
        )
        assert product["arrival_times"] == [{"status": reason}]
