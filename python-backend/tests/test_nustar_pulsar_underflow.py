"""Numerical tail and display stress using selected real NuSTAR arrivals.

The explicit phase selection intentionally concentrates measured photons. The
reported ideal-Poisson tail checks numerical behavior only, with the original
TT LOCAL clock metadata and a source-lineage warning retained in every result.
"""

import json
from pathlib import Path

import numpy as np
from scipy.special import erfcx
from stingray.pulse.pulsar import pulse_phase, z_n_events

from services.pulsar_service import PulsarService
from services.state_manager import StateManager
from tests.mission_nustar import EPOCH, OBS_ID, SHA256, magnetar_events


WARNING = "The measured source rows were deliberately phase-selected for a numerical probability stress test; this selection cannot establish astrophysical significance."


def phase_selected_events():
    measured = magnetar_events()
    epoch = int(EPOCH)
    offsets = measured.time - epoch
    intervals = measured.gti - epoch
    lower = np.ceil(intervals[:, 0] / 8) * 8
    upper = np.floor(intervals[:, 1] / 8) * 8
    complete = lower < upper
    lower, upper = lower[complete], upper[complete]
    live = np.zeros(len(offsets), dtype=bool)
    for start, stop in zip(lower, upper, strict=True):
        live |= (offsets >= start) & (offsets < stop)
    keep = live & (np.remainder(offsets / 8, 1) < 1 / 16)
    selected = measured.apply_mask(keep, inplace=False)
    selected.gti = epoch + np.column_stack((lower, upper))
    selected.event_lineage = {
        "operation": "measured_phase_selection",
        "observation_id": OBS_ID,
        "source_sha256": SHA256["A"],
        "parameters": {
            "frequency_hz": .125,
            "reference_time": EPOCH,
            "phase_max_exclusive": 1 / 16,
            "observing_window": "complete 8 s cycles inside recorded GTIs",
        },
        "warnings": [WARNING],
    }
    assert len(selected.time) == 790 and len(selected.gti) == 45
    assert np.diff(selected.gti).sum() == 3224 * 8
    return selected


def actual_underflow_views():
    selected = phase_selected_events()
    state = StateManager()
    state.add_event_data("phase-selected-stress", selected)
    common = dict(
        event_list_name="phase-selected-stress",
        expected_event_list_id=state.get_event_identity("phase-selected-stress"),
        reference_time=EPOCH, nbin=4,
    )
    service = PulsarService(state)
    responses = {
        "search": service.search(dict(
            common, output_name="underflow-search", frequency_min=.125 - 1024e-5,
            frequency_max=.125 + 1024e-5, frequency_count=2049, nharm=2, method="z2_n",
        )),
        "fold": service.fold(dict(common, output_name="underflow-fold", frequency=.125)),
        "phaseogram": service.phaseogram(dict(
            common, output_name="underflow-phaseogram", frequency=.125, nt=20,
        )),
    }
    for name, response in responses.items():
        assert response["success"], (name, response["message"])
        assert WARNING in response["data"]["warnings"]
    return selected, {name: response["data"] for name, response in responses.items()}


def test_measured_phase_selection_underflow_capture_matches_independent_math():
    capture = json.loads((Path(__file__).parents[2] / "src/test/nustarPulsarUnderflow.json").read_bytes())
    selected, views = actual_underflow_views()
    x = np.asarray(selected.time - int(EPOCH), dtype=float)
    grid = np.linspace(.125 - 1024e-5, .125 + 1024e-5, 2049)
    independent = np.asarray([z_n_events(pulse_phase(x, f), 2) for f in grid])
    assert np.argmax(independent) == 1024
    candidate = views["search"]["candidates"][0]
    assert candidate["index"] == 1024 and candidate["frequency"] == .125
    np.testing.assert_allclose(candidate["statistic"], independent[1024], rtol=2e-12)
    # Closed-form chi-square df=4 log survival, including its finite tail
    # long after the ordinary floating-point probability underflows to zero.
    z = independent[1024] / 2
    search_log = -z + np.log1p(z)
    display = views["search"]["display"]
    position = display["frequency_indices"].index(1024)
    assert len(display["frequency_indices"]) < len(grid)
    assert views["search"]["inference"]["local_p_values"][position] == 0
    np.testing.assert_allclose(views["search"]["inference"]["local_log_p_values"][position], search_log, rtol=2e-12)
    np.testing.assert_allclose(views["search"]["arrays"]["statistics"], independent[display["frequency_indices"]], rtol=2e-12, atol=2e-10)
    unavailable = views["search"]["candidates"][1:]
    assert any(row["local_p_value"] is None for row in unavailable)

    statistic = 3 * len(x)
    ef_log = -statistic / 2 + np.log(erfcx(np.sqrt(statistic / 2)) + 2 * np.sqrt(statistic / 2 / np.pi))
    for name in ("fold", "phaseogram"):
        view = views[name]
        np.testing.assert_array_equal(view["arrays"]["counts"], [len(x), 0, 0, 0])
        assert view["inference"]["local_p_values"] == [0]
        np.testing.assert_allclose(view["inference"]["local_log_p_values"], [ef_log], rtol=2e-12)
        assert view["inference"]["global_p_value"] is None

    for kind, view in views.items():
        recorded = capture[kind]
        # Identity belongs to the previously captured real run. Compare
        # measured projections, model controls and all probability statuses.
        for field in view["arrays"]:
            np.testing.assert_allclose(view["arrays"][field], recorded["arrays"][field], rtol=2e-12, atol=2e-10)
        for field in ("local_p_values", "local_log_p_values"):
            for measured, saved in zip(view["inference"][field], recorded["inference"][field], strict=True):
                if measured is None:
                    assert saved is None
                else:
                    np.testing.assert_allclose(measured, saved, rtol=2e-12)
        assert view["inference"]["local_probability_status"] == recorded["inference"]["local_probability_status"]
