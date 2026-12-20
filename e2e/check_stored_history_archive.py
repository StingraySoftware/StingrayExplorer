"""Independently compare preserved scientific records after a native History save/merge."""

import argparse
import io
import json
from contextlib import ExitStack
from pathlib import Path
from zipfile import ZipFile

import numpy as np


def manifest(archive):
    return json.loads(archive.read("manifest.json"))


def state_groups(record):
    return {name: dict(value["$dict"]) for name, value in dict(record["state"]["$dict"]).items()}


def compare(original, saved, source_archive, saved_archive, path, evidence):
    if isinstance(original, dict) and "$array_file" in original:
        assert isinstance(saved, dict) and "$array_file" in saved, path
        assert original.get("scalar", False) == saved.get("scalar", False), path
        source = np.load(io.BytesIO(source_archive.read(original["$array_file"])), allow_pickle=False)
        reopened = np.load(io.BytesIO(saved_archive.read(saved["$array_file"])), allow_pickle=False)
        assert source.dtype == reopened.dtype and source.shape == reopened.shape, path
        np.testing.assert_array_equal(source, reopened, err_msg=path)
        # Native extended floats can have irrelevant padding bytes. Test their
        # exact numeric values, including the sign of real or complex zero.
        if source.dtype.kind in {"f", "c"}:
            for first, second in ((source.real, reopened.real), (source.imag, reopened.imag)):
                zero = first == 0
                np.testing.assert_array_equal(np.signbit(first[zero]), np.signbit(second[zero]), err_msg=path)
        evidence["arrays"] += 1
        return
    if isinstance(original, dict) and "$dict" in original:
        assert isinstance(saved, dict) and "$dict" in saved, path
        compare(dict(original["$dict"]), dict(saved["$dict"]), source_archive, saved_archive, path, evidence)
    elif isinstance(original, dict):
        assert isinstance(saved, dict), path
        assert original.keys() <= saved.keys(), (path, sorted(original.keys() - saved.keys()))
        evidence["added_fields"].extend(f"{path}/{key}" for key in saved.keys() - original.keys())
        for key in original:
            compare(original[key], saved[key], source_archive, saved_archive, f"{path}/{key}", evidence)
    elif isinstance(original, list):
        assert isinstance(saved, list) and len(original) == len(saved), path
        for index, value in enumerate(original):
            compare(value, saved[index], source_archive, saved_archive, f"{path}/{index}", evidence)
    else:
        assert original == saved, (path, original, saved)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--saved", type=Path, required=True)
    parser.add_argument("source", nargs="+", type=Path)
    args = parser.parse_args()
    evidence = {"status": "pending", "arrays": 0, "added_fields": [], "records": {}, "identities": {}}
    with ExitStack() as stack:
        saved = stack.enter_context(ZipFile(args.saved))
        result = manifest(saved)
        groups = state_groups(result)
        for source_path in args.source:
            source = stack.enter_context(ZipFile(source_path))
            record = manifest(source)
            for group, objects in state_groups(record).items():
                names = evidence["records"].setdefault(group, [])
                for name, value in objects.items():
                    assert name not in names and name in groups[group], (group, name)
                    compare(value, groups[group][name], source, saved, f"{group}/{name}", evidence)
                    names.append(name)
            for key in ("event_ids", "lightcurve_ids"):
                identities = evidence["identities"].setdefault(key, {})
                for name, value in record[key].items():
                    assert name not in identities and result[key][name] == value, (key, name)
                    identities[name] = value
        assert {group: set(names) for group, names in evidence["records"].items()} == {
            group: set(objects) for group, objects in groups.items()
        }
        for key, identities in evidence["identities"].items():
            assert identities == result[key], key
    evidence["status"] = "passed"
    print(json.dumps(evidence, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
