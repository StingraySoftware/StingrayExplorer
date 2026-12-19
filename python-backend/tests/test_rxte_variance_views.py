"""Exercise the actual excess variance form settings and compare every band.

Run python -m tests.test_rxte_variance_views > NEW_FILE.json.
"""

import asyncio
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys

import numpy as np
import pytest
from scipy.special import gammaincinv, ndtr
import stingray
from stingray.utils import excess_variance
from stingray.varenergyspectrum import ExcessVarianceSpectrum

from services.state_manager import StateManager
from tests.mission_rxte import SHA256, load_observation, reference_events
from tests.test_process_jobs import _client, worker_application


def compare(events, request, data):
    dt = request["bin_time"]
    normalization = request["normalization"]
    direct = ExcessVarianceSpectrum(
        events,
        [0, 0.5 / dt],
        (0.5, 10, 5, "lin"),
        bin_time=dt,
        normalization=normalization,
    )
    np.testing.assert_array_equal(data["energy"], direct.energy)
    edges = events.gti[0, 0] + np.arange(round(99 / dt) + 1) * dt
    assert edges[-1] <= events.gti[0, 1] < edges[-1] + dt
    for i, (lo, hi) in enumerate(direct.energy_intervals):
        curve = direct._construct_lightcurves((lo, hi), exclude=False, only_base=True)
        measured = events.time[(events.energy >= lo) & (events.energy < hi)]
        counts = np.diff(np.searchsorted(measured, edges))
        np.testing.assert_array_equal(curve.counts, counts)
        expected = excess_variance(curve, normalization)
        lower = np.zeros(len(counts))
        lower[counts > 0] = gammaincinv(counts[counts > 0], ndtr(-1))
        upper = gammaincinv(counts + 1, ndtr(1))
        noise = np.mean(((upper - lower) / 2) ** 2)
        variance = np.mean((counts - counts.mean()) ** 2) - noise
        error = (
            np.sqrt((2 * noise**2 + 4 * noise * variance) / len(counts))
            if variance > 0
            else np.nan
        )
        if normalization == "fvar":
            error = (
                error / (2 * counts.mean() * np.sqrt(variance))
                if variance > 0
                else np.nan
            )
            variance = np.sqrt(variance) / counts.mean() if variance > 0 else np.nan
        np.testing.assert_allclose(expected, [variance, error], rtol=2e-12, atol=2e-14)
        for field, value in zip(("spectrum", "spectrum_error"), expected, strict=True):
            if np.isfinite(value):
                assert data[field][i] == value
            else:
                assert data[field][i] is None


async def capture():
    state = StateManager()
    load_observation(state)
    raw = reference_events()
    start, stop = raw.gti[0]
    events = raw.apply_mask((raw.time >= start) & (raw.time < stop))
    events.gti = raw.gti
    result = {"observation_sha256": SHA256, "stingray": stingray.__version__}
    for app in worker_application(state):
        async with await _client(app) as client:
            result["events"] = (await client.get("/api/data/")).json()["data"]
            for key, dt, norm in (
                ("default", 0.1, "fvar"),
                ("signed", 0.1, "none"),
                ("coarse", 1, "fvar"),
            ):
                request = dict(
                    event_list_name="m82",
                    expected_dataset_id=state.get_event_identity("m82"),
                    energy_min=0.5,
                    energy_max=10,
                    n_bands=5,
                    bin_time=dt,
                    log_bands=False,
                    normalization=norm,
                )
                response = (
                    await client.post("/api/varenergy/excess-variance", json=request)
                ).json()
                assert response["success"], response["message"]
                data = response["data"]
                compare(events, request, data)
                assert (
                    sum(v is None for v in data["spectrum"])
                    == {"default": 5, "signed": 0, "coarse": 3}[key]
                )
                result[key] = {"request": request, "data": data}
    return result


@pytest.mark.asyncio
async def test_m82_variance_form():
    saved = json.loads(
        (
            Path(__file__).resolve().parents[2] / "src/test/rxteVariance.json"
        ).read_bytes()
    )
    current = await capture()
    assert saved["observation_sha256"] == current["observation_sha256"] == SHA256
    for key in ("default", "signed", "coarse"):
        request = saved[key]["request"]
        assert request["expected_dataset_id"] == saved["events"][0]["dataset_id"]
        assert current[key]["request"] == dict(
            request, expected_dataset_id=current["events"][0]["dataset_id"]
        )
        for field in ("energy", "spectrum", "spectrum_error"):
            np.testing.assert_allclose(
                np.asarray(saved[key]["data"][field], float),
                np.asarray(current[key]["data"][field], float),
                rtol=2e-12,
                atol=2e-14,
                equal_nan=True,
            )


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        result = asyncio.run(capture())
    print(json.dumps(result, indent=2, allow_nan=False))
