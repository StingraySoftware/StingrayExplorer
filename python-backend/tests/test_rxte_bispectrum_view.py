"""Generate via python -m tests.test_rxte_bispectrum_view > NEW.json."""

import asyncio
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys

from packaging.version import Version
import numpy as np
import stingray
from stingray import Lightcurve
from stingray.bispectrum import Bispectrum

from services.state_manager import StateManager
from tests.mission_rxte import SHA256, load_observation, reference_events
from tests.rxte_bispectrum_cases import bispectrum_cases
from tests.test_process_jobs import _client, worker_application
from tests.test_rxte_bispectrum_grid import independent


def verify(data):
    events = reference_events()
    dt = 1049 * 2**-20
    assert data["dt"] == dt and data["requested_dt"] == 0.001
    assert (
        data["maxlag"] == 4
        and data["window"] == "uniform"
        and data["scale"] == "unbiased"
    )
    assert len(set(data["warnings"])) == len(data["warnings"])
    assert any("time resolution" in w for w in data["warnings"])
    counts, moments, spectrum = independent(events, dt, 4)
    assert any(f"{len(counts)} complete bins" in w for w in data["warnings"])
    np.testing.assert_array_equal(data["lags"], np.arange(-4, 5) * dt)
    np.testing.assert_allclose(data["freq"], np.arange(-4, 5) / (8 * dt), rtol=1e-14)
    measured = data["bispec_mag"] * np.exp(1j * np.asarray(data["bispec_phase"]))
    np.testing.assert_allclose(measured, spectrum, rtol=1e-12, atol=1e-13)
    # The unmodified 2.2–2.2.2 constructor cannot run on SciPy 1.17.
    if Version(stingray.__version__) >= Version("2.2.3"):
        origin = events.gti[0, 0]
        curve = Lightcurve(
            origin + (np.arange(len(counts)) + 0.5) * dt,
            counts,
            dt=dt,
            gti=[[origin, origin + len(counts) * dt]],
            mjdref=events.mjdref,
            skip_checks=True,
        )
        direct = Bispectrum(curve, maxlag=4, window="uniform", scale="unbiased")
        np.testing.assert_allclose(direct.cum3, moments, rtol=1e-12, atol=1e-13)
        for key in ("freq", "lags", "bispec_phase", "bispec_mag"):
            np.testing.assert_allclose(
                data[key], getattr(direct, key), rtol=1e-12, atol=1e-13
            )


async def capture():
    state = StateManager()
    load_observation(state)
    cases = bispectrum_cases(state)
    for app in worker_application(state):
        async with await _client(app) as client:
            catalogue = (await client.get("/api/data/")).json()["data"]
            path = "/api/timing/bispectrum"
            response = (await client.post(path, json=cases["m82"])).json()
            assert response["success"], response["message"]
            data = response["data"]
            assert data["warnings"] == response["warnings"]
            verify(data)
            rejected = (await client.post(path, json=cases["gapped"])).json()
            assert (
                not rejected["success"]
                and "continuous good-time interval" in rejected["message"]
            )
    return dict(
        observation_sha256=SHA256,
        stingray=stingray.__version__,
        events=catalogue,
        request=cases["m82"],
        data=data,
    )


def test_bispectrum_view():
    current = asyncio.run(capture())
    saved = json.loads(
        (
            Path(__file__).resolve().parents[2] / "src/test/rxteBispectrum.json"
        ).read_bytes()
    )
    verify(saved["data"])
    for record in (current, saved):
        assert record["observation_sha256"] == SHA256
        ids = {e["name"]: e["dataset_id"] for e in record["events"]}
        assert ids["m82"] == record["request"].pop("expected_dataset_id")
        assert ids["m82"] == record["data"]["provenance"]["input_source"]["dataset_id"]
    assert current["request"] == saved["request"]


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        result = asyncio.run(capture())
    print(json.dumps(result, indent=2, allow_nan=False))
