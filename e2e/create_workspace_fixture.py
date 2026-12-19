"""Prepare selected genuine mission rows for desktop workspace checks."""

import argparse
from hashlib import sha256
from pathlib import Path

from astropy.io import fits
import numpy as np


def create_crab_inputs(directory: Path) -> None:
    """Keep the original Crab excerpt and a reversed copy without header bounds."""
    source = (Path(__file__).resolve().parents[1] / "python-backend" / "tests"
              / "fixtures" / "laxpc_file_read.fits")
    data = source.read_bytes()
    if sha256(data).hexdigest() != "c8b71a5caf767852d31cadec887d6cc70d63344d6fcf598ba7fd7d77553d9fe4":
        raise ValueError("Unexpected AstroSat LAXPC input")
    with (directory / "no_gti.evt").open("xb") as stream:
        stream.write(data)
    with fits.open(directory / "no_gti.evt") as hdus:
        hdus[1].data = hdus[1].data[::-1].copy()
        for hdu in hdus[:2]:
            for key in ("TSTART", "TSTOP"):
                for suffix in ("", "I", "F"):
                    del hdu.header[key + suffix]
        hdus.writeto(directory / "endpoints.evt", checksum=True)


def create_correction_fixtures(directory: Path) -> None:
    """Use disjoint RXTE PCA pulse-height bands for correction arithmetic."""
    source = Path(__file__).resolve().parents[1] / "files/data/xte_gx_test.evt.gz"
    digest = sha256(source.read_bytes()).hexdigest()
    if digest != "34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d":
        raise ValueError("Unexpected M82 observation")
    starts = np.arange(32)
    fractions = np.ones(32)
    fractions[[0, 7, 15]] = [0.9375, 0.8125, 0.5]
    with fits.open(source) as hdus:
        for hdu in hdus:
            if hdu.verify_checksum() != 1 or hdu.verify_datasum() != 1:
                raise ValueError("Invalid M82 FITS checksum")
        photons = hdus["XTE_SE"]
        header = photons.header
        assert header["TIMEPIXR"] == 0 and header["TIMEZERO"] == 0
        # Exact binary shift inside the common GTI. The half-tick shift
        # applies to individual photon times, never to the GTI edges.
        days = 5830.99365234375
        offset = days * 86400
        assert all(
            h.data["START"][0] <= offset and h.data["STOP"][0] >= offset + 32
            for h in hdus if h.name == "GTI"
        )
        times = photons.data["TIME"] + header["TIMEDEL"] / 2 - offset
        pha = photons.data["PHA"].copy()
        clock = dict(
            MJDREFI=header["MJDREFI"] + int(days),
            MJDREFF=header["MJDREFF"] + (days - int(days)),
            TIMESYS=header["TIMESYS"], TIMEREF=header["TIMEREF"],
            PLEPHEM=header["PLEPHEM"], TIMEUNIT="s", TIMEZERO=0.0,
        )
    for name, select in (("raw_signal", pha < 64), ("raw_sky", pha >= 64)):
        # Take a measured leading interval per bin. These are selection
        # fractions, not an instrument live-time calibration or a sky region.
        band = times[select]
        rate = np.searchsorted(band, starts + fractions) - np.searchsorted(band, starts)
        table = fits.BinTableHDU.from_columns([
            fits.Column(name="TIME", format="D", unit="s", array=starts + 0.5),
            fits.Column(name="RATE", format="D", unit="count/s", array=rate),
            fits.Column(name="RATE_ERR", format="D", unit="count/s", array=np.sqrt(rate)),
            fits.Column(name="FRACEXP", format="D", array=fractions),
        ], name="RATE")
        table.header.update(
            **clock, TIMEDEL=1.0, TSTART=0.0, TSTOP=32.0, TIMEPIXR=0.5,
            TELESCOP=header["TELESCOP"], INSTRUME=header["INSTRUME"],
            OBJECT=header["OBJECT"], SRCSHA=digest,
            PHACUT="PHA < 64" if name == "raw_signal" else "PHA >= 64",
        )
        gti = fits.BinTableHDU.from_columns([
            fits.Column(name="START", format="D", unit="s", array=starts[:1]),
            fits.Column(name="STOP", format="D", unit="s", array=starts[-1:] + 1),
        ], name="GTI")
        gti.header.update(**clock)
        fits.HDUList([fits.PrimaryHDU(), table, gti]).writeto(
            directory / f"{name}.fits", checksum=True
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    real = parser.add_mutually_exclusive_group()
    real.add_argument("--crab", action="store_true", help="Prepare the two real AstroSat inputs")
    real.add_argument("--corrections", action="store_true", help="Prepare measured RXTE M82 band selections")
    # Recognize the historical flags to identify their retired synthetic inputs.
    legacy = parser.add_argument_group("historical options (retired)")
    legacy.add_argument("--duration", type=float)
    legacy.add_argument("--detector", type=int, choices=(1, 2))
    legacy.add_argument("--responses", action="store_true")
    legacy.add_argument("--weighted", action="store_true")
    legacy.add_argument("--rates", action="store_true")
    arguments = parser.parse_args()
    if (arguments.duration is not None or arguments.detector is not None
            or arguments.responses or arguments.weighted or arguments.rates
            or not (arguments.crab or arguments.corrections)):
        parser.error(
            "Synthetic workspace inputs are retired. Use --crab or --corrections "
            "for measured mission inputs, or use the real suites in workspace-workflow.mjs --plan."
        )
    if arguments.crab:
        create_crab_inputs(arguments.destination)
    else:
        create_correction_fixtures(arguments.destination)
