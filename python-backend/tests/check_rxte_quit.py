"""Observe protected desktop Quit with a real, saved RXTE fit and a new draft."""

import argparse
from hashlib import sha256
from pathlib import Path
import time
import zipfile

import numpy as np
import psutil

from services.project_archive import ArrayReader, verify
from services.project_service import decode
from tests.mission_rxte import reference_events


def inspect(path, draft):
    with zipfile.ZipFile(path) as archive:
        manifest = verify(archive, allocating=True)
        reader = ArrayReader(archive, manifest)
        workspace = decode(manifest["workspace"], arrays=reader)
        state = decode(manifest["state"], arrays=reader)
        views = decode(manifest["renderer"], arrays=reader)
    assert workspace["fields"]["Modeling/PSD Fitting:outputName"] == draft
    raw = reference_events()
    for field in ("time", "gti", "pi", "mjdref", "timesys", "timeref"):
        np.testing.assert_array_equal(getattr(state["event_data"]["m82"], field),
                                      getattr(raw, field))
    result = state["analysis_results"]["m82_constant"]
    parent = state["spectrum_data"]["m82_pairs"]
    assert result["parent"]["result_id"] == parent.result_identity["result_id"]
    assert result["result_id"] == views["PSD Fitting"]["resultIdentity"]["resultId"]
    assert result["name"] == "m82_constant" and result["grouping"]["bin_counts"] == [2] * 9
    np.testing.assert_array_equal(result["power"], parent.power)
    np.testing.assert_allclose(result["model_power"], parent.power.mean(), rtol=1e-12)
    return result


def watch(pid, original, destination):
    assert not destination.exists() and not destination.is_symlink()
    digest = sha256(original.read_bytes()).digest()
    fit = inspect(original, "m82_constant")
    app = psutil.Process(pid)
    children = app.children(recursive=True)
    assert any("python" in child.name().lower() for child in children), (
        "Use the source desktop main PID after Backend Ready"
    )
    print("Ready for toolbar Quit, watching", pid, "and", len(children), "children", flush=True)
    deadline = time.monotonic() + 180
    while not destination.is_file():
        assert app.is_running(), "Exited before saving the new snapshot"
        assert time.monotonic() < deadline, "No snapshot within three minutes"
        time.sleep(.1)
    _, alive = psutil.wait_procs([app, *children], timeout=30)
    assert not alive, f"Application or backend still running after save: {alive}"
    assert sha256(original.read_bytes()).digest() == digest
    restored = inspect(destination, "m82_constant_followup")
    for key in ("freq", "power", "model_power", "ratio"):
        np.testing.assert_array_equal(restored[key], fit[key])
    for key in ("result_id", "statistics", "parameters", "parent", "provenance"):
        assert restored[key] == fit[key], key
    print("Closed, original unchanged, new draft and fit verified", fit["result_id"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pid", type=int)
    parser.add_argument("original", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    watch(args.pid, args.original, args.destination)
