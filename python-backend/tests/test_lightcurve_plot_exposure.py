"""Reproduce the measured M82 renderer examples using real service projections."""

import json
from pathlib import Path

import numpy as np
from stingray import Lightcurve

from services.lightcurve_service import LightcurveService
from services.state_manager import StateManager
from tests.mission_rxte import SHA256, reference_events
from tests.test_curve_corrections import measured_fits


def projections(directory):
    events = reference_events()
    edges = float(events.gti[0, 0]) + 1 + np.arange(13) / 20
    counts = np.diff(np.searchsorted(events.time, edges))
    pick = np.r_[0:6, 8:12]
    cut = Lightcurve(
        (edges[pick] + edges[pick + 1]) / 2, counts[pick], dt=0.05,
        mjdref=events.mjdref, gti=edges[[[0, 6], [8, 12]]],
    )
    curve, _, _ = measured_fits(directory / "m82-preview.lc", fractions=[1] * 5 + [0.5] + [1] * 6)
    state = StateManager()
    state.add_lightcurve_data("cut", cut)
    state.add_lightcurve_data("live", curve)
    service = LightcurveService(state)

    def plot(name, cap):
        response = service.get_lightcurve_data(name, max_points=cap)
        assert response["success"], response
        data = response["data"]
        return {key: data[key] for key in (
            "name", "dt", "n_bins", "time", "counts", "plot_stride", "n_accepted",
            "plot_gap_before", "plot_exposure_accepted",
        ) if key in data}

    return {"sha256": SHA256, "cut": plot("cut", 5), "full": plot("live", 0), "stride": plot("live", 6)}


def test_renderer_series_match_rxte_service(tmp_path):
    path = Path(__file__).resolve().parents[2] / "src/test/rxtePlotSeries.json"
    assert projections(tmp_path) == json.loads(path.read_text())
