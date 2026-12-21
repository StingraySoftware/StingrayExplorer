"""Run and collect the strict measured desktop gates on a native Windows package.

The caller supplies the real installed or preserved portable extraction and the
original package artifact plus the exact unpacked build used to make it. Native
installer/portable-wrapper acceptance is a separate operating-system lifecycle
check; this runner independently qualifies the actual scientific application.
"""

import argparse
import json
import os
from pathlib import Path
from types import SimpleNamespace

from build_backend import (
    bundle_digest, is_public_ca_store, source_digest, validate_frozen_architecture,
    windows_pe_architecture,
)
from qualification_evidence import (
    QualificationRun, json_digest, load_json, process_passed, resolve_executable, save_json, sha256_file,
    tree_entries,
)
from qualification_native import (
    NATIVE_GATES, WINDOWS_PULSAR_SOURCE_SHA256, app_files, execute_native, fail_if_unavailable, flag,
    fresh_paths, native_layout_architecture, require, run_native, verify_native, verify_watched,
)


ROOT = Path(__file__).resolve().parents[1]
MODES = ("windows-installed", "windows-portable-extracted")
PUBLIC_BOTOCORE_MODEL_FILES = {
    "endpoint-rule-set-1.json": (21623, "b720ff541322f2e9e7c52a7a548132fad9fbb7d3e425cef4ae10d313e227703d"),
    "examples-1.json": (22410, "dcb298c7fb9ce3ca970c5c7b9bc714da5f17072ab5c2edbc8797ce820ae60c22"),
    "paginators-1.json": (188, "c05a045ba9bf8d148002df03d6be786bd5d75a765eae4167f37b078f8d77fb0c"),
    "service-2.json": (144029, "238bf56f013ca1a54e8a4288dcef0ea39d371d56dc3a6d7dafd128ec84661402"),
    "service-2.sdk-extras.json": (120, "204037bb1b633d8f08d689feab65bdfada331c72159a7790c81ea00937184eba"),
}


def real_path(value, *, directory):
    path = Path(value)
    require(path.is_absolute() and path.resolve(strict=True) == path and not path.is_symlink()
            and not path.is_junction() and (path.is_dir() if directory else path.is_file()),
            f"Expected an actual absolute {'directory' if directory else 'file'}: {path}")
    return path.resolve(strict=True)


def is_public_bundled_sdk_model_directory(path, backend):
    # The locked Botocore distribution includes public API definitions whose
    # service name otherwise matches the restricted-directory guard.
    if (not path.is_relative_to(backend)
            or path.relative_to(backend).as_posix() != "_internal/botocore/data/secretsmanager"
            or path.is_symlink() or path.is_junction()):
        return False
    version = path / "2017-10-17"
    if ({entry.name for entry in path.iterdir()} != {version.name}
            or not version.is_dir() or version.is_symlink() or version.is_junction()):
        return False
    files = {entry.name: entry for entry in version.iterdir()}
    if files.keys() != PUBLIC_BOTOCORE_MODEL_FILES.keys():
        return False
    if not all(file.is_file() and not file.is_symlink() and not file.is_junction()
               and file.stat().st_size == PUBLIC_BOTOCORE_MODEL_FILES[name][0]
               for name, file in files.items()):
        return False
    return all(sha256_file(file) == PUBLIC_BOTOCORE_MODEL_FILES[name][1]
               for name, file in files.items())


def package_inventory(root, backend):
    # Windows release artifacts must contain regular files/directories. Refuse
    # reparse-point escapes before the ordinary evidence walker hashes anything.
    for directory, names, files in os.walk(root, followlinks=False):
        for name in names + files:
            path = Path(directory) / name
            require(not path.is_symlink() and not path.is_junction(),
                    f"Unexpected Windows application link: {path}")
            if name in names and (name.lower().startswith(".env") or any(
                word in name.lower() for word in ("credentials", "private_key", "secrets")
            )):
                require(is_public_bundled_sdk_model_directory(path, backend),
                        f"Unexpected restricted directory in application: {path}")
    entries = tree_entries(root)
    for name, entry in entries.items():
        if entry["kind"] == "restricted-file":
            path = root / name
            require(path.is_relative_to(backend) and is_public_ca_store(path, backend),
                    f"Unexpected restricted file in the application: {path}")
    return entries


def verify_candidate(args):
    architecture = native_layout_architecture("windows")
    app = real_path(args.app, directory=True)
    reference = real_path(args.reference_app, directory=True)
    raw = real_path(args.raw_backend, directory=True)
    artifact = real_path(args.package, directory=False)
    require(app != reference and not app.is_relative_to(reference) and not reference.is_relative_to(app)
            and not artifact.is_relative_to(app) and not artifact.is_relative_to(reference)
            and not raw.is_relative_to(app) and not raw.is_relative_to(reference)
            and not app.is_relative_to(raw) and not reference.is_relative_to(raw)
            and not app.is_relative_to(ROOT), "Use a real relocated installed or extracted package")
    require(artifact.suffix.lower() == ".exe" and sha256_file(artifact) == args.package_sha256,
            "Original Windows installer/portable artifact differs from its expected SHA256")
    asar, executable, backend, receipt_path = app_files(app, layout="windows")
    ref_asar, ref_exe, ref_backend, ref_receipt = app_files(reference, layout="windows")
    raw_exe, raw_receipt = raw / "stingray-backend.exe", raw / "build-receipt.json"
    for path in (executable, backend, ref_exe, ref_backend, raw_exe,
                 Path(args.node).resolve(strict=True), Path(args.python).resolve(strict=True)):
        require(windows_pe_architecture(path) == architecture,
                f"Actual PE executable is not the native Windows architecture: {path}")
    reference_entries = package_inventory(reference, ref_backend.parent)
    require(json_digest(reference_entries) == args.reference_manifest_sha256,
            "Exact unpacked application tree differs from the original build manifest")
    app_entries = package_inventory(app, backend.parent)
    expected_entries = reference_entries.copy()
    if args.mode == "windows-installed":
        # Actual NSIS installation adds its generated uninstaller and the
        # configured app icon. Bind both in the exact watched installed tree;
        # the latter must be the same original tracked icon bytes.
        uninstaller = "Uninstall Stingray Explorer.exe"
        icon_name = "uninstallerIcon.ico"
        require(uninstaller not in expected_entries and app_entries.get(uninstaller, {}).get("kind") == "file",
                "A real NSIS-installed layout must contain its generated uninstaller")
        source_icon = ROOT / "resources/icon.ico"
        actual_icon = app_entries.get(icon_name, {})
        require(icon_name not in expected_entries and actual_icon.get("kind") == "file"
                and actual_icon.get("bytes") == source_icon.stat().st_size
                and actual_icon.get("sha256") == sha256_file(source_icon),
                "A real NSIS-installed layout must contain its exact configured uninstaller icon")
        expected_entries[uninstaller] = app_entries[uninstaller]
        expected_entries[icon_name] = actual_icon
    require(app_entries == expected_entries, "Installed/extracted native package payload differs from the original unpacked build")
    raw_entries = package_inventory(raw, raw)
    require(raw_entries.get("stingray-backend.exe", {}).get("kind") == "file",
            "Actual raw frozen backend executable is missing")
    require(all(sha256_file(path) == args.backend_receipt_sha256 for path in
                (receipt_path, ref_receipt, raw_receipt)), "Native backend receipt differs from original build")
    receipt = load_json(receipt_path)
    require(receipt.get("schema") == "stingray-explorer.frozen-backend.v1"
            and receipt.get("source_sha256") == source_digest()
            and receipt.get("executable_sha256") == sha256_file(backend)
            and receipt.get("host_architecture") == architecture,
            "Native frozen receipt does not match actual source, executable, and build host")
    validate_frozen_architecture(receipt, backend)
    require(bundle_digest(raw) == bundle_digest(ref_backend.parent) == bundle_digest(backend.parent)
            == receipt.get("bundle_sha256"), "Actual raw, unpacked and installed/extracted frozen bundles differ")
    require(sha256_file(ref_asar) == sha256_file(asar), "Installed/extracted renderer differs from original build")
    return {
        "mode": args.mode, "architecture": architecture,
        "artifact": str(artifact), "artifact_sha256": args.package_sha256,
        "application": str(app), "application_manifest_sha256": json_digest(app_entries),
        "reference_application": str(reference), "reference_manifest_sha256": args.reference_manifest_sha256,
        "raw_backend": str(raw), "backend_receipt_sha256": args.backend_receipt_sha256,
        "backend_source_sha256": receipt["source_sha256"], "backend_bundle_sha256": receipt["bundle_sha256"],
        "backend_executable_sha256": sha256_file(backend), "asar_sha256": sha256_file(asar),
        "launcher_sha256": sha256_file(executable),
    }


def collect(run, application, additional, pulsar_fixture_source):
    run.require_current()
    accepted = {}
    for gate_id in NATIVE_GATES:
        attempt = run.latest(gate_id)
        require(attempt is not None, f"Missing native Windows gate: {gate_id}")
        verify_watched(attempt, additional)
        if gate_id == "native-pulsar":
            require(flag(attempt["command"], "--fixture-source") == str(pulsar_fixture_source),
                    "Native Windows Pulsar command differs from the bound original observation path")
        accepted[gate_id] = verify_native(gate_id, attempt, run, application=application, layout="windows")
    run.require_current()
    return accepted


def run_selected_gate(run, args, gate, application, additional):
    """Use the same strict command/readback for one native gate and retain it."""
    prior_inputs = ()
    if gate.endswith("-fresh"):
        previous = run.latest(gate.removesuffix("-fresh"))
        require(previous is not None, f"Missing successful main workflow for {gate}")
        verify_watched(previous, additional)
        verify_native(gate.removesuffix("-fresh"), previous, run,
                      application=application, layout="windows")
        prior_inputs = fresh_paths(gate.removeprefix("native-").removesuffix("-fresh"), previous)
    attempt = run.latest(gate)
    if attempt is None or not process_passed(attempt):
        attempt = execute_native(run, args, gate, application, fresh_inputs=prior_inputs,
                                 additional_inputs=additional, layout="windows")
    verify_watched(attempt, additional)
    return verify_native(gate, attempt, run, application=application, layout="windows")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=MODES, required=True)
    for name in ("app", "reference-app", "raw-backend", "package", "tools-dir", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    for name in ("package-sha256", "reference-manifest-sha256", "backend-receipt-sha256", "python", "node"):
        parser.add_argument(f"--{name}", required=True)
    parser.add_argument("--pulsar-fixture-source", type=Path, required=True,
                        help="Absolute path to the original verified NuSTAR FPMA observation")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--collect-only", action="store_true", help="Reverify existing real gate receipts")
    mode.add_argument("--only-gate", choices=NATIVE_GATES, help="Run or reverify one exact measured native gate")
    args = parser.parse_args()
    args.python = resolve_executable(args.python)
    args.node = resolve_executable(args.node)
    args.tools_dir = real_path(args.tools_dir, directory=True)
    fail_if_unavailable(args.tools_dir, layout="windows")
    candidate = verify_candidate(args)
    pulsar_fixture_source = real_path(args.pulsar_fixture_source, directory=False)
    require(sha256_file(pulsar_fixture_source) == WINDOWS_PULSAR_SOURCE_SHA256,
            "Original NuSTAR FPMA observation SHA256 differs")
    fixture_binding = {"path": str(pulsar_fixture_source), "sha256": WINDOWS_PULSAR_SOURCE_SHA256}
    run = QualificationRun(ROOT, args.output, create=not args.collect_only)
    run.require_current()
    binding = {"run_id": run.metadata["run_id"], "source_sha256": run.metadata["source"]["sha256"],
               "candidate": candidate, "pulsar_fixture": fixture_binding}
    binding_path = run.output / "windows-candidate-binding.json"
    if binding_path.exists() or binding_path.is_symlink():
        require(load_json(binding_path) == binding, "Existing native run has a different package/source binding")
    else:
        require(not args.collect_only and not any(run.attempts(gate) for gate in NATIVE_GATES),
                "Missing original package binding for existing native attempts")
        save_json(binding_path, binding)
    application = (Path(candidate["application"]), candidate["application_manifest_sha256"])
    additional = (Path(candidate["artifact"]), Path(candidate["raw_backend"]) / "build-receipt.json",
                  Path(candidate["reference_application"]) / "resources/python-backend/build-receipt.json",
                  pulsar_fixture_source)
    workflow_args = SimpleNamespace(node=args.node, python=args.python, tools_dir=args.tools_dir,
                                    pulsar_fixture_source=pulsar_fixture_source)
    if args.only_gate:
        result = run_selected_gate(run, workflow_args, args.only_gate, application, additional)
        require(verify_candidate(args) == candidate, "Native candidate package changed during the scoped gate")
        summary = {"schema": "stingray-explorer.windows-native-scoped-qualification.v1",
                   "status": "passed", "source_sha256": run.metadata["source"]["sha256"],
                   "candidate": candidate, "pulsar_fixture": fixture_binding,
                   "gate": args.only_gate, "result": result}
        summary_path = run.output / f"{args.only_gate}-scoped-qualification.json"
        if summary_path.exists() or summary_path.is_symlink():
            require(load_json(summary_path) == summary, "Prior scoped native qualification summary differs")
        else:
            save_json(summary_path, summary)
        print(json.dumps(summary, indent=2))
        return
    if not args.collect_only:
        run_native(run, workflow_args, application=application, additional_inputs=additional, layout="windows")
    accepted = collect(run, application, additional, pulsar_fixture_source)
    require(verify_candidate(args) == candidate, "Native candidate package changed during qualification")
    summary = {
        "schema": "stingray-explorer.windows-native-qualification.v1",
        "status": "passed", "source_sha256": run.metadata["source"]["sha256"],
        "candidate": candidate, "pulsar_fixture": fixture_binding, "gates": accepted,
    }
    summary_path = run.output / "windows-native-qualification.json"
    if summary_path.exists() or summary_path.is_symlink():
        require(load_json(summary_path) == summary, "Prior native qualification summary differs")
    else:
        save_json(summary_path, summary)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
