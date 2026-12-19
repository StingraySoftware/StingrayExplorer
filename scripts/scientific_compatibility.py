"""Qualify supported Stingray releases under an explicit shared Python runtime."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path
import platform
import re
import sys
import xml.etree.ElementTree as ET

from compatibility_runtime import (
    RUNTIME_MARKER,
    WHEEL_LOCK,
    install_runtime,
    isolated_environment,
    runtime_identity,
    runtime_paths,
    sha256,
    stingray_fingerprint,
    validate_target,
)
from qualification_evidence import (
    load_json,
    process_passed,
    resolve_executable,
    run_process,
    save_json,
    snapshot,
    utc_now,
)
from qualification_skip_policy import (
    FOCUSED_EXCLUSIONS,
    FOCUSED_EXCLUSION_REASON,
    FOCUSED_TESTS,
    PULSAR_TESTS,
    expected_skips,
    pending_evidence_skips,
)


ROOT = Path(__file__).resolve().parents[1]
RUNNER = "scripts/scientific_compatibility.py"
SUPPORTED_RELEASES = (
    "2.2",
    "2.2.1",
    "2.2.2",
    "2.2.3",
    "2.2.4",
    "2.2.5",
    "2.2.6",
    "2.2.7",
    "2.2.9",
    "2.2.10",
    "2.3.0",
    "2.3.1",
    "2.3.2",
)
SCHEMA = "stingray-explorer.compatibility.v3"
STATISTICS = ("tests", "passed", "failures", "errors", "skipped")
SUMMARY_COUNTS = ("passed", "failed", "error", "skipped", "warning", "deselected")
PYTEST_SUMMARY = re.compile(
    r"^(?P<counts>\d+ [a-zA-Z]+(?:, \d+ [a-zA-Z]+)*) in \d+(?:\.\d+)?s(?: \([^)]*\))?$"
)


def read_junit(path):
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    if len(suites) != 1:
        raise ValueError("Expected a single pytest JUnit suite")
    suite = suites[0]
    identities, skips, failures = [], [], []
    counts = {name: 0 for name in STATISTICS}
    for case in suite.findall("testcase"):
        identity = [case.attrib["classname"], case.attrib["name"]]
        identities.append(identity)
        outcomes = [
            node for node in case if node.tag in {"failure", "error", "skipped"}
        ]
        if len(outcomes) > 1:
            raise ValueError(f"Multiple outcomes reported for {identity}")
        counts["tests"] += 1
        if not outcomes:
            counts["passed"] += 1
        elif outcomes[0].tag == "skipped":
            counts["skipped"] += 1
            skips.append(
                dict(
                    zip(
                        ("classname", "name", "message"),
                        [
                            *identity,
                            outcomes[0].attrib["message"],
                        ],
                        strict=True,
                    )
                )
            )
        else:
            counts[outcomes[0].tag + "s"] += 1
            failures.append({"case": identity, "outcome": outcomes[0].tag})
    if counts["tests"] == 0 or len({tuple(item) for item in identities}) != len(
        identities
    ):
        raise ValueError("Missing or duplicate test cases in pytest JUnit")
    for name in ("tests", "failures", "errors", "skipped"):
        if int(suite.attrib[name]) != counts[name]:
            raise ValueError(
                f"Pytest JUnit {name} attribute differs from its case outcomes"
            )
    return {
        "statistics": counts,
        "identities": sorted(identities),
        "skips": sorted(skips, key=lambda item: (item["classname"], item["name"])),
        "failures": failures,
    }


def read_summary(path):
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    match = PYTEST_SUMMARY.fullmatch(lines[-1].strip("= ")) if lines else None
    if not match:
        raise ValueError("Missing pytest terminal summary")
    counts = {name: 0 for name in SUMMARY_COUNTS}
    observed = set()
    for section in match["counts"].split(", "):
        number, name = section.split()
        name = {"errors": "error", "warnings": "warning"}.get(name, name)
        if name not in counts or name in observed:
            raise ValueError(f"Unexpected pytest terminal outcome: {name}")
        counts[name] = int(number)
        observed.add(name)
    return counts


def read_identity(path):
    with path.open(encoding="utf-8", errors="replace") as log:
        records = [
            json.loads(line.removeprefix(RUNTIME_MARKER))
            for line in log
            if line.startswith(RUNTIME_MARKER)
        ]
    if len(records) != 1:
        raise ValueError("Expected one runtime identity in the pytest process log")
    return records[0]


def profile(coverage):
    return {
        "full": {"tests": (), "exclusions": (), "exclusion_reason": None},
        "focused": {
            "tests": FOCUSED_TESTS,
            "exclusions": FOCUSED_EXCLUSIONS,
            "exclusion_reason": FOCUSED_EXCLUSION_REASON,
        },
        "pulsar": {"tests": PULSAR_TESTS, "exclusions": (), "exclusion_reason": None},
    }[coverage]


def selected_run(root, output, work, coverage, allow_git):
    selection = profile(coverage)
    tests = root / "python-backend/tests"
    command = [
        "-c",
        str(root / "pyproject.toml"),
        "-q",
        "-rs",
        "--color=no",
        "-o",
        "junit_family=xunit1",
        f"--junitxml={output / 'junit.xml'}",
        f"--basetemp={work / 'pytest-tmp'}",
    ]
    if coverage == "full" and not allow_git:
        command.append("--qualification-no-git")
    command.extend(
        f"--deselect=python-backend/tests/{node}" for node in selection["exclusions"]
    )
    command.extend(f"{tests / node}" for node in selection["tests"])
    if coverage == "full":
        command.append(str(tests))
    return command


def worker_command(python, root, output, work, version, target, coverage, allow_git):
    return [
        str(python),
        "-X",
        "utf8",
        "-X",
        "context_aware_warnings=0",
        str(root / RUNNER),
        "--worker",
        version,
        str(target) if target else "",
        *selected_run(root, output, work, coverage, allow_git),
    ]


def validate_case_scope(report, coverage, root=ROOT):
    """Ensure that individual selected nodes and whole selected modules ran."""
    selection = profile(coverage)
    identities = {tuple(item) for item in report["identities"]}
    modules = {".".join(classname.split(".")[:3]) for classname, _ in identities}
    if coverage == "full":
        modules_on_disk = {
            f"python-backend.tests.{path.stem}"
            for path in (root / "python-backend/tests").glob("test_*.py")
        }
        if modules != modules_on_disk:
            missing = sorted(modules_on_disk - modules)
            extra = sorted(modules - modules_on_disk)
            raise ValueError(
                f"Full backend module coverage differs: missing {missing}, extra {extra}"
            )
        return
    selected_modules = set()
    unrestricted_modules = set()
    selected_cases = set()
    for node in selection["tests"]:
        filename, _, name = node.partition("::")
        module = f"python-backend.tests.{Path(filename).stem}"
        selected_modules.add(module)
        if not name:
            unrestricted_modules.add(module)
        else:
            cases = {
                case
                for case in identities
                if case[0] == module
                and (case[1] == name or case[1].startswith(f"{name}["))
            }
            if not cases:
                raise ValueError(f"Required focused case missing: {node}")
            selected_cases.update(cases)
    if coverage != "full" and (
        modules != selected_modules
        or any(
            case[0] not in unrestricted_modules and case not in selected_cases
            for case in identities
        )
    ):
        raise ValueError("Focused suite case set differs from its selected tests")
    for node in selection["exclusions"]:
        filename, _, name = node.partition("::")
        module = f"python-backend.tests.{Path(filename).stem}"
        if (module, name) in identities:
            raise ValueError(f"Explicitly deselected case appeared in JUnit: {node}")


def classify_skip_evidence(observed, allowances, pending, *, portable_ci):
    """Validate complete exact case/reason lists and retain pending CI evidence."""
    expected = (
        sorted(allowances + pending, key=lambda skip: (skip["classname"], skip["name"]))
        if portable_ci
        else allowances
    )
    if pending and not portable_ci:
        raise ValueError(f"Required qualification evidence unavailable: {pending}")
    if observed != expected:
        raise ValueError(
            f"Unexpected pytest skips: observed {observed}; expected {expected}; "
            f"known unavailable evidence (required for release): {pending}"
        )
    return {
        "allowed_skips": allowances,
        "pending_evidence_skips": pending if portable_ci else [],
        "release_qualified": not portable_ci,
    }


def inspect_release(
    output,
    version,
    target,
    coverage,
    allow_git,
    root,
    python_digest,
    *,
    portable_ci=False,
):
    identity = read_identity(output / "pytest.log")
    expected_name = version if version != "2.2" else "2.2.0"
    if identity["version"] not in {version, expected_name}:
        raise ValueError(f"Wrong Stingray version executed: {identity['version']}")
    if identity["supported"] != sorted(
        "2.2.0" if release == "2.2" else release for release in SUPPORTED_RELEASES
    ):
        raise ValueError("Release wheel lock differs from backend support policy")
    origin = Path(identity["origin"])
    if target:
        validate_target(target)
        if not origin.is_relative_to(target):
            raise ValueError(
                f"Runtime package was loaded outside the declared target: {origin}"
            )
    if identity["package"] != stingray_fingerprint(origin):
        raise ValueError(
            "Stingray package bytes changed during or after the compatibility run"
        )
    if identity["context_aware_warnings_enabled"]:
        raise ValueError("The runtime did not use the qualification warning mode")
    if identity["python_binary_sha256"] != python_digest:
        raise ValueError(
            "The compatibility process used different Python executable bytes"
        )
    report = read_junit(output / "junit.xml")
    validate_case_scope(report, coverage, root)
    summary = read_summary(output / "pytest.log")
    if (
        report["statistics"]["failures"]
        or report["statistics"]["errors"]
        or report["statistics"]["passed"] == 0
        or summary["failed"]
        or summary["error"]
        or summary["passed"] != report["statistics"]["passed"]
        or summary["skipped"] != report["statistics"]["skipped"]
        or summary["deselected"] != len(profile(coverage)["exclusions"])
    ):
        raise ValueError(
            "Pytest results disagree, contain failures or differ from declared coverage"
        )
    allowances = expected_skips(identity, coverage=coverage, allow_git=allow_git)
    pending = pending_evidence_skips(identity, coverage=coverage)
    classification = classify_skip_evidence(
        report["skips"], allowances, pending, portable_ci=portable_ci
    )
    return {
        "identity": identity,
        **report,
        "warnings": summary["warning"],
        "deselected": summary["deselected"],
        **classification,
    }


def safe_result_files(output):
    return {
        name: sha256(output / name)
        for name in ("pytest.log", "junit.xml")
        if (output / name).is_file()
    }


def run_release(version, target, context):
    output = context["output"] / version
    work = context["work"] / version
    output.mkdir()
    work.mkdir()
    cwd = work / "cwd"
    cwd.mkdir()
    (work / "tmp").mkdir()
    python, root = context["python"], context["root"]
    coverage, allow_git = context["coverage"], context["allow_git"]
    row = {
        "version": version,
        "target": str(target) if target else None,
        "cwd": str(cwd),
        "success": False,
    }
    try:
        if context["install"]:
            (output / "tmp").mkdir()
            install = install_runtime(
                python,
                version,
                context["wheel_hashes"][version],
                target,
                output,
                run_process,
                context["timeout"],
            )
            row["installation"] = install
            if not process_passed(install["process"]):
                raise ValueError(
                    "Pinned wheel installation failed or left owned children"
                )
        if target:
            validate_target(target)
        command = worker_command(
            python, root, output, work, version, target, coverage, allow_git
        )
        environment = isolated_environment(
            python, work, target=target, backend=root / "python-backend"
        )
        result = run_process(
            command,
            cwd=cwd,
            env=environment,
            log=output / "pytest.log",
            timeout=context["timeout"],
        )
        row.update(command=command, process=result, files=safe_result_files(output))
        if not process_passed(result):
            if "junit.xml" in row["files"]:
                row["failed_test_report"] = read_junit(output / "junit.xml")
            row["failed_terminal_summary"] = read_summary(output / "pytest.log")
            raise ValueError(
                "Pytest did not exit successfully with complete owned-child cleanup"
            )
        row["observed"] = inspect_release(
            output,
            version,
            target,
            coverage,
            allow_git,
            root,
            context["python_sha256"],
            portable_ci=context["portable_ci"],
        )
        row["success"] = True
    except (OSError, ValueError, ET.ParseError, KeyError) as error:
        row["error"] = f"{type(error).__name__}: {error}"
    return row


def verify_shared_runtime(rows):
    """Every release must run the same tests on the same shared scientific stack."""
    first = rows[0]["observed"]
    common_keys = (
        "python",
        "platform",
        "machine",
        "dependencies",
        "shared_module_origins",
        "shared_module_versions",
        "python_binary_sha256",
        "optional_evidence",
    )
    for row in rows[1:]:
        item = row["observed"]
        if item["identities"] != first["identities"]:
            raise ValueError("Release test-case definitions differ across runtimes")
        if any(first["identity"][key] != item["identity"][key] for key in common_keys):
            raise ValueError("Non-Stingray dependencies differ across release runtimes")


def totals(rows):
    return {
        key: sum(
            row.get("observed", {}).get("statistics", {}).get(key, 0) for row in rows
        )
        for key in STATISTICS
    } | {
        key: sum(row.get("observed", {}).get(key, 0) for row in rows)
        for key in ("warnings", "deselected")
    }


def safe_directory(value, root):
    directory = value.resolve()
    if directory.is_relative_to(root) and not directory.is_relative_to(
        root / "test-results"
    ):
        raise ValueError(
            f"Use a directory outside the checkout or under test-results/: {value}"
        )
    return directory


def settings(args):
    root = args.root.resolve(strict=True)
    python = Path(resolve_executable(args.python))
    output = safe_directory(args.output, root)
    work = safe_directory(args.workdir or (output / "work"), root)
    wheel_hashes = runtime_paths(root)
    if set(wheel_hashes) != set(SUPPORTED_RELEASES):
        raise ValueError("Invalid supported release wheel lock")
    release_targets = {}
    for runtime in args.runtime:
        version, separator, target = runtime.partition("=")
        if not separator or version in release_targets or version not in wheel_hashes:
            raise ValueError(
                f"Expected a unique supported version and target: {runtime}"
            )
        release_targets[version] = Path(target).resolve(strict=True) if target else None
    if (args.runtime_root or args.install_runtimes) and release_targets:
        raise ValueError("Use either --runtime or a common runtime root/installation")
    if args.install_runtimes or args.runtime_root:
        runtime_root = (
            safe_directory(args.runtime_root or (work / "runtimes"), root)
            if args.install_runtimes
            else args.runtime_root.resolve(strict=True)
        )
        release_targets = {
            release: runtime_root / release for release in SUPPORTED_RELEASES
        }
    if not release_targets or (
        args.require_supported and set(release_targets) != set(SUPPORTED_RELEASES)
    ):
        raise ValueError("Specify all required release runtimes")
    if (
        any(path is not None and not path.is_dir() for path in release_targets.values())
        and not args.install_runtimes
    ):
        raise ValueError("One or more Stingray runtime target directories are missing")
    if not 1 <= args.jobs <= len(SUPPORTED_RELEASES) or args.timeout <= 0:
        raise ValueError("Invalid compatibility worker count or timeout")
    portable_ci = getattr(args, "portable_ci", False)
    if portable_ci and (
        args.coverage != "full" or len(release_targets) != 1 or args.require_supported
    ):
        raise ValueError(
            "Portable CI evidence requires one full per-release backend suite"
        )
    return {
        "root": root,
        "python": python,
        "python_sha256": sha256(python.resolve(strict=True)),
        "output": output,
        "work": work,
        "wheel_hashes": wheel_hashes,
        "release_targets": release_targets,
        "jobs": args.jobs,
        "coverage": args.coverage,
        "allow_git": args.allow_git,
        "portable_ci": portable_ci,
        "install": args.install_runtimes,
        "timeout": args.timeout,
    }


def run_matrix(args):
    context = settings(args)
    root, output, work = (context[key] for key in ("root", "output", "work"))
    output.mkdir(parents=True)
    work.mkdir(parents=True)
    if context["install"]:
        runtime_root = next(iter(context["release_targets"].values())).parent
        runtime_root.mkdir(parents=True)
    source_before = snapshot(root)
    save_json(output / "source-before.json", source_before)
    started = utc_now()
    rows = {}

    def execute(version):
        return run_release(version, context["release_targets"][version], context)

    versions = tuple(
        release
        for release in SUPPORTED_RELEASES
        if release in context["release_targets"]
    )
    with ThreadPoolExecutor(max_workers=context["jobs"]) as workers:
        for row in workers.map(execute, versions):
            rows[row["version"]] = row
            save_json(output / "progress.json", rows)
            print(
                json.dumps(
                    {
                        "version": row["version"],
                        "success": row["success"],
                        "statistics": row.get("observed", {}).get("statistics"),
                        "warnings": row.get("observed", {}).get("warnings"),
                        "pending_evidence_skips": row.get("observed", {}).get(
                            "pending_evidence_skips"
                        ),
                        "error": row.get("error"),
                    }
                ),
                flush=True,
            )
    source_after = snapshot(root)
    save_json(output / "source-after.json", source_after)
    errors = []
    if source_before != source_after:
        errors.append("Source changed during compatibility")
    if not all(row["success"] for row in rows.values()):
        errors.append("One or more release attempts failed")
    else:
        try:
            verify_shared_runtime(list(rows.values()))
        except ValueError as error:
            errors.append(str(error))
    record = {
        "schema": SCHEMA,
        "source_before": source_before["sha256"],
        "source_after": source_after["sha256"],
        "started_at": started,
        "finished_at": utc_now(),
        "coverage": context["coverage"],
        "allow_git": context["allow_git"],
        "portable_ci": context["portable_ci"],
        "release_qualified": not errors and not context["portable_ci"],
        "selection": profile(context["coverage"]),
        "platform": platform.platform(),
        "python_executable": str(context["python"]),
        "python_sha256": context["python_sha256"],
        "workdir": str(work),
        "releases": rows,
        "totals": totals(list(rows.values())),
        "wheel_lock_sha256": sha256(root / WHEEL_LOCK),
        "installation_requested": context["install"],
        "errors": errors,
        "success": not errors,
    }
    save_json(output / "results.json", record)
    return int(bool(errors))


def run_compatibility(run, args):
    coverage = args.coverage or ("full" if args.release else "focused")
    runtime_root = args.runtime_root.resolve(strict=True) if args.runtime_root else None

    def command(attempt):
        result = [
            args.python,
            str(run.root / RUNNER),
            "--root",
            str(run.root),
            "--python",
            args.python,
            "--output",
            str(attempt / "matrix"),
            "--workdir",
            str(run.workdir / f"compatibility-{attempt.name}"),
            "--coverage",
            coverage,
            "--jobs",
            str(args.matrix_jobs),
        ]
        if args.allow_git:
            result.append("--allow-git")
        if getattr(args, "portable_ci", False):
            result.append("--portable-ci")
        if args.release:
            target = runtime_root / args.release if runtime_root else ""
            result.extend(["--runtime", f"{args.release}={target}"])
        else:
            result.append("--require-supported")
            if runtime_root:
                result.extend(["--runtime-root", str(runtime_root)])
            else:
                result.append("--install-runtimes")
        return result

    attempt = run.execute("compatibility", command, cwd=run.workdir, timeout=14400)
    if not process_passed(attempt):
        raise ValueError(
            f"Compatibility matrix failed. See {attempt['attempt_dir']}/matrix/results.json"
        )
    return attempt


def verify_compatibility(gate_id, attempt, run):
    if gate_id != "compatibility":
        raise ValueError(f"Unexpected compatibility gate: {gate_id}")
    output = Path(attempt["attempt_dir"]) / "matrix"
    result = load_json(output / "results.json")
    outer = attempt["command"]
    if len(outer) < 3 or Path(outer[1]) != run.root / RUNNER:
        raise ValueError("Evidence was generated by another compatibility entry point")
    try:
        context = settings(parser_for_matrix(receipt=True).parse_args(outer[2:]))
    except (argparse.ArgumentError, SystemExit) as error:
        raise ValueError("Invalid command in compatibility evidence") from error
    releases = result["releases"]
    if (
        result["schema"] != SCHEMA
        or result["success"] is not True
        or result["errors"] != []
        or result["source_before"] != attempt["source_before"]
        or result["source_after"] != attempt["source_after"]
        or result["coverage"] != context["coverage"]
        or result["selection"] != json.loads(json.dumps(profile(context["coverage"])))
        or result["allow_git"] is not context["allow_git"]
        or result["portable_ci"] is not context["portable_ci"]
        or result["release_qualified"] is not (not context["portable_ci"])
        or result["installation_requested"] is not context["install"]
        or result["python_executable"] != str(context["python"])
        or result["python_sha256"] != context["python_sha256"]
        or outer[0] != str(context["python"])
        or result["workdir"] != str(context["work"])
        or context["root"] != run.root
        or context["output"] != output
        or context["work"] != run.workdir / f"compatibility-{output.parent.name}"
        or result["wheel_lock_sha256"] != sha256(run.root / WHEEL_LOCK)
        or not releases
        or set(releases) != set(context["release_targets"])
    ):
        raise ValueError(
            "Compatibility result differs from source snapshot or declared invocation"
        )
    source = run.metadata["source"]
    if any(
        load_json(output / f"source-{stage}.json") != source
        for stage in ("before", "after")
    ):
        raise ValueError(
            "Compatibility source inventories differ from the qualification baseline"
        )
    timestamps = [
        datetime.fromisoformat(value)
        for value in (
            attempt["started_at"],
            result["started_at"],
            result["finished_at"],
            attempt["finished_at"],
        )
    ]
    if any(value.tzinfo is None for value in timestamps) or timestamps != sorted(
        timestamps
    ):
        raise ValueError(
            "Compatibility evidence chronology is outside its observed attempt"
        )
    for version, row in releases.items():
        target = context["release_targets"][version]
        directory = output / version
        work = context["work"] / version
        if (
            row["success"] is not True
            or row["version"] != version
            or row["target"] != (str(target) if target else None)
            or row["cwd"] != str(work / "cwd")
            or row["command"]
            != worker_command(
                context["python"],
                run.root,
                directory,
                work,
                version,
                target,
                context["coverage"],
                context["allow_git"],
            )
            or not process_passed(row["process"])
            or not (
                timestamps[1]
                <= datetime.fromisoformat(row["process"]["started_at"])
                <= datetime.fromisoformat(row["process"]["finished_at"])
                <= timestamps[2]
            )
            or row["files"] != safe_result_files(directory)
            or row["observed"]
            != inspect_release(
                directory,
                version,
                target,
                context["coverage"],
                context["allow_git"],
                run.root,
                context["python_sha256"],
                portable_ci=context["portable_ci"],
            )
        ):
            raise ValueError(f"Compatibility evidence differs for Stingray {version}")
        if context["install"]:
            installation = row["installation"]
            if (
                installation["target"] != str(target)
                or not process_passed(installation["process"])
                or installation["wheel_sha256"] != context["wheel_hashes"][version]
                or not (
                    timestamps[1]
                    <= datetime.fromisoformat(installation["process"]["started_at"])
                    <= datetime.fromisoformat(installation["process"]["finished_at"])
                    <= datetime.fromisoformat(row["process"]["started_at"])
                )
                or installation["requirements_sha256"]
                != sha256(directory / "wheel-requirement.txt")
                or installation["log_sha256"] != sha256(directory / "install.log")
            ):
                raise ValueError(
                    f"Pinned wheel installation evidence differs for Stingray {version}"
                )
    verify_shared_runtime(list(releases.values()))
    if result["totals"] != totals(list(releases.values())):
        raise ValueError("Compatibility totals differ from actual per-release results")
    return {
        "schema": result["schema"],
        "coverage": result["coverage"],
        "portable_ci": result["portable_ci"],
        "release_qualified": result["release_qualified"],
        "releases": {
            version: {
                **row["observed"]["statistics"],
                "warnings": row["observed"]["warnings"],
                "deselected": row["observed"]["deselected"],
                "pending_evidence_skips": row["observed"]["pending_evidence_skips"],
                "package": row["observed"]["identity"]["package"],
            }
            for version, row in releases.items()
        },
        "totals": result["totals"],
        "source_sha256": result["source_before"],
        "shared_environment": {
            name: next(iter(releases.values()))["observed"]["identity"][name]
            for name in ("python", "platform", "machine", "dependencies")
        },
    }


def parser_for_matrix(default_coverage="full", *, receipt=False):
    parser = argparse.ArgumentParser(
        description=__doc__,
        add_help=not receipt,
        exit_on_error=not receipt,
    )
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument(
        "--runtime", action="append", default=[], metavar="VERSION=TARGET"
    )
    parser.add_argument("--runtime-root", type=Path)
    parser.add_argument("--install-runtimes", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workdir", type=Path)
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument(
        "--coverage", choices=("full", "focused", "pulsar"), default=default_coverage
    )
    parser.add_argument("--require-supported", action="store_true")
    parser.add_argument("--allow-git", action="store_true")
    parser.add_argument(
        "--portable-ci",
        action="store_true",
        help="Report exact unavailable private mission/optional adapter evidence as pending in a single hosted CI suite",
    )
    return parser


def main(default_coverage="full"):
    if sys.argv[1:2] == ["--worker"]:
        import pytest

        version, target, *pytest_arguments = sys.argv[2:]
        identity = runtime_identity(version, Path(target) if target else None)
        print(RUNTIME_MARKER + json.dumps(identity, sort_keys=True), flush=True)
        return pytest.main(pytest_arguments)
    parser = parser_for_matrix(default_coverage)
    try:
        return run_matrix(parser.parse_args())
    except (OSError, ValueError) as error:
        print(f"Compatibility error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
