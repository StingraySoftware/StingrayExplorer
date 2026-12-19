"""Independently verify the actual native NICER mission-I/O project archive."""

import argparse
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import numpy as np

from services.project_archive import ArrayReader, verify
from services.project_service import decode
from tests.mission_nicer import checked_observation


def check(path):
    with ZipFile(path) as archive:
        manifest = verify(archive, allocating=True)
        reader = ArrayReader(archive, manifest)
        state = decode(manifest["state"], arrays=reader)
        views = decode(manifest["renderer"], arrays=reader)

    times, channels, detectors, gtis = checked_observation()
    events = state["event_data"]
    assert set(events) == {"nicer_native", "nicer_native_rough"}
    for event in events.values():
        for field, measured in (
            ("time", times), ("pi", channels), ("detector_id", detectors), ("gti", gtis),
        ):
            np.testing.assert_array_equal(getattr(event, field), measured)
        np.testing.assert_allclose(event.energy, channels / 100, rtol=2e-15, atol=0)
        assert event.timesys.lower() == "tt" and event.timeref.lower() == "local"
        assert event.dt == 4e-8
    ids = manifest["event_ids"]
    assert ids["nicer_native"] != ids["nicer_native_rough"]
    derived = events["nicer_native_rough"]
    assert derived.event_lineage["parents"][0]["dataset_id"] == ids["nicer_native"]
    assert derived.mission_io_conversion_type == "rough_approximate"
    converted = views["Approximate PI-to-energy conversion"]["result"]
    assert converted["count"] == len(times) and converted["preview_count"] == 500
    assert converted["energy_unit"] == "keV"
    assert converted["saved_event_list"] == "nicer_native_rough"
    assert converted["saved_dataset_id"] == ids["nicer_native_rough"]
    np.testing.assert_array_equal([row["pi"] for row in converted["rows"]], channels[:500])
    np.testing.assert_allclose(
        [row["energy_kev"] for row in converted["rows"]],
        channels[:500] / 100, rtol=2e-15, atol=0,
    )
    print(
        "Verified", len(times), "photons per dataset, all coordinates and GTIs, "
        "52 detector IDs, source and derived identity, all 500 renderer preview rows."
    )
    print("Stingray", manifest["stingray_version"], "project SHA256", sha256(path.read_bytes()).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    check(parser.parse_args().project)
