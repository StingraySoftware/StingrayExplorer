"""Check the two-band single-spectrum desktop exports in qualification.rst."""

import argparse
import json
import subprocess
from pathlib import Path
import zipfile

from astropy import units as u
from astropy.table import Table
import numpy as np
import stingray
from stingray import AveragedCrossspectrum, Crossspectrum

from services.project_archive import ArrayReader, verify
from services.project_service import decode
from tests.check_rxte_cross import check_coherence, check_exports, independent_powers
from tests.mission_rxte import reference_events


def check(project, exports, *, renderer=False, coherence=False):
    with zipfile.ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        reader = ArrayReader(archive, manifest)
        state = decode(manifest["state"], arrays=reader)
        views = decode(manifest["renderer"], arrays=reader)
        workspace = decode(manifest["workspace"], arrays=reader)
    print(
        "Stingray saved", manifest["stingray_version"], "direct", stingray.__version__
    )
    raw = reference_events()
    original = state["event_data"]["xte_gx_test"]
    for field in (
        "time",
        "gti",
        "mjdref",
        "pi",
        "energy",
        "detector_id",
        "dt",
        "timesys",
        "timeref",
        "ephem",
    ):
        np.testing.assert_array_equal(getattr(original, field), getattr(raw, field))
    source_id = manifest["event_ids"]["xte_gx_test"]
    cs = state["spectrum_data"]["m82_single"]
    lag = state["analysis_results"]["m82_single_lags"]
    identity = cs.result_identity
    source = lag["provenance"]["input_source"]
    assert source["dataset_ids"] == [source_id] * 2
    bands = [[0, 64], [64, 256]]
    assert [s["pi_range"] for s in source["selections"]] == bands
    assert [s["dataset_id"] for s in identity["inputs"]] == [source_id] * 2
    assert [s["selection"]["pi_range"] for s in identity["inputs"]] == bands
    assert lag["time_lags_err"] is None and lag["phase_lags_err"] is None
    assert cs.norm == "leahy" and cs.m == lag["n_segments"] == 1
    assert lag["spectrum_type"] == "single"
    start = raw.gti[0, 0]
    gti = np.array([[start, start + 99]])
    for label, meta in (("Cross Spectrum", identity), ("Time Lags", lag["provenance"])):
        view = views[label]
        assert view["resultIdentity"]["resultId"] == meta["result_id"]
        assert meta["parameters"]["dt"] == 0.125
        np.testing.assert_array_equal(
            np.array(meta["parameters"]["analysis_gti"], np.longdouble), gti
        )
        assert any("incomplete final bin" in item for item in view["warnings"])
        print(label, meta["result_id"])
    assert any("unavailable for a single" in item for item in lag["warnings"])
    first, second = [raw.filter_energy_range(band, use_pi=True) for band in bands]
    assert (len(first.time), len(second.time)) == (1828, 1690)
    direct = Crossspectrum.from_events(first, second, dt=0.125, gti=gti, norm="leahy")
    for field in ("freq", "power", "power_err", "unnorm_power", "gti"):
        np.testing.assert_array_equal(getattr(cs, field), getattr(direct, field))
    cross = Table.read(exports / "m82_single.ecsv", format="ascii.ecsv")
    lags = Table.read(exports / "m82_single_lags.ecsv", format="ascii.ecsv")
    assert len(cross) == len(lags) == 395
    assert cross.meta["result_identity"] == identity
    assert lags.meta["provenance"] == lag["provenance"]
    assert lags.meta["warnings"] == lag["warnings"]
    assert lags.meta["time_lags_err"] is None and lags.meta["phase_lags_err"] is None
    for table, key, expected, unit in (
        (cross, "freq", direct.freq, u.Hz),
        (cross, "power_real", direct.power.real, u.one),
        (cross, "power_imag", direct.power.imag, u.one),
        (cross, "power_magnitude", abs(direct.power), u.one),
        (cross, "power_phase", np.angle(direct.power), u.rad),
        (cross, "power_err_real", direct.power_err.real, u.one),
        (cross, "power_err_imag", direct.power_err.imag, u.one),
        (cross, "df", direct.df, u.Hz),
        (cross, "n_averaged", 1, u.one),
        (cross, "rebin_count", 1, u.one),
        (lags, "freq", direct.freq, u.Hz),
        (lags, "time_lags", direct.time_lag(), u.s),
        (lags, "phase_lags", direct.phase_lag(), u.rad),
    ):
        assert table[key].unit == unit, key
        np.testing.assert_array_equal(table[key], expected, err_msg=key)
        if table is lags:
            np.testing.assert_array_equal(lag[key], expected)
            np.testing.assert_array_equal(views["Time Lags"]["result"][key], expected)

    # Independent PI cuts on original arrivals and an explicit half-open histogram.
    edges = start + np.arange(793) / 8
    counts = [
        np.diff(np.searchsorted(raw.time[(raw.pi >= a) & (raw.pi < b)], edges))
        for a, b in bands
    ]
    assert [int(c.sum()) for c in counts] == [1781, 1634]
    x, y = [np.fft.rfft(c)[1:-1] for c in counts]
    power = 2 * x.conj() * y / np.sqrt(1781 * 1634)
    freq = np.arange(1, 396) / 99
    phase = np.angle(power)
    delay = phase / (2 * np.pi * freq)
    for name, actual, expected in (
        ("frequency (Hz)", cs.freq, freq),
        ("Leahy complex power", cs.power, power),
        ("phase (rad)", lag["phase_lags"], phase),
        ("time (s)", lag["time_lags"], delay),
    ):
        print(
            name, "max absolute difference", np.max(abs(np.asarray(actual) - expected))
        )
        np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12)

    labels = ["Time Lags"]
    if coherence:
        labels.append("Coherence")
        coh = state["analysis_results"]["m82_coherence"]
        view = views["Coherence"]
        meta = coh["provenance"]
        assert view["resultIdentity"]["resultId"] == meta["result_id"]
        assert meta["input_source"] == source
        assert meta["parameters"]["dt"] == 0.125
        assert meta["parameters"]["segment_size"] == 8
        assert meta["parameters"]["intrinsic_adjust_bias"] is False
        averaged = AveragedCrossspectrum.from_events(
            first, second, dt=0.125, segment_size=8.0, norm="leahy", silent=True
        )
        assert averaged.m == coh["n_segments"] == 12
        np.testing.assert_array_equal(coh["freq"], averaged.freq)
        assert coh["metadata"]["units"]["freq"] == "Hz"
        for key, pair in (
            ("coherence", averaged.raw_coherence()),
            ("intrinsic_coherence", averaged.intrinsic_coherence()),
        ):
            for col, values in zip((key, key + "_err"), pair, strict=True):
                assert coh["metadata"]["units"][col] == "1"
                assert view["result"][col] == coh[col]
                expected = [v if np.isfinite(v) else None for v in values]
                if col == "coherence_err":
                    # The compatibility calculation takes sqrt(g² m) in
                    # one step. Stingray 2.3.2 multiplies sqrt(g²) by sqrt(m).
                    g = np.asarray(coh["coherence"])
                    err = np.full_like(g, 1 / averaged.m)
                    pos = g > 0
                    err[pos] = np.maximum(
                        err[pos],
                        np.sqrt(2)
                        * g[pos]
                        * (1 - g[pos])
                        / np.sqrt(g[pos] * averaged.m),
                    )
                    np.testing.assert_array_equal(coh[col], err)
                    np.testing.assert_array_max_ulp(err, values, maxulp=3)
                    print("Stingray uncertainty difference", np.max(abs(err - values)))
                    continue
                assert coh[col] == expected, col
        freqs, z, px, py = independent_powers(raw)
        np.testing.assert_array_equal(freqs, coh["freq"])
        check_coherence(coh, z, px, py)
        check_exports(exports, state["analysis_results"], ["m82_coherence"])

    if renderer:
        script = Path(__file__).resolve().parents[2] / "e2e/check-timing-warnings.mjs"
        subprocess.run(
            ["node", str(script)],
            input=json.dumps(
                {
                    "records": {key: views[key] for key in labels},
                    "workspace": workspace,
                },
                allow_nan=False,
            ),
            text=True,
            check=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("exports", type=Path)
    parser.add_argument("--renderer", action="store_true")
    parser.add_argument("--coherence", action="store_true")
    check(**vars(parser.parse_args()))
