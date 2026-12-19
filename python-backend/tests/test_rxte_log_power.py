"""Measure RXTE logarithmic bins for current and legacy project displays.

Regenerate the renderer capture with python -m tests.test_rxte_log_power.
"""

import asyncio
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys

import numpy as np
import stingray
from stingray import Powerspectrum

from services.state_manager import StateManager
from tests.mission_rxte import SHA256, load_observation, reference_events
from tests.rxte_power_cases import single_request
from tests.test_process_jobs import _client, worker_application


def verify(record):
    assert record["observation_sha256"] == SHA256
    result = record["data"]
    assert record["creation"] == single_request(result["inputs"][0]["dataset_id"], "m82_log")
    parent = result["provenance"]["parent_result"]
    assert record["request"] == dict(
        name="m82_log", expected_result_id=parent["result_id"],
        rebin_factor=.02, log=True, output_name="m82_variable",
    )
    assert result["warnings"] == record["warnings"]
    assert result["metadata"]["units"] == dict(freq="Hz", power="", frequency_bin_width="Hz")
    source = Powerspectrum(reference_events().to_lc(1 / 16), norm="leahy")
    direct = source.rebin_log(.02)
    # Work in units of the original df. Edge j is half a bin plus
    # the sum of j widths growing geometrically from one.
    edges = .5 + np.expm1(np.arange(len(direct.freq) + 1) * np.log1p(.02)) / .02
    indices = np.searchsorted(np.arange(1, 792), edges)
    counts = np.diff(indices)
    assert counts.sum() == 791 and counts.min() == 1 and counts.max() > 1
    assert len(counts) == result["n_freq"]
    np.testing.assert_array_equal(direct.k, counts)
    np.testing.assert_allclose(result["frequency_bin_width"], counts / 99, rtol=2e-15)
    for measured, expected, original, error in (
        (result["freq"], direct.freq, source.freq, False),
        (result["power"], direct.power, source.power, False),
        (record["errors"], direct.power_err, source.power_err, True),
    ):
        summed = np.add.reduceat(original**2 if error else original, indices[:-1])
        independent = (np.sqrt(summed) if error else summed) / counts
        np.testing.assert_allclose(measured, independent, rtol=2e-12, atol=1e-14)
        np.testing.assert_allclose(measured, expected, rtol=2e-12, atol=1e-14)


async def capture():
    state = StateManager()
    load_observation(state)
    creation = single_request(state.get_event_identity("m82"), "m82_log")
    for app in worker_application(state):
        async with await _client(app) as client:
            response = await client.post("/api/spectrum/power-spectrum", json=creation)
            assert response.status_code == 200 and response.json()["success"], response.text
            request = dict(
                name="m82_log", expected_result_id=response.json()["data"]["result_id"],
                rebin_factor=.02, log=True, output_name="m82_variable",
            )
            response = await client.post("/api/spectrum/rebin", json=request)
            assert response.status_code == 200 and response.json()["success"], response.text
            product = state.get_spectrum_data("m82_variable")
            record = dict(
                observation_sha256=SHA256, stingray=stingray.__version__,
                creation=creation, request=request, data=response.json()["data"],
                warnings=response.json()["warnings"], errors=product.power_err.tolist(),
            )
    verify(record)
    return record


def test_rxte_logarithmic_power():
    asyncio.run(capture())
    saved = Path(__file__).resolve().parents[2] / "src/test/rxteLogPower.json"
    verify(json.loads(saved.read_bytes()))


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        result = asyncio.run(capture())
    print(json.dumps(result, indent=2, allow_nan=False))
