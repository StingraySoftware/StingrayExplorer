"""RXTE PCA photon phases, independent Fourier estimates and propagated errors."""

from copy import deepcopy
from decimal import Decimal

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


def _measured_arrivals(frequency, conditional):
    raw = reference_events()
    origin = raw.gti[0, 0]
    seconds = raw.time - origin
    # The second selection exercises two measured cycles across a gap.
    # This explicit phase cut cannot be used to claim a pulsation.
    keep = (
        ((seconds % 1 >= 0.125) & (seconds % 1 < 0.375)) if conditional else raw.pi < 64
    )
    source = raw.apply_mask(keep, inplace=False)
    windows = np.array([[0, 16], [32, 48]])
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
