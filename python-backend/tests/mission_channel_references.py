"""Portable PI samples extracted from five public mission event products.

The fixture contains the first 32 unmodified rows in each EVENTS table. The
optional archive check verifies those rows and their provenance against the
retained original files, with no network access or generated measurements.
"""

import argparse
import gzip
from hashlib import file_digest
import json
from pathlib import Path

from astropy.io import fits
import numpy as np


REFERENCE = Path(__file__).parent / "fixtures" / "mission_channel_references.json"


def _reference_key(mission):
    mission = mission.upper()
    return {"CHANDRA": "AXAF", "XMM-NEWTON": "XMM"}.get(mission, mission)


def channel_reference(mission):
    """Return the immutable archived sample's metadata and channels as a fresh dict."""
    return json.loads(REFERENCE.read_text())[_reference_key(mission)]


def measured_pi(mission):
    """Return the 32 measured integer PI channels from the selected observation."""
    return channel_reference(mission)["pi"]


def independent_rough_energy_kev(mission):
    """Evaluate the nominal rough channel-to-energy relation in keV.

    IXPE bins are 40 eV wide with centers 20 eV above this lower edge. The
    Chandra ACIS convention encodes PI starting at 1 with 14.6 eV bins. The
    event energy is not exactly recoverable from either binned channel value.
    NuSTAR uses the channel midpoint (40 eV width, channel 0 begins at 1.60 keV).
    Swift XRT has no supported public Stingray rough-calibration function.
    """
    mission = _reference_key(mission)
    pi = np.asarray(measured_pi(mission), dtype=np.float64)
    if mission == "XMM":
        return pi / 1000
    if mission == "IXPE":
        return pi * 40 / 1000
    if mission == "AXAF":
        return (pi - 1) * 14.6 / 1000
    if mission == "NUSTAR":
        return (40 * pi + 1620) / 1000
    raise ValueError(f"No supported rough relation for {mission}")


def verify_archived_observation(archive_root, mission):
    """Verify the complete retained source and the captured rows independently."""
    reference = channel_reference(mission)
    source = Path(archive_root) / reference["archive_relpath"]
    assert source.stat().st_size == reference["compressed_size_bytes"]
    with source.open("rb") as stream:
        assert file_digest(stream, "sha256").hexdigest() == reference["sha256"]
    # Reading to EOF checks the gzip CRC and length, including XMM PPS files
    # whose archive does not contain FITS checksum cards.
    with gzip.open(source, "rb") as stream:
        size = sum(len(chunk) for chunk in iter(lambda: stream.read(1024 * 1024), b""))
    assert size == reference["decompressed_size_bytes"]
    with fits.open(source) as hdus:
        hdus.verify("exception")
        integrity = []
        for hdu in hdus:
            if hdu.header.get("DATASUM") == "":
                assert hdu.name == "PRIMARY" and hdu.data is None
                datasum = "blank"
            else:
                datasum = hdu.verify_datasum()
            integrity.append({"name": hdu.name, "checksum": hdu.verify_checksum(), "datasum": datasum})
        assert integrity == reference["hdu_integrity"]
        events = hdus["EVENTS"]
        assert {key: events.header.get(key) for key in reference["header"]} == reference["header"]
        assert events.columns["PI"].unit == reference["pi_unit"]
        start, stop = reference["row_range"]
        np.testing.assert_array_equal(events.data["PI"][start:stop], reference["pi"])
        if "energy_ev" in reference:
            energy = events.data["ENERGY"][start:stop].astype(float)
            np.testing.assert_array_equal(energy, reference["energy_ev"])
            np.testing.assert_array_equal(np.floor(energy / 14.6) + 1, reference["pi"])
    return reference


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive_root", type=Path, help="Root of retained original mission observations")
    args = parser.parse_args()
    for mission in ("XMM", "IXPE", "AXAF", "SWIFT", "NUSTAR"):
        reference = verify_archived_observation(args.archive_root, mission)
        print(mission, reference["header"]["OBS_ID"], reference["sha256"], len(reference["pi"]), "measured channels verified")


if __name__ == "__main__":
    main()
