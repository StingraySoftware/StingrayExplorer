"""Record actual covariance requests and results for the renderer tests.

Run python -m tests.test_rxte_covariance_views > NEW_FILE.json from python-backend.
"""

import argparse
import asyncio
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys

import numpy as np
import pytest
import stingray
from stingray.varenergyspectrum import CovarianceSpectrum

from services.state_manager import StateManager
from tests.mission_rxte import SHA256, load_observation, reference_events
from tests.test_process_jobs import _client, worker_application


def independent(events, request, data, *, minimum=0):
    """Check all measured bands without Stingray spectral or binning helpers."""
    duration = data["segment_size"]
    dt = request["bin_time"]
    low, high = data["freq_range"]
    size = int(round(duration / dt))
    segments = int(data["exposure_total"] // duration)
    assert segments == data["n_segments_hint"]
    edges = np.arange(segments * size + 1) * dt
    frequency = np.fft.rfftfreq(size, dt)
    take = (frequency >= low) & (frequency < high)
    count = segments * int(take.sum())
    bandwidth = take.sum() / duration
    times = events.time - events.gti[0, 0]

    def fourier(lo, hi):
        band = times[(events.energy >= lo) & (events.energy < hi)]
        bins = np.diff(np.searchsorted(band, edges)).reshape(segments, size)
        # The unbinned Fourier iterators omit singleton segments. The
        # count-rate estimate still uses the total selected exposure.
        usable = bins.sum(axis=1) >= 2
        transform = np.fft.rfft(bins[usable])[:, take]
        return transform, 2 * np.mean(abs(transform)**2) / duration, 2 * bins.mean() / dt, usable

    ref_lo, ref_hi = data["ref_band"] or (0, np.inf)
    ref, power_ref, noise_ref, ref_usable = fourier(ref_lo, ref_hi)
    assert ref_usable.all()
    bands = np.linspace(request["energy_min"], request["energy_max"], request["n_bands"] + 1)
    np.testing.assert_allclose(data["energy"], (bands[:-1] + bands[1:]) / 2, rtol=2e-15)
    if power_ref <= noise_ref:
        assert all(v is None for v in data["spectrum"] + data["spectrum_error"])
        return
    scale = np.sqrt(bandwidth / (power_ref - noise_ref))
    for i, (lo, hi) in enumerate(zip(bands[:-1], bands[1:], strict=True)):
        # Stingray's default minimum is ten photons per segment on
        # average. Count only complete segments in this observation.
        measured = times[(events.energy >= lo) & (events.energy < hi)]
        photons = np.searchsorted(measured, edges[-1]) - np.searchsorted(measured, edges[0])
        if photons < minimum * segments:
            assert data["spectrum"][i] is None and data["spectrum_error"][i] is None
            continue
        signal, power, noise, usable = fourier(lo, hi)
        cross = 2 * np.mean(signal.conj() * ref[usable]) / duration
        if max(lo, ref_lo) < min(hi, ref_hi):
            # Stingray uses the full subject noise even for partial band overlap.
            cross -= noise
            bias = (power * noise_ref + power_ref * noise - noise * noise_ref) / count
            correlated = (abs(cross)**2 - bias) / (power_ref - noise_ref)
            error = np.sqrt(power_ref * (power - correlated) / (2 * count))
        else:
            error = np.sqrt(power_ref * power / count)
        np.testing.assert_allclose(
            [data["spectrum"][i], data["spectrum_error"][i]],
            [scale * abs(cross), scale * error], rtol=2e-12, atol=2e-14,
        )


async def capture():
    state = StateManager()
    raw = load_observation(state)
    reference = reference_events()
    start, stop = reference.gti[0]
    inside = reference.apply_mask((reference.time >= start) & (reference.time < stop))
    inside.gti = reference.gti
    assert len(inside.time) == 3415
    output = {"observation_sha256": SHA256, "stingray": stingray.__version__}
    defaults = dict(
        event_list_name="m82", expected_dataset_id=state.get_event_identity("m82"),
        bin_time=0.1, freq_min=0.1, freq_max=1, energy_min=0.5,
        energy_max=10, n_bands=5, log_bands=False, ref_min=None, ref_max=None, norm="abs",
    )
    for app in worker_application(state):
        async with await _client(app) as client:
            output["events"] = (await client.get("/api/data/")).json()["data"]
            assert output["events"][0]["n_events"] == raw.time.size
            for key, changes in (
                ("default", {}),
                ("reference", dict(ref_min=2, ref_max=6)),
                ("undefined", dict(bin_time=0.0625, freq_min=2, freq_max=4)),
                ("average", dict(bin_time=0.0625, segment_size=8, n_bands=3, energy_max=80)),
            ):
                params = {**defaults, **changes}
                route = "avg-covariance-spectrum" if key == "average" else "covariance-spectrum"
                response = (await client.post(f"/api/varenergy/{route}", json=params)).json()
                assert response["success"], response["message"]
                data = response["data"]
                ref = [2, 6] if key == "reference" else None
                duration = 8 if key == "average" else 99
                assert data["ref_band"] == ref and data["segment_size"] == duration
                assert data["exposure_total"] == stop - start
                assert data["exposure_used"] == (96 if key == "average" else 99)
                direct = CovarianceSpectrum(
                    inside, energy_spec=(0.5, params["energy_max"], params["n_bands"], "lin"),
                    freq_interval=[params["freq_min"], params["freq_max"]],
                    bin_time=params["bin_time"], segment_size=duration, ref_band=ref, norm="abs",
                )
                for field in ("energy", "spectrum", "spectrum_error"):
                    np.testing.assert_allclose(
                        np.asarray(data[field], float), getattr(direct, field),
                        rtol=2e-13, atol=2e-13, equal_nan=True,
                    )
                assert all(x is None for x in data["spectrum"]) == (key == "undefined")
                independent(inside, params, data)
                output[key] = {"request": params, "data": data}
    return output


def check_project(path, output):
    from tests.test_rxte_energy_units import read_native

    dataset, records, views = read_native(path)
    for key in ("default", "reference", "undefined"):
        name = "cov_" + key
        record = records[name]
        expected = output[key]
        provenance = record["provenance"]
        assert provenance["input_source"]["dataset_id"] == dataset
        assert provenance["input_source"]["selection"] is None
        params = provenance["parameters"]
        assert params["output_name"] == name and params["segment_derived_from_longest_gti"]
        for field in ("bin_time", "freq_min", "freq_max", "energy_min", "energy_max",
                      "n_bands", "log_bands", "norm"):
            assert params[field] == expected["request"][field]
        assert params["ref_band"] == expected["data"]["ref_band"]
        assert params["segment_size"] == 99 and params["requested_segment_size"] == record["exposure_total"]
        assert record["metadata"]["units"] == {
            "energy": "keV", "spectrum": "ct / s", "spectrum_error": "ct / s",
        }
        check_values(record, expected["data"])
        print(name, provenance["result_id"])
    view = views["Covariance Spectrum"]
    assert view["resultInputs"] == dict(
        output["undefined"]["request"], operation="covariance_spectrum",
        expected_dataset_id=dataset, output_name="cov_undefined",
    )
    assert view["resultIdentity"]["resultId"] == records["cov_undefined"]["provenance"]["result_id"]
    check_values(view["result"], output["undefined"]["data"])


def check_values(actual, expected):
    for field in ("energy", "spectrum", "spectrum_error"):
        np.testing.assert_allclose(
            np.asarray(actual[field], float), np.asarray(expected[field], float),
            rtol=2e-13, atol=2e-13, equal_nan=True,
        )
    for field in ("n_segments_hint", "segment_size", "exposure_used", "exposure_total",
                  "n_gtis_total", "n_gtis_used", "freq_range", "ref_band", "norm", "selection"):
        assert actual[field] == expected[field]


@pytest.mark.asyncio
async def test_m82_covariance_renderer_capture():
    path = Path(__file__).resolve().parents[2] / "src" / "test" / "rxteCovariance.json"
    saved = json.loads(path.read_bytes())
    current = await capture()
    assert saved["observation_sha256"] == current["observation_sha256"] == SHA256
    for key in ("default", "reference", "undefined", "average"):
        request = saved[key]["request"]
        assert request["expected_dataset_id"] == saved["events"][0]["dataset_id"]
        # A fresh load has its own real workspace identity.
        assert current[key]["request"] == dict(
            request, expected_dataset_id=current["events"][0]["dataset_id"],
        )
        check_values(saved[key]["data"], current[key]["data"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path)
    args = parser.parse_args()
    with redirect_stdout(sys.stderr):
        result = asyncio.run(capture())
    if args.project:
        check_project(args.project, result)
    else:
        print(json.dumps(result, indent=2, allow_nan=False))
