"""RXTE PCA 64 s, PI split at channel 64, eight 8 s Fourier windows."""

import numpy as np
import pytest
from stingray import AveragedCrossspectrum

from services.curve_pairs import CurvePairRequest, CurvePairService
from services.timing_service import TimingService


def compare_pair(first, second, data):
    """Match the 2.3 estimators, including on releases using the backport."""
    dt = 1 / 16
    direct = AveragedCrossspectrum.from_events(
        first, second, dt=dt, segment_size=8, norm="leahy", silent=True
    )
    assert direct.m == 8
    freq = np.arange(1, 64) / 8
    np.testing.assert_array_equal(data["freq"], freq)
    np.testing.assert_array_equal(direct.freq, freq)
    bins = np.arange(1025) / 16
    x, y = [
        np.diff(np.searchsorted(ev.time, bins)).reshape(8, 128)
        for ev in (first, second)
    ]
    a, b = [np.fft.rfft(row, axis=1)[:, 1:-1] for row in (x, y)]
    cross = (a.conj() * b).mean(axis=0)
    p, q = [(abs(fft) ** 2).mean(axis=0) for fft in (a, b)]
    noise_x, noise_y = [row.sum(axis=1).mean() for row in (x, y)]
    bias = (p * q - (p - noise_x) * (q - noise_y)) / 8
    raw = np.maximum(abs(cross) ** 2 - bias, 0) / (p * q)
    with np.errstate(divide="ignore", invalid="ignore"):
        phase_err = np.sqrt((1 - raw) / (16 * raw))
        raw_err = np.maximum(1 / 8, np.sqrt(2 * raw / 8) * (1 - raw))

    def check(key, reference):
        expected = np.asarray(reference, float)
        expected = np.where(np.isfinite(expected), expected, np.nan)
        np.testing.assert_allclose(
            np.asarray(data[key], float), expected, rtol=2e-12, atol=2e-13
        )

    if "coherence" in data:
        check("coherence", raw)
        check("coherence_err", raw_err)
        if hasattr(direct, "raw_coherence"):
            value, error = direct.raw_coherence()
            check("coherence", value)
            check("coherence_err", error)
    else:
        phase = np.angle(cross)
        check("phase_lags", phase)
        check("time_lags", phase / (2 * np.pi * freq))
        check("phase_lags_err", phase_err)
        check("time_lags_err", phase_err / (2 * np.pi * freq))
        for key, (value, error) in (
            ("phase_lags", direct.phase_lag()),
            ("time_lags", direct.time_lag()),
        ):
            check(key, value)
            if hasattr(direct, "raw_coherence"):
                check(key + "_err", error)


@pytest.mark.parametrize("operation", ["calculate_time_lags", "calculate_coherence"])
def test_uncertainty_grid(m82_pair, operation):
    result = getattr(TimingService(m82_pair), operation)(
        "ev1", "ev2", dt=1 / 16, segment_size=8
    )
    assert result["success"], result["message"]
    compare_pair(
        m82_pair.get_event_data("ev1"), m82_pair.get_event_data("ev2"), result["data"]
    )


@pytest.mark.parametrize("source", ["events", "curves"])
@pytest.mark.parametrize("averaged", [False, True])
def test_no_frequency_in_selected_range(m82_pair, source, averaged):
    names = ["ev1", "ev2"]
    if source == "curves":
        for name in names:
            m82_pair.add_lightcurve_data(
                name, m82_pair.get_event_data(name).to_lc(dt=1 / 16)
            )

    def run(interval):
        options = dict(
            segment_size=8 if averaged else None,
            freq_range=interval,
            output_name="lags",
        )
        if source == "events":
            return TimingService(m82_pair).calculate_time_lags(
                *names,
                dt=1 / 16,
                spectrum_type="averaged" if averaged else "single",
                **options,
            )
        return CurvePairService(m82_pair).run(
            CurvePairRequest(
                operation="time_lags",
                lightcurve_names=names,
                expected_lightcurve_ids=[
                    m82_pair.get_lightcurve_identity(n) for n in names
                ],
                **options,
            )
        )

    result = run((1.001, 1.01))
    assert not result["success"], "Empty lag result was published"
    assert "No sampled frequencies" in result["message"]
    assert not m82_pair.has_analysis_result("lags")
    retry = run((1, 1.01))
    assert retry["success"], retry["message"]
    assert retry["data"]["freq"] == [1]
    assert m82_pair.get_analysis_result("lags")["freq"] == [1]
