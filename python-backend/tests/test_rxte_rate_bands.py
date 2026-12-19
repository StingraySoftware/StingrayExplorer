"""Import the same RXTE PCA measurements as scalar and vector OGIP tables."""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pytest
from astropy.io import fits
from stingray.io import lcurve_from_fits

from services.lightcurve_files import describe_lightcurve_hdus, read_lightcurve_fits
from services.project_archive import ArrayReader, verify
from services.project_service import decode
from tests.mission_rxte import SHA256, reference_events


def write_bands(destination):
    photons = reference_events()
    dt = 0.5
    start, stop = photons.gti[0]
    edges = start + np.arange(101) * dt
    assert edges[-1] <= stop
    # Identical leading time cuts in both PHA bands. The live intervals
    # here describe the selection only, not PCA dead time.
    ends = edges[1:].copy()
    ends[[0, 10]] -= [dt / 16, dt / 2]
    exposure = (ends - edges[:-1]) / dt
    counts = []
    for select in (photons.pi < 64, photons.pi >= 64):
        times = photons.time[select]
        counts.append(np.searchsorted(times, ends) - np.searchsorted(times, edges[:-1]))
    counts = np.column_stack(counts)
    clock = dict(
        MJDREF=float(photons.mjdref), TIMESYS=photons.timesys, TIMEREF=photons.timeref,
        TIMEUNIT="s", TIMEZERO=0.0, TSTART=float(start), TSTOP=float(edges[-1]),
    )

    def table(name, data, vector_exposure, cut):
        width = "2D" if data.ndim == 2 else "D"
        hdu = fits.BinTableHDU.from_columns([
            fits.Column(name="TIME", format="D", unit="s", array=edges[:-1] + dt / 2),
            fits.Column(name="RATE", format=width, unit="ct/s", array=data / dt),
            fits.Column(name="ERROR", format=width, unit="ct/s", array=np.sqrt(data) / dt),
            fits.Column(name="FRACEXP", format="D", dim="(1)" if vector_exposure else None,
                        array=exposure[:, None] if vector_exposure else exposure),
        ], name=name)
        hdu.header.update(
            **clock, TIMEDEL=dt, TIMEPIXR=0.5, PHACUT=cut, SRCSHA=SHA256,
            TELESCOP=photons.mission, INSTRUME=photons.instr, OBJECT="M82_ULX",
        )
        return hdu

    gti = fits.BinTableHDU.from_columns([
        fits.Column(name="START", format="D", unit="s", array=edges[:1]),
        fits.Column(name="STOP", format="D", unit="s", array=edges[-1:]),
    ], name="GTI")
    gti.header.update(**clock)
    fits.HDUList([
        fits.PrimaryHDU(),
        table("BANDS", counts, True, "PHA < 64, PHA >= 64"),
        table("HARD", counts[:, 1], True, "PHA >= 64"),
        table("REFERENCE", counts[:, 1], False, "PHA >= 64"),
        gti,
    ]).writeto(destination, checksum=True)
    return edges, exposure, counts


@pytest.mark.parametrize("hdu,band,override", [
    ("BANDS", 1, False), ("HARD", None, True), ("HARD", None, False),
])
def test_shared_exposure(tmp_path, hdu, band, override):
    path = tmp_path / "m82.lc"
    edges, exposure, counts = write_bands(path)
    with fits.open(path) as hdus:
        assert all(t.verify_checksum() == t.verify_datasum() == 1 for t in hdus)
        assert [x["n_bands"] for x in describe_lightcurve_hdus(hdus)] == [2, 1, 1]
        assert hdus[hdu].data["FRACEXP"].shape == (100, 1)
    direct = lcurve_from_fits(str(path), ratehdu=3, ratecolumn="RATE", fracexp_limit=0.9)
    with path.open("rb") as stream:
        curve, record, _ = read_lightcurve_fits(
            stream, hdu=hdu, band=band, mjdref=float(direct["mjdref"]) if override else None
        )
    assert record["band"] == band and record["excluded_bins"] == 1
    assert curve.dt == direct["dt"] == 0.5
    assert curve.mjdref == direct["mjdref"]
    for attr, key in [("time", "time"), ("gti", "gti"), ("counts", "counts")]:
        np.testing.assert_array_equal(getattr(curve, attr), direct[key])
    # Stingray retains the unscaled error at rejected rows. Explorer
    # flags them and zeros both counts and uncertainty on the same grid.
    accepted = exposure >= 0.9
    np.testing.assert_array_equal(curve.exposure_accepted, accepted)
    np.testing.assert_array_equal(curve.counts_err[accepted], direct["err"][accepted])
    np.testing.assert_array_equal(direct["err"][~accepted], np.sqrt(counts[~accepted, 1]))
    np.testing.assert_array_equal(curve.input_frac_exp, exposure)
    np.testing.assert_array_equal(curve.time, edges[:-1] + 0.25)
    expected = counts[:, 1]
    np.testing.assert_array_equal(curve.counts, np.where(exposure >= 0.9, expected / exposure, 0))
    np.testing.assert_array_equal(
        curve.counts_err, np.where(exposure >= 0.9, np.sqrt(expected) / exposure, 0)
    )


def check_project(path, project, capture=None):
    """Check both desktop selections against the scalar OGIP reference and raw events."""
    with ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        state = decode(manifest["state"], arrays=ArrayReader(archive, manifest))
    with fits.open(path) as hdus:
        assert all(t.verify_checksum() == t.verify_datasum() == 1 for t in hdus)
        assert hdus["REFERENCE"].header["SRCSHA"] == SHA256
        exposure = hdus["REFERENCE"].data["FRACEXP"].copy()
    events = reference_events()
    times = events.time[events.pi >= 64]
    starts = events.gti[0, 0] + np.arange(100) / 2
    measured = np.array([
        np.count_nonzero((times >= start) & (times < start + live / 2))
        for start, live in zip(starts, exposure, strict=True)
    ])
    identities = set()
    rows = []
    selections = [("m82bands", "BANDS", 1, 0.9), ("m82hard", "HARD", None, 0.9)]
    if capture or "m82half" in state["lightcurve_data"]:
        selections.append(("m82half", "HARD", None, 0.5))
    for name, hdu, band, limit in selections:
        direct = lcurve_from_fits(str(path), ratehdu=3, ratecolumn="RATE", fracexp_limit=limit)
        accepted = exposure >= limit
        curve = state["lightcurve_data"][name]
        identity = curve.result_identity
        identities.add(identity["result_id"])
        source = identity["inputs"][0]
        assert source["sha256"] == sha256(path.read_bytes()).hexdigest()
        assert source["hdu"]["name"] == hdu and source["band"] == band
        assert source["fracexp_limit"] == limit
        assert source["excluded_bins"] == np.count_nonzero(~accepted)
        assert any("failed exposure" in w for w in identity["warnings"]) == (limit == 0.9)
        rows.append({
            "selection": {
                key: identity["parameters"][key]
                for key in ("output_name", "hdu", "rate_column", "band", "mjdref")
            } | {"fracexp_limit": source["fracexp_limit"]},
            "warnings": identity["warnings"],
            "source": source["source_name"],
            "sha256": source["sha256"],
            "result_id": identity["result_id"],
        })
        assert curve.err_dist == "gauss" and curve.dt == direct["dt"] == 0.5
        assert curve.mjdref == direct["mjdref"] == float(events.mjdref)
        assert (curve.timesys.upper(), curve.timeref.upper()) == ("TDB", "SOLARSYSTEM")
        np.testing.assert_array_equal(curve.input_frac_exp, exposure)
        np.testing.assert_array_equal(curve.exposure_accepted, accepted)
        np.testing.assert_array_equal(curve.time, starts + 0.25)
        np.testing.assert_array_equal(curve.time, direct["time"])
        np.testing.assert_array_equal(curve.gti, direct["gti"])
        np.testing.assert_array_equal(curve.counts, direct["counts"])
        np.testing.assert_array_equal(curve.counts_err[accepted], direct["err"][accepted])
        for attr, values in [("counts", measured), ("counts_err", np.sqrt(measured))]:
            np.testing.assert_array_equal(
                getattr(curve, attr), np.where(accepted, values / exposure, 0)
            )
        print(name, identity["result_id"], source["stingray_version"], measured.sum(),
              curve.counts.sum(), accepted.sum(), direct["err"][~accepted])
    assert len(identities) == len(selections)
    if capture:
        with capture.open("x", encoding="utf-8") as file:
            print(json.dumps(rows, indent=2), file=file)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--project", type=Path)
    parser.add_argument("--capture", type=Path)
    args = parser.parse_args()
    if args.project:
        check_project(args.destination, args.project, args.capture)
    elif args.capture:
        parser.error("--capture requires --project")
    else:
        write_bands(args.destination)
