"""Independent spin-polynomial checks on a gapped, two-sided observing window."""

from copy import deepcopy
from decimal import Decimal, localcontext
from fractions import Fraction

import numpy as np
import pytest
from scipy.optimize import brentq
from stingray.pulse.pulsar import pulse_phase

from services.pulsar_math import (
    compute_pulsar_fold,
    compute_pulsar_phaseogram,
    compute_pulsar_search,
    validate_pulsar_request,
)
from services.pulsar_products import (
    build_pulsar_record,
    build_pulsar_view,
    capture_pulsar_source_snapshot,
    validate_pulsar_product,
    validate_pulsar_view,
)
from services.state_manager import StateManager
from tests.mission_rxte import local_epoch_events, reference_events


GTIS = np.array([[0, 3.125], [5, 10.25]])
PARAMS = dict(reference_time="4", nbin=8, fdot=-0.125, fddot=0.046875)


@pytest.fixture(scope="module")
def measured():
    raw = local_epoch_events()
    assert raw.gti[0, 0] < GTIS[0, 0] and GTIS[-1, 1] < raw.gti[0, 1]
    # Keep measured arrivals throughout the chosen interval, including those
    # in the explicitly excluded middle window, to test GTI filtering too.
    events = raw.apply_mask((raw.time >= 0) & (raw.time < GTIS[-1, 1]))
    events.gti = GTIS.copy()
    assert np.count_nonzero((events.time >= 3.125) & (events.time < 5)) > 0
    return events


def observed(events):
    times = events.time
    return times[(times < 3.125) | ((times >= 5) & (times < 10.25))]


def rational(value):
    return Fraction(*value.as_integer_ratio())


def phase(x, f=2):
    return f * x - x**2 / 16 + x**3 / 128


def exposure(left, right, f=2):
    result = np.zeros(8)
    for start, stop in GTIS - 4:
        lo, hi = max(start, left), min(stop, right)
        if lo >= hi:
            continue
        crossings = range(
            int(np.floor(8 * phase(lo, f))) + 1, int(np.ceil(8 * phase(hi, f)))
        )
        edges = [
            lo,
            *[
                brentq(lambda x: phase(x, f) - i / 8, lo, hi, xtol=1e-14)
                for i in crossings
            ],
            hi,
        ]
        mid = (np.array(edges[1:]) + edges[:-1]) / 2
        np.add.at(result, np.floor(8 * phase(mid, f)).astype(int) % 8, np.diff(edges))
    return result


def test_derivative_phaseogram_keeps_exact_edges_and_correct_exposure(measured):
    settings = dict(**PARAMS, frequency=2.0, nt=7)
    result = compute_pulsar_phaseogram(measured.time, GTIS, settings)
    arrays = result["arrays"]
    relative = observed(measured) - 4
    indices = [int((phase(rational(x)) % 1) * 8) for x in relative]
    expected = np.histogram2d(
        relative, indices, bins=[arrays["time_edges"], np.arange(9)]
    )[0]
    np.testing.assert_array_equal(arrays["counts_matrix"], expected)
    for i, row in enumerate(arrays["exposure_matrix"]):
        np.testing.assert_allclose(
            row, exposure(*arrays["time_edges"][i : i + 2]), rtol=0, atol=2e-14
        )
    np.testing.assert_allclose(
        arrays["exposure"], exposure(-4, 6.25), rtol=0, atol=3e-14
    )
    assert result["inference"]["local_p_values"] == [None]
    check_record(measured, "pulsar_phaseogram", settings, result)


def check_record(measured, kind, settings, result):
    state = StateManager()
    state.add_event_data("measured", measured)
    source_id = state.get_event_identity("measured")
    snapshot = capture_pulsar_source_snapshot(
        measured,
        {"name": "measured", "result_id": source_id, "backend_session_id": state.session_id},
    )
    record = build_pulsar_record(
        kind=kind,
        name="pulse",
        backend_session_id=state.session_id,
        request_dict=dict(
            **settings,
            output_name="pulse",
            event_list_name="measured",
            expected_event_list_id=source_id,
        ),
        math_result=result,
        source_snapshot=snapshot,
    )
    validate_pulsar_view(build_pulsar_view(record), record)
    tampered = deepcopy(record)
    for values in tampered["settings"].values():
        values["fdot"] *= -1
    with pytest.raises(ValueError):
        validate_pulsar_product(tampered)


@pytest.mark.parametrize("method", ["epoch_folding", "z2_n"])
def test_search_derivatives_apply_at_every_frequency(measured, method):
    settings = dict(
        **PARAMS,
        frequency_min=1.5,
        frequency_max=2.5,
        frequency_count=5,
        method=method,
        nharm=2,
    )
    result = compute_pulsar_search(measured.time, GTIS, settings)
    for i, f in enumerate(np.linspace(1.5, 2.5, 5)):
        relative = observed(measured) - 4
        p = np.asarray([float(phase(rational(x), rational(f)) % 1) for x in relative])
        stingray_phases = pulse_phase(np.asarray(relative, dtype=float), f, -0.125, 0.046875)
        np.testing.assert_allclose(stingray_phases, p, atol=8e-15, rtol=0)
        counts = np.histogram(p, bins=np.arange(9) / 8)[0]
        if method == "epoch_folding":
            stat = np.sum((counts - counts.mean()) ** 2 / counts.mean())
        else:
            stat = (
                sum(abs(np.exp(2j * np.pi * h * p).sum()) ** 2 for h in (1, 2))
                * 2
                / len(p)
            )
        np.testing.assert_allclose(result["arrays"]["statistics"][i], stat, atol=1e-12)
        np.testing.assert_allclose(
            result["arrays"]["exposure_profiles"][i],
            exposure(-4, 6.25, f),
            atol=3e-14,
            rtol=0,
        )
    assert result["inference"]["local_p_values"] == [None] * 5
    check_record(measured, "pulsar_search", settings, result)


def test_spin_down_tiny_last_phase_arc_and_zero_derivative_compatibility(measured):
    photon = observed(measured)[observed(measured) > 1][0]
    # Select one actual photon with a reference-coordinate shift making its
    # offset exactly 1 s. The sub-ULP GTI boundary is a deliberately selected
    # numerical stress window, entirely within the recorded exposure.
    offset = photon - 1
    arrival = np.array([photon - offset], dtype=float)
    assert arrival[0] == 1 and measured.gti[0, 0] < offset < photon < measured.gti[0, 1]
    end = np.nextafter(1.0, np.inf)
    result = compute_pulsar_fold(
        arrival, [[0, end]], dict(frequency=1.25, fdot=-0.5, nbin=8)
    )
    # Exactly one cycle at 1 s. The last ULP belongs to bin zero.
    assert result["arrays"]["counts"][0] == 1
    assert result["arrays"]["exposure"].sum() == pytest.approx(end, abs=4e-16)
    old = compute_pulsar_fold(measured.time, GTIS, dict(frequency=2))
    zero = compute_pulsar_fold(measured.time, GTIS, dict(frequency=2, fdot=0.0, fddot=0.0))
    assert old["settings"] == zero["settings"]
    assert old["algorithm"] == zero["algorithm"]
    for key in old["arrays"]:
        np.testing.assert_array_equal(old["arrays"][key], zero["arrays"][key])


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"fdot": -1.0}, "instantaneous frequency"),
        ({"fdot": -2.0, "fddot": 1.0}, "instantaneous frequency"),
        ({"fdot": 1e-6, "frequency": 100000.0}, "crossing"),
        ({"fdot": np.nan}, "finite"),
    ],
)
def test_preflight_refuses_invalid_or_excessive_spin_models(measured, changes, message):
    with pytest.raises(ValueError, match=message):
        validate_pulsar_request(
            "fold", measured.time, GTIS, {"frequency": 2.0, "nbin": 32, **changes}
        )


def test_one_ulp_window_and_large_exact_epoch_preserve_exposure():
    raw = reference_events()
    unique, multiplicity = np.unique(raw.time, return_counts=True)
    index = np.flatnonzero(multiplicity[:-1] == 1)[0]
    start, following = map(float, unique[index:index + 2])
    assert raw.gti[0, 0] < start < following < raw.gti[0, 1]
    stop = np.nextafter(start, np.inf)
    with localcontext() as context:
        context.prec = 100
        epoch = str(Decimal.from_float(start) - 1)
    assert following >= stop
    settings = dict(reference_time=epoch, frequency=1.25, fdot=-0.5, nbin=8)
    arrivals = np.array([start, following])
    result = compute_pulsar_fold(
        arrivals,
        [[start, stop]],
        settings,
    )
    np.testing.assert_array_equal(result["arrays"]["counts"], [1, *([0] * 7)])
    np.testing.assert_array_equal(
        result["arrays"]["exposure"], [stop - start, *([0] * 7)]
    )
    # The next distinct measured arrival supplies an exact half-open end
    # boundary in a second extraction on the original absolute RXTE clock.
    boundary = compute_pulsar_fold(arrivals, [[start, following]], settings)
    np.testing.assert_array_equal(boundary["arrays"]["counts"], [1, *([0] * 7)])
    assert sum(boundary["arrays"]["exposure"]) == pytest.approx(following - start, abs=1e-14)


def test_large_exposure_honors_cancellation_between_crossing_blocks(measured):
    from services.psd_fit_math import FitCancelled

    checks = iter((False, False, True))
    with pytest.raises(FitCancelled):
        compute_pulsar_fold(
            measured.time[measured.time < 10],
            [[0.0, 10.0]],
            dict(frequency=1000.0, fdot=0.25, nbin=32),
            cancel_check=lambda: next(checks),
        )
