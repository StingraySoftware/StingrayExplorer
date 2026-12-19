"""Check RMS spectra and all-null advice against the measured RXTE observation."""

import asyncio
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys

import numpy as np
import pytest
import stingray
from stingray.varenergyspectrum import RmsSpectrum

from services.state_manager import StateManager
from services.varenergy_service import VarEnergyService
from tests.mission_rxte import SHA256, load_observation, reference_events
from tests.test_process_jobs import _client, worker_application


@pytest.mark.parametrize("kind", ["rms", "lag", "covariance", "avg_covariance"])
def test_empty_energy_range_explains_the_selected_measurement(kind):
    state = StateManager()
    events = load_observation(state)
    top = float(np.ceil(events.energy.max()))
    assert not (events.energy >= top).any()
    settings = dict(
        bin_time=0.1,
        freq_min=0.1,
        freq_max=1,
        energy_min=top,
        energy_max=top + 10,
        n_bands=5,
    )
    if kind != "covariance":
        settings["segment_size"] = 8
    response = getattr(VarEnergyService(state), kind + "_spectrum")("m82", **settings)
    assert response["success"], response["message"]
    data = response["data"]
    assert data["spectrum"] == data["spectrum_error"] == [None] * 5
    (warning,) = [line for line in data["warnings"] if "could not be computed" in line]
    assert "photon" in warning.lower()
    if kind == "rms":
        assert "reference band" not in warning
    if kind == "covariance":
        assert "segment_size" not in warning
    if kind == "lag":
        assert "Poisson noise floor" not in warning


def in_good_time():
    reference = reference_events()
    start, stop = reference.gti[0]
    inside = reference.apply_mask((reference.time >= start) & (reference.time < stop))
    inside.gti = reference.gti
    assert len(inside.time) == 3415
    return inside


def segment_counts(events, bounds):
    lo, hi = bounds
    times = events.time[(events.energy >= lo) & (events.energy < hi)]
    edges = np.arange(961) * 0.1
    assert edges[-1] <= np.diff(events.gti[0]).item() < edges[-1] + 8
    return np.diff(np.searchsorted(times - events.gti[0, 0], edges)).reshape(12, 80)


def check_rms(inside, data, norm):
    direct = RmsSpectrum(
        inside,
        energy_spec=(0.5, 10, 5, "lin"),
        bin_time=0.1,
        segment_size=8,
        freq_interval=[0.1, 1],
        norm=norm,
    )
    assert data["norm"] == norm and data["freq_range"] == [0.1, 1]
    assert data["n_segments_hint"] == 12
    np.testing.assert_array_equal(data["energy"], direct.energy)
    edges = np.linspace(0.5, 10, 6)
    np.testing.assert_allclose(data["energy"], (edges[1:] + edges[:-1]) / 2, rtol=1e-15)
    for i, bounds in enumerate(zip(edges[:-1], edges[1:], strict=True)):
        counts = segment_counts(inside, bounds)
        used = counts[counts.sum(axis=1) >= 2]
        # The noise level uses all complete segments. The FFT and fractional
        # normalization omit segments containing fewer than two photons.
        noise = 2 * counts.sum() / 96
        power = 2 * np.mean(abs(np.fft.rfft(used)[:, 1:8]) ** 2) / 8
        # Positive estimates in the two highest bands reflect the absolute
        # difference in Stingray, even though their mean power is below noise.
        assert (power < noise) == (i in (3, 4))
        rms = np.sqrt(abs(power - noise) * 7 / 8)
        noise_rms = np.sqrt(noise * 7 / 8)
        error = np.sqrt(
            (rms**4 + noise_rms**4 + 2 * rms * noise_rms) / (4 * len(used) * 7 * rms**2)
        )
        expected = np.array([rms, error])
        if norm == "frac":
            expected /= used.sum() / (8 * len(used))
        actual = np.array([direct.spectrum[i], direct.spectrum_error[i]])
        returned = [data["spectrum"][i], data["spectrum_error"][i]]
        if counts.sum() < 120:
            assert i == 0 and counts.sum() == 74 and len(used) == 11
            assert returned == [None, None]
            if hasattr(direct, "min_phot_per_segment"):
                assert np.isnan(actual).all()
                continue
        else:
            np.testing.assert_array_equal(returned, actual)
        np.testing.assert_allclose(actual, expected, rtol=2e-12, atol=2e-14)


async def capture():
    state = StateManager()
    load_observation(state)
    inside = in_good_time()
    result = {"observation_sha256": SHA256, "stingray": stingray.__version__}
    route = "/api/varenergy/rms-spectrum"
    listing = "/api/results/stored"
    for app in worker_application(state):
        async with await _client(app) as client:
            result["events"] = (await client.get("/api/data/")).json()["data"]
            for key, extra in (
                ("default", {}),
                ("absolute", {"norm": "abs"}),
                ("stored", {"output_name": "rms run"}),
            ):
                request = dict(
                    event_list_name="m82",
                    expected_dataset_id=state.get_event_identity("m82"),
                    bin_time=0.1,
                    segment_size=8,
                    freq_min=0.1,
                    freq_max=1,
                    energy_min=0.5,
                    energy_max=10,
                    n_bands=5,
                    log_bands=False,
                    norm="frac",
                )
                request.update(extra)
                response = (await client.post(route, json=request)).json()
                assert response["success"], response["message"]
                check_rms(inside, response["data"], request["norm"])
                result[key] = {"request": request, "data": response["data"]}
                records = (await client.get(listing)).json()["data"]
                if key != "stored":
                    assert records == []
                    continue
                stored = response["stored_result"]
                assert (
                    stored["name"] == "rms run"
                    and stored["kind"] == "rms_energy_spectrum"
                )
                assert (
                    len(records) == 1 and records[0]["result_id"] == stored["result_id"]
                )
                assert records[0]["backend_session_id"] == stored["backend_session_id"]
                result[key]["identity"] = stored
                result["records"] = records
                duplicate = (await client.post(route, json=request)).json()
                assert not duplicate["success"] and "already" in duplicate["message"]
                assert (await client.get(listing)).json()["data"] == records
    return result


@pytest.mark.asyncio
async def test_m82_rms_form():
    saved = json.loads(
        (Path(__file__).resolve().parents[2] / "src/test/rxteRms.json").read_bytes()
    )
    current = await capture()
    assert saved["observation_sha256"] == current["observation_sha256"] == SHA256
    assert saved["records"][0]["result_id"] == saved["stored"]["identity"]["result_id"]
    for key in ("default", "absolute", "stored"):
        request = saved[key]["request"]
        assert request["expected_dataset_id"] == saved["events"][0]["dataset_id"]
        assert (
            dict(request, expected_dataset_id=current["events"][0]["dataset_id"])
            == current[key]["request"]
        )
        for field in ("energy", "spectrum", "spectrum_error"):
            np.testing.assert_allclose(
                np.asarray(saved[key]["data"][field], float),
                np.asarray(current[key]["data"][field], float),
                rtol=2e-12,
                atol=2e-14,
            )


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        result = asyncio.run(capture())
    print(json.dumps(result, indent=2, allow_nan=False))
