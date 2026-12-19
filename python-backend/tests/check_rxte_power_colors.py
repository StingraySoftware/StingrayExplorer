"""Cross-check a desktop Power Colors result against M82 photons and Stingray."""

import argparse
import json
from pathlib import Path

import numpy as np
from stingray import DynamicalPowerspectrum
from stingray.fourier import integrate_power_in_frequency_range

from services.project_service import ProjectService
from services.state_manager import StateManager
from tests.mission_rxte import reference_events
from tests.mission_session import _start_session, grant

BANDS = {"A": (0.0625, 0.125), "B": (0.125, 0.25), "C": (0.25, 2), "D": (2, 16)}
DT = 1 / 64
DURATION = 16


def close(actual, expected):
    # Independent FFTs and up to 256 summed ordinates, including cancellation
    # after subtraction of the white noise level. Use an absolute floor at zero.
    np.testing.assert_allclose(actual, expected, rtol=2e-13, atol=2e-15)


def compare(record, events):
    assert record["normalization"] == "frac"
    assert record["dt"] == DT and record["segment_size"] == DURATION
    assert {k: tuple(v) for k, v in record["freq_ranges"].items()} == BANDS
    direct = DynamicalPowerspectrum(
        events, sample_time=DT, segment_size=DURATION, norm="frac"
    )
    samples = int(DURATION / DT)
    start, stop = events.gti[0]
    assert int((stop - start) // DURATION) == 6
    edges = start + np.arange(6 * samples + 1) * DT
    counts = np.diff(np.searchsorted(events.time, edges)).reshape(6, samples)
    rates = counts.sum(axis=1) / DURATION
    np.testing.assert_array_equal(rates * DURATION, [367, 269, 242, 277, 286, 283])
    np.testing.assert_array_equal(record["time"], edges[samples // 2 :: samples])
    np.testing.assert_array_equal(record["time"], direct.time)
    np.testing.assert_array_equal(record["segment_count_rates"], rates)
    close(record["common_mean_count_rate"], rates.mean())
    close(direct.meanrate, rates.mean())
    noise = 2 * rates / rates.mean() ** 2
    close(record["poisson_power_by_segment"], noise)
    close(record["poisson_power"], 2 / rates.mean())
    freq = np.fft.rfftfreq(samples, DT)[1:-1]
    np.testing.assert_array_equal(direct.freq, freq)
    assert record["df"] == direct.df == 1 / DURATION
    power = np.abs(np.fft.rfft(counts, axis=1)[:, 1:-1]) ** 2
    power *= 2 * DT / (samples * counts.mean() ** 2)
    close(direct.dyn_ps.T, power)
    for i, density in enumerate(power):
        detected = []
        # The edges coincide with FFT centres, so the two endpoints each
        # contribute half an ordinate, including at the band boundaries.
        for band, (lo, hi) in BANDS.items():
            first, last = int(lo * DURATION) - 1, int(hi * DURATION) - 1
            sub = density[first : last + 1]
            assert record["band_bin_counts"][band] == len(sub)
            weights = np.full(len(sub), 1 / DURATION)
            weights[[0, -1]] /= 2
            variance = np.dot(sub - noise[i], weights)
            error = np.linalg.norm(sub * weights)
            direct_band = integrate_power_in_frequency_range(
                direct.freq,
                direct.dyn_ps[:, i],
                [lo, hi],
                df=direct.df,
                m=1,
                poisson_power=noise[i],
            )
            saved = (
                record["power_colors"][band][i],
                record["band_variance_errors"][band][i],
            )
            close(saved, direct_band)
            close(saved, [variance, error])
            detected.append(variance > 0 and variance >= 3 * error)
        assert not all(detected)
        assert record["valid_segments"][i] is False
        for key in ("pc1", "pc2", "hue", "pc1_err", "pc2_err", "hue_err"):
            assert record[key][i] is None
        # Sum the contiguous band as one interval. Shared edges contribute
        # once and their errors are perfectly correlated across bands.
        total = density[: int(16 * DURATION)]
        widths = np.full(len(total), 1 / DURATION)
        widths[[0, -1]] /= 2
        variance = np.dot(total - noise[i], widths)
        if variance > 0:
            rms = np.sqrt(variance)
            close(record["total_rms"][i], rms)
            close(
                record["total_rms_err"][i], np.linalg.norm(total * widths) / (2 * rms)
            )
        else:
            assert record["total_rms"][i] is record["total_rms_err"][i] is None


def check(project, exported):
    state = StateManager()
    result = ProjectService(state).reopen(str(project), grant(project, "read"))
    assert result["success"], result["message"]
    raw = reference_events()
    events = raw.apply_mask(raw.pi < 64, inplace=False)
    restored = state.get_event_data("a")
    for field in (
        "time",
        "pi",
        "detector_id",
        "gti",
        "dt",
        "mjdref",
        "timesys",
        "timeref",
    ):
        np.testing.assert_array_equal(getattr(restored, field), getattr(events, field))
    record = state.get_analysis_result("M82 colours")
    compare(record, events)
    payload = json.loads(exported.read_text(encoding="utf-8"))
    assert payload["row_count"] == 6
    # Tuples of band edges become arrays in the JSON envelope.
    assert payload["metadata"]["provenance"] == json.loads(
        json.dumps(record["provenance"], allow_nan=False)
    )
    assert record["provenance"]["input_source"][
        "dataset_id"
    ] == state.get_event_identity("a")
    columns = {
        key: record[key]
        for key in (
            "time",
            "pc1",
            "pc1_err",
            "pc2",
            "pc2_err",
            "hue",
            "hue_err",
            "total_rms",
            "total_rms_err",
            "valid_segments",
            "segment_count_rates",
            "poisson_power_by_segment",
        )
    }
    for field in ("power_colors", "band_variance_errors"):
        columns.update({f"{field}_{band}": record[field][band] for band in BANDS})
    assert payload["columns"] == columns
    assert payload["column_units"] == {
        **dict.fromkeys(columns, ""),
        "time": "s",
        "hue": "deg",
        "hue_err": "deg",
        "valid_segments": None,
        "segment_count_rates": "ct / s",
        "poisson_power_by_segment": "1 / Hz",
    }
    print(
        "M82 Power Colors verified",
        record["provenance"]["stingray_version"],
        len(columns),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("exported", type=Path)
    args = parser.parse_args()
    _start_session()
    check(args.project.resolve(), args.exported.resolve())
