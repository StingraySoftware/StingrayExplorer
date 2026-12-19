"""Capture only renderer identity fields from actual RXTE power calculations.

From python-backend run python -m tests.rxte_identity > NEW_FILE.json.
Session, dataset and product IDs and timestamps change with each capture.
"""

from contextlib import redirect_stdout
import json
import sys

import numpy as np
from stingray import Powerspectrum

from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import SHA256, load_observation, reference_events


def capture():
    observation = reference_events()
    curve = observation.to_lc(dt=0.125)
    session = StateManager()
    second = StateManager()
    load_observation(session, "m82")
    load_observation(session, "m82_reloaded")
    load_observation(second, "m82")
    products = {}
    for key, state, source, norm, name in (
        ("original", session, "m82", "leahy", "m82_power"),
        ("alternate", session, "m82_reloaded", "frac", "m82_fractional"),
        ("anonymous", session, "m82", "leahy", None),
        ("repeated", second, "m82", "leahy", "m82_power"),
    ):
        request = dict(
            event_list_name=source,
            expected_dataset_id=state.get_event_identity(source),
            dt=0.125,
            norm=norm,
            output_name=name,
        )
        response = SpectrumService(state).create_power_spectrum(**request)
        assert response["success"], response["message"]
        data = response["data"]
        direct = Powerspectrum(curve, norm=norm)
        np.testing.assert_array_equal(data["freq"], direct.freq)
        np.testing.assert_allclose(data["power"], direct.power, rtol=1e-12, atol=1e-15)
        assert data["inputs"][0]["dataset_id"] == request["expected_dataset_id"]
        fields = ["name", "result_id", "backend_session_id", "created_at"]
        if key == "original":
            fields.extend(["operation", "inputs", "parameters"])
        products[key] = dict(
            request=request, product={field: data[field] for field in fields}
        )
    return dict(observation_sha256=SHA256, products=products)


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        result = capture()
    print(json.dumps(result, indent=2, allow_nan=False))
