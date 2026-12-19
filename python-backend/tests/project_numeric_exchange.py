"""Record the x87 project codec samples on a machine with 80-bit long doubles.

From python-backend, run python -m tests.project_numeric_exchange prepare INPUT
with the application interpreter, then python tests/project_numeric_exchange.py
write INPUT OUTPUT_DIR with an x86 NumPy interpreter. Both destinations must
be new. Compare the resulting archives with the real observation in
test_project_numeric_platforms before retaining new copies.
"""

import argparse
import json
from pathlib import Path
import sys
import zipfile

import numpy as np


def prepare(path):
    from astropy.io import fits
    from stingray import Crossspectrum, __version__
    from tests.mission_rxte import OBSERVATION, SHA256, reference_events

    events = reference_events()
    with fits.open(OBSERVATION) as hdus:
        header = hdus["XTE_SE"].header
        epoch = (header["MJDREFI"], header["MJDREFF"])
    curves = [
        events.apply_mask(mask, inplace=False).to_lc(dt=0.125)
        for mask in (events.pi < 64, events.pi >= 64)
    ]
    cross = Crossspectrum(*curves, norm="leahy")
    times = events.time.astype(np.float64)
    powers = cross.power.astype(np.complex128)
    np.testing.assert_array_equal(times, events.time)
    np.testing.assert_array_equal(powers, cross.power)
    assert times[-1] > events.gti[-1, 1]
    with path.open("xb") as stream:
        np.savez(
            stream,
            times=times,
            cross=powers,
            epoch=epoch,
            observation=SHA256,
            stingray=__version__,
            stop=float(events.gti[-1, 1]),
        )


def write(path, destination):
    # The standalone writer only needs NumPy. Use the same archive module
    # without loading the other backend services in this interpreter.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services"))
    from project_archive import ArrayReader, ArrayWriter, SCHEMA, verify

    assert (
        np.finfo(np.longdouble).nmant == 63 and np.dtype(np.longdouble).itemsize == 16
    )
    assert sys.byteorder == "little"
    with np.load(path, allow_pickle=False) as data:
        times = data["times"].astype(np.longdouble)
        cross = data["cross"].astype(np.clongdouble)
        epoch = np.sum(data["epoch"].astype(np.longdouble))
        outside = times[times >= data["stop"]]
        origin = dict(
            observation=str(data["observation"]),
            stingray=str(data["stingray"]),
            numpy=np.__version__,
        )
    # Codec boundary case only. Use paired fields for out-of-GTI photons:
    # unavailable in-GTI time and the measured arrival MJD. A NaN in the
    # first field must not hide precision loss in the second.
    pair = np.empty(len(outside), dtype=np.clongdouble)
    pair.real = np.nan
    pair.imag = epoch + outside / 86400
    assert pair.size and np.any(
        pair.imag.astype(np.float64).astype(np.longdouble) != pair.imag
    )
    destination.mkdir()
    for name, arrays in (
        ("portable", {"real": times, "complex": cross}),
        ("epoch", {"epoch": epoch, "masked": pair}),
    ):
        target = destination / f"rxte_x87_{name}.npz"
        with zipfile.ZipFile(target, "x") as archive:
            writer = ArrayWriter(archive)
            refs = {field: writer(array) for field, array in arrays.items()}
            manifest = dict(
                schema=SCHEMA, arrays=writer.records, refs=refs, origin=origin
            )
            archive.writestr(zipfile.ZipInfo("manifest.json"), json.dumps(manifest))
        with zipfile.ZipFile(target) as archive:
            reader = ArrayReader(archive, verify(archive))
            for field, ref in refs.items():
                value = reader(ref)
                np.testing.assert_array_equal(value.real, arrays[field].real)
                np.testing.assert_array_equal(value.imag, arrays[field].imag)
                assert value.dtype == arrays[field].dtype
                with archive.open(ref["$array_file"]) as stream:
                    raw = np.load(stream, allow_pickle=False)
                assert not np.any(
                    raw.reshape(-1).view(np.uint8).reshape(-1, 16)[:, 10:]
                )
                assert ("portable_file" in writer.records[ref["$array_file"]]) == (
                    name == "portable"
                )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["prepare", "write"])
    parser.add_argument("path", type=Path)
    parser.add_argument("destination", type=Path, nargs="?")
    args = parser.parse_args()
    if args.mode == "prepare":
        prepare(args.path)
    else:
        if args.destination is None:
            parser.error("write requires an output directory")
        write(args.path, args.destination)
