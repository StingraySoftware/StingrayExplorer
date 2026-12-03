"""Read and preserve the audited macOS arm64 qualification baseline."""

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path, PurePosixPath
import plistlib
import re
import subprocess

from qualification_candidate import (
    app_paths,
    application_manifest,
    codesign,
    native_platform,
    require,
    verify_archive_members,
)
from qualification_evidence import (
    clean_environment,
    file_identity,
    json_digest,
    path_entry,
    process_passed,
)


RUN_SCHEMA = "stingray-explorer.qualification-run.v1"
MANIFEST_SCHEMA = "stingray-explorer.qualification.v1"
AUDIT_SCHEMA = "stingray-explorer.independent-release-qualification-audit.v1"
ATTEMPT_SCHEMA = "stingray-explorer.qualification-attempt.v1"


@dataclass(frozen=True)
class PriorPulsar:
    project: Path
    summary: Path
    draft: Path
    identities: dict


@dataclass(frozen=True)
class Baseline:
    manifest: dict
    audit: dict
    app: Path
    archive: Path
    tree: dict
    backend_receipt: dict
    source_changes: tuple[str, ...]
    prior_pulsar: PriorPulsar
    report: dict
    protected_roots: tuple[Path, ...] = ()


def _public_path(path):
    """Refuse credential-like names and symlinked evidence inputs."""
    path = Path(path).absolute()
    tokens = ("credentials", "private_key", "secrets")
    require(
        all(
            not part.lower().startswith(".env")
            and part.lower().lstrip(".") not in tokens
            for part in path.parts
        )
        and not any(token in path.name.lower() for token in tokens)
        and path.suffix.lower() not in {".key", ".pem", ".p8", ".p12", ".pfx"},
        f"Protected file cannot be read as distribution evidence: {path.name}",
    )
    require(
        path.resolve(strict=True) == path,
        f"Noncanonical or symlinked evidence path: {path}",
    )
    return path


def _relative_path(name, root):
    relative = PurePosixPath(name)
    require(
        not relative.is_absolute()
        and ".." not in relative.parts
        and relative.as_posix() == name
        and name != ".",
        "Unsafe relative baseline path",
    )
    return root / relative


def _checked_json(path, *, expected_sha256=None, identity=None):
    path = _public_path(path)
    before = path.lstat()
    require(
        path.is_file() and path.suffix == ".json",
        f"Expected a regular JSON record: {path}",
    )
    data = path.read_bytes()
    after = path.lstat()
    require(
        (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mode,
            before.st_mtime_ns,
        )
        == (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mode,
            after.st_mtime_ns,
        ),
        f"Changed during read: {path}",
    )
    observed = {
        "kind": "file",
        "bytes": len(data),
        "mode": after.st_mode & 0o7777,
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    if expected_sha256 is not None:
        require(
            observed["sha256"] == expected_sha256,
            f"Evidence SHA-256 mismatch: {path.name}",
        )
    if identity is not None:
        require(observed == identity, f"Evidence identity mismatch: {path.name}")
    value = json.loads(data)
    require(isinstance(value, dict), f"Expected a JSON object: {path.name}")
    return value, observed


def _attempt(manifest, directory, gate):
    last = manifest["attempt_history"][gate][-1]
    name = last["receipt"]
    require(
        re.fullmatch(rf"gates/{re.escape(gate)}/[0-9]+/receipt\.json", name),
        f"Invalid receipt path for {gate}",
    )
    path = _relative_path(name, directory)
    receipt, _ = _checked_json(path, identity=last["identity"])
    require(
        last["process_passed"] is True
        and last["exit_code"] == 0
        and receipt.get("schema") == ATTEMPT_SCHEMA
        and receipt.get("gate_id") == gate
        and receipt.get("attempt_dir") == str(path.parent)
        and receipt.get("run_id") == manifest["run_id"]
        and process_passed(receipt)
        and receipt.get("source_before")
        == receipt.get("source_after")
        == manifest["source_sha256"]
        and receipt.get("inputs_before") == receipt.get("inputs_after"),
        f"Unqualified or unrelated attempt: {gate}",
    )
    return path.parent, receipt["outputs"]


def _output_json(directory, outputs, name):
    require(outputs.get(name), f"Missing sealed output: {name}")
    return _checked_json(_relative_path(name, directory), identity=outputs[name])[0]


def _check_original_source(root, entries):
    differences = []
    for name, expected in entries.items():
        path = _relative_path(name, root)
        try:
            if file_identity(_public_path(path)) == expected:
                continue
        except (OSError, ValueError):
            pass
        differences.append(name)
    return tuple(sorted(differences))


def _verify_preserved(root, metadata):
    preserved = metadata["preservation"]
    require(
        json_digest(preserved["entries"]) == preserved["sha256"],
        "Package 9 preservation inventory hash differs",
    )
    for name, expected in preserved["entries"].items():
        path = _relative_path(name, root)
        require(
            not any(
                parent.is_symlink()
                for parent in path.parents
                if parent.is_relative_to(root)
            ),
            f"Symlinked parent for preserved baseline entry: {name}",
        )
        if expected["kind"] == "file":
            _public_path(path)
        require(
            path_entry(path) == expected, f"Preserved Package 9 entry changed: {name}"
        )


def _app_tree(app, expected):
    # Screen the filenames against the audited list before opening bundle files.
    names = {".", *(path.relative_to(app).as_posix() for path in app.rglob("*"))}
    require(
        names == {row["path"] for row in expected["entries"]},
        "Application paths differ from the audited inventory",
    )
    tree = application_manifest(app)
    require(
        tree == expected,
        "Application bytes, modes or links differ from the audited tree",
    )
    return tree


def _prior_pulsar(manifest, directory, build):
    native = manifest["accepted_gates"]["native-pulsar"]
    main_dir, main_outputs = _attempt(manifest, directory, "native-pulsar")
    fresh_dir, fresh_outputs = _attempt(manifest, directory, "native-pulsar-fresh")
    main = _output_json(main_dir, main_outputs, "workflow/result.json")
    fresh = _output_json(fresh_dir, fresh_outputs, "workflow/result.json")
    fresh_gate = manifest["accepted_gates"]["native-pulsar-fresh"]
    for gate, result, attempt_dir, outputs in (
        (native, main, main_dir, main_outputs),
        (fresh_gate, fresh, fresh_dir, fresh_outputs),
    ):
        require(
            gate["report"] == str(attempt_dir / "workflow/result.json")
            and gate["report_sha256"] == outputs["workflow/result.json"]["sha256"]
            and gate["application"] == build["app"]
            and gate["application_manifest_sha256"] == build["manifest_sha256"]
            and gate["backend_receipt_sha256"] == build["backend_receipt_sha256"]
            and result["status"] == "passed"
            and result["process_exit"]
            == {
                "code": 0,
                "signal": None,
                "captured_owned_children_remaining": 0,
            },
            "Package 9 Pulsar run is not bound to the qualified App",
        )
    require(
        fresh["api_posts"] == ["/api/projects/open"]
        and fresh["scientific_posts"]
        == {
            "searches": 0,
            "folds": 0,
            "phaseograms": 0,
            "other_scientific": 0,
        },
        "Package 9 fresh Pulsar run did not prove prior project reopen",
    )
    paths = {}
    identities = {}
    for name, main_key, fresh_key in (
        ("project", "projectCopy", "original_project"),
        ("summary", "expectedSummaryPath", "expected_summary"),
        ("draft", "expectedDraftPath", "expected_draft"),
    ):
        path = _public_path(main["artifacts"][main_key])
        require(
            path.is_relative_to(main_dir / "workflow")
            and str(path) == fresh[fresh_key],
            f"Prior Pulsar {name} does not match the fresh run input",
        )
        expected = main_outputs[path.relative_to(main_dir).as_posix()]
        require(file_identity(path) == expected, f"Prior Pulsar {name} changed")
        paths[name] = path
        identities[name] = expected
    require(
        identities["project"]["sha256"] == fresh["source_project_sha256"],
        "Prior project does not match the fresh reopen digest",
    )
    return PriorPulsar(**paths, identities=identities)


def load_baseline(
    manifest_path,
    audit_path,
    *,
    expected_manifest_sha256,
    expected_audit_sha256,
    source_root=None,
    historical_source_root=None,
):
    """Verify exact Package 9 data without authenticating to any service."""
    require(
        native_platform() == ("darwin", "arm64"),
        "A native macOS arm64 host is required",
    )
    for name, digest in (
        ("manifest", expected_manifest_sha256),
        ("audit", expected_audit_sha256),
    ):
        require(
            isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest),
            f"A trusted Package 9 {name} SHA-256 is required",
        )
    audit_path = _public_path(audit_path)
    audit, audit_identity = _checked_json(
        audit_path, expected_sha256=expected_audit_sha256
    )
    require(
        audit.get("schema") == AUDIT_SCHEMA
        and audit.get("status") == "passed"
        and audit.get("qualification_status") == "passed"
        and audit.get("findings") == []
        and audit["preservation"]["every_record_matches"] is True,
        "Independent Package 9 audit did not pass",
    )
    manifest_path = _public_path(manifest_path)
    require(
        str(manifest_path) == audit["manifest"]["path"]
        and audit["manifest"]["sha256"] == expected_manifest_sha256,
        "Independent audit does not identify this Package 9 manifest",
    )
    manifest, manifest_identity = _checked_json(
        manifest_path,
        expected_sha256=expected_manifest_sha256,
    )
    require(
        manifest_identity["bytes"] == audit["manifest"]["bytes"],
        "Manifest byte count differs from the independent audit",
    )
    accepted = manifest["accepted_gates"]
    gates = set(manifest["required_gates"])
    require(
        manifest.get("schema") == MANIFEST_SCHEMA
        and manifest.get("profile") == "local-release"
        and manifest.get("status") == "passed"
        and manifest.get("platform") == {"system": "Darwin", "architecture": "arm64"}
        and manifest.get("findings") == []
        and gates == set(accepted)
        and len(gates) == 31
        and manifest["preservation"]["changed_paths"] == [],
        "A complete accepted macOS arm64 Package 9 manifest is required",
    )
    metadata, _ = _checked_json(
        manifest_path.with_name("run.json"), identity=manifest["run_metadata"]
    )
    entries = metadata["source"]["entries"]
    require(
        metadata["schema"] == RUN_SCHEMA
        and metadata["run_id"] == manifest["run_id"]
        and json_digest(entries)
        == metadata["source"]["sha256"]
        == manifest["source_sha256"]
        == audit["source"]["sha256"]
        and len(entries) == audit["source"]["files_verified"]
        and metadata["preservation"]["sha256"]
        == manifest["preservation"]["baseline_sha256"]
        and len(metadata["preservation"]["entries"])
        == manifest["preservation"]["baseline_entries"],
        "Package 9 source or preservation bindings differ",
    )
    checkout = _public_path(
        source_root if source_root is not None else metadata["root"]
    )
    differences = _check_original_source(checkout, entries)
    protected_roots = [checkout, Path(metadata["workdir"])]
    if historical_source_root is not None:
        history = _public_path(historical_source_root)
        require(
            not _check_original_source(history, entries),
            "Preserved Package 9 source snapshot differs",
        )
        protected_roots.append(history)
    _verify_preserved(checkout, metadata)

    build_dir, build_outputs = _attempt(
        manifest, manifest_path.parent, "candidate-build"
    )
    archive_dir, archive_outputs = _attempt(
        manifest, manifest_path.parent, "candidate-archive"
    )
    build = _output_json(build_dir, build_outputs, "application.json")
    archive_report = _output_json(archive_dir, archive_outputs, "archive.json")
    independent = audit["macos_archive"]
    require(
        build == accepted["candidate-build"]
        and archive_report == accepted["candidate-archive"]
        and all(
            build[key] == archive_report[key]
            for key in (
                "app",
                "architecture",
                "platform",
                "manifest_sha256",
                "signature",
            )
        )
        and build["platform"] == "darwin"
        and build["architecture"] == "arm64"
        and build["signature"]["type"] == "ad-hoc"
        and independent["every_original_and_extracted_entry_matches"] is True
        and independent["original_signature_verification"]["exit_code"] == 0
        and independent["extracted_signature_verification"]["exit_code"] == 0
        and archive_report["app"] == independent["application_path"]
        and archive_report["archive"] == independent["archive_path"]
        and archive_report["sha256"] == independent["archive"]["sha256"]
        and archive_report["size"] == independent["archive"]["bytes"],
        "Package 9 candidate and archive records do not agree",
    )

    app = _public_path(build["app"])
    archive = _public_path(archive_report["archive"])
    require(
        app.is_dir() and app.suffix == ".app" and archive.suffix == ".zip",
        "Expected a Package 9 macOS App and ZIP",
    )
    tree = _output_json(build_dir, build_outputs, "application-tree.json")
    require(
        _app_tree(app, tree)["sha256"] == build["manifest_sha256"],
        "Package 9 application tree hash changed",
    )
    require(
        codesign(app, build_dir) == build["signature"],
        "Package 9 App signature changed",
    )
    archive_identity = file_identity(archive)
    require(
        archive_identity["sha256"] == archive_report["sha256"]
        and archive_identity["bytes"] == archive_report["size"],
        "Package 9 ZIP bytes changed",
    )
    verify_archive_members(archive, app.name, tree["entries"], "darwin")
    require(
        file_identity(archive) == archive_identity,
        "Package 9 ZIP changed during verification",
    )

    launcher, asar, backend = app_paths(app, "darwin")
    for path, key in (
        (launcher, "launcher_sha256"),
        (asar, "asar_sha256"),
        (backend / "stingray-backend", "backend_executable_sha256"),
    ):
        require(
            file_identity(_public_path(path))["sha256"] == build[key],
            f"Package 9 payload changed: {path.name}",
        )
    backend_path = backend / "build-receipt.json"
    receipt, receipt_identity = _checked_json(
        backend_path, expected_sha256=build["backend_receipt_sha256"]
    )
    require(
        str(backend_path) == independent["backend_receipt"]["path"]
        and receipt_identity["sha256"] == independent["backend_receipt"]["sha256"]
        and receipt == _output_json(build_dir, build_outputs, "build-receipt.json")
        and receipt["schema"] == "stingray-explorer.frozen-backend.v1"
        and receipt["platform"] == "darwin"
        and receipt["architecture"] == "arm64"
        and receipt["source_sha256"] == build["backend_source_sha256"]
        and receipt["versions"]
        == build["backend_versions"]
        == independent["backend_receipt"]["versions"]
        and receipt["bundle_sha256"] == build["raw_bundle_sha256"],
        "Package 9 backend receipt differs",
    )
    with _public_path(app / "Contents/Info.plist").open("rb") as stream:
        info = plistlib.load(stream)
    require(
        info["CFBundleIdentifier"] == "com.stingray.explorer"
        and info["CFBundleShortVersionString"] == independent["application_version"],
        "Package 9 bundle identity differs",
    )
    prior_pulsar = _prior_pulsar(manifest, manifest_path.parent, build)
    report = {
        "schema": "stingray-explorer.macos-distribution-baseline.v1",
        "status": "passed",
        "scope": "preserved Package 9 ad-hoc baseline",
        "manifest": {"path": str(manifest_path), **manifest_identity},
        "audit": {"path": str(audit_path), **audit_identity},
        "qualification_gates": len(gates),
        "source": {
            "sha256": manifest["source_sha256"],
            "recorded_files": len(entries),
            "current_changed_paths": list(differences),
            "historical_copy_verified": historical_source_root is not None,
        },
        "preserved_entries": len(metadata["preservation"]["entries"]),
        "app": {
            "path": str(app),
            "tree_sha256": tree["sha256"],
            "entries": len(tree["entries"]),
            "bundle_id": info["CFBundleIdentifier"],
            "version": info["CFBundleShortVersionString"],
            "declared_minimum_macos": info["LSMinimumSystemVersion"],
            "signature": build["signature"],
        },
        "archive": {"path": str(archive), **archive_identity},
        "backend_receipt": {"path": str(backend_path), **receipt_identity},
        "prior_pulsar": prior_pulsar.identities,
    }
    return Baseline(
        manifest=manifest,
        audit=audit,
        app=app,
        archive=archive,
        tree=tree,
        backend_receipt=receipt,
        source_changes=differences,
        prior_pulsar=prior_pulsar,
        report=report,
        protected_roots=tuple(protected_roots),
    )


def copy_candidate(baseline, destination):
    """Copy into a fresh App directory and verify exact ad-hoc bytes."""
    destination = Path(destination).absolute()
    parent = _public_path(destination.parent)
    require(
        destination.suffix == ".app" and parent.is_dir(),
        "A fresh .app path under an existing output directory is required",
    )
    protected = (
        baseline.app,
        baseline.archive.parent,
        Path(baseline.report["manifest"]["path"]).parent,
        Path(baseline.report["audit"]["path"]).parent,
    )
    for path in (*protected, *baseline.protected_roots):
        require(
            not (destination.is_relative_to(path) or path.is_relative_to(destination)),
            "Distribution output overlaps the Package 9 baseline",
        )
    require(
        not destination.exists() and not destination.is_symlink(),
        "Distribution App already exists",
    )
    _app_tree(_public_path(baseline.app), baseline.tree)
    destination.mkdir(exist_ok=False)
    subprocess.run(
        ["/usr/bin/ditto", baseline.app, destination],
        cwd=parent,
        env=clean_environment(),
        check=True,
    )
    _app_tree(destination, baseline.tree)
    require(
        codesign(destination, parent) == baseline.report["app"]["signature"],
        "Copied candidate signature differs from its qualified baseline",
    )
    return destination
