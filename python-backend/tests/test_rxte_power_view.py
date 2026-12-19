"""RXTE PCA M82 fractional periodogram and its desktop toolkit.

Follow the 8 s AveragedPowerspectrum.from_lightcurve example at
https://docs.stingray.science/en/stable/notebooks/Powerspectrum/Powerspectrum_tutorial.html
on the measured M82 GTI. Generate the renderer capture with
python -m tests.test_rxte_power_view from python-backend.
"""

import asyncio
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys

import numpy as np
from packaging.version import Version
from scipy.optimize import brentq
from scipy.stats import ncx2
import stingray
from stingray import AveragedPowerspectrum

from services.state_manager import StateManager
from tests.mission_rxte import SHA256, load_observation, reference_events
from tests.rxte_power_cases import averaged_request, toolkit_requests
from tests.test_process_jobs import _client, worker_application


def close(actual, expected):
    # Allow for differences in FFT reduction order and float64 serialization.
    np.testing.assert_allclose(actual, expected, rtol=2e-12, atol=1e-14)


def verify(record):
    assert record["observation_sha256"] == SHA256
    request = record["request"]
    power = record["averaged"]
    sub = record["subtract-white-noise"]
    rms = record["band-rms"]
    limit = record["modulation-upper-limit"]
    assert request == averaged_request(power["inputs"][0]["dataset_id"])
    parent_id = power["result_id"]
    assert rms["result_id"] == limit["result_id"] == parent_id
    assert sub["provenance"]["parent_result"]["result_id"] == parent_id != sub["result_id"]
    assert power["name"] == rms["name"] == limit["name"] == "m82_aps"
    assert sub["name"] == "m82_aps_nsub" and sub["white_noise_subtracted"]
    assert power["parameters"]["requested_dt"] == request["dt"]
    assert power["requested_segment_size"] == request["segment_size"]
    assert not power["white_noise_subtracted"]
    assert len(set(power["warnings"])) == len(power["warnings"]) >= 2
    assert set(power["warnings"]) <= set(sub["warnings"])
    events = reference_events()
    dt = 1 / 16
    direct = AveragedPowerspectrum.from_lightcurve(
        events.to_lc(dt), segment_size=8, norm="frac", silent=True
    )
    edges = np.arange(12 * 128 + 1) * dt
    counts = np.diff(np.searchsorted(events.time - events.gti[0, 0], edges)).reshape(12, 128)
    assert counts.sum() == 3311 and direct.m == 12
    photons = counts.sum() / 12
    leahy = 2 * np.mean(abs(np.fft.rfft(counts)[:, 1:-1]) ** 2, axis=0) / photons
    density = leahy / (photons / 8)
    noise = 2 / (photons / 8)
    freq = np.fft.rfftfreq(128, dt)[1:-1]
    sigma = density / np.sqrt(12)
    np.testing.assert_array_equal(direct.freq, freq)
    close(direct.power, density)
    close(direct.power_err, sigma)
    for result, expected in ((power, density), (sub, density - noise)):
        assert result["metadata"]["units"] == {"freq": "Hz", "power": "1 / Hz"}
        assert result["norm"] == "frac" and result["dt"] == dt
        assert result["segment_size"] == 8 and result["df"] == 0.125
        assert result["n_freq"] == 63 and result["n_segments"] == result["n_averaged"] == 12
        np.testing.assert_array_equal(result["freq"], freq)
        close(result["power"], expected)
    close(sub["parameters"]["white_noise_level"], noise)
    close(record["errors"], sigma)
    close(record["subtracted_errors"], sigma)

    # Stingray includes whole bins centred in the band for fractional rms.
    # The integral instead weights both edge bins by the covered width.
    assert rms["band"] == [1, 3] and rms["n_bins"] == 17 and rms["noise"] == "poisson"
    chosen = (freq >= 1) & (freq <= 3)
    widths = np.maximum(0, np.minimum(3, freq + 1 / 16) - np.maximum(1, freq - 1 / 16))
    expected = np.sqrt((density[chosen] - noise).sum() / 8)
    close(rms["white_noise_level"], noise)
    close(rms["rms"], expected)
    close(rms["rms_err"], np.linalg.norm(sigma[chosen]) / (16 * expected))
    close([rms["rms"], rms["rms_err"]], direct.compute_rms(1, 3))
    close(rms["integrated_power"], np.dot(widths, density - noise))
    close(rms["integrated_power_err"], np.linalg.norm(widths * sigma))

    # Independently solve the noncentral chi-square CDF of the summed powers.
    # Stingray uses the highest retained frequency for its sinc correction.
    peak = np.argmax(leahy)
    assert limit["confidence"] == 0.95 and limit["m"] == 12 and limit["band"] == [None, None]
    assert limit["peak_frequency"] == freq[peak] == 0.375
    close(limit["peak_power"], density[peak])
    close(limit["peak_leahy_power"], leahy[peak])
    close(limit["n_photons_per_segment"], photons)
    ratio = freq[peak] / freq.max()
    close(limit["nyq_ratio"], ratio)
    signal = brentq(lambda p: ncx2.cdf(12 * leahy[peak], 24, 12 * p) - 0.05, 0, 20)
    amp = np.sqrt(2 * signal / photons / 0.773) / np.sinc(ratio / 2)
    # Older releases invert the quantile with a different iterative solver.
    np.testing.assert_allclose(
        [limit["signal_power_upper_limit"], limit["amplitude_upper_limit"],
         limit["pulsed_fraction_upper_limit"]],
        [signal, amp, 2 * amp / (1 + amp)], rtol=2e-8, atol=0,
    )
    if Version(stingray.__version__) >= Version("2.3.0"):
        close(direct.modulation_upper_limit(c=0.95), amp)


async def capture():
    state = StateManager()
    load_observation(state)
    request = averaged_request(state.get_event_identity("m82"))
    record = dict(observation_sha256=SHA256, stingray=stingray.__version__, request=request)
    for app in worker_application(state):
        async with await _client(app) as client:
            async def submit(action, payload):
                response = await client.post("/api/spectrum/" + action, json=payload)
                assert response.status_code == 200 and response.json()["success"], response.text
                return response.json()["data"]

            power = await submit("averaged-power-spectrum", request)
            record["averaged"] = power
            for action, payload in toolkit_requests(power["result_id"]).items():
                record[action] = await submit(action, payload)
            for key, name in (("errors", "m82_aps"), ("subtracted_errors", "m82_aps_nsub")):
                record[key] = state.get_spectrum_data(name).power_err.tolist()
    verify(record)
    return record


def test_rxte_power_view():
    asyncio.run(capture())
    saved = Path(__file__).resolve().parents[2] / "src/test/rxtePower.json"
    verify(json.loads(saved.read_bytes()))


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        result = asyncio.run(capture())
    print(json.dumps(result, indent=2, allow_nan=False))
