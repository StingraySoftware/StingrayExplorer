"""Check the real desktop walkthrough against RXTE photons and direct Stingray."""

import argparse
from pathlib import Path
import zipfile

from astropy import units as u
from astropy.table import Table
import numpy as np
import stingray
from stingray.varenergyspectrum import RmsSpectrum

from services.project_archive import ArrayReader, verify
from services.project_service import decode
from tests.mission_rxte import reference_events


def good_photons(raw):
    start, stop = raw.gti[0]
    inside = (raw.time >= start) & (raw.time < stop)
    events = raw.apply_mask(inside, inplace=False)
    events.gti = raw.gti
    assert len(events.time) == 3415
    return events


def check_color(data, events, soft, hard, total, use_pi):
    assert data["band_unit"] == ("PI" if use_pi else "keV")
    events.dt = 0  # Segment photon times, even on older Stingray releases.
    starts, stops, ratio, error = events.get_color_evolution(
        [soft, hard], segment_size=8.0, use_pi=use_pi
    )
    _, _, rate, rate_error = events.get_intensity_evolution(
        total, segment_size=8.0, use_pi=use_pi
    )
    edges = events.gti[0, 0] + np.arange(13) * 8
    for key, actual, expected in (
        ("start", starts, edges[:-1]),
        ("stop", stops, edges[1:]),
        ("time", (starts + stops) / 2, edges[:-1] + 4),
    ):
        np.testing.assert_array_equal(data[key], actual)
        np.testing.assert_array_equal(actual, expected)
    channels = events.pi if use_pi else events.energy

    def counts(band):
        times = events.time[(channels >= band[0]) & (channels < band[1])]
        return np.diff(np.searchsorted(times, edges))

    low, high = counts(soft), counts(hard)
    np.testing.assert_array_equal(low + high, counts(total))
    assert np.all(low > 0) and np.all(high > 0)
    for key, actual, expected in (
        ("color1", ratio, high / low),
        ("color1_error", error, high / low * (1 / np.sqrt(low) + 1 / np.sqrt(high))),
        ("intensity", rate, (low + high) / 8),
        ("intensity_error", rate_error, np.sqrt(low + high) / 8),
    ):
        np.testing.assert_array_equal(data[key], actual)
        np.testing.assert_allclose(actual, expected, rtol=2e-15, atol=0)


def check_rms(data, events):
    direct = RmsSpectrum(
        events,
        energy_spec=[1, 40.5, 80],
        freq_interval=[0.125, 3.5],
        bin_time=0.125,
        segment_size=8,
        norm="frac",
    )
    assert data["norm"] == "frac" and data["freq_range"] == [0.125, 3.5]
    np.testing.assert_array_equal(data["energy"], [20.75, 60.25])
    for key in ("energy", "spectrum", "spectrum_error"):
        np.testing.assert_array_equal(data[key], getattr(direct, key))

    # 12 complete 8-s segments, harmonics 1..27. Sum the DFT directly,
    # including the same absolute residual and error convention as Stingray.
    edges = events.gti[0, 0] + np.arange(12 * 64 + 1) / 8
    kernel = np.exp(-2j * np.pi * np.outer(np.arange(64), np.arange(1, 28)) / 64)
    for i, (lo, hi) in enumerate(((1, 40.5), (40.5, 80))):
        times = events.time[(events.energy >= lo) & (events.energy < hi)]
        counts = np.diff(np.searchsorted(times, edges)).reshape(12, 64)
        rate = counts.sum() / 96
        power = np.mean(np.abs(counts @ kernel) ** 2) * 2 / 8
        noise = np.sqrt(2 * rate * 27 / 8)
        rms = np.sqrt(abs(power - 2 * rate) * 27 / 8)
        error = np.sqrt((rms**4 + noise**4 + 2 * rms * noise) / (4 * 12 * 27 * rms**2))
        np.testing.assert_allclose(
            [data["spectrum"][i], data["spectrum_error"][i]],
            [rms / rate, error / rate],
            rtol=2e-12,
            atol=0,
        )


def check_walkthrough(state, views, dataset_id, raw, directory):
    curve = state["lightcurve_data"]["demo"]
    direct = raw.to_lc(dt=0.125)
    for field in ("time", "counts", "counts_err", "dt"):
        np.testing.assert_array_equal(getattr(curve, field), getattr(direct, field))
    edges = raw.gti[0, 0] + np.arange(793) / 8
    counts = np.diff(np.searchsorted(raw.time, edges))
    assert counts.sum() == 3415
    np.testing.assert_array_equal(curve.gti, [[edges[0], edges[-1]]])
    np.testing.assert_array_equal(curve.counts, counts)
    np.testing.assert_array_equal(curve.time, edges[:-1] + 1 / 16)
    spectrum = state["spectrum_data"]["demo_power"]
    identity = spectrum.result_identity
    assert (
        views["Power Spectrum"]["resultIdentity"]["resultId"] == identity["result_id"]
    )
    assert identity["inputs"][0]["dataset_id"] == dataset_id
    assert spectrum.norm == "leahy" and spectrum.m == 1 and spectrum.n == 792
    ps = stingray.Powerspectrum(direct, norm="leahy")
    table = Table.read(directory / "demo_power.ecsv", format="ascii.ecsv")
    assert table.meta["result_identity"] == identity
    for field in ("freq", "power", "power_err", "df"):
        value = getattr(spectrum, field)
        np.testing.assert_array_equal(value, getattr(ps, field))
        np.testing.assert_array_equal(table[field], np.broadcast_to(value, (395,)))
        assert table[field].unit == (u.Hz if field in ("freq", "df") else u.one)
    np.testing.assert_allclose(spectrum.freq, np.arange(1, 396) / 99, rtol=2e-15)
    independent = 2 * abs(np.fft.rfft(counts)[1:-1]) ** 2 / counts.sum()
    for field in ("power", "power_err"):
        np.testing.assert_allclose(
            getattr(spectrum, field), independent, rtol=1e-12, atol=1e-12
        )
    print("792 bins, 3415 counts, 395 frequencies, Leahy powers and errors verified")


def check(project, directory):
    with zipfile.ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        reader = ArrayReader(archive, manifest)
        state = decode(manifest["state"], arrays=reader)
        views = decode(manifest["renderer"], arrays=reader)
    print(
        "Saved Stingray", manifest["stingray_version"], "direct", stingray.__version__
    )
    raw = reference_events()
    original = state["event_data"]["example"]
    dataset_id = manifest["event_ids"]["example"]
    for field in (
        "time",
        "gti",
        "energy",
        "pi",
        "detector_id",
        "timesys",
        "timeref",
        "ephem",
        "mjdref",
        "dt",
    ):
        np.testing.assert_array_equal(getattr(original, field), getattr(raw, field))
    check_walkthrough(state, views, dataset_id, raw, directory)
    products = state["analysis_results"]
    color = products["m82_color"]
    assert color["hid_color"] == "color1" and color["color2"] is None
    assert color["segment_size"] == 8 and color["exposure_used"] == 96
    assert color["color1_soft_band"] == [1, 5] and color["color1_hard_band"] == [5, 80]
    assert color["intensity_band"] == [1, 80] and not color["use_pi"]
    check_color(color, good_photons(raw), [1, 5], [5, 80], [1, 80], False)
    check_rms(products["m82_rms"], good_photons(raw))
    for label, name, columns in (
        (
            "Colour Diagrams",
            "m82_color",
            {
                "time": u.s,
                "start": u.s,
                "stop": u.s,
                "color1": None,
                "color1_error": None,
                "intensity": u.ct / u.s,
                "intensity_error": u.ct / u.s,
            },
        ),
        (
            "RMS Energy Spectrum",
            "m82_rms",
            {
                "energy": u.keV,
                "spectrum": None,
                "spectrum_error": None,
            },
        ),
    ):
        record, view = products[name], views[label]
        provenance = record["provenance"]
        assert provenance["input_source"]["dataset_id"] == dataset_id
        assert provenance["input_source"]["selection"] is None
        assert view["resultInputs"]["expected_dataset_id"] == dataset_id
        assert record["selection"] is None
        for key, value in view["result"].items():
            assert record[key] == value, key
        table = Table.read(directory / (name + ".ecsv"), format="ascii.ecsv")
        assert table.meta["provenance"] == provenance
        assert set(table.colnames) == set(columns)
        for key, unit in columns.items():
            assert table[key].unit == unit
            assert not np.ma.is_masked(table[key])
            np.testing.assert_array_equal(table[key], record[key])
        print(label, len(table), "rows verified", provenance["result_id"])
        assert view["resultIdentity"]["resultId"] == provenance["result_id"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    check(args.project, args.directory)
