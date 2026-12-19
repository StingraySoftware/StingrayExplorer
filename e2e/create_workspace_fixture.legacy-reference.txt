"""Prepare measured mission rows or legacy workspace inputs for desktop checks."""

from hashlib import sha256
from pathlib import Path
import argparse

from astropy.io import fits
import numpy as np


def create_fixture(
    destination: Path, duration: float = 128.0, detector: int | None = None,
    weighted: bool = False,
) -> None:
    if not np.isfinite(duration) or duration <= 0:
        raise ValueError("The synthetic observation duration must be positive")
    if detector is None:
        resolution = 1 / 128
        rng = np.random.default_rng(20261112)
        rate = 1_000.0
        amplitude = 0.4
        peak = rate * (1 + amplitude)
        candidates = np.sort(rng.uniform(0, duration, rng.poisson(peak * duration)))
        accepted = rng.uniform(0, peak, candidates.size) < rate * (
            1 + amplitude * np.sin(2 * np.pi * 5 * candidates)
        )
        times = candidates[accepted]
    else:
        # Independent constant-rate counters on a microsecond clock. Following
        # each detection the counter is insensitive for 2,500 ticks. Arrivals
        # during this interval do not extend the dead time.
        rng = np.random.default_rng(20261112 + detector)
        resolution = 1e-6
        waits = rng.geometric(-np.expm1(-300 * resolution), size=int(duration * 400) + 2)
        ticks = np.cumsum(waits + 2500) - 2500
        times = (ticks[ticks + 0.5 < duration / resolution] + 0.5) * resolution
    channels = rng.integers(100, 900, size=times.size, dtype=np.int32)
    primary = fits.PrimaryHDU()
    primary.header.update(TELESCOP="NICER", INSTRUME="XTI", OBJECT="SYNTHETIC")
    events = fits.BinTableHDU.from_columns(
        [
            fits.Column(name="TIME", format="D", unit="s", array=times),
            fits.Column(name="PI", format="J", array=channels),
            *([fits.Column(name="WEIGHT", format="D", array=(np.arange(len(times)) % 13 - 3) / 8)]
              if weighted else []),
        ],
        name="EVENTS",
    )
    events.header.update(
        TELESCOP="NICER",
        INSTRUME="XTI",
        MJDREFI=58_000,
        MJDREFF=0.0,
        TIMESYS="TT",
        TIMEREF="LOCAL",
        TIMEUNIT="s",
        TIMEZERO=0.0,
        TIMEDEL=resolution,
        TSTART=0.0,
        TSTOP=duration,
    )
    gtis = fits.BinTableHDU.from_columns(
        [
            fits.Column(name="START", format="D", unit="s", array=[0.0]),
            fits.Column(name="STOP", format="D", unit="s", array=[duration]),
        ],
        name="GTI",
    )
    fits.HDUList([primary, events, gtis]).writeto(destination, checksum=True)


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


def create_rate_fixtures(directory: Path) -> None:
    """Distinct OGIP inputs for grant-backed inspections and manual epochs."""
    create_crab_inputs(directory)
    create_fixture(directory / "by_offset.evt")
    with fits.open(directory / "by_offset.evt", mode="update", checksum=True) as hdus:
        for hdu in hdus[1:]:
            hdu.header.update(TIMEZERO=12345.25, TIMEUNIT="s")
    create_fixture(directory / "by_independent.evt")
    with fits.open(directory / "by_independent.evt", mode="update", checksum=True) as hdus:
        hdus["EVENTS"].header["TIMEZERO"] = 12345.25
        hdus["GTI"].header.update(TIMEZERO=0.0, TIMEUNIT="s")
        hdus["GTI"].data["START"][0] = 12361.25
        hdus["GTI"].data["STOP"][0] = 12377.25
    create_fixture(directory / "by_units.evt")
    with fits.open(directory / "by_units.evt", mode="update", checksum=True) as hdus:
        photons = hdus["EVENTS"]
        photons.columns["TIME"].unit = "us"
        photons.data["TIME"] = np.rint(photons.data["TIME"] * 1_000_000)
        photons.header.update(
            TIMEUNIT="ms", TIMEZERO=12345250.0, TIMEDEL=1000 / 128,
            TSTART=12345250.0, TSTOP=12473250.0,
        )
        hdus["GTI"].header.update(TIMEUNIT="s", TIMEZERO=0.0)
        hdus["GTI"].data["START"][0] = 12345.25
        hdus["GTI"].data["STOP"][0] = 12473.25
    for name, length in (
        ("early_rate", 64), ("selected_rate", 128),
        ("epoch_first", 96), ("epoch_second", 112),
        ("large_rate", 2_000_001),
    ):
        times = np.arange(length, dtype=float) + 0.5
        rate = 20 + np.arange(length) % 7
        table = fits.BinTableHDU.from_columns(
            [
                fits.Column(name="TIME", format="D", unit="s", array=times),
                fits.Column(name="RATE", format="E", unit="count/s", array=rate),
                fits.Column(name="ERROR", format="E", array=np.sqrt(rate)),
            ],
            name="RATE",
        )
        table.header.update(
            TELESCOP="NICER", INSTRUME="XTI", MJDREFI=58000, MJDREFF=0.0,
            TIMESYS="TT", TIMEUNIT="s", TIMEDEL=1.0, TSTART=0.0, TSTOP=length,
        )
        if name.startswith("epoch_"):
            del table.header["MJDREFI"]
            del table.header["MJDREFF"]
        hdus = [fits.PrimaryHDU(), table]
        if name == "epoch_second":
            bands = np.column_stack([rate + 1, rate + 2, rate + 3])
            other = fits.BinTableHDU.from_columns(
                table.columns + fits.ColDefs([
                    fits.Column(name="RATE1", format="3E", array=bands),
                    fits.Column(name="ERROR1", format="3E", array=bands / 4),
                    fits.Column(name="COUNTS", format="257J", array=np.tile(rate[:, None], (1, 257))),
                ]), header=table.header,
            )
            other.name = "RATE_ALT"
            other.data["RATE"] += 10
            hdus.append(other)
        fits.HDUList(hdus).writeto(
            directory / f"{name}.fits", checksum=True
        )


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


def create_response_fixtures(directory: Path):
    channels = np.arange(900, -1, -1)
    for name, shift in (("calibration", 0), ("other_calibration", 1)):
        table = fits.BinTableHDU.from_columns([
            fits.Column(name="CHANNEL", format="J", array=channels),
            fits.Column(name="E_MIN", format="D", unit="eV", array=125 * (channels + shift)),
            fits.Column(name="E_MAX", format="D", unit="keV", array=(channels + shift + 1) / 8),
        ], name="EBOUNDS")
        table.writeto(directory / f"{name}.rmf", checksum=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--duration", type=float, default=128.0)
    parser.add_argument("--detector", type=int, choices=(1, 2))
    parser.add_argument("--responses", action="store_true")
    parser.add_argument("--weighted", action="store_true")
    parser.add_argument("--rates", action="store_true")
    parser.add_argument("--crab", action="store_true", help="Only the two real AstroSat inputs")
    parser.add_argument("--corrections", action="store_true")
    arguments = parser.parse_args()
    if arguments.crab:
        create_crab_inputs(arguments.destination)
    elif arguments.responses:
        create_response_fixtures(arguments.destination)
    elif arguments.corrections:
        create_correction_fixtures(arguments.destination)
    elif arguments.rates:
        create_rate_fixtures(arguments.destination)
    else:
        create_fixture(arguments.destination, arguments.duration, arguments.detector, arguments.weighted)
