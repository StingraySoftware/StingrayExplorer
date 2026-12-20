"""Generate with python -m tests.test_rxte_correlation_views > NEW.json."""

import asyncio
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys

import numpy as np
import pytest
import stingray
from stingray import Lightcurve
from stingray.crosscorrelation import AutoCorrelation, CrossCorrelation

from services.state_manager import StateManager
from tests.mission_rxte import SHA256, load_observation, reference_events
from tests.rxte_correlation_cases import correlation_cases
from tests.test_process_jobs import _client, worker_application


WINDOWS_LIGHTCURVE_ADVISORY = (
    "On Windows, the size of an integer is 32 bits. "
    "To avoid integer overflow, I'm converting the input array to float"
)


def verify(events, request, data):
    dt = request["dt"]
    start, stop = events.gti[0]
    bins = int((stop - start) // dt)
    edges = np.arange(bins + 1) * dt
    assert data["n"] == bins and data["dt"] == dt
    assert data["mode"] == "same" and data["norm"] == request["norm"]

    def measured(name, selection=None):
        if selection and "pi_range" in selection:
            lo, hi = selection["pi_range"]
            times = events.time[(events.pi >= lo) & (events.pi < hi)]
        elif selection:
            lo, hi = selection["energy_range"]
            times = events.time[(events.energy >= lo) & (events.energy < hi)]
        elif name == "m82":
            times = events.time
        else:
            lo, hi = (0, 64) if name == "soft" else (64, 256)
            times = events.time[(events.pi >= lo) & (events.pi < hi)]
        counts = np.diff(np.searchsorted(times - start, edges))
        return Lightcurve(
            start + edges[:-1] + dt / 2,
            counts,
            dt=dt,
            gti=[[start, start + edges[-1]]],
            mjdref=events.mjdref,
            skip_checks=True,
        )

    if "event_list_name" in request:
        a = b = measured("m82")
        direct = (
            AutoCorrelation(a, mode="same")
            if request["norm"] == "none"
            else CrossCorrelation(a, a, mode="same", norm="variance")
        )
    else:
        a = measured(request["event_list_1_name"], request.get("selection_1"))
        b = measured(request["event_list_2_name"], request.get("selection_2"))
        direct = CrossCorrelation(a, b, mode="same", norm=request["norm"])
    lags = np.arange(bins) - bins // 2
    np.testing.assert_array_equal(data["time_lags"], direct.time_lags)
    np.testing.assert_array_equal(direct.time_lags, lags * dt)
    x, y = [lc.counts - lc.counts.mean() for lc in (a, b)]
    dots = np.array(
        [
            np.dot(
                x[max(0, k) : min(bins, bins + k)], y[max(0, -k) : min(bins, bins - k)]
            )
            for k in lags
        ]
    )
    actual = np.asarray(data["corr"], float)
    np.testing.assert_allclose(actual, direct.corr, rtol=1e-13, atol=1e-11)
    if request["norm"] == "variance" and a is b:
        variance = np.var(a.counts) - np.mean(a.counts_err) ** 2
        assert variance > 0 and actual.max() > 13
        dots /= len(a.counts) * variance
    elif request["norm"] == "variance":
        np.testing.assert_array_equal(a.counts, [636, 519, 569])
        np.testing.assert_array_equal(b.counts, [505, 545, 537])
        v1, v2 = [np.var(lc.counts) - np.mean(lc.counts_err) ** 2 for lc in (a, b)]
        assert v1 * v2 < 0 and np.isnan(actual).all()
        assert data["time_shift"] is None and any("NaN" in w for w in data["warnings"])
        return
    np.testing.assert_allclose(actual, dots, rtol=1e-13, atol=1e-11)
    assert np.count_nonzero(dots == dots.max()) == 1
    assert data["time_shift"] == direct.time_shift == lags[dots.argmax()] * dt


async def capture():
    state = StateManager()
    load_observation(state)
    cases = correlation_cases(state)
    events = reference_events()
    saved = dict(observation_sha256=SHA256, stingray=stingray.__version__)
    for app in worker_application(state):
        async with await _client(app) as client:
            saved["events"] = (await client.get("/api/data/")).json()["data"]
            for form in ("auto_correlation", "cross_correlation"):
                saved[form] = (await client.get("/api/schemas/" + form)).json()["data"]
            for key, request in cases.items():
                operation = (
                    "auto-correlation"
                    if "event_list_name" in request
                    else "cross-correlation"
                )
                response = (
                    await client.post("/api/correlation/" + operation, json=request)
                ).json()
                assert response["success"], response["message"]
                data = response["data"]
                verify(events, request, data)
                if key in ("auto", "normalized", "cross", "undefined"):
                    saved[key] = dict(request=request, data=data)
                else:
                    saved[key] = dict(
                        request=request,
                        n=data["n"],
                        time_shift=data["time_shift"],
                        peak=max(data["corr"]),
                    )
    return saved


@pytest.mark.asyncio
async def test_correlation_views():
    path = Path(__file__).resolve().parents[2] / "src/test/rxteCorrelations.json"
    saved = json.loads(path.read_bytes())
    current = await capture()
    for record in (saved, current):
        names = {v["dataset_id"]: v["name"] for v in record["events"]}
        assert set(names.values()) == {"m82", "soft", "hard"}
        for item in record.values():
            if not isinstance(item, dict) or "request" not in item:
                continue
            request = item["request"]
            if "expected_dataset_ids" in request:
                ids = request.pop("expected_dataset_ids")
                assert [names[i] for i in ids] == [
                    request["event_list_1_name"],
                    request["event_list_2_name"],
                ]
            else:
                assert names[request.pop("expected_dataset_id")] == "m82"
    assert current.keys() == saved.keys()
    for key in current.keys() - {"events", "stingray"}:
        # Keep schema, warnings, lags and undefined masks exact. Dot products
        # can differ by roundoff between supported NumPy builds.
        before, after = saved[key], current[key]
        if "data" in before:
            left = before["data"].pop("corr")
            right = after["data"].pop("corr")
            np.testing.assert_allclose(
                np.asarray(left, float),
                np.asarray(right, float),
                rtol=1e-13,
                atol=1e-11,
            )
            if sys.platform == "win32":
                # The actual Stingray Lightcurve constructor on Windows
                # emits this extra advisory. Require it before comparing
                # the remaining warnings to the historical M82 capture.
                warnings = after["data"]["warnings"]
                assert warnings.count(WINDOWS_LIGHTCURVE_ADVISORY) == 1
                warnings.remove(WINDOWS_LIGHTCURVE_ADVISORY)
        elif "peak" in before:
            np.testing.assert_allclose(
                before.pop("peak"), after.pop("peak"), rtol=1e-13, atol=1e-11
            )
        assert before == after


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        result = asyncio.run(capture())
    print(json.dumps(result, indent=2, allow_nan=False))
