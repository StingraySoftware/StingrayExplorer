"""Rebuild the portable measured NICER PSD from the official tutorial file.

Run with the verified NASA/Zenodo observation file as the sole argument. The
stored derivative credits the tutorial authors and records its source digest,
selection and license. Only the selected row interval is decoded.
"""

import argparse
import bisect
import hashlib
import json
from pathlib import Path

import numpy as np
from astropy.io import fits
from stingray import AveragedPowerspectrum, EventList


REFERENCE = Path(__file__).parent / "fixtures" / "nicer_1200120106_psd.json"


def load_reference():
    return json.loads(REFERENCE.read_bytes())


def check(source, *, verify_source=False):
    record = load_reference()
    provenance = record["source"]
    selection = record["selection"]
    calculation = record["calculation"]
    assert source.stat().st_size == provenance["source_file_bytes"]
    if verify_source:
        with source.open("rb") as stream:
            assert hashlib.file_digest(stream, "sha256").hexdigest() == provenance["source_sha256"]
    origin = selection["origin_seconds"]
    length = selection["time_range_relative_seconds"][1]
    with fits.open(source, memmap=True, lazy_load_hdus=True) as hdus:
        events = hdus["EVENTS"]
        hdr = events.header
        assert str(hdr["OBS_ID"]) == provenance["obs_id"]
        assert hdr["TELESCOP"] == provenance["mission"]
        assert f"{hdr['TIMESYS']} {hdr['TIMEREF']}" == selection["time_reference"]
        assert hdr["TIMEZERO"] == selection["timezero"]
        assert hdr["TIMEPIXR"] == selection["timepixr"]
        assert hdr["TIMEDEL"] == selection["native_resolution_seconds"]
        intervals = hdus["GTI"].data
        assert np.any((intervals["START"] <= origin) & (intervals["STOP"] >= origin + length))
        time = events.data["TIME"]
        start = bisect.bisect_left(time, origin - 1e-7)
        stop = bisect.bisect_left(time, origin + length)
        assert [start, stop] == selection["native_row_slice"]
        local = np.array(time[start:stop], dtype=float) - origin + hdr["TIMEDEL"] / 2
        pi = np.array(events.data["PI"][start:stop])
        low, high = selection["pi_range_half_open"]
        local = local[(pi >= low) & (pi < high) & (local >= 0) & (local < length)]
    assert np.all(np.diff(local) >= 0)
    assert len(local) == selection["n_photons"]
    digest = hashlib.sha256(local.astype("<f8").tobytes()).hexdigest()
    assert digest == selection["selection_time_sha256_little_endian_float64"]
    dt = calculation["dt_seconds"]
    segment = calculation["segment_seconds"]
    averages = calculation["m"]
    counts = np.diff(np.searchsorted(local, np.arange(round(length / dt) + 1) * dt))
    assert counts.sum() == len(local)
    n_bins = round(segment / dt)
    blocks = counts.reshape(averages, n_bins)
    powers = 2 * np.sum(abs(np.fft.rfft(blocks)[:, 1:-1]) ** 2, axis=0) / counts.sum()
    frequency = np.fft.rfftfreq(n_bins, dt)[1:-1]
    direct = AveragedPowerspectrum.from_events(
        EventList(time=local, gti=[[0, length]], dt=selection["native_resolution_seconds"]),
        dt=dt, segment_size=segment, norm="leahy", silent=True,
    )
    assert direct.m == averages
    for result in (direct.freq, record["freq_hz"]):
        np.testing.assert_array_equal(result, frequency)
    for result in (direct.power, record["power"]):
        np.testing.assert_allclose(result, powers, rtol=2e-12, atol=2e-10)
    for result in (direct.power_err, record["power_err"]):
        np.testing.assert_allclose(result, powers / np.sqrt(averages), rtol=2e-12, atol=2e-10)
    print(f"Verified {len(local):,} photons and {len(powers):,} measured powers from NICER {provenance['obs_id']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--verify-source", action="store_true", help="Also hash the full source file")
    arguments = parser.parse_args()
    check(arguments.source, verify_source=arguments.verify_source)
