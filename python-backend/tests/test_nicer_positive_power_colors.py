"""Measured NICER 1200120106 power colours using the verified tutorial selection.

The tutorial authors' barycentric file is redistributed under CC BY 4.0, with
credit and source digests in the existing PSD reference. The wider first band
was explicitly selected to exercise both detected and undetected colours; the
per-segment white-noise estimates are exploratory, without a dead-time model.
"""

import bisect
import hashlib
import json
from decimal import Decimal, localcontext
from pathlib import Path

import numpy as np
import pytest
from astropy.io import fits
from stingray import DynamicalPowerspectrum, EventList
from stingray.fourier import integrate_power_in_frequency_range
from stingray.power_colors import hue_from_power_color

from services.state_manager import StateManager
from services.timing_service import TimingService
from tests.check_nicer_psd import load_reference

SOURCE = Path(
    "/Volumes/data/StingrayExplorer/mission-observations/nicer/1200120106-zenodo-v1/ni1200120106_0mpu7_cl_bary.evt"
)
DT = 1 / 64
DURATION = 64
BANDS = {"A": (0.0625, 0.5), "B": (0.5, 2), "C": (2, 6), "D": (6, 16)}
CENTER = [4.5192, 0.453724]
NAME = "nicer-colours"
OUTPUT = "measured-positive-colours"
CAPTURE = Path(__file__).parents[2] / "src/test/nicerPositivePowerColors.json"


def measured_events():
    if not SOURCE.is_file():
        pytest.skip(
            "Optional verified NICER spectral timing tutorial observation unavailable"
        )
    reference = load_reference()
    provenance, selection = reference["source"], reference["selection"]
    assert SOURCE.stat().st_size == provenance["source_file_bytes"]
    origin = selection["origin_seconds"]
    duration = selection["time_range_relative_seconds"][1]
    with fits.open(SOURCE, memmap=True, lazy_load_hdus=True) as hdus:
        hdu, good = hdus["EVENTS"], hdus["GTI"]
        header = hdu.header
        assert (
            header["OBS_ID"] == "1200120106"
            and header["CHECKSUM"] == "5hUIAhRI6hRIAhRI"
        )
        assert good.header["CHECKSUM"] == "GVcFGSZDGSbDGSZD"
        assert header["TIMESYS"] == "TDB" and header["TIMEREF"] == "SOLARSYSTEM"
        assert header["TIMEZERO"] == header["TIMEPIXR"] == 0
        assert np.any(
            (good.data["START"] <= origin) & (good.data["STOP"] >= origin + duration)
        )
        time = hdu.data["TIME"]
        start = bisect.bisect_left(time, origin - 1e-7)
        stop = bisect.bisect_left(time, origin + duration)
        assert [start, stop] == selection["native_row_slice"]
        local = np.array(time[start:stop], dtype=float) - origin + header["TIMEDEL"] / 2
        pi = np.array(hdu.data["PI"][start:stop])
        lo, hi = selection["pi_range_half_open"]
        keep = (pi >= lo) & (pi < hi) & (local >= 0) & (local < duration)
        selected = local[keep]
        native_resolution = header["TIMEDEL"]
        with localcontext() as context:
            context.prec = 40
            original_epoch = Decimal(str(header["MJDREFI"])) + Decimal(
                str(header["MJDREFF"])
            )
            adjusted = original_epoch + Decimal(origin) / Decimal(86400)
    assert len(selected) == selection["n_photons"]
    assert (
        hashlib.sha256(selected.astype("<f8").tobytes()).hexdigest()
        == selection["selection_time_sha256_little_endian_float64"]
    )
    events = EventList(
        time=selected,
        gti=[[0, duration]],
        dt=native_resolution,
        mjdref=float(adjusted),
        timesys="TDB",
        timeref="SOLARSYSTEM",
        mission="NICER",
        instr="XTI",
    )
    events.event_lineage = {
        "operation": "measured_source_selection",
        "source": provenance,
        "selection": selection,
        "original_mjdref_decimal": str(original_epoch),
        "local_mjdref_decimal": str(adjusted),
        "warnings": [
            "Local time coordinates preserve the selected tutorial's elapsed times; the epoch is shifted by the original selection origin. The tutorial is for timing-method qualification."
        ],
    }
    return events


def requests(state):
    return dict(
        event_list_name=NAME,
        expected_dataset_id=state.get_event_identity(NAME),
        output_name=OUTPUT,
        dt=DT,
        segment_size=DURATION,
        freq_ranges=BANDS,
    )


def compare(view, measured):
    n = int(DURATION / DT)
    duration = measured.gti[0, 1]
    edges = np.arange(round(duration / DT) + 1) * DT
    counts = np.diff(np.searchsorted(measured.time, edges)).reshape(-1, n)
    rates = counts.sum(axis=1) / DURATION
    assert counts.sum() == len(measured.time)
    frequency = np.fft.rfftfreq(n, DT)[1:-1]
    df = 1 / DURATION
    power = (
        2
        * DT
        * abs(np.fft.rfft(counts, axis=1)[:, 1:-1]) ** 2
        / (n * counts.mean() ** 2)
    )
    noise = 2 * rates / rates.mean() ** 2
    direct = DynamicalPowerspectrum(
        measured, segment_size=DURATION, norm="frac", sample_time=DT
    )
    np.testing.assert_array_equal(direct.freq, frequency)
    np.testing.assert_allclose(direct.dyn_ps.T, power, rtol=2e-12, atol=2e-15)
    np.testing.assert_array_equal(view["time"], edges[n // 2 :: n])
    np.testing.assert_allclose(view["segment_count_rates"], rates, rtol=0, atol=1e-12)
    np.testing.assert_allclose(
        view["poisson_power_by_segment"], noise, rtol=2e-12, atol=2e-15
    )
    assert view["valid_segments"] == [True, False, True, True]
    weights = np.array(
        [
            np.maximum(
                0,
                np.minimum(frequency + df / 2, hi) - np.maximum(frequency - df / 2, lo),
            )
            for lo, hi in BANDS.values()
        ]
    )

    def close(actual, expected):
        np.testing.assert_allclose(actual, expected, rtol=2e-12, atol=2e-14)

    for i, density in enumerate(power):
        variances = weights @ (density - noise[i])
        covariance = (weights * density) @ (weights * density).T
        errors = np.sqrt(np.diag(covariance))
        for k, band in enumerate(BANDS):
            expected = integrate_power_in_frequency_range(
                frequency,
                direct.dyn_ps[:, i],
                BANDS[band],
                df=df,
                m=1,
                poisson_power=noise[i],
            )
            close(
                [view["power_colors"][band][i], view["band_variance_errors"][band][i]],
                [variances[k], errors[k]],
            )
            close(expected, [variances[k], errors[k]])
        rms = np.sqrt(variances.sum())
        close(view["total_rms"][i], rms)
        close(view["total_rms_err"][i], np.sqrt(covariance.sum()) / (2 * rms))
        if not view["valid_segments"][i]:
            assert any(variances < 3 * errors)
            assert all(
                view[field][i] is None
                for field in ("pc1", "pc2", "hue", "pc1_err", "pc2_err", "hue_err")
            )
            continue
        assert np.all(variances >= 3 * errors)
        a, b, c, d = variances
        expected_pc = [c / a, b / d]
        close([view["pc1"][i], view["pc2"][i]], expected_pc)
        derivative = np.array([[-c / a**2, 0, 1 / a, 0], [0, 1 / d, 0, -b / d**2]])
        close(
            [view["pc1_err"][i], view["pc2_err"][i]],
            np.sqrt(np.diag(derivative @ covariance @ derivative.T)),
        )

        def hue(v):
            a, b, c, d = v
            return np.degrees(hue_from_power_color(c / a, b / d, center=CENTER)) % 360

        close(view["hue"][i], hue(variances))
        # Independently differentiate the public angle as a function of the
        # four measured band variances, then propagate their covariance.
        gradient = []
        for k in range(4):
            step = np.eye(4)[k] * variances[k] * 1e-5
            delta = (hue(variances + step) - hue(variances - step) + 180) % 360 - 180
            gradient.append(delta / (2 * step[k]))
        gradient = np.array(gradient)
        assert view["hue_err"][i] == pytest.approx(
            np.sqrt(gradient @ covariance @ gradient), rel=5e-9
        )
    # Portable measured Fourier columns also qualify helper-level edge and
    # uncertainty tests without requiring the multi-GB FITS in every run.
    return dict(
        frequency=frequency.tolist(),
        density=power[:2].tolist(),
        poisson_power=noise[:2].tolist(),
    )


def actual_capture():
    measured = measured_events()
    state = StateManager()
    state.add_event_data(NAME, measured)
    request = requests(state)
    response = TimingService(state).calculate_power_colors(**request)
    assert response["success"], response["message"]
    periodograms = compare(response["data"], measured)
    return dict(
        source=measured.event_lineage,
        request=request,
        data=response["data"],
        periodograms=periodograms,
    )


def _compare_capture_wire(recorded, current, max_ulp):
    """Keep exact null masks, finite signs and the measured binary64 bound."""
    assert [value is None for value in recorded] == [value is None for value in current]
    expected, actual = [
        np.asarray([value for value in values if value is not None], dtype=np.float64)
        for values in (recorded, current)
    ]
    assert np.isfinite(expected).all() and np.isfinite(actual).all()
    np.testing.assert_array_equal(np.signbit(expected), np.signbit(actual))
    if max_ulp == 0:
        np.testing.assert_array_equal(actual, expected)
    else:
        np.testing.assert_array_max_ulp(actual, expected, maxulp=max_ulp)


def test_positive_measured_power_colours_capture():
    recorded = json.loads(CAPTURE.read_bytes())
    current = actual_capture()
    assert recorded["source"] == current["source"]
    assert recorded["request"]["freq_ranges"] == {k: list(v) for k, v in BANDS.items()}
    np.testing.assert_array_equal(
        recorded["periodograms"]["frequency"], current["periodograms"]["frequency"]
    )
    for field in ("density", "poisson_power"):
        np.testing.assert_allclose(
            recorded["periodograms"][field],
            current["periodograms"][field],
            rtol=2e-12,
            atol=2e-15,
        )
    for field in ("time", "valid_segments", "band_order", "hue_center"):
        assert recorded["data"][field] == current["data"][field]

    # The unchanged measured capture was produced on binary64 M1. Actual
    # Ubuntu binary128 and Windows ARM64 binary64 qualification measured these
    # last-bit JSON differences after compare() passed all independent and
    # direct Stingray checks. Use the maximum observed per-field ULP distance.
    for field, ulps in (
        ("power_colors", {"A": 1, "B": 0, "C": 1, "D": 2}),
        ("band_variance_errors", {"A": 1, "B": 1, "C": 1, "D": 2}),
    ):
        assert recorded["data"][field].keys() == current["data"][field].keys() == ulps.keys()
        for band, bound in ulps.items():
            _compare_capture_wire(recorded["data"][field][band], current["data"][field][band], bound)
    for field, bound in {
        "pc1": 2, "pc1_err": 4, "pc2": 2, "pc2_err": 2,
        "hue": 0, "hue_err": 2, "total_rms": 0, "total_rms_err": 0,
    }.items():
        _compare_capture_wire(recorded["data"][field], current["data"][field], bound)
