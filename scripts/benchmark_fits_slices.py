"""Measure FITS reads from a generated observation in a pinned file.

Supply an existing scratch directory with room for two uncompressed files.
Only the generated file is opened. Native grant issuance and desktop rendering
are tested separately. The segment scan is a backend experiment, not a new
desktop input mode. The scratch measurement counts logical snapshot bytes.
"""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import time

from astropy.io import fits
import numpy as np
import psutil
from stingray import AveragedPowerspectrum

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python-backend"))

from services.data_service import (
    DataService,
    _event_row_count,
    _fits_event_gtis,
    _fits_time_chunks,
    _partial_event_source,
    _partial_fits_reader,
)
from services.state_manager import StateManager
from services.streamed_spectrum import segment_counts
from services.utility_helpers import GrantedReadFile


DT = 1 / 16
SECONDS = 32
COUNTS = np.tile([48, 64, 80, 64], SECONDS * 4)
ROWS = int(COUNTS.sum())
RECORD = np.dtype([("TIME", ">f8"), ("PI", ">i4")])
EVENT_OFFSET = 12345.25
SPARSE_STRIDE = 4096


def _events(indices):
    bins = np.repeat(np.arange(len(COUNTS)), COUNTS)
    # Photons are sorted, including coincident times. Every 32 s segment
    # has the same known Fourier spectrum.
    data = np.empty(len(indices), dtype=RECORD)
    data["TIME"] = (indices // ROWS) * SECONDS + (bins[indices % ROWS] + 0.5) * DT
    data["PI"] = 100 + indices % 200
    return data


def _write_observation(stream, segments, independent_clock=False, microsecond_photons=False, *, sparse=False):
    rows = segments * ROWS
    events = fits.BinTableHDU.from_columns(
        [
            fits.Column(name="TIME", format="D", unit="us" if microsecond_photons else "s"),
            fits.Column(name="PI", format="J"),
        ],
        name="EVENTS",
    )
    events.header.update(
        NAXIS2=rows,
        TELESCOP="NICER",
        INSTRUME="XTI",
        MJDREFI=58000,
        MJDREFF=0.0,
        TIMESYS="TT",
        TIMEUNIT="s",
        TIMEDEL=1 / 1024,
        TSTART=0.0,
        TSTOP=float(segments * SECONDS),
    )
    # Omit the middle segment from the good time intervals.
    gap = segments // 2
    gti = fits.BinTableHDU.from_columns(
        [
            fits.Column(name="START", format="D", array=[0, (gap + 1) * SECONDS]),
            fits.Column(
                name="STOP", format="D", array=[gap * SECONDS, segments * SECONDS]
            ),
        ],
        name="GTI",
    )
    if independent_clock or microsecond_photons:
        events.header["TIMEZERO"] = EVENT_OFFSET
        gti.header.update(TIMEZERO=0.0, TIMEUNIT="ms")
        for key in ("START", "STOP"):
            gti.data[key] = (gti.data[key] + EVENT_OFFSET) * 1000
    if microsecond_photons:
        events.header.update(
            TIMEUNIT="ms", TIMEZERO=EVENT_OFFSET * 1000, TIMEDEL=1000 / 1024,
            TSTART=EVENT_OFFSET * 1000, TSTOP=(EVENT_OFFSET + segments * SECONDS) * 1000,
        )
    trailer = io.BytesIO()
    primary = fits.PrimaryHDU()
    fits.HDUList([primary, gti]).writeto(trailer)
    header = primary.header.tostring().encode("ascii")
    stream.write(header)
    stream.write(events.header.tostring().encode("ascii"))
    for start in range(0, rows, 8 * ROWS):
        block = _events(np.arange(start, min(rows, start + 8 * ROWS)))
        if sparse:
            # Move one photon per stride into an otherwise empty half-bin.
            block["TIME"][SPARSE_STRIDE - 1::SPARSE_STRIDE] = DT / 4
        if microsecond_photons:
            block["TIME"] *= 1_000_000
        stream.write(block.tobytes())
    stream.write(bytes(-(rows * RECORD.itemsize) % 2880))
    stream.write(trailer.getvalue()[len(header) :])
    stream.flush()
    return GrantedReadFile(Path(stream.name), stream, stream.tell())


def _slice(source, segments, offset):
    state = StateManager()
    start = segments * ROWS // 2 - 31
    count = min(4 * ROWS, segments * ROWS - start)
    result = DataService(state).load_event_list_by_event_count(
        str(source.path),
        "selected",
        start_index=start,
        count=count,
        _file_source=source,
    )
    if not result["success"]:
        raise RuntimeError(result["message"])
    info = result["data"]["lazy_loading_info"]
    np.testing.assert_equal(info["total_file_events"], segments * ROWS)
    np.testing.assert_equal(info["total_file_duration"], (segments - 1) * SECONDS)
    selected = state.get_event_data("selected")
    expected = _events(np.arange(start, start + count))
    np.testing.assert_array_equal(selected.time, expected["TIME"] + offset)
    np.testing.assert_array_equal(selected.pi, expected["PI"])
    return {"selected_rows": count, "start_index": start}


def _time_range(source, segments, offset):
    """Keep photons in the middle gap but exclude it from the two GTIs."""
    state = StateManager()
    gap = segments // 2
    bounds = offset + np.arange(gap - 1, gap + 3) * SECONDS
    result = DataService(state).load_event_list_by_time_range(
        str(source.path), "window", start_time=float(bounds[0]), end_time=float(bounds[-1]),
        _file_source=source,
    )
    if not result["success"]:
        raise RuntimeError(result["message"])
    info = result["data"]["lazy_loading_info"]
    np.testing.assert_equal(info["total_file_duration"], (segments - 1) * SECONDS)
    np.testing.assert_array_equal(info["actual_range"], bounds[[0, -1]])
    selected = state.get_event_data("window")
    expected = _events(np.arange((gap - 1) * ROWS, (gap + 2) * ROWS))
    np.testing.assert_array_equal(selected.time, expected["TIME"] + offset)
    np.testing.assert_array_equal(selected.pi, expected["PI"])
    np.testing.assert_array_equal(selected.gti, bounds.reshape(2, 2))
    return {"selected_rows": len(selected.time), "gtis": len(selected.gti)}


def _sparse_time_scan(source, segments, offset):
    state = StateManager()
    result = DataService(state).load_event_list_by_time_range(
        str(source.path), "sparse", start_time=offset, end_time=offset + DT / 2,
        scan_all_times=True, _file_source=source,
    )
    if not result["success"]:
        raise RuntimeError(result["message"])
    info = result["data"]["lazy_loading_info"]
    assert info["scanned_all_times"]
    np.testing.assert_equal(info["total_file_events"], segments * ROWS)
    selected = state.get_event_data("sparse")
    indices = np.arange(SPARSE_STRIDE - 1, segments * ROWS, SPARSE_STRIDE)
    np.testing.assert_array_equal(selected.time, np.full(len(indices), offset + DT / 4))
    np.testing.assert_array_equal(selected.pi, 100 + indices % 200)
    np.testing.assert_array_equal(selected.gti, [[offset, offset + DT / 2]])
    return {"selected_rows": len(indices), "stride": SPARSE_STRIDE}


def _scan(source, segments, offset):
    with _partial_event_source(source, "ogip", None) as snapshot:
        with _partial_fits_reader(snapshot, data_kind="times") as reader:
            rows = _event_row_count(reader)
            np.testing.assert_equal(rows, segments * ROWS)
            gap = segments // 2
            gtis = _fits_event_gtis(reader)
            np.testing.assert_array_equal(
                gtis, offset + np.array([[0, gap], [gap + 1, segments]]) * SECONDS
            )
            # Uneven chunks split bins and segments across read boundaries.
            chunks = _fits_time_chunks(reader, rows, None, chunk_size=65521)
            spectrum = AveragedPowerspectrum.from_lc_iterable(
                segment_counts(chunks, gtis, DT, SECONDS),
                DT,
                segment_size=SECONDS,
                norm="leahy",
                silent=True,
            )
    expected = 2 * np.abs(np.fft.rfft(COUNTS)[1:-1]) ** 2 / ROWS
    np.testing.assert_equal(spectrum.m, segments - 1)
    np.testing.assert_array_equal(spectrum.freq, np.fft.rfftfreq(len(COUNTS), DT)[1:-1])
    np.testing.assert_allclose(spectrum.power, expected, rtol=1e-12, atol=1e-12)
    np.testing.assert_allclose(
        spectrum.power_err, expected / np.sqrt(segments - 1), rtol=1e-12, atol=1e-12
    )
    return {"used_segments": int(spectrum.m), "frequencies": len(expected)}


def _measure(operation, source, segments, root, offset):
    proc = psutil.Process()
    initial = proc.memory_info().rss
    peak = initial
    scratch = 0
    done = threading.Event()

    def sample():
        nonlocal peak, scratch
        while not done.is_set():
            peak = max(peak, proc.memory_info().rss)
            try:
                scratch = max(
                    scratch,
                    sum(
                        p.stat().st_size
                        for p in root.glob("stingray-input-*/events.evt")
                    ),
                )
            except FileNotFoundError:
                pass  # The snapshot was removed between glob and stat.
            done.wait(0.1)

    sampler = threading.Thread(target=sample)
    sampler.start()
    start = time.perf_counter()
    try:
        details = operation(source, segments, offset)
    finally:
        elapsed = time.perf_counter() - start
        done.set()
        sampler.join()
    print(
        json.dumps(
            dict(
                operation=operation.__name__,
                seconds=elapsed,
                initial_rss=initial,
                sampled_peak_rss=peak,
                sampled_snapshot_bytes=scratch,
                **details,
            )
        ),
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument(
        "--sparse-time-scan", action="store_true",
        help="Measure only the complete time scan on disordered photons with sparse matches.",
    )
    parser.add_argument(
        "--independent-gti-clock", action="store_true",
        help="Use absolute GTIs in milliseconds and shifted photons in seconds. Also verify a time slice.",
    )
    parser.add_argument(
        "--microsecond-photons", action="store_true",
        help="Use microsecond photon times, millisecond keywords and independent absolute GTIs.",
    )
    parser.add_argument(
        "--segments", type=int, default=9, help="5500 for a 2.16 GB table"
    )
    args = parser.parse_args()
    if not 3 <= args.segments <= 20000:
        parser.error("Use 3 to 20000 segments")
    with tempfile.TemporaryDirectory(dir=args.scratch.resolve()) as directory:
        root = Path(directory)
        previous = tempfile.tempdir
        try:
            tempfile.tempdir = directory
            with (root / "generated.evt").open("x+b") as stream:
                independent = args.independent_gti_clock or args.microsecond_photons
                source = _write_observation(
                    stream, args.segments, independent, args.microsecond_photons,
                    sparse=args.sparse_time_scan,
                )
                print(
                    json.dumps(
                        dict(rows=args.segments * ROWS, input_bytes=source.size_bytes)
                    ),
                    flush=True,
                )
                operations = (_slice, _time_range, _scan) if independent else (_slice, _scan)
                if args.sparse_time_scan:
                    operations = (_sparse_time_scan,)
                offset = EVENT_OFFSET if independent else 0
                for operation in operations:
                    _measure(operation, source, args.segments, root, offset)
        finally:
            tempfile.tempdir = previous


if __name__ == "__main__":
    main()
