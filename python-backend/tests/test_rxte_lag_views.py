"""Lag and combined energy forms on RXTE PCA M82.

Run python -m tests.test_rxte_lag_views lag > NEW_FILE.json, or use variable.
"""

import argparse
import asyncio
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys

import numpy as np
from packaging.version import Version
import pytest
import stingray
from stingray.varenergyspectrum import CountSpectrum, LagSpectrum, RmsSpectrum

from services.state_manager import StateManager
from tests.mission_rxte import SHA256, load_observation
from tests.test_process_jobs import _client, worker_application
from tests.test_rxte_rms_views import check_rms, in_good_time


def compare(values, expected):
    np.testing.assert_allclose(
        np.asarray(values, float), np.asarray(expected, float), rtol=2e-12, atol=2e-14
    )


def independent(events, dt, edges, reference):
    """Use measured GTI counts for noise and paired segments for cross power."""
    width = round(8 / dt)
    bins = np.arange(12 * width + 1) * dt
    frequencies = np.arange(1, 8) / 8

    def fft(low, high):
        times = events.time[(events.energy >= low) & (events.energy < high)]
        counts = np.diff(np.searchsorted(times - events.gti[0, 0], bins)).reshape(
            12, width
        )
        valid = counts.sum(axis=1) >= 2
        return len(times), valid, np.fft.rfft(counts)[:, 1:8]

    low, high = reference or [0, np.inf]
    nr, used, ref = fft(low, high)
    assert used.all()
    pr = np.mean(abs(ref) ** 2)
    noise_r = nr / 12
    m = 84
    values = []
    for lo, hi in zip(edges[:-1], edges[1:], strict=True):
        ns, valid, sub = fft(lo, hi)
        if not valid.any():
            values.append([ns, np.nan, np.nan])
            continue
        noise_s = ns / valid.sum()
        ps = np.mean(abs(sub[valid]) ** 2)
        cross = np.mean(sub[valid].conj() * ref[valid], axis=0)
        omega = 2 * np.pi * np.average(frequencies, weights=abs(cross))
        lag = np.angle(cross.mean()) / omega
        bias = (pr * noise_s + ps * noise_r - noise_s * noise_r) / m
        corrected = abs(cross.mean()) ** 2 - bias
        if lo < high and hi > low:
            variance = pr / (2 * m) * (ps / corrected - 1 / (pr - noise_r))
        else:
            coherence = max(0, corrected) / (pr * ps)
            variance = (
                (1 - coherence) / (2 * m * coherence) if coherence > 0 else np.nan
            )
        error = np.sqrt(variance) / omega if variance >= 0 else np.nan
        values.append([ns, lag, error])
    return np.asarray(values).T


def verify(events, request, data, combined):
    spec = (request["energy_min"], request["energy_max"], 5, "lin")
    edges = np.linspace(*spec[:2], 6)
    assert data["n_segments_hint"] == 12 and data["freq_range"] == [0.1, 1]
    ref = (
        None if request["ref_min"] is None else [request["ref_min"], request["ref_max"]]
    )
    assert data["ref_band"] == ref
    options = dict(
        energy_spec=spec,
        bin_time=request["bin_time"],
        segment_size=8,
        freq_interval=[0.1, 1],
    )
    direct = LagSpectrum(events, ref_band=ref, **options)
    np.testing.assert_array_equal(data["energy"], direct.energy)
    compare(data["energy"], (edges[1:] + edges[:-1]) / 2)
    counts, lag, errors = independent(events, request["bin_time"], edges, ref)
    measured = data["lag"]["spectrum"] if combined else data["spectrum"]
    uncertainties = data["lag"]["error"] if combined else data["spectrum_error"]
    compare(measured, lag)
    compare(measured, direct.spectrum)
    compare(uncertainties, errors)
    # Before 2.3, a disjoint band with negative bias-corrected cross power
    # falls back to uncorrected coherence. Explorer applies the 2.3 convention.
    for i, err in enumerate(direct.spectrum_error):
        if ref and Version(stingray.__version__) < Version("2.3") and i == 4:
            assert uncertainties[i] is None and np.isfinite(err)
        elif np.isfinite(err):
            assert uncertainties[i] == err
        else:
            assert uncertainties[i] is None
    if not combined:
        return
    direct_counts = CountSpectrum(events, spec)
    for key, expected, actual in (
        ("spectrum", counts, direct_counts.spectrum),
        ("error", np.sqrt(counts), direct_counts.spectrum_error),
    ):
        np.testing.assert_array_equal(data["counts"][key], expected)
        np.testing.assert_array_equal(actual, expected)
    assert data["norm"] == "frac"
    if spec[:2] == (0.5, 10):
        check_rms(
            events,
            dict(
                data,
                spectrum=data["rms"]["spectrum"],
                spectrum_error=data["rms"]["error"],
            ),
            "frac",
        )
    else:
        direct_rms = RmsSpectrum(events, norm="frac", **options)
        assert np.all(counts < 120)
        assert data["rms"]["spectrum"] == data["rms"]["error"] == [None] * 5
        if hasattr(direct_rms, "min_phot_per_segment"):
            assert np.isnan(direct_rms.spectrum).all()
            assert np.isnan(direct_rms.spectrum_error).all()


async def capture(kind):
    combined = kind == "variable"
    state = StateManager()
    load_observation(state)
    events = in_good_time()
    result = {"observation_sha256": SHA256, "stingray": stingray.__version__}
    route = "/api/varenergy/" + (
        "variable-energy-spectrum" if combined else "lag-spectrum"
    )
    settings = dict(
        event_list_name="m82",
        expected_dataset_id=state.get_event_identity("m82"),
        bin_time=0.1 if combined else 0.01,
        segment_size=8,
        freq_min=0.1,
        freq_max=1,
        energy_min=0.5,
        energy_max=10,
        n_bands=5,
        log_bands=False,
        ref_min=None,
        ref_max=None,
    )
    cases = {"default": {}, "empty": dict(energy_max=1.1)}
    if combined:
        cases["sparse"] = dict(energy_min=106, energy_max=110)
    else:
        cases["reference"] = dict(ref_min=2, ref_max=4)
    for app in worker_application(state):
        async with await _client(app) as client:
            result["events"] = (await client.get("/api/data/")).json()["data"]
            for key, changes in cases.items():
                request = {**settings, **changes}
                response = (await client.post(route, json=request)).json()
                assert response["success"], response["message"]
                verify(events, request, response["data"], combined)
                result[key] = dict(request=request, data=response["data"])
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["lag", "variable"])
async def test_m82_energy_forms(kind):
    filename = "rxte" + kind.capitalize() + ".json"
    saved = json.loads(
        (Path(__file__).resolve().parents[2] / "src/test" / filename).read_bytes()
    )
    current = await capture(kind)
    assert current.keys() == saved.keys()
    assert current["observation_sha256"] == saved["observation_sha256"] == SHA256
    for key in current.keys() - {"events", "observation_sha256", "stingray"}:
        request = saved[key]["request"]
        assert request["expected_dataset_id"] == saved["events"][0]["dataset_id"]
        assert (
            dict(request, expected_dataset_id=current["events"][0]["dataset_id"])
            == current[key]["request"]
        )
        before = saved[key]["data"]
        after = current[key]["data"]
        compare(before["energy"], after["energy"])
        if kind == "variable":
            for panel in ("counts", "rms", "lag"):
                for field in ("spectrum", "error"):
                    compare(before[panel][field], after[panel][field])
        else:
            for field in ("spectrum", "spectrum_error"):
                compare(before[field], after[field])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("lag", "variable"))
    with redirect_stdout(sys.stderr):
        result = asyncio.run(capture(parser.parse_args().kind))
    print(json.dumps(result, indent=2, allow_nan=False))
