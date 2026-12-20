"""Independent FITS, Stingray and Fourier readback of the packaged core workflow."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from astropy import units as u
from astropy.io import fits
from astropy.table import Table
import numpy as np
import stingray
from stingray import AveragedPowerspectrum, DynamicalPowerspectrum, EventList

SOURCE_SHA = "34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d"
RTOL = 2e-12
ATOL = 1e-13


def measured_observation(path):
    assert sha256(path.read_bytes()).hexdigest() == SOURCE_SHA
    with fits.open(path, memmap=False) as hdus:
        for hdu in hdus:
            assert hdu.verify_checksum() == hdu.verify_datasum() == 1
        photons = hdus["XTE_SE"]
        header = photons.header
        assert header["OBJECT"] == "M82_ULX" and header["TELESCOP"] == "XTE"
        assert header["INSTRUME"] == "PCA" and header["TIMESYS"] == "TDB"
        assert header["TIMEREF"] == "SOLARSYSTEM" and header["TIMEPIXR"] == 0
        assert header["TIMEZERO"] == 0 and header["TIMEDEL"] == 2**-20
        times = photons.data["TIME"].copy() + header["TIMEDEL"] / 2
        channels = photons.data["PHA"].copy()
        intervals = [hdu.data for hdu in hdus if hdu.name == "GTI"]
        assert len(intervals) == 2 and all(len(table) == 1 for table in intervals)
        assert all(h.header["TIMEZERO"] == 0 for h in hdus if h.name == "GTI")
        common = np.array([[max(table["START"][0] for table in intervals),
                            min(table["STOP"][0] for table in intervals)]], dtype=np.longdouble)
        observation = dict(mission="RXTE", instrument="PCA", target=header["OBJECT"],
                           date_obs=header["DATE-OBS"], obs_id=header.get("OBS_ID"),
                           timesys=header["TIMESYS"], timeref=header["TIMEREF"],
                           ephemeris=header["PLEPHEM"], input_sha256=SOURCE_SHA,
                           gti=[[str(value) for value in common[0]]], photons=len(times))
    events = EventList.read(str(path), fmt="ogip")
    np.testing.assert_array_equal(events.time, times)
    np.testing.assert_array_equal(events.pi, channels)
    events.gti = common
    assert len(events.time) == 3518
    return events, observation


def complete_counts(events, dt, segment=None):
    start, stop = events.gti[0]
    bins = int((stop - start) // dt)
    if segment is not None:
        size = round(segment / dt)
        bins = bins // size * size
    grid = np.arange(bins + 1) * dt
    values = np.diff(np.searchsorted(events.time - start, grid))
    centres = start + grid[:-1] + dt / 2
    return centres, values


def dynamic_readback(events, data, path):
    dt, segment = data["dt"], data["segment_size"]
    assert dt == 1 / 256 and segment == 8 and data["norm"] == "leahy"
    direct = DynamicalPowerspectrum(events.to_lc(dt), segment_size=segment, norm="leahy")
    _, counts = complete_counts(events, dt, segment)
    size = int(segment / dt)
    blocks = counts.reshape(-1, size)
    assert blocks.shape[0] == 12 and counts.sum() == 3311
    frequency = np.fft.rfftfreq(size, dt)[1:-1]
    time = events.gti[0, 0] + (np.arange(len(blocks)) + .5) * segment
    independent = (2 * abs(np.fft.rfft(blocks, axis=1)[:, 1:-1]) ** 2
                   / blocks.sum(axis=1).mean()).T
    np.testing.assert_array_equal(direct.freq, frequency)
    np.testing.assert_array_equal(direct.time, time)
    np.testing.assert_allclose(direct.dyn_ps, independent, rtol=RTOL, atol=ATOL)
    table = Table.read(path, format="ascii.ecsv")
    assert table.meta["result_identity"]["result_id"] == data["result_id"]
    assert table.meta["result_identity"]["backend_session_id"] == data["backend_session_id"]
    assert table.meta["norm"] == "leahy"
    shape = independent.shape
    assert list(shape) == data["shape"] == [1023, 12]
    assert table.meta["dynamical_layout"]["full_shape"] == list(shape)
    assert len(table) == independent.size
    assert table["freq"].unit == u.Hz and table["time"].unit == u.s
    assert table["power"].unit in (None, u.dimensionless_unscaled)
    np.testing.assert_array_equal(table["frequency_index"], np.repeat(np.arange(shape[0]), shape[1]))
    np.testing.assert_array_equal(table["time_index"], np.tile(np.arange(shape[1]), shape[0]))
    np.testing.assert_array_equal(table["freq"], np.repeat(frequency, shape[1]))
    np.testing.assert_array_equal(table["time"], np.tile(time, shape[0]))
    np.testing.assert_allclose(table["power"], independent.ravel(), rtol=RTOL, atol=ATOL)
    np.testing.assert_allclose(table["power"], direct.dyn_ps.ravel(), rtol=RTOL, atol=ATOL)
    projection = data["display_projection"]
    assert projection["full_shape"] == [1023, 12] and projection["display_shape"] == [512, 12]
    assert projection["method"] == "finite_mean" and projection["omitted_nonfinite"] == 0
    rows = np.arange(513) * shape[0] // 512
    np.testing.assert_array_equal(projection["frequency_index_edges"], rows)
    np.testing.assert_array_equal(projection["time_index_edges"], np.arange(13))
    means = np.vstack([independent[lo:hi].mean(axis=0) for lo, hi in zip(rows[:-1], rows[1:])])
    axis = np.array([frequency[lo:hi].mean() for lo, hi in zip(rows[:-1], rows[1:])])
    np.testing.assert_allclose(data["dyn_ps"], means, rtol=RTOL, atol=ATOL)
    np.testing.assert_allclose(data["freq"], axis, rtol=RTOL, atol=ATOL)
    np.testing.assert_array_equal(data["time"], time.astype(float))
    return dict(result_id=data["result_id"], full_shape=list(shape), rendered_shape=[512, 12],
                exported_cells=len(table), photons_used=int(counts.sum()),
                max_fft_difference=float(np.max(np.abs(np.asarray(table["power"]) - independent.ravel()))),
                file_sha256=sha256(path.read_bytes()).hexdigest())


def average_readback(events, baseline, path):
    source = baseline["source"]
    curve_data = baseline["lightcurve"]
    prior = baseline["original"]
    current = baseline["current"]
    assert curve_data["inputs"][0]["dataset_id"] == source["dataset_id"]
    assert current["inputs"][0]["result_id"] == curve_data["result_id"]
    dt = curve_data["dt"]
    assert dt == 1 / 16 and curve_data["plot_stride"] == 1
    assert curve_data["parameters"]["requested_dt"] == .06250001
    selected = events.apply_mask((events.pi >= 0) & (events.pi < 64))
    selected.gti = events.gti.copy()
    curve = selected.to_lc(dt)
    centres, counts = complete_counts(selected, dt)
    np.testing.assert_array_equal(curve.counts, counts)
    np.testing.assert_array_equal(curve_data["counts"], counts)
    np.testing.assert_array_equal(curve_data["time"], centres.astype(float))
    assert curve_data["n_bins"] == len(counts)
    assert any("time resolution" in warning for warning in curve_data["warnings"])
    segment = current["segment_size"]
    assert segment == 8 and current["norm"] == "frac" and prior["norm"] == "leahy"
    direct = AveragedPowerspectrum.from_lightcurve(curve, segment_size=segment, norm="frac", silent=True)
    direct_prior = AveragedPowerspectrum.from_lightcurve(curve, segment_size=segment, norm="leahy", silent=True)
    size = round(segment / dt)
    _, retained = complete_counts(selected, dt, segment)
    blocks = retained.reshape(-1, size)
    assert len(blocks) == 12 and np.all(blocks.sum(axis=1) > 0)
    f = np.fft.rfftfreq(size, dt)[1:-1]
    independent = (2 * dt * np.mean(abs(np.fft.rfft(blocks, axis=1)[:, 1:-1]) ** 2, axis=0)
                   / (size * blocks.mean() ** 2))
    np.testing.assert_array_equal(direct.freq, f)
    np.testing.assert_allclose(direct.power, independent, rtol=RTOL, atol=ATOL)
    np.testing.assert_allclose(prior["power"], direct_prior.power, rtol=RTOL, atol=ATOL)
    np.testing.assert_allclose(current["power"], independent, rtol=RTOL, atol=ATOL)
    table = Table.read(path, format="ascii.ecsv")
    assert table.meta["result_identity"]["result_id"] == current["result_id"]
    assert table.meta["result_identity"]["backend_session_id"] == current["backend_session_id"]
    assert table.meta["norm"] == "frac" and table["freq"].unit == u.Hz
    assert table["power"].unit == 1 / u.Hz and table["power_err"].unit == 1 / u.Hz
    np.testing.assert_array_equal(table["freq"], f)
    np.testing.assert_allclose(table["power"], direct.power, rtol=RTOL, atol=ATOL)
    np.testing.assert_allclose(table["power_err"], direct.power_err, rtol=RTOL, atol=ATOL)
    np.testing.assert_allclose(table["power_err"], independent / np.sqrt(len(blocks)), rtol=RTOL, atol=ATOL)
    np.testing.assert_array_equal(table["n_averaged"], np.full(len(f), len(blocks)))
    old_noise, new_noise = baseline["diagnostics"]["old_noise"], baseline["diagnostics"]["new_noise"]
    assert old_noise["result_id"] == prior["result_id"] and old_noise["level"] == 2
    assert new_noise["result_id"] == current["result_id"]
    np.testing.assert_allclose(new_noise["level"], 2 / (blocks.mean() / dt), rtol=RTOL, atol=ATOL)
    return dict(result_id=current["result_id"], selected_photons=int(counts.sum()),
                retained_photons=int(retained.sum()), frequencies=len(f), segments=len(blocks),
                max_fft_difference=float(np.max(np.abs(np.asarray(table["power"]) - independent))),
                max_error_difference=float(np.max(np.abs(np.asarray(table["power_err"]) - direct.power_err))),
                file_sha256=sha256(path.read_bytes()).hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--dynamical", type=Path, required=True)
    parser.add_argument("--averaged", type=Path, required=True)
    args = parser.parse_args()
    events, observation = measured_observation(args.source)
    baseline = json.loads(args.baseline.read_bytes())
    assert baseline["source"]["sha256"] == SOURCE_SHA and baseline["source"]["n_events"] == 3518
    assert baseline["dynamic"]["inputs"][0]["dataset_id"] == baseline["source"]["dataset_id"]
    result = dict(status="passed", stingray_version=stingray.__version__, observation=observation,
                  dynamical=dynamic_readback(events, baseline["dynamic"], args.dynamical),
                  averaged=average_readback(events, baseline, args.averaged),
                  tolerances=dict(rtol=RTOL, atol=ATOL))
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
