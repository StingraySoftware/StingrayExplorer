"""RXTE PCA M82 colour diagrams. Run python -m tests.test_rxte_colour_views."""

import asyncio
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys

import numpy as np
import pytest
import stingray

from services.state_manager import StateManager
from tests.mission_rxte import SHA256, load_observation
from tests.test_process_jobs import _client, worker_application
from tests.test_rxte_rms_views import in_good_time


def verify(events, request, data):
    dt = request["segment_size"]
    origin = events.gti[0, 0] if dt == 0.01 else 0
    events = events.shift(-origin)
    events.dt = 0  # Segment unbinned photons by time, including on 2.2.
    start, stop = events.gti[0]
    edges = (
        events.gti[0]
        if dt is None
        else start + np.arange(int((stop - start) / dt) + 1) * dt
    )
    assert data["band_unit"] == "keV" and not data["use_pi"]
    assert data["hid_color"] == request["hid_color"]
    assert data["segment_size"] == dt
    kept = np.diff(np.searchsorted(events.time, edges)) > 1
    assert data["n_segments"] == kept.sum()
    assert data["n_skipped_segments"] == (~kept).sum()
    if dt == 0.01:
        assert kept.sum() == 466
        assert data["exposure_used"] == pytest.approx(466 * dt, rel=2e-12)
    else:
        assert kept.all()
        assert data["exposure_used"] == edges[-1] - start
    assert data["exposure_total"] == stop - start

    def counts(band):
        good = (events.energy >= band[0]) & (events.energy < band[1])
        return np.diff(np.searchsorted(events.time[good], edges))[kept]

    def compare(field, direct, expected, rtol=2e-15):
        actual = np.asarray(data[field], float)
        np.testing.assert_array_equal(actual, np.asarray(direct, float))
        np.testing.assert_allclose(actual, expected, rtol=rtol, atol=0)

    total = request["intensity_band"]
    assert data["intensity_band"] == total
    t0, t1, rate, err = events.get_intensity_evolution(total, dt)
    compare("start", origin + t0[kept], origin + edges[:-1][kept])
    compare("stop", origin + t1[kept], origin + edges[1:][kept])
    compare(
        "time",
        origin + (t0[kept] + t1[kept]) / 2,
        origin + (edges[:-1] + np.diff(edges) / 2)[kept],
    )
    n = counts(total)
    # At 10 ms Stingray divides by stop - start, rounded at up to 99 s.
    width = dt if dt is not None else stop - start
    tol = 2e-12 if dt == 0.01 else 2e-15
    compare("intensity", rate, n / width, tol)
    compare("intensity_error", err, np.sqrt(n) / width, tol)
    for key in ("color1", "color2"):
        soft = request.get(key + "_soft")
        hard = request.get(key + "_hard")
        assert data[key + "_soft_band"] == soft and data[key + "_hard_band"] == hard
        if soft is None:
            assert data[key] is None and data[key + "_error"] is None
            continue
        left, right, value, uncertainty = events.get_color_evolution([soft, hard], dt)
        np.testing.assert_array_equal(left, t0)
        np.testing.assert_array_equal(right, t1)
        low, high = counts(soft), counts(hard)
        ok = (low > 0) & (high > 0)
        ratio = np.full(len(low), np.nan)
        error = ratio.copy()
        ratio[ok] = high[ok] / low[ok]
        error[ok] = ratio[ok] * (1 / np.sqrt(low[ok]) + 1 / np.sqrt(high[ok]))
        compare(key, value, ratio)
        compare(key + "_error", uncertainty, error)


async def capture():
    state = StateManager()
    load_observation(state)
    events = in_good_time()
    result = {"observation_sha256": SHA256, "stingray": stingray.__version__}
    single = dict(
        event_list_name="m82",
        expected_dataset_id=state.get_event_identity("m82"),
        color1_soft=[0.5, 2],
        color1_hard=[2, 4],
        intensity_band=[0.5, 10],
        hid_color="color1",
        use_pi=False,
        segment_size=None,
    )
    both = dict(
        single,
        color2_soft=[4, 6],
        color2_hard=[6, 10],
        hid_color="color2",
        segment_size=16,
    )
    cases = {
        "default": both,
        "sparse": dict(both, segment_size=2),
        "whole": dict(single, output_name="ccd run"),
    }
    for app in worker_application(state):
        async with await _client(app) as client:
            result["events"] = (await client.get("/api/data/")).json()["data"]
            for key, request in cases.items():
                response = (
                    await client.post("/api/varenergy/color-evolution", json=request)
                ).json()
                assert response["success"], response["message"]
                verify(events, request, response["data"])
                result[key] = dict(request=request, data=response["data"])
    return result


@pytest.mark.asyncio
async def test_m82_colour_forms():
    saved = json.loads(
        (Path(__file__).resolve().parents[2] / "src/test/rxteColor.json").read_bytes()
    )
    current = await capture()
    assert current.keys() == saved.keys()
    assert current["observation_sha256"] == saved["observation_sha256"] == SHA256
    assert None in current["sparse"]["data"]["color1"]
    for key in ("default", "sparse", "whole"):
        for record in (saved, current):
            identity = record["events"][0]["dataset_id"]
            assert record[key]["request"].pop("expected_dataset_id") == identity
            assert record[key]["data"].pop("source_dataset_id") == identity
        assert current[key] == saved[key]


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        result = asyncio.run(capture())
    print(json.dumps(result, indent=2, allow_nan=False))
