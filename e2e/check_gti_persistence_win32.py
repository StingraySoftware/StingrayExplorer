"""Independent measured RXTE FITS/Stingray check of native Windows GTI persistence."""

from decimal import Decimal, localcontext
from hashlib import sha256
from io import BytesIO, StringIO
import argparse
import csv
import json
import os
from pathlib import Path
import sys
import sysconfig
from zipfile import ZipFile
import numpy as np
import stingray
from astropy.io import fits
from astropy.stats import poisson_conf_interval
from stingray.gti import create_gti_from_condition, create_gti_mask, cross_two_gtis

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument(
    "--root", type=Path, required=True, help="Exact bound private source root"
)
parser.add_argument("--native-output", type=Path, required=True)
args = parser.parse_args()
assert sys.platform == "win32" and np.finfo(np.longdouble).nmant == 52
assert args.root.is_absolute() and args.native_output.is_absolute()
sys.path.insert(0, str(args.root / "scripts"))
sys.path.insert(0, str(args.root / "python-backend"))
from qualification_evidence import windows_process_architecture  # noqa: E402
from tests.mission_rxte import OBSERVATION, SHA256, reference_events  # noqa: E402

native_platforms = {
    "win-arm64": ("arm64", 0xAA64, "ARM64"),
    "win-amd64": ("x64", 0x8664, "x64"),
}
python_platform = sysconfig.get_platform()
assert python_platform in native_platforms, "Unsupported native Windows Python ABI"
expected_architecture, expected_native_machine, architecture_label = native_platforms[
    python_platform
]
python_process_machine, python_native_machine = windows_process_architecture(os.getpid())
assert (python_process_machine, python_native_machine) == (0, expected_native_machine), (
    "Independent GTI checker must use an untranslated native Windows interpreter"
)

out = args.native_output
report = json.loads((out / "native-evidence.json").read_text())
assert report["success"] and not report["errors"] and not report["renderer_errors"]
assert report["source_sha256"] == SHA256 == sha256(OBSERVATION.read_bytes()).hexdigest()
assert (
    report["decoded_fits_sha256"]
    == sha256((out / "m82.evt").read_bytes()).hexdigest()
    == "eacf49b9740968dc591f66e25fea32f9657812f381f3acb6c2ada221f22a3aaf"
)
assert stingray.__version__ == "2.3.2"
source = reference_events()
with fits.open(OBSERVATION) as z:
    header = z["XTE_SE"].header
    measured = z["XTE_SE"].data["TIME"] + header["TIMEDEL"] / 2
    pha = z["XTE_SE"].data["PHA"]
    detector = z["XTE_SE"].data["PCUID"]
    gti = np.array(
        [
            [
                max(h.data["START"][0] for h in z if h.name == "GTI"),
                min(h.data["STOP"][0] for h in z if h.name == "GTI"),
            ]
        ]
    )
    epoch = Decimal(header["MJDREFI"]) + Decimal(str(header["MJDREFF"]))
np.testing.assert_array_equal(source.time, measured)
np.testing.assert_array_equal(source.pi, pha)
np.testing.assert_array_equal(source.detector_id, detector)
np.testing.assert_array_equal(source.gti, gti)
width = 0.5
edges = gti[0, 0] + np.arange(int((gti[0, 1] - gti[0, 0]) / width) + 1) * width
counts = np.diff(np.searchsorted(measured, edges))
centers = edges[:-1] + width / 2
lc = source.to_lc(dt=width)
np.testing.assert_array_equal(lc.time, centers)
np.testing.assert_array_equal(lc.counts, counts)
curve = report["curves"]["gti_lc"]["payload"]["data"]
np.testing.assert_array_equal(curve["time"], centers)
np.testing.assert_array_equal(curve["counts"], counts)
assert curve["n_bins"] == 198 and counts.sum() == 3415
sel = (counts / width >= 24) & (counts / width < 40)
# Stingray 2.3.2's internal indexed dt argument is a vector of half widths,
# matching its default inferred bin half-width. Passing full bin widths or a
# scalar would either extend the intervals or hit an upstream TypeError.
upstream = create_gti_from_condition(
    lc.time, sel, safe_interval=[0.125, 0.125], dt=np.full(len(centers), width / 2)
)
upstream = upstream[np.diff(upstream, axis=1).ravel() >= 0.75]
# Independent run boundaries using FITS counts only; end index is exclusive.
transitions = np.diff(np.r_[False, sel, False].astype(int))
a, b = np.where(transitions == 1)[0], np.where(transitions == -1)[0]
intervals = np.column_stack((edges[a] + 0.125, edges[b] - 0.125))
intervals = intervals[np.diff(intervals, axis=1).ravel() >= 0.75]
np.testing.assert_array_equal(upstream, intervals)
products = report["products"]
condition = products["condition"]["payload"]["data"]


def rows(data):
    return np.array([[row["start"], row["stop"]] for row in data["intervals"]])


np.testing.assert_array_equal(rows(condition), intervals)
np.testing.assert_array_equal(
    condition["lengths_s"], np.diff(intervals, axis=1).ravel()
)
np.testing.assert_array_equal(
    condition["separations_s"], intervals[1:, 0] - intervals[:-1, 1]
)
assert (
    condition["interval_count"] == len(intervals) == 28
    and condition["total_exposure_s"] == 50.5
)
meta = condition["metadata"]
curve_id = curve["result_id"]
assert meta["time_unit"] == "s" and meta["time_reference"] == "absolute_mission_time"
assert meta["timesys"].lower() == "tdb" and meta["timeref"].lower() == "solarsystem"
# This native Windows build stores a binary64 clock. Demand the same exact
# representable epoch as the genuine direct Stingray input and independently
# bound rounding of the FITS Decimal epoch by half a binary64 ULP.
expected_epoch = np.longdouble(str(epoch))
assert np.longdouble(meta["mjdref"]) == source.mjdref == expected_epoch
with localcontext() as ctx:
    ctx.prec = 60
    epoch_error = abs(Decimal.from_float(float(expected_epoch)) - epoch)
    half_ulp = Decimal.from_float(float(np.spacing(expected_epoch))) / 2
    assert epoch_error <= half_ulp
assert meta["condition"] == {
    "name": "gti_lc",
    "expected_result_id": curve_id,
    "quantity": "rate",
    "minimum": 24,
    "maximum": 40,
    "trim_start_s": 0.125,
    "trim_stop_s": 0.125,
    "min_duration_s": 0.75,
}
assert (
    products["imported"]["metadata"] == meta
    and products["imported"]["intervals"] == condition["intervals"]
)
raw = (out / "windows.csv").read_bytes()
assert raw == (out / "windows-reopened.csv").read_bytes()
assert (
    sha256(raw).hexdigest()
    == products["export"]["sha256"]
    == products["imported"]["provenance"]["input_source"]["sha256"]
)
magic = b"# stingray-gti-v1 "
assert raw.startswith(magic)
digest, payload = raw[len(magic) :].split(b" ", 1)
assert sha256(payload).hexdigest().encode() == digest
csv_meta, csv_body = payload.split(b"\n", 1)
assert json.loads(csv_meta) == meta
np.testing.assert_array_equal(
    np.array(
        [
            [float(r["START"]), float(r["STOP"])]
            for r in csv.DictReader(StringIO(csv_body.decode()))
        ]
    ),
    intervals,
)
plot = [
    p
    for p in report["plots"]["threshold"]
    if p["x"] == "Mission/relative time (s)"
    and p["y"] == "Interval index"
    and p.get("traces")
    and len(p["traces"][0].get("x") or []) == len(intervals)
][0]["traces"][0]
np.testing.assert_array_equal(plot["base"], intervals[:, 0])
np.testing.assert_array_equal(plot["x"], np.diff(intervals, axis=1).ravel())
np.testing.assert_array_equal(plot["y"], np.arange(1, len(intervals) + 1))
requested = np.array([[503797844, 503797860], [503797880, 503797900]], dtype=float)
applied = np.array([[max(a, gti[0, 0]), min(b, gti[0, 1])] for a, b in requested])
np.testing.assert_array_equal(cross_two_gtis(gti, requested), applied)
# Independent measured centered event mask with Stingray's documented edge allowance.
margin = source.dt / 2 - 0.001 * source.dt
mask = np.any(
    (measured[:, None] >= applied[:, 0] + margin)
    & (measured[:, None] <= applied[:, 1] - margin),
    axis=1,
)
np.testing.assert_array_equal(
    create_gti_mask(source.time, applied, dt=source.dt, epsilon=0.001), mask
)
assert mask.sum() == 1218 and np.diff(applied, axis=1).sum() == 35.28388237953186
parent_id = report["parent"]["dataset_id"]
child_id = products["saved"]["destination_dataset_id"]
for key in ("mask", "finalPreview", "saved"):
    d = products[key]
    assert (
        d["source_dataset_id"] == parent_id
        and d["retained_event_count"] == mask.sum()
        and d["retained_exposure_s"] == np.diff(applied, axis=1).sum()
    )
    assert (
        d["time_unit"] == "s"
        and d["time_reference"] == "absolute_mission_time"
        and any("clipped" in w.lower() for w in d["warnings"])
    )
    np.testing.assert_array_equal(rows(d["applied_gtis"]), applied)
    if key != "saved":
        np.testing.assert_array_equal(d["mask_preview"]["time"], measured)
        np.testing.assert_array_equal(d["mask_preview"]["retained"], mask)
maskplot = [
    p
    for p in report["plots"]["mask"]
    if p["x"] == "Mission time (s)"
    and p["y"] == "Mask"
    and p.get("traces")
    and len(p["traces"][0].get("x") or []) == len(measured)
][0]["traces"][0]
preview = products["mask"]
np.testing.assert_array_equal(maskplot["x"], preview["plot"]["time"])
np.testing.assert_array_equal(maskplot["y"], preview["plot"]["retained"])
assert report["old"]["dataset_id"] != report["current"]["dataset_id"]
assert products["oldPreview"]["source_dataset_id"] == report["old"]["dataset_id"]
assert (
    products["currentPreview"]["source_dataset_id"] == report["current"]["dataset_id"]
)
np.testing.assert_array_equal(
    products["oldPreview"]["mask_preview"]["retained"],
    products["currentPreview"]["mask_preview"]["retained"],
)
assert products["reopenedExport"]["sha256"] == sha256(raw).hexdigest()
archive = out / "gti.srproj"
assert sha256(archive.read_bytes()).hexdigest() == report["archive"]["sha"]
with ZipFile(archive) as z:
    assert z.testzip() is None
    m = json.loads(z.read("manifest.json"))
    assert m["stingray_version"] == "2.3.2"
    for name, r in m["arrays"].items():
        b = z.read(name)
        assert sha256(b).hexdigest() == r["sha256"] and len(b) == r["size"]

    def decode(ref):
        if isinstance(ref, list):
            return [decode(value) for value in ref]
        if not isinstance(ref, dict):
            return ref
        if "$dict" in ref:
            return {key: decode(value) for key, value in ref["$dict"].items()}
        if "$array_file" in ref:
            name = ref["$array_file"]
            record = m["arrays"][name]
            # This archive was created on native binary64 Windows; there must
            # be no opaque or down-converted extended precision members.
            assert "numeric_dtype" not in record
            value = np.load(BytesIO(z.read(name)), allow_pickle=False)
            assert value.dtype.kind != "V"
            return value.item() if ref["scalar"] else value
        return {key: decode(value) for key, value in ref.items()}

    state = m["state"]["$dict"]
    event = state["event_data"]["$dict"]
    ids = m["event_ids"]
    assert ids == {
        "gti_parent": parent_id,
        "gti_reused": report["current"]["dataset_id"],
        "gti_masked": child_id,
    }
    parent = decode(event["gti_parent"]["attributes"])
    child = decode(event["gti_masked"]["attributes"])
    current = decode(event["gti_reused"]["attributes"])
    for d in (parent, current):
        np.testing.assert_array_equal(d["_time"], measured)
        np.testing.assert_array_equal(d["_gti"], gti)
        np.testing.assert_array_equal(d["pi"], pha)
        np.testing.assert_array_equal(d["detector_id"], detector)
        np.testing.assert_array_equal(d["energy"], source.energy)
    np.testing.assert_array_equal(child["_time"], measured[mask])
    np.testing.assert_array_equal(child["_gti"], applied)
    np.testing.assert_array_equal(child["pi"], pha[mask])
    np.testing.assert_array_equal(child["detector_id"], detector[mask])
    np.testing.assert_array_equal(child["energy"], source.energy[mask])
    for data in (parent, current, child):
        assert np.longdouble(data["mjdref"]) == expected_epoch
        assert np.longdouble(data["dt"]) == source.dt
        assert data["timesys"].lower() == source.timesys.lower()
        assert data["timeref"].lower() == source.timeref.lower()
    for key in ("energy", "detector_id", "pcuid", "anodeid", "pha"):
        if isinstance(parent.get(key), np.ndarray):
            np.testing.assert_array_equal(child[key], parent[key][mask])
            np.testing.assert_array_equal(current[key], parent[key])
    lineage = child["event_lineage"]
    assert (
        lineage["operation"] == "gti.save_masked"
        and lineage["parents"][0]["dataset_id"] == parent_id
        and lineage["parents"][0]["n_events"] == len(measured)
    )
    np.testing.assert_array_equal(lineage["parameters"]["effective_gtis"], applied)
    assert m["lightcurve_ids"]["gti_lc"] == curve_id
    stored = decode(state["lightcurve_data"]["$dict"]["gti_lc"]["attributes"])
    np.testing.assert_array_equal(stored["_time"], centers)
    np.testing.assert_array_equal(stored["_counts"], counts)
    lo, hi = poisson_conf_interval(counts, interval="frequentist-confidence", sigma=1)
    np.testing.assert_allclose(lc.counts_err, (hi - lo) / 2, rtol=4e-14, atol=4e-14)
    if stored.get("_counts_err") is not None:
        np.testing.assert_allclose(
            stored["_counts_err"], lc.counts_err, rtol=4e-14, atol=4e-14
        )
    else:
        assert stored["err_dist"].lower() == "poisson"
    fields = decode(m["workspace"])["fields"]
    assert (
        fields["Utilities/GTI/Table:minimum"] == "26"
        and fields["Utilities/GTI/Table:maximum"] == "40"
    )
    assert (
        fields["Utilities/GTI/index.tsx:maskRows:4"]
        == "503797850, 503797860\n503797880, 503797898"
    )
    renderer = decode(m["renderer"])
    assert renderer["GTI table"]["result"]["metadata"] == meta
    assert renderer["Preview GTI mask"]["result"]["source_dataset_id"] == parent_id
    assert (
        renderer["Save filtered EventList"]["result"]["destination_dataset_id"]
        == child_id
    )
# Independently verify the restored full plot arrays and exact newly inspected
# derived source. The actual Save As and fresh native Open are independently
# evidenced by their project/CSV digests, real chooser receipts and no science POSTs.
restored_threshold = next(
    p
    for p in report["thresholdReopenedPlot"]
    if p["x"] == "Mission/relative time (s)"
    and p["y"] == "Interval index"
    and p.get("traces")
    and len(p["traces"][0].get("x") or []) == len(intervals)
)["traces"][0]
for key, value in (
    ("base", intervals[:, 0]),
    ("x", np.diff(intervals, axis=1).ravel()),
    ("y", np.arange(1, len(intervals) + 1)),
):
    np.testing.assert_array_equal(restored_threshold[key], value)
restored_mask = next(
    p
    for p in report["maskReopenedPlot"]
    if p["x"] == "Mission time (s)"
    and p["y"] == "Mask"
    and p.get("traces")
    and len(p["traces"][0].get("x") or []) == len(measured)
)["traces"][0]
np.testing.assert_array_equal(restored_mask["x"], measured)
np.testing.assert_array_equal(restored_mask["y"], mask)
child_inspection = report["childInspection"]
assert child_inspection["source_dataset_id"] == child_id and child_inspection[
    "event_count"
] == int(mask.sum())
assert child_inspection["total_exposure_s"] == float(np.diff(applied, axis=1).sum())
assert (
    child_inspection["time_unit"] == "s"
    and child_inspection["time_reference"] == "absolute_mission_time"
)
assert np.longdouble(child_inspection["mjdref"]) == expected_epoch
np.testing.assert_array_equal(rows(child_inspection), applied)
current_id = report["current"]["dataset_id"]
assert report["currentInspection"]["source_dataset_id"] == current_id
assert report["currentInspection"]["event_count"] == len(measured)
np.testing.assert_array_equal(rows(report["currentInspection"]), gti)
assert report["deletedAfterReopen"] == {
    "deleted": current_id,
    "parent": parent_id,
    "child": child_id,
}
assert report["clearAll"] == {"empty": True, "inspectDisabled": True}
assert report["reopenPosts"] == [
    "/api/projects/open",
    "/api/utilities/gti/table/export",
]
assert report["posts"][-4:] == report["reopenPosts"] + [
    "/api/utilities/gti/inspect",
    "/api/utilities/gti/inspect",
]
restored_ids = {entry["name"]: entry["dataset_id"] for entry in report["restored"]}
assert restored_ids == {
    "gti_parent": parent_id,
    "gti_reused": current_id,
    "gti_masked": child_id,
}
assert (
    report["cancelled_native_save"]["action"] == "cancel"
    and report["cancelled_native_save"]["path"] is None
)
picker = report["windows_native_pickers"]
assert len([r for r in picker if r["action"] == "cancel"]) == 1
assert any(
    r["profile"] == "fresh-profile"
    and r["action"] == "select"
    and Path(r["path"]).name == "gti.srproj"
    for r in picker
)
assert any(
    r["profile"] == "fresh-profile"
    and r["action"] == "select"
    and Path(r["path"]).name == "windows-reopened.csv"
    for r in picker
)


def identity(row):
    return row["pid"], row["created"], Path(row["executable"])


profiles = ("first-profile", "fresh-profile")
assert sorted(row["profile"] for row in report["windows_profiles"]) == sorted(profiles)
assert sorted(
    row["profile"] for row in report["windows_application_exit_receipts"]
) == sorted(profiles)
native_exits = {}
for profile in profiles:
    folder = out / (profile + "-runtime")
    ended = json.loads((folder / "application-exit.json").read_text())
    owned = json.loads((folder / "application-processes.json").read_text())
    assert (
        ended["code"] == 0
        and ended["signal"] is None
        and owned["root"] == ended
        and owned["remaining"] == []
    )
    native = [
        row for row in report["windows_native_processes"] if row["profile"] == profile
    ]
    assert {row["role"] for row in native} >= {"application", "backend"}
    assert all(
        row["process_machine"] == 0 and row["native_machine"] == expected_native_machine
        for row in native
    )
    # Playwright can own a cmd launcher instead of the real Electron process.
    # Verify both independent exits and the recorded relationship, without
    # treating the launcher's return code as the application's return code.
    (app,) = [row for row in native if row["role"] == "application"]
    launcher = app["launcher"]
    ancestry = app["ancestry"]
    assert launcher["pid"] == ended["pid"]
    assert 0 < launcher["created"] * 1000 <= ended["at_epoch_ms"]
    if identity(app) == identity(launcher):
        assert ancestry == []
    else:
        assert ancestry and ancestry[-1] == launcher
        chain = [identity(app), *(identity(row) for row in ancestry)]
        assert len(set(chain)) == len(chain)
    actual = json.loads((folder / "windows-application-exit.json").read_text())
    assert actual == {
        **{
            key: app[key]
            for key in (
                "pid",
                "created",
                "executable",
                "process_machine",
                "native_machine",
            )
        },
        "code": 0,
        "signal": None,
        "at_epoch_ms": actual["at_epoch_ms"],
    }
    assert 0 < app["created"] * 1000 <= actual["at_epoch_ms"]
    assert {"profile": profile, **actual} in report["windows_application_exit_receipts"]
    shell = next(
        row["shell"] for row in report["windows_profiles"] if row["profile"] == profile
    )
    assert (
        shell["packaged"] is True
        and shell["architecture"] == expected_architecture
        and shell["sandboxDisabled"] is False
    )
    assert Path(shell["executable"]) == Path(app["executable"])
    expected_backend = (
        Path(shell["appPath"]).parent / "python-backend" / "stingray-backend.exe"
    )
    captured = {identity(row) for row in owned["captured"]}
    assert identity(app) in captured
    for backend in (row for row in native if row["role"] == "backend"):
        assert (
            Path(backend["executable"]) == expected_backend
            and identity(backend) in captured
        )
    profile_pickers = [row for row in picker if row["profile"] == profile]
    assert profile_pickers and all(
        (row["pid"], row["created"]) == (app["pid"], app["created"])
        for row in profile_pickers
    )
    native_exits[profile] = {
        "application": actual,
        "launcher": launcher,
        "launcher_exit": ended,
    }
assert len(report["windows_file_permissions"]) == 5
receipt = {
    "status": "passed",
    "guide": "https://docs.stingray.science/en/stable/notebooks/Spectral%20Timing/Spectral%20Timing%20Exploration.html",
    "api": "https://docs.stingray.science/en/stable/api.html",
    "observation": "RXTE/PCA M82_ULX GoodXenon_2s; DATE-OBS 2009-12-18T23:51:44; OBS_ID absent from packaged excerpt",
    "gzip_sha256": SHA256,
    "independent_stingray": stingray.__version__,
    "platform": f"native Windows {architecture_label} binary64",
    "independent_python_abi": {
        "platform": python_platform,
        "process_machine": python_process_machine,
        "native_machine": python_native_machine,
    },
    "clock": "TDB SOLARSYSTEM, TIMEDEL=2^-20 s, TIMEPIXR=0; raw photon centers + half width",
    "native_mjdref": str(expected_epoch),
    "independent_decimal_epoch": str(epoch),
    "epoch_error_days": str(epoch_error),
    "half_ulp_days": str(half_ulp),
    "threshold": {
        "bins": len(counts),
        "counts": int(counts.sum()),
        "dt_s": width,
        "inclusive_min_rate": 24,
        "exclusive_max_rate": 40,
        "trim_start_s": 0.125,
        "trim_stop_s": 0.125,
        "minimum_duration_s": 0.75,
        "interval_count": 28,
        "exposure_s": 50.5,
    },
    "mask": {
        "source_count": len(measured),
        "retained": int(mask.sum()),
        "exposure_s": float(np.diff(applied, axis=1).sum()),
        "requested_rows": requested.tolist(),
        "applied_rows": applied.tolist(),
    },
    "zero_tolerance_array_comparisons": "FITS timestamps, counts, GTI rows, lengths, separations, complete mask, archived parent/child photons, PI, detector IDs, direct Stingray energy, both native plots/axes, CSV rows and SHA exact",
    "uncertainty": "Independent Astropy Poisson frequentist half width and direct Stingray errors rtol=atol=4e-14; no GTI uncertainty arrays",
    "source_ids": restored_ids,
    "result_id": curve_id,
    "application_binding": report["application_binding"],
    "backend_sha256": report["backend_sha256"],
    "archive_sha256": sha256(archive.read_bytes()).hexdigest(),
    "csv_sha256": sha256(raw).hexdigest(),
    "fresh_posts": report["reopenPosts"],
    "catalogue_cleared": True,
    "native_application_exits": native_exits,
    "success": True,
}
with (out / "independent-verification.json").open("x") as stream:
    json.dump(receipt, stream, indent=2, allow_nan=False)
print(json.dumps(receipt, indent=2, allow_nan=False))
