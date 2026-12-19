"""Reproduce the two Leahy normalizations on verified RXTE PCA Cyg X-2 data.

Run python -m tests.check_rxte_red_noise /path/to/std1_ao9_01_01.lc
from python-backend. Use --write with an unused path to save the count PSD.
Only the derived spectrum is needed for assessment tests.
"""

import argparse
import json
from pathlib import Path

from astropy.io import fits
import numpy as np
from stingray import AveragedPowerspectrum, Lightcurve

from services.lightcurve_service import LightcurveService
from services.modeling_service import eligible_psd
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.check_rxte_cyg import OBSERVATIONS, reference
from tests.mission_session import _start_session, grant

CATALOG = Path(__file__).with_name("fixtures") / "cyg_std1_psd.json"
COMPLETE_COUNTS = 41_740_489


def _segments(curve, values):
    parts = []
    for start, stop in curve.gti:
        rows = values[(curve.time >= start) & (curve.time < stop)]
        parts.append(rows[: len(rows) // 128 * 128].reshape(-1, 128))
    assert [len(part) for part in parts] == [26, 27, 27]
    return np.vstack(parts)


def _spectrum(state, name, curve, expected):
    result = SpectrumService(state).create_averaged_power_spectrum(
        lightcurve_name=name,
        segment_size=128,
        norm="leahy",
        output_name="original-spectrum",
    )
    assert result["success"], result
    stored = state.get_spectrum_data("original-spectrum")
    direct = AveragedPowerspectrum.from_lightcurve(
        curve, segment_size=128, norm="leahy", silent=True
    )
    for ps in (stored, direct):
        assert ps.m == 80 and ps.dt == 1 and ps.norm == "leahy"
        np.testing.assert_array_equal(ps.freq, np.fft.rfftfreq(128)[1:-1])
        np.testing.assert_allclose(ps.power, expected, rtol=2e-13, atol=0)
        np.testing.assert_allclose(
            ps.power_err, expected / np.sqrt(80), rtol=2e-13, atol=0
        )
    return stored


def _check_presto_inputs(path, ref):
    """Independently verify the small derived count integrations in PRESTO tests."""
    from tests.test_presto_export import CYG, HIGH_COUNT, START, TOTALS, cyg

    _, curve = cyg()
    with fits.open(path) as hdus:
        header = hdus["RATE"].header
        assert header["OBJECT"] == CYG["target"]
        assert header["RA"] == CYG["ra_deg"] and header["DEC"] == CYG["dec_deg"]
        assert header["EQUINOX"] == 2000
        for key in ("mission", "instr", "timesys", "timeref"):
            card = {"mission": "TELESCOP", "instr": "INSTRUME"}.get(key, key.upper())
            assert getattr(curve, key) == header[card]
    assert START == ref.gti[0, 0] and curve.mjdref == ref.mjdref
    np.testing.assert_array_equal(curve.gti, [[START, START + 2048]])
    np.testing.assert_array_equal(
        curve.time, ref.time[:2048].reshape(16, 128).mean(axis=1)
    )
    np.testing.assert_array_equal(
        ref.counts[:2048].reshape(16, 128).sum(axis=1), TOTALS
    )
    assert (
        ref.counts[:3985].sum() == HIGH_COUNT
        and np.float32(HIGH_COUNT).item() != HIGH_COUNT
    )


def measure(path):
    assert path.name == "std1_ao9_01_01.lc"
    ref = reference(path)
    _check_presto_inputs(path, ref)
    with fits.open(path) as hdus:
        header = hdus["RATE"].header
        assert header["HDUCLAS2"] == "TOTAL"
        assert not any(header[key] for key in ("BACKAPP", "DEADAPP", "VIGNAPP"))
        assert header["TELESCOP"] == "XTE" and header["INSTRUME"] == "PCA"
        assert all("OBS_ID" not in hdu.header for hdu in hdus)
        # One fully exposed second per row, no subtraction or correction.
        counts = hdus["RATE"].data["RATE"].astype(np.float64) * header["TIMEDEL"]
    np.testing.assert_array_equal(counts, counts.astype(np.int64))
    np.testing.assert_array_equal(counts, ref.counts)
    segments = _segments(ref, counts)
    assert segments.shape == (80, 128)
    assert segments.sum() == COMPLETE_COUNTS
    unnorm = (abs(np.fft.rfft(segments)) ** 2).mean(axis=0)[1:-1]

    # Keep the original file loader's measurement errors. Stingray 2.3.2
    # averages the squared segment means of ERROR for this normalization.
    _start_session()
    loaded = StateManager()
    result = LightcurveService(loaded).load_lightcurve_file(
        str(path), grant(path, "read"), "std1", hdu=1, rate_column="RATE"
    )
    assert result["success"], result
    variance = np.mean(_segments(ref, ref.counts_err).mean(axis=1) ** 2)
    gaussian = _spectrum(loaded, "std1", ref, 2 * unnorm / (128 * variance))
    assert gaussian.err_dist == "gauss"

    # Independently construct a count light curve, leaving the imported
    # product untouched. This conditional model ignores detector dead time.
    raw = Lightcurve(
        ref.time, counts, dt=ref.dt, gti=ref.gti, mjdref=ref.mjdref, err_dist="poisson"
    )
    state = StateManager()
    state.add_lightcurve_data("std1_total_counts", raw)
    ps = _spectrum(
        state, "std1_total_counts", raw, 2 * unnorm / segments.sum(axis=1).mean()
    )
    eligible_psd(ps)
    print(
        "first power, supplied errors and total counts", gaussian.power[0], ps.power[0]
    )
    digest, date, dt, _ = OBSERVATIONS[path.name]
    return {
        "source": {
            "file": path.name,
            "sha256": digest,
            "date_obs": date,
            "obs_id": None,
            "mission": "RXTE PCA",
            "target": "CYG_X-2",
            "clock": "TT LOCAL",
            "mjdref": float(ref.mjdref),
            "gti_seconds": ref.gti.astype(float).tolist(),
            "dt_seconds": dt,
            "timepixr": 0,
            "timezero": 0,
            "selection": "All RATE * TIMEDEL total counts, FRACEXP=1, independent Poisson model, no dead-time correction",
        },
        "identity": ps.result_identity,
        "m": int(ps.m),
        "norm": ps.norm,
        "freq_hz": ps.freq.tolist(),
        "power": ps.power.tolist(),
        "power_err": ps.power_err.tolist(),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("observation", type=Path)
    parser.add_argument("--write", type=Path)
    args = parser.parse_args()
    measured = measure(args.observation.resolve())
    if args.write:
        data = json.dumps(measured, allow_nan=False, indent=2)
        assert "/Volumes/" not in data and "/Users/" not in data
        with args.write.open("x", encoding="utf-8") as file:
            file.write(data + "\n")
    else:
        saved = json.loads(CATALOG.read_text(encoding="utf-8"))
        for key in ("source", "m", "norm", "freq_hz"):
            assert measured[key] == saved[key]
        for key in ("power", "power_err"):
            np.testing.assert_allclose(measured[key], saved[key], rtol=2e-13, atol=0)
        assert saved["identity"]["parameters"] == measured["identity"]["parameters"]
