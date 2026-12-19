"""Check RXTE PCA Cyg X-2 Standard 1 and 2 tables without distributing them."""

import argparse
from decimal import Decimal, localcontext
from hashlib import sha256
from pathlib import Path
import zipfile

from astropy.io import fits
import numpy as np
import stingray
from stingray import Lightcurve
from stingray.io import lcurve_from_fits

from services.curve_transforms import observed_runs
from services.curve_likelihood import CurveLikelihood, LikelihoodRequest
from services.state_manager import StateManager
from services.lightcurve_files import read_lightcurve_fits
from services.project_archive import ArrayReader, verify
from services.project_service import decode


OBSERVATIONS = {
    "std1_ao9_01_01.lc": (
        "05b9299f2d952e6dd75f5dab2ebf012596e6c8fb7764f23c9e57727277a8f747",
        "2005-05-21T20:48:48",
        1,
        [3434, 3540, 3477],
    ),
    "std2_ao9_01_00.lc": (
        "0afaeb550b82955f1531ca6dd733cbb9de48b46247e28ffdd303aa8a6ff40fea",
        "2005-05-20T21:10:40",
        16,
        [217, 217, 217],
    ),
}


def reference(path):
    digest, date, dt, sizes = OBSERVATIONS[path.name]
    assert sha256(path.read_bytes()).hexdigest() == digest
    with fits.open(path) as hdus:
        for hdu in hdus:
            assert hdu.verify_checksum() == hdu.verify_datasum() == 1
        table = hdus["RATE"]
        header = table.header
        assert header["OBJECT"] == "CYG_X-2" and header["DATE-OBS"] == date
        assert header["TIMESYS"] == "TT" and header["TIMEREF"] == "LOCAL"
        assert header["TIMEPIXR"] == 0 and header["TIMEDEL"] == dt
        assert header["TIMEZERI"] == header["TIMEZERF"] == 0
        assert np.all(table.data["FRACEXP"] == 1)
        intervals = np.array([list(r) for r in hdus["STDGTI"].data])
        np.testing.assert_array_equal(np.diff(intervals).ravel(), np.array(sizes) * dt)
        # Reconstruct each center independently from the interval boundaries.
        centers = np.concatenate(
            [
                start + (np.arange(size) + 0.5) * dt
                for (start, _), size in zip(intervals, sizes, strict=True)
            ]
        )
        np.testing.assert_array_equal(table.data["TIME"], centers - dt / 2)
        counts = table.data["RATE"] * dt
        errors = table.data["ERROR"] * dt
        np.testing.assert_allclose(errors**2, counts, rtol=5e-15, atol=0)
        epoch = header["MJDREFI"] + header["MJDREFF"]
    data = lcurve_from_fits(str(path), gtistring="STDGTI", ratecolumn="RATE")
    np.testing.assert_array_equal(data["gti"], intervals)
    np.testing.assert_array_equal(data["counts"], counts)
    np.testing.assert_array_equal(data["err"].astype(float), errors)
    np.testing.assert_array_equal(data["time"] + dt / 2, centers)
    return Lightcurve(
        centers,
        counts,
        dt=dt,
        err=errors,
        err_dist="gauss",
        gti=intervals,
        mjdref=epoch,
        skip_checks=True,
    )


def compare(path, curve, meta, warnings, ref):
    digest, _, dt, sizes = OBSERVATIONS[path.name]
    indices, edges = observed_runs(curve)
    print(
        path.name,
        meta["reader"],
        "center offset (s)",
        float(curve.time[0] - ref.time[0]),
        "complete bins",
        np.diff(edges).tolist(),
        "counts",
        float(curve.counts.sum()),
    )
    for attr in ("time", "counts", "counts_err", "gti", "mjdref", "dt"):
        np.testing.assert_array_equal(
            getattr(curve, attr), getattr(ref, attr), err_msg=attr
        )
    np.testing.assert_array_equal(indices, np.arange(sum(sizes)))
    np.testing.assert_array_equal(np.diff(edges), sizes)
    assert (curve.timesys, curve.timeref, curve.mission, curve.instr) == (
        "TT",
        "LOCAL",
        "XTE",
        "PCA",
    )
    assert curve.err_dist == "gauss"
    assert meta["timepixr"] == 0 and meta["bin_center_offset_s"] == dt / 2
    assert any("TIMEPIXR" in message for message in warnings)
    if hasattr(curve, "result_identity"):
        assert meta["sha256"] == digest
        print("Desktop result", curve.result_identity["result_id"])


def check_deviance(directory):
    """Two adjacent equal-duration PCA measurements one photon from the mean."""
    path = directory / "std1_ao9_01_01.lc"
    ref = reference(path)
    with fits.open(path) as hdus:
        header = hdus["RATE"].header
        assert not any(header[key] for key in ("BACKAPP", "DEADAPP", "VIGNAPP"))
    window = ref[729:3355]
    counts = window.counts.reshape(2, 1313).sum(axis=1)
    np.testing.assert_array_equal(counts, [5691973, 5691975])
    start = window.time[0] - window.dt / 2
    centers = window.time.reshape(2, 1313)[:, 656]
    curve = Lightcurve(
        centers, counts, dt=1313, gti=window.gti, mjdref=ref.mjdref, err_dist="poisson"
    )
    np.testing.assert_array_equal(curve.gti, [[start, start + 2626]])
    state = StateManager()
    state.add_lightcurve_data("standard1", curve)
    response = CurveLikelihood(state).run(
        LikelihoodRequest(
            name="standard1",
            expected_result_id=state.get_lightcurve_identity("standard1"),
            method="poisson",
        )
    )
    assert response["success"], response["message"]
    with localcontext() as ctx:
        ctx.prec = 60
        mean = Decimal(int(counts.sum())) / 2
        expected = []
        for n in map(int, counts):
            divergence = mean - n + n * (Decimal(n) / mean).ln()
            expected.append(float((2 * divergence).sqrt().copy_sign(Decimal(n) - mean)))
    np.testing.assert_allclose(
        response["data"]["residual"], expected, rtol=1e-12, atol=0
    )
    print("Signed Poisson residuals", response["data"]["residual"])


def check(directory, *, project=None, explicit=False, deviance=False):
    print("Stingray", stingray.__version__)
    if deviance:
        return check_deviance(directory)
    if project:
        with zipfile.ZipFile(project) as archive:
            manifest = verify(archive, allocating=True)
            print("Saved with", manifest["stingray_version"])
            state = decode(manifest["state"], arrays=ArrayReader(archive, manifest))
    for filename in OBSERVATIONS:
        path = directory / filename
        ref = reference(path)
        if project:
            curve = state["lightcurve_data"]["cyg_" + filename.split("_")[0]]
            identity = curve.result_identity
            compare(path, curve, identity["inputs"][0], identity["warnings"], ref)
        else:
            with path.open("rb") as stream:
                curve, meta, warnings = read_lightcurve_fits(
                    stream, mjdref=float(ref.mjdref) if explicit else None
                )
            compare(path, curve, meta, warnings, ref)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--project", type=Path)
    mode.add_argument("--explicit", action="store_true")
    mode.add_argument("--deviance", action="store_true")
    check(**vars(parser.parse_args()))
