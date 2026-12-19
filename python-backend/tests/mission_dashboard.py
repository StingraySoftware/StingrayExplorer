"""Distinct measured M82 (RXTE) and kappa Cet (NICER) QuickLook inputs."""

import numpy as np
from stingray import AveragedPowerspectrum, Powerspectrum

from tests.mission_nicer import reference_events
from tests.mission_rxte import observed_window

DT = 0.125
SEGMENT = 8.0
CONFIG = {
    "version": 1,
    "panels": ["lightcurve", "power", "averaged_power"],
    "analysis": {"dt": DT, "segment_size": SEGMENT, "norm": "leahy"},
    "layout": {"columns": 2},
}


def observations():
    # NICER's first 64-second continuous extraction stays on the native
    # TT/LOCAL clock. The M82 selection stays on its rebased TDB clock.
    nicer = reference_events()
    start, stop = 187470884, 187470948
    assert any(lo <= start < stop <= hi for lo, hi in nicer.gti)
    selected = nicer.apply_mask((nicer.time >= start) & (nicer.time < stop))
    selected.gti = np.array([[start, stop]], dtype=np.longdouble)
    return {"M82": observed_window(), "NICER": selected}


def independent_dashboard(events):
    start, stop = events.gti[0]
    edges = start + np.arange(round((stop - start) / DT) + 1) * DT
    counts = np.diff(np.searchsorted(events.time, edges))
    time = edges[:-1] + DT / 2
    curve = events.to_lc(dt=DT, tstart=start, tseg=stop - start)
    np.testing.assert_array_equal(curve.time, time)
    np.testing.assert_array_equal(curve.counts, counts)
    result = {
        "lightcurve": {
            "counts": counts.tolist(),
            "time": time.astype(float).tolist(),
            "dt": DT,
        }
    }
    for key, width, direct in (
        ("power", len(counts), Powerspectrum(curve, norm="leahy")),
        (
            "averaged_power",
            int(SEGMENT / DT),
            AveragedPowerspectrum(
                curve, segment_size=SEGMENT, norm="leahy", silent=True
            ),
        ),
    ):
        segments = counts.reshape(-1, width)
        fourier = np.fft.rfft(segments, axis=-1)[:, 1:-1]
        expected = (
            2 * np.mean(np.abs(fourier) ** 2, axis=0) / segments.sum(axis=1).mean()
        )
        freq = np.fft.rfftfreq(width, DT)[1:-1]
        np.testing.assert_allclose(direct.power, expected, rtol=1e-12, atol=1e-12)
        np.testing.assert_array_equal(direct.freq, freq)
        assert direct.m == len(segments)
        result[key] = {
            "freq": freq.tolist(),
            "power": expected.tolist(),
            "n_segments": len(segments),
            "standard_error": (expected / np.sqrt(len(segments))).tolist(),
        }
    return result
