"""Exercise the application array codec on measured projects without a desktop runtime."""

import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import platform
import sys
from zipfile import ZipFile

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python-backend/services"))
from project_archive import ArrayReader, ArrayWriter, SCHEMA, verify  # noqa: E402


def checked_project(path, expected):
    digest = sha256(path.read_bytes()).hexdigest()
    assert digest == expected["sha256"]
    with ZipFile(path) as archive:
        manifest = verify(archive, allocating=True)
        reader = ArrayReader(archive, manifest)
        arrays = {}

        def visit(item):
            if isinstance(item, list):
                for child in item:
                    visit(child)
            elif isinstance(item, dict):
                if "$array_file" in item:
                    arrays[item["$array_file"]] = reader(item)
                else:
                    for child in item.values():
                        visit(child)

        visit(manifest["state"])
        visit(manifest["renderer"])
        visit(manifest["workspace"])
        assert arrays
    print(path.name, len(arrays), "decoded arrays", len(manifest["arrays"]), "verified members")
    return manifest, arrays


def measurements(path):
    identity = json.loads(Path(str(path) + ".json").read_text())
    assert identity["observation_sha256"] == "34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d"
    assert identity["portable"]["observation_sha256"] == "c8b71a5caf767852d31cadec887d6cc70d63344d6fcf598ba7fd7d77553d9fe4"
    manifest, arrays = checked_project(path, identity)
    companion, crab = checked_project(Path(str(path) + ".portable.srproj"), identity["portable"])

    def values(group, name, key):
        data = manifest["state"]["$dict"][group]["$dict"][name]["attributes"]["$dict"]
        return arrays[data[key]["$array_file"]]

    observed = {
        "times": values("event_data", "a", "_time"),
        "other_times": values("event_data", "b", "_time"),
        "counts": values("lightcurve_data", "curve", "_counts"),
    }
    for name in ("power", "cross"):
        for suffix, key in (("", "power"), ("_freq", "freq"), ("_err", "power_err")):
            observed[name + suffix] = values("spectrum_data", name, key)
    with np.load(str(path) + ".npz", allow_pickle=False) as expected:
        assert set(observed) == set(expected.files)
        for key, array in observed.items():
            np.testing.assert_array_equal(array, expected[key])
    attrs = companion["state"]["$dict"]["event_data"]["$dict"]["crab"]["attributes"]["$dict"]
    assert attrs["_gti"] is None
    for key in ("_time", "energy", "detector_id"):
        measured = crab[attrs[key]["$array_file"]]
        assert measured.shape == (1000,)
        observed["crab" + key] = measured
    return observed


def write_probe(values):
    """Promote existing measurements exactly to exercise the host floating ABI."""
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        writer = ArrayWriter(archive)
        refs = {}
        for key, array in values.items():
            dtype = {"c": np.clongdouble, "f": np.longdouble}.get(array.dtype.kind, array.dtype)
            promoted = array.astype(dtype)
            np.testing.assert_array_equal(promoted, array)
            refs[key] = writer(promoted)
        archive.writestr("manifest.json", json.dumps({
            "schema": SCHEMA, "arrays": writer.records, "measurements": refs,
            "source": [platform.system(), platform.machine(), np.finfo(np.longdouble).nmant],
        }))
    return buffer.getvalue()


def read_probe(source, values):
    with ZipFile(source) as archive:
        manifest = verify(archive, allocating=True)
        reader = ArrayReader(archive, manifest)
        refs = manifest["measurements"]
        assert set(refs) == set(values)
        for key, reference in refs.items():
            np.testing.assert_array_equal(reader(reference), values[key])
        print("Equal measurements", len(values), manifest["source"], "to", platform.system(), platform.machine())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path, help="Main project from project_platform_fixture.py")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", type=Path, help="New codec-only ZIP for a second host")
    mode.add_argument("--read", type=Path, help="Codec ZIP from the first host")
    args = parser.parse_args()
    measured = measurements(args.project)
    if args.write:
        encoded = write_probe(measured)
        read_probe(BytesIO(encoded), measured)
        with args.write.open("xb") as output:
            output.write(encoded)
    else:
        read_probe(args.read, measured)
