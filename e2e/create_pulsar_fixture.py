"""Extract measured NuSTAR FPMA photons for independent Pulsar acceptance.

The original public 4U 0142+61 observation 30001023002 was checksum verified.
The 60-arcsec on-source region, 3 <= energy < 79 keV and recorded half-open
GTIs select actual photons without changing their arrival times or PI values.
The optional measured phase-selection stress deliberately concentrates phases
and must never be interpreted as a pulsation detection. Both products retain
TT LOCAL satellite times with CLOCKAPP=False; no barycentric correction is
applied by this extraction.
"""

import argparse
import hashlib
import json
from os import getenv
from pathlib import Path

from astropy.io import fits
import numpy as np

OBS_ID = "30001023002"
SOURCE_NAME = "nu30001023002A01_cl.evt.gz"
SOURCE = (
    Path(getenv("STINGRAY_TEST_NAS_ROOT") or "/Volumes/data/StingrayExplorer")
    / "mission-observations" / "nustar" / OBS_ID
    / SOURCE_NAME
)
SOURCE_SHA256 = "16bb367ef24254782b87a1995da1d217be49ad0726f29d54d411467f9948c80a"
SOURCE_URL = f"https://heasarc.gsfc.nasa.gov/FTP/nustar/data/obs/00/3/{OBS_ID}/event_cl/{SOURCE_NAME}"
FREQUENCY = 1 / 8.689158
REFERENCE_TIME = 133623621


def create_fixture(
    destination: Path,
    metadata_destination: Path | None = None,
    *,
    source: Path = SOURCE,
    probability_stress=False,
) -> dict:
    """Write a compact measured event extraction and reproducible reference."""
    destination = Path(destination)
    source = Path(source)
    if destination.exists():
        raise FileExistsError(f"Refusing to replace an existing fixture: {destination}")
    if metadata_destination is not None and Path(metadata_destination).exists():
        raise FileExistsError("Refusing to replace existing fixture metadata")
    assert hashlib.sha256(source.read_bytes()).hexdigest() == SOURCE_SHA256
    destination.parent.mkdir(parents=True, exist_ok=True)
    with fits.open(source, memmap=False) as archive:
        assert len(archive) == 7
        assert all(
            hdu.verify_checksum() == hdu.verify_datasum() == 1 for hdu in archive
        )
        original = archive["EVENTS"]
        header = original.header
        assert header["OBS_ID"] == OBS_ID and header["OBJECT"] == "4U0142p61"
        assert header["INSTRUME"] == "FPMA" and header["TELESCOP"] == "NuSTAR"
        assert header["TIMESYS"] == "TT" and header["TIMEREF"] == "LOCAL"
        assert header["TASSIGN"] == "SATELLITE" and not header["CLOCKAPP"]
        assert header["TIMEZERO"] == 0 and header["TSTART"] == REFERENCE_TIME
        assert "TIMEDEL" not in header and "TIMEPIXR" not in header
        assert header["TCRPX38"] == header["TCRPX39"] == 500.5
        assert abs(header["TCDLT38"]) == header["TCDLT39"] == 0.0006828076
        gtis = np.column_stack(
            (archive["GTI"].data["START"], archive["GTI"].data["STOP"])
        )
        assert len(original.data) == 47410 and len(gtis) == 153
        data = original.data
        times = np.asarray(data["TIME"])
        radius = 60 / (0.0006828076 * 3600)
        region = (data["X"] - 500.5) ** 2 + (data["Y"] - 500.5) ** 2 <= radius**2
        energy = 1.62 + 0.04 * data["PI"]
        index = np.searchsorted(gtis[:, 0], times, side="right") - 1
        keep = (
            region
            & (energy >= 3)
            & (energy < 79)
            & (index >= 0)
            & (times < gtis[np.maximum(index, 0), 1])
        )
        assert np.count_nonzero(keep) == 12637
        if probability_stress:
            # Keep unchanged measured arrivals only in complete measured 8 s
            # cycles. An explicit phase cut intentionally stresses numerical
            # probability underflow, rather than describing the actual pulse.
            relative = gtis - REFERENCE_TIME
            lower = np.ceil(relative[:, 0] / 8) * 8
            upper = np.floor(relative[:, 1] / 8) * 8
            complete = lower < upper
            gtis = REFERENCE_TIME + np.column_stack((lower[complete], upper[complete]))
            idx = np.searchsorted(gtis[:, 0], times, side="right") - 1
            keep &= (idx >= 0) & (times < gtis[np.maximum(idx, 0), 1])
            keep &= np.remainder((times - REFERENCE_TIME) / 8, 1) < 1 / 16
            assert np.count_nonzero(keep) == 790 and len(gtis) == 45
            assert np.diff(gtis).sum() == 3224 * 8
        selected = data[keep].copy()
        primary = archive[0].copy()
        events = fits.BinTableHDU(data=selected, header=header.copy(), name="EVENTS")
        if probability_stress:
            gti = fits.BinTableHDU.from_columns(
                [
                    fits.Column(name="START", format="D", unit="s", array=gtis[:, 0]),
                    fits.Column(name="STOP", format="D", unit="s", array=gtis[:, 1]),
                ],
                header=archive["GTI"].header.copy(),
                name="GTI",
            )
            for hdu in (primary, events, gti):
                hdu.header["TSTART"] = float(gtis[0, 0])
                hdu.header["TSTOP"] = float(gtis[-1, 1])
                if "ONTIME" in hdu.header:
                    hdu.header["ONTIME"] = float(np.diff(gtis).sum())
                # These mission livetime/exposure corrections do not describe
                # the specifically trimmed stress windows.
                for key in ("EXPOSURE", "LIVETIME", "DEADC"):
                    if key in hdu.header:
                        del hdu.header[key]
                hdu.header.add_history(
                    "Measured phase-selection numerical stress only; no detection claim."
                )
        else:
            gti = archive["GTI"].copy()
        events.header.add_history(
            "Measured NuSTAR FPMA archive extraction; 60 arcsec, 3-79 keV, original GTIs."
        )
        events.header.add_history(
            f"Original source: {SOURCE_NAME}; no clock correction applied."
        )
        fits.HDUList([primary, events, gti]).writeto(destination, checksum=True)
        mjdref_components = {key: header[key] for key in ("MJDREFI", "MJDREFF")}
        mjdref = mjdref_components["MJDREFI"] + mjdref_components["MJDREFF"]
    times = np.asarray(selected["TIME"], dtype=np.float64)
    channels = np.asarray(selected["PI"])
    with fits.open(destination) as exported:
        assert all(
            hdu.verify_checksum() == hdu.verify_datasum() == 1 for hdu in exported
        )
        np.testing.assert_array_equal(exported["EVENTS"].data["TIME"], times)
        np.testing.assert_array_equal(exported["EVENTS"].data["PI"], channels)
        np.testing.assert_array_equal(
            np.column_stack(
                (exported["GTI"].data["START"], exported["GTI"].data["STOP"])
            ),
            gtis,
        )
    summary = {
        "schema": "stingray-explorer.measured-pulsar-fixture.v2",
        "photons": int(times.size),
        "duration_seconds": float(gtis[-1, 1] - gtis[0, 0]),
        "observed_seconds": float(np.diff(gtis).sum()),
        "frequency": 0.125 if probability_stress else FREQUENCY,
        "reference_time": str(REFERENCE_TIME),
        "probability_stress": probability_stress,
        "source": {
            "mission": "NuSTAR",
            "instrument": "FPMA",
            "observation_id": OBS_ID,
            "source_url": SOURCE_URL,
            "sha256": SOURCE_SHA256,
            "archive_hdu_checksums_verified": 7,
            "selection": {
                "sky_reference_pixel": [500.5, 500.5],
                "radius_arcsec": 60,
                "energy_kev_half_open": [3, 79],
                "gti_convention": "[start, stop)",
                **(
                    {
                        "phase_cut_at_hz": 0.125,
                        "phase_max_exclusive": 1 / 16,
                        "gtis": "complete 8 s cycles inside recorded intervals",
                    }
                    if probability_stress
                    else {}
                ),
            },
        },
        "clock_warning": "TT LOCAL satellite clock, CLOCKAPP=False. No barycentric correction applied. Local algorithm comparisons only.",
        "timing_metadata": {
            "mjdref": mjdref,
            "mjdref_components": mjdref_components,
            "timesys": "TT",
            "timeref": "LOCAL",
            "ephem": None,
            "timeunit": "s",
            "clockapp": False,
            "barycentric_correction_applied": False,
        },
        "event_times": times.tolist(),
        "event_pi": channels.tolist(),
        "gti": gtis.tolist(),
        "fits_path": str(destination.resolve()),
        "fits_sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
        "event_times_float64_le_sha256": hashlib.sha256(
            times.astype("<f8").tobytes()
        ).hexdigest(),
    }
    if metadata_destination is not None:
        metadata_destination = Path(metadata_destination)
        metadata_destination.parent.mkdir(parents=True, exist_ok=True)
        with metadata_destination.open("x", encoding="utf-8") as file:
            json.dump(summary, file, indent=2)
            file.write("\n")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--summary", type=Path)
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--probability-stress", action="store_true")
    arguments = parser.parse_args()
    result = create_fixture(
        arguments.destination,
        arguments.summary,
        source=arguments.source,
        probability_stress=arguments.probability_stress,
    )
    print(
        json.dumps(
            {
                key: value
                for key, value in result.items()
                if key not in {"event_times", "event_pi"}
            }
        )
    )
