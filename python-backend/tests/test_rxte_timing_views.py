"""Capture actual timing responses with python -m tests.test_rxte_timing_views."""

import asyncio
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys

import numpy as np
from packaging.version import Version
import stingray
from stingray import AveragedCrossspectrum, Crossspectrum, Lightcurve

from services.state_manager import StateManager
from tests.mission_rxte import SHA256, load_observation, reference_events
from tests.rxte_correlation_cases import correlation_cases
from tests.rxte_timing_cases import timing_cases
from tests.test_process_jobs import _client, worker_application


def close(actual, expected):
    y = np.asarray(expected, float)
    np.testing.assert_allclose(
        np.asarray(actual, float),
        np.where(np.isfinite(y), y, np.nan),
        rtol=2e-12,
        atol=2e-13,
    )


def verify(events, request, data):
    dt = request["dt"]
    start, stop = events.gti[0]
    segment = request.get("segment_size")
    duration = segment or dt * int((stop - start) // dt)
    m = int((stop - start) // duration)
    n = int(duration / dt)
    assert data["n_segments"] == m and data["dt"] == dt
    edges = np.arange(n * m + 1) * dt
    curves = []
    for lo, hi in ((0, 64), (64, 256)):
        arrivals = events.time[(events.pi >= lo) & (events.pi < hi)] - start
        counts = np.diff(np.searchsorted(arrivals, edges))
        curves.append(
            Lightcurve(
                edges[:-1] + dt / 2,
                counts,
                dt=dt,
                gti=[[0, edges[-1]]],
                mjdref=events.mjdref + start / 86400,
                skip_checks=True,
            )
        )
    direct = (
        AveragedCrossspectrum(*curves, segment_size=segment, norm="leahy", silent=True)
        if segment
        else Crossspectrum(*curves, norm="leahy")
    )
    limit = (n + 1) // 2
    freq = np.arange(1, limit) / duration
    low, high = request.get("freq_range", (0, np.inf))
    mask = (freq >= low) & (freq <= high)
    close(data["freq"], freq[mask])
    close(data["freq"], direct.freq[mask])
    a, b = [np.fft.rfft(c.counts.reshape(m, n), axis=1)[:, 1:limit] for c in curves]
    cross = (a.conj() * b).mean(axis=0)
    p, q = [(abs(f) ** 2).mean(axis=0) for f in (a, b)]
    nx, ny = [c.counts.sum() / m for c in curves]
    bias = (p * q - (p - nx) * (q - ny)) / m
    raw = np.maximum(abs(cross) ** 2 - bias, 0) / (p * q)
    modern = hasattr(direct, "raw_coherence")
    if "coherence" in data:
        close(data["coherence"], raw)
        close(
            data["coherence_err"], np.maximum(1 / m, np.sqrt(2 * raw / m) * (1 - raw))
        )
        adjust = request.get("intrinsic_adjust_bias", False)
        assert data["intrinsic_adjust_bias"] is adjust
        if modern:
            for field, (values, errors) in (
                ("coherence", direct.raw_coherence()),
                ("intrinsic_coherence", direct.intrinsic_coherence(adjust_bias=adjust)),
            ):
                close(data[field], values)
                close(data[field + "_err"], np.where(errors >= 0, errors, np.nan))
        else:
            assert data["intrinsic_coherence"] is None
            assert "needs Stingray" in data["intrinsic_coherence_unavailable"]
        return
    phase = np.angle(cross)
    with np.errstate(divide="ignore", invalid="ignore"):
        error = np.sqrt((1 - raw) / (2 * m * raw))
    for field, measured, scale in (
        ("phase_lags", direct.phase_lag(), np.ones(len(freq))),
        ("time_lags", direct.time_lag(), 2 * np.pi * freq),
    ):
        close(data[field], (phase / scale)[mask])
        if segment:
            close(data[field + "_err"], (error / scale)[mask])
            measured, uncertainty = measured
            if modern:
                close(data[field + "_err"], uncertainty[mask])
        else:
            assert data[field + "_err"] is None
        close(data[field], measured[mask])


async def capture():
    state = StateManager()
    load_observation(state)
    correlation_cases(state)
    events = reference_events()
    saved = dict(observation_sha256=SHA256, stingray=stingray.__version__)
    for app in worker_application(state):
        async with await _client(app) as client:
            saved["events"] = (await client.get("/api/data/")).json()["data"]
            for route, cases in timing_cases(state).items():
                for name, request in cases.items():
                    response = (
                        await client.post("/api/timing/" + route, json=request)
                    ).json()
                    assert response["success"], response["message"]
                    data = response["data"]
                    verify(events, request, data)
                    saved[name] = dict(request=request, data=data)
    return saved


def test_timing_views():
    current = asyncio.run(capture())
    suffix = "22" if Version(stingray.__version__) < Version("2.3") else ""
    path = Path(__file__).resolve().parents[2] / f"src/test/rxteTiming{suffix}.json"
    saved = json.loads(path.read_bytes())
    assert current.keys() == saved.keys()
    assert saved["observation_sha256"] == SHA256
    for record in (current, saved):
        ids = {item["name"]: item["dataset_id"] for item in record["events"]}
        for key in current.keys() - {"events", "observation_sha256", "stingray"}:
            req = record[key]["request"]
            assert req.pop("expected_dataset_ids") == [ids["soft"], ids["hard"]]
    for key in current.keys() - {"events", "observation_sha256", "stingray"}:
        assert current[key]["request"] == saved[key]["request"]
        before, after = saved[key]["data"], current[key]["data"]
        for field in (
            "name",
            "dt",
            "n_segments",
            "spectrum_type",
            "freq_range",
            "intrinsic_adjust_bias",
            "intrinsic_coherence_unavailable",
        ):
            assert before.get(field) == after.get(field)
        for field in (
            "freq",
            "time_lags",
            "phase_lags",
            "coherence",
            "intrinsic_coherence",
        ):
            for column in (field, field + "_err"):
                if before.get(column) is None:
                    assert after.get(column) is None
                else:
                    close(before[column], after[column])


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        result = asyncio.run(capture())
    print(json.dumps(result, indent=2, allow_nan=False))
