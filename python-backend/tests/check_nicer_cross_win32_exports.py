"""Read the actual six native NICER ECSV publications against their saved project."""

import argparse
import hashlib
import json
import math
import ntpath
import os
from pathlib import Path
import platform
import re
import sys
import zipfile

from astropy import units as u
from astropy.table import Table
import numpy as np
import stingray

from services.project_archive import ArrayReader, verify
from services.project_service import decode


PRODUCTS = {
    "single": ("nicer_cross_single_native", "spectrum", 511),
    "averaged": ("nicer_cross_averaged_native", "spectrum", 127),
    "fractional": ("nicer_cross_frac_native", "spectrum", 127),
    "single_lag": ("nicer_lags_single_native", "analysis_result", 511),
    "averaged_lag": ("nicer_lags_averaged_native", "analysis_result", 127),
    "coherence": ("nicer_coherence_native", "analysis_result", 127),
}


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def native_host_abi(backend_executable=None):
    """Check the actual current Windows process and its executable PE machine."""
    assert sys.platform == "win32"
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    sys.path.insert(0, str(scripts))
    try:
        from build_backend import windows_pe_architecture
        from qualification_evidence import windows_process_architecture

        architecture = windows_pe_architecture(Path(sys.executable))
        process_machine, native_machine = windows_process_architecture(os.getpid())
        assert process_machine == 0
        assert native_machine == {"AMD64": 0x8664, "ARM64": 0xAA64}[architecture]
        if backend_executable is not None:
            assert windows_pe_architecture(backend_executable) == architecture
    finally:
        sys.path.pop(0)
    assert platform.machine().upper() == architecture
    info = np.finfo(np.longdouble)
    assert (info.nmant, info.maxexp, np.dtype(np.longdouble).itemsize) == (52, 1024, 8)
    return {
        "platform": sys.platform,
        "architecture": architecture,
        "process_machine": process_machine,
        "native_machine": native_machine,
        "python": platform.python_version(),
        "numpy": np.__version__,
        "stingray": stingray.__version__,
        "longdouble_mantissa": info.nmant,
        "longdouble_maxexp": info.maxexp,
        "longdouble_bytes": np.dtype(np.longdouble).itemsize,
        "python_executable_sha256": digest(Path(sys.executable)),
    }


def validate_backend_receipt(receipt_path, evidence, abi):
    """Read the actual same-candidate receipt and distinguish native builds."""
    binding = evidence["candidate_binding"]
    architecture = abi["architecture"]
    assert binding["abi"] == abi
    assert binding["backend_architecture"] == architecture
    assert binding["node_architecture"] == {"AMD64": "x64", "ARM64": "arm64"}[architecture]
    assert binding["native_machine"] == abi["native_machine"]
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    assert binding["abi_helpers_sha256"] == {
        name: digest(scripts / name) for name in ("build_backend.py", "qualification_evidence.py")
    }
    assert digest(Path(__file__)) == binding["export_checker_sha256"]
    assert digest(receipt_path) == binding["backend_receipt_sha256"]
    receipt = json.loads(receipt_path.read_bytes())
    assert receipt["schema"] == "stingray-explorer.frozen-backend.v1"
    assert receipt["platform"] == abi["platform"] == "win32"
    assert receipt["architecture"] == receipt["host_architecture"].upper() == architecture
    assert receipt["python"] == abi["python"]
    assert receipt["versions"]["numpy"] == abi["numpy"]
    assert receipt["versions"]["stingray"] == abi["stingray"]
    assert receipt["source_sha256"] == binding["backend_source_sha256"]
    assert receipt["bundle_sha256"] == binding["backend_bundle_sha256"]
    assert receipt["executable_sha256"] == evidence["backend_sha256"]
    assert digest(receipt_path.with_name("stingray-backend.exe")) == receipt["executable_sha256"]
    if architecture == "ARM64":
        runtime = receipt["windows_arm64_runtime_sha256"]
        assert re.fullmatch(r"[a-f0-9]{64}", runtime)
        assert binding["windows_arm64_runtime_sha256"] == runtime
    else:
        assert "windows_arm64_runtime_sha256" not in receipt
        assert binding["windows_arm64_runtime_sha256"] is None


def compare_column(table, name, values, unit):
    expected = np.ma.asarray(values)
    if expected.ndim == 0:
        expected = np.ma.repeat(expected, len(table))
    actual = np.ma.asarray(table[name])
    assert expected.shape == actual.shape == (len(table),), name
    expected_mask = np.ma.getmaskarray(expected) | ~np.isfinite(expected.data)
    actual_mask = np.ma.getmaskarray(actual) | ~np.isfinite(actual.data)
    np.testing.assert_array_equal(actual_mask, expected_mask, err_msg=name)
    np.testing.assert_array_equal(
        actual.data[~actual_mask], expected.data[~expected_mask], err_msg=name
    )
    assert (table[name].unit or u.one) == unit, name


def spectrum_columns(table, spectrum, identity):
    power = np.ma.asarray(spectrum.power)
    assert np.iscomplexobj(power)
    unit = {"leahy": u.one, "frac": u.Hz**-1}[spectrum.norm]
    columns = {
        "freq": (spectrum.freq, u.Hz),
        "power_real": (power.real, unit),
        "power_imag": (power.imag, unit),
        "power_magnitude": (np.ma.abs(power), unit),
        "power_phase": (
            np.ma.array(np.angle(power.data), mask=np.ma.getmaskarray(power)),
            u.rad,
        ),
    }
    error = getattr(spectrum, "power_err", None)
    if error is not None:
        error = np.ma.asarray(error)
        if np.iscomplexobj(error):
            columns.update(
                power_err_real=(error.real, unit), power_err_imag=(error.imag, unit)
            )
        else:
            columns["power_err"] = (error, unit)
    for name, attribute, column_unit in (
        ("df", "df", u.Hz),
        ("n_averaged", "m", u.one),
        ("rebin_count", "k", u.one),
    ):
        value = getattr(spectrum, attribute, None)
        if value is not None:
            columns[name] = (value, column_unit)
    assert table.colnames == list(columns)
    for name, (values, column_unit) in columns.items():
        compare_column(table, name, values, column_unit)
    assert table.meta["result_identity"] == identity
    assert table.meta["norm"] == spectrum.norm
    assert table.meta["spectrum_type"] == type(spectrum).__name__
    for name, column in table.columns.items():
        assert u.Unit(table.meta["units"][name]) == (column.unit or u.one)
    np.testing.assert_array_equal(
        np.asarray(table.meta["gti"], dtype=np.longdouble), spectrum.gti
    )


def analysis_columns(table, result, key):
    fields = (
        ("freq", "coherence", "coherence_err", "intrinsic_coherence", "intrinsic_coherence_err")
        if key == "coherence"
        else ("freq", "time_lags", "phase_lags", "time_lags_err", "phase_lags_err")
    )
    expected_columns = {name for name in fields if result[name] is not None}
    assert set(table.colnames) == expected_columns
    units = result["metadata"]["units"]
    for name in fields:
        values = result[name]
        if values is None:
            assert name in table.meta and table.meta[name] is None
            continue
        # Mean estimates and undefined uncertainties are scientific array
        # values. Assert the exact null mask as well as all finite numbers.
        expected = np.asarray(values, dtype=float)
        compare_column(table, name, expected, u.Unit(units[name]))
    for name, value in result.items():
        if name not in expected_columns:
            assert name in table.meta, name
            assert table.meta[name] == value, name


def process_identity(item):
    assert isinstance(item["pid"], int) and item["pid"] > 0
    assert math.isfinite(item["created"]) and item["created"] > 0
    assert ntpath.isabs(item["executable"])
    return {key: item[key] for key in ("pid", "created", "executable")}


def native_identity(item, native_machine):
    assert item["process_machine"] == 0 and item["native_machine"] == native_machine
    return {
        **process_identity(item),
        "process_machine": item["process_machine"],
        "native_machine": item["native_machine"],
    }


def same_win_path(left, right):
    return ntpath.normcase(ntpath.normpath(left)) == ntpath.normcase(ntpath.normpath(right))


def validate_profile_receipts(directory, evidence, proof, profile, abi, backend_executable):
    native_machine = abi["native_machine"]
    node_architecture = {"AMD64": "x64", "ARM64": "arm64"}[abi["architecture"]]
    runtime = directory / f"{profile}-runtime"
    exit_path = runtime / "application-exit.json"
    inventory_path = runtime / "application-processes.json"
    native_exit_path = runtime / "windows-application-exit.json"
    exit_receipt = json.loads(exit_path.read_bytes())
    inventory = json.loads(inventory_path.read_bytes())
    native_exit = json.loads(native_exit_path.read_bytes())
    assert exit_receipt["code"] == 0 and exit_receipt["signal"] is None
    assert inventory["root"] == exit_receipt and inventory["remaining"] == []
    applications = [
        item for item in evidence["windows_native_processes"]
        if item["profile"] == profile and item["role"] == "application"
    ]
    assert len(applications) == 1
    application = applications[0]
    actual = native_identity(application, native_machine)
    assert native_identity(native_exit, native_machine) == actual
    assert native_exit["code"] == 0 and native_exit["signal"] is None
    assert math.isfinite(native_exit["at_epoch_ms"]) and native_exit["at_epoch_ms"] > 0
    assert [
        item for item in evidence["windows_application_exit_receipts"]
        if item["profile"] == profile
    ] == [{"profile": profile, **native_exit}]
    pickers = [item for item in evidence["windows_native_pickers"] if item["profile"] == profile]
    assert len(pickers) == (2 if profile == "first-profile" else 7)
    assert all(item["pid"] == actual["pid"] and item["closed"] for item in pickers)
    shells = [item["shell"] for item in evidence["windows_profiles"] if item["profile"] == profile]
    assert len(shells) == 1 and same_win_path(shells[0]["executable"], actual["executable"])
    assert shells[0]["architecture"] == node_architecture
    launcher = process_identity(application["launcher"])
    ancestry = [process_identity(item) for item in application["ancestry"]]
    assert exit_receipt["pid"] == launcher["pid"]
    if actual["pid"] == launcher["pid"]:
        assert process_identity(actual) == launcher and ancestry == []
    else:
        assert ancestry[-1] == launcher and all(item["pid"] != actual["pid"] for item in ancestry)

    def captured(identity):
        return any(
            item["pid"] == identity["pid"] and item["created"] == identity["created"]
            and same_win_path(item["executable"], identity["executable"])
            for item in inventory["captured"]
        )

    assert captured(actual) and captured(launcher)
    backends = [
        native_identity(item, native_machine) for item in evidence["windows_native_processes"]
        if item["profile"] == profile and item["role"] == "backend"
    ]
    backend_path = ntpath.join(ntpath.dirname(actual["executable"]), "resources", "python-backend", "stingray-backend.exe")
    assert same_win_path(backend_path, str(backend_executable.resolve()))
    assert backends and all(captured(item) and same_win_path(item["executable"], backend_path) for item in backends)
    assert proof == {
        "profile": profile,
        "exit_sha256": digest(exit_path),
        "processes_sha256": digest(inventory_path),
        "native_exit_sha256": digest(native_exit_path),
        "native_application": actual,
        "launcher": launcher,
        "ancestry": ancestry,
        "backend_processes": backends,
        "native_picker_count": len(pickers),
    }


def check(directory, project, input_project, backend_receipt):
    evidence = json.loads((directory / "evidence.json").read_bytes())
    backend_executable = backend_receipt.with_name("stingray-backend.exe")
    abi = native_host_abi(backend_executable)
    validate_backend_receipt(backend_receipt, evidence, abi)
    assert digest(project) == evidence["projectHash"]
    assert digest(input_project) == evidence["sourceHash"]
    assert evidence["scientific_posts_after_reopen"] == []
    posts = evidence["reopen_posts"]
    assert [path for path in posts if path in {"/api/projects/open", "/api/utilities/io/export"}] == (
        ["/api/projects/open"] + ["/api/utilities/io/export"] * 6
    )
    assert "/api/projects/save" not in posts
    archive_proof = evidence.get("saved_archive_check")
    label = "saved"
    if archive_proof is None:
        archive_proof = evidence["predecessor"]["independent"]
        label = "predecessor"
    assert archive_proof["exit_code"] == 0
    assert archive_proof["project_sha256"] == evidence["projectHash"]
    assert archive_proof["input_project_sha256"] == evidence["sourceHash"]
    assert archive_proof["checker_sha256"] == evidence["candidate_binding"]["archive_checker_sha256"]
    check_input = directory / f"{label}-archive-check-input.json"
    assert digest(check_input) == archive_proof["evidence_sha256"]
    assert digest(directory / f"{label}-archive-check.log") == archive_proof["log_sha256"]
    checked = json.loads(check_input.read_bytes())
    assert checked["results"] == evidence["results"]
    assert checked["candidate_binding"] == evidence["candidate_binding"]
    assert checked["application_binding"] == evidence["application_binding"]
    assert checked["backend_sha256"] == evidence["backend_sha256"]
    assert checked["sourceHash"] == evidence["sourceHash"]
    assert checked["projectHash"] == evidence["projectHash"]
    first_profile_proof = (
        evidence["first_profile_proof"] if label == "saved"
        else evidence["predecessor"]["first_profile_proof"]
    )
    assert checked["first_profile_proof"] == first_profile_proof
    validate_profile_receipts(project.parent, checked, first_profile_proof, "first-profile", abi, backend_executable)
    validate_profile_receipts(directory, evidence, evidence["reopen_profile_proof"], "reopen-profile", abi, backend_executable)
    with zipfile.ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        state = decode(manifest["state"], arrays=ArrayReader(archive, manifest))
    with zipfile.ZipFile(input_project) as archive:
        original_manifest = verify(archive, allocating=True)
    source_id = manifest["event_ids"]["nicer_native"]
    assert source_id == original_manifest["event_ids"]["nicer_native"]
    assert len(evidence["exports"]) == len(PRODUCTS)
    assert {item["key"] for item in evidence["exports"]} == set(PRODUCTS)
    identities = []
    for item in evidence["exports"]:
        key = item["key"]
        name, kind, rows = PRODUCTS[key]
        assert item["file"] == name + ".ecsv"
        file = directory / item["file"]
        receipt = item["receipt"]
        assert digest(file) == item["sha256"]
        assert file.stat().st_size == receipt["bytes"]
        assert receipt["object_name"] == name and receipt["object_type"] == kind
        assert receipt["row_count"] == rows and receipt["format"] == "ecsv"
        assert receipt["verified"] is True
        assert receipt["provenance"]["parameters"]["exclusive_non_overwrite"] is True
        assert receipt["provenance"]["parameters"]["reopen_verified"] is True
        payload = evidence["results"][key]["payload"]
        result_id = (payload.get("stored_result") or payload["data"])["result_id"]
        assert receipt["result_id"] == result_id
        assert receipt["provenance"]["input_source"]["result_id"] == result_id
        table = Table.read(file, format="ascii.ecsv")
        assert len(table) == rows
        if kind == "spectrum":
            spectrum = state["spectrum_data"][name]
            identity = spectrum.result_identity
            assert identity["result_id"] == result_id
            assert [parent["dataset_id"] for parent in identity["inputs"]] == [source_id, source_id]
            assert receipt["result_identity"] == identity
            spectrum_columns(table, spectrum, identity)
        else:
            result = state["analysis_results"][name]
            assert result["provenance"]["result_id"] == result_id
            assert result["provenance"]["input_source"]["dataset_ids"] == [source_id, source_id]
            analysis_columns(table, result, key)
        identities.append(result_id)
        print(name, rows, result_id, "exact scientific rows, units and provenance")
    assert len(set(identities)) == len(PRODUCTS)
    assert digest(project) == evidence["projectHash"]
    assert digest(input_project) == evidence["sourceHash"]
    print("All six actual ECSV files preserve the independently verified saved project")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--input-project", required=True, type=Path)
    parser.add_argument("--backend-receipt", required=True, type=Path)
    args = parser.parse_args()
    check(args.directory, args.project, args.input_project, args.backend_receipt)
