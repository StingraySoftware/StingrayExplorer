"""Run and verify the source-only release gates with their normal tools."""

import os
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from qualification_evidence import (
    load_json,
    process_passed,
    resolve_executable,
)
from qualification_skip_policy import expected_skips, pending_evidence_skips
from scientific_compatibility import read_junit as read_pytest_junit, read_summary


BACKEND_GATES = ("backend-runtime", "backend-full")
DESKTOP_GATES = (
    "desktop-runtime",
    "renderer-full",
    "typescript",
    "eslint-renderer",
    "eslint-electron",
    "production-build",
)
STATIC_GATES = ("ruff", "sphinx-strict", "workflow-lint", "qualification-adversarial")
SOURCE_GATES = {
    "backend": BACKEND_GATES,
    "desktop": DESKTOP_GATES,
    "static": STATIC_GATES,
    "full": (*BACKEND_GATES, *DESKTOP_GATES, "mission-renderer", *STATIC_GATES),
}
PRODUCTION_FILES = ("main/main.js", "preload/preload.cjs", "renderer/index.html")
ADVERSARIAL_PATH = "scripts/tests/test_qualification_adversarial.py"
NODE_TOOLS = {
    "renderer-full": "vitest/vitest.mjs",
    "mission-renderer": "vitest/vitest.mjs",
    "typescript": "typescript/bin/tsc",
    "eslint-renderer": "eslint/bin/eslint.js",
    "eslint-electron": "eslint/bin/eslint.js",
    "production-build": "electron-vite/bin/electron-vite.js",
}


PYTHON_IDENTITY_PROBE = r"""
import json
import os
from pathlib import Path
import sys

if sys.version_info < (3, 12):
    raise SystemExit("Python 3.12 or later required")

root, output = map(Path, sys.argv[1:3])
sys.path[:0] = [str(root / "scripts"), str(root / "python-backend")]
from compatibility_runtime import runtime_identity
import stingray

def write_identity(output):
    identity = runtime_identity(stingray.__version__, None)
    identity["executable"] = sys.executable
    identity["thread_limits"] = {
        key: os.environ.get(key) for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS")
    }
    output.write_text(json.dumps(identity, indent=2) + "\n", encoding="utf-8")

write_identity(output / "runtime.json")
"""


PYTHON_IDENTITY = PYTHON_IDENTITY_PROBE + r"""
if len(sys.argv) > 3:
    import pytest
    try:
        status = pytest.main(sys.argv[3:])
    finally:
        write_identity(output / "runtime-after.json")
    sys.exit(status)
"""


MISSION_RENDERER_IDENTITY = PYTHON_IDENTITY_PROBE + r"""
import shutil
import subprocess

# The real renderer harnesses start Python through PATH. Bind those child
# processes to the same scientific interpreter as the backend source gate.
os.environ["PATH"] = str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", "")
python = shutil.which("python")
if python is None or not Path(python).samefile(sys.executable):
    raise SystemExit("The scientific interpreter must expose a matching python executable")
try:
    status = subprocess.run(sys.argv[3:], check=False).returncode
finally:
    write_identity(output / "runtime-after.json")
sys.exit(status)
"""


NODE_IDENTITY = r"""
const fs = require('node:fs');
const path = require('node:path');
const [output] = process.argv.slice(1);
const lock = JSON.parse(fs.readFileSync('package-lock.json', 'utf8'));
const installed = {};
const absentOptional = [];
for (const [key, descriptor] of Object.entries(lock.packages)) {
  if (!key || !descriptor.version) continue;
  if (!key.startsWith('node_modules/') || key.split('/').includes('..')) {
    throw new Error(`Unexpected package-lock path: ${key}`);
  }
  const resource = path.join(key, 'package.json');
  if (!fs.existsSync(resource) && descriptor.optional) {
    absentOptional.push(key);
    continue;
  }
  const metadata = JSON.parse(fs.readFileSync(resource, 'utf8'));
  if (metadata.version !== descriptor.version) {
    throw new Error(`Installed version differs from lock: ${key} ${metadata.version}`);
  }
  installed[key] = metadata.version;
}
const identity = {
  executable: process.execPath,
  platform: process.platform,
  architecture: process.arch,
  versions: process.versions,
  installed,
  absent_optional: absentOptional.sort(),
};
fs.writeFileSync(output, JSON.stringify(identity, null, 2) + '\n', { flag: 'wx' });
"""


DOCS_BUILD = r"""
import importlib.metadata as metadata
import json
from pathlib import Path
import sys

from sphinx.cmd.build import main

Path(sys.argv[1]).write_text(json.dumps({
    item.metadata["Name"].lower(): item.version for item in metadata.distributions()
}, indent=2) + "\n", encoding="utf-8")
sys.exit(main(sys.argv[2:]))
"""


TOOL_CHECK = r"""
from pathlib import Path
import subprocess
import sys

version = subprocess.run([sys.argv[2], sys.argv[3]], check=True, capture_output=True)
Path(sys.argv[1]).write_bytes(version.stdout + version.stderr)
sys.exit(subprocess.run([sys.argv[2], *sys.argv[4:]], check=False).returncode)
"""


def _pytest_command(python, attempt, root, *, allow_git, adversarial=False):
    target = root / (ADVERSARIAL_PATH if adversarial else "python-backend/tests")
    command = [
        python,
        "-B",
        "-X",
        "utf8",
    ]
    if adversarial:
        command.extend(["-m", "pytest"])
    else:
        command.extend(["-c", PYTHON_IDENTITY, root, attempt])
    command.extend(
        [
            "-q",
            "-rs",
            "-c",
            root / "pyproject.toml",
            target,
            "-o",
            "junit_family=xunit1",
            "--junitxml",
            attempt / "junit.xml",
            "--basetemp",
            attempt / "pytest-tmp",
            "-p",
            "no:cacheprovider",
        ]
    )
    if not allow_git and not adversarial:
        command.append("--qualification-no-git")
    return command


def _node_command(gate, node, attempt, root):
    command = [node, root / "node_modules" / NODE_TOOLS[gate]]
    options = {
        "renderer-full": [
            "run",
            "--maxWorkers=2",
            "--reporter=default",
            "--reporter=junit",
            f"--outputFile.junit={attempt / 'junit.xml'}",
        ],
        "mission-renderer": [
            "run",
            "--config", root / "e2e/mission.vitest.config.ts",
            "--maxWorkers=1",
            "--reporter=default",
            "--reporter=junit",
            f"--outputFile.junit={attempt / 'junit.xml'}",
        ],
        "typescript": ["--noEmit"],
        "eslint-renderer": ["src"],
        "eslint-electron": ["electron"],
        "production-build": ["build", "--outDir", attempt / "build"],
    }
    return command + options[gate]


def _mission_renderer_command(python, node, attempt, root):
    return [python, "-B", "-X", "utf8", "-c", MISSION_RENDERER_IDENTITY,
            root, attempt, *_node_command("mission-renderer", node, attempt, root)]


def _check_vite_inputs(root):
    # Vite discovers these files before running the build/tests. Qualification
    # runs without a local environment overlay and never opens any of them.
    names = (
        ".env",
        ".env.local",
        ".env.test",
        ".env.test.local",
        ".env.production",
        ".env.production.local",
    )
    if any(os.path.lexists(root / name) for name in names):
        raise ValueError(
            "Run desktop qualification in a checkout without Vite environment files"
        )


def _node_watch_files(root, node):
    watch = [Path(node).resolve()]
    for key, descriptor in load_json(root / "package-lock.json")["packages"].items():
        if not key or not descriptor.get("version"):
            continue
        if not key.startswith("node_modules/") or ".." in Path(key).parts:
            raise ValueError(f"Unexpected package-lock path: {key}")
        metadata = root / key / "package.json"
        if metadata.is_file():
            if not metadata.resolve().is_relative_to(root / "node_modules"):
                raise ValueError(f"Package metadata escapes node_modules: {metadata}")
            watch.append(metadata)
    return tuple(watch)


def _tool_options(gate, root):
    if gate == "ruff":
        return "--version", ["check", "python-backend", "scripts", "e2e"]
    workflows = sorted(
        str(path)
        for path in (root / ".github/workflows").iterdir()
        if path.suffix in {".yml", ".yaml"}
    )
    if not workflows:
        raise ValueError("No workflow files to lint")
    return "-version", ["-no-color", "-shellcheck=", "-pyflakes=", *workflows]


def mission_fixture_environment(value=None):
    """Resolve only the explicit, non-secret test observation root."""
    value = value if value is not None else os.getenv("STINGRAY_TEST_NAS_ROOT")
    if not value:
        return {}
    path = Path(value).resolve(strict=True)
    if not path.is_dir():
        raise ValueError(f"Mission fixture root is not a directory: {path}")
    return {"STINGRAY_TEST_NAS_ROOT": str(path)}


def run_source(run, args, subset):
    """Run the selected source gates. Every command gets its own attempt."""
    selected = SOURCE_GATES[subset]
    python = resolve_executable(args.python) if subset != "desktop" else None
    node = resolve_executable(args.node) if "desktop-runtime" in selected else None
    backend_watch = (Path(python).resolve(),) if python else ()
    desktop_watch = _node_watch_files(run.root, node) if node else ()
    if node:
        _check_vite_inputs(run.root)
    results = {}
    failures = []
    config_directory = run.workdir / "source-config"
    cache_directory = run.workdir / "source-cache"
    for directory in (config_directory, cache_directory):
        for package in ("astropy", "astroquery", "lightkurve"):
            (directory / package).mkdir(parents=True, exist_ok=True)
    fixture_environment = mission_fixture_environment(getattr(args, "mission_fixture_root", None))
    python_cache = {
        **fixture_environment,
        "MPLCONFIGDIR": str(run.workdir / "source-matplotlib-cache"),
        "NUMBA_CACHE_DIR": str(run.workdir / "source-numba-cache"),
        "XDG_CONFIG_HOME": str(config_directory),
        "XDG_CACHE_HOME": str(cache_directory),
        "MPL_IGNORE_SYSTEM_FONTS": "1",
        "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
    }

    for gate in selected:
        if gate == "backend-runtime":
            attempt = run.execute(
                gate,
                lambda output: [
                    python,
                    "-B",
                    "-X",
                    "utf8",
                    "-c",
                    PYTHON_IDENTITY,
                    run.root,
                    output,
                ],
                cwd=run.workdir,
                env=python_cache,
                watch=backend_watch,
            )
        elif gate in {"backend-full", "qualification-adversarial"}:
            attempt = run.execute(
                gate,
                lambda output: _pytest_command(
                    python,
                    output,
                    run.root,
                    allow_git=args.allow_git,
                    adversarial=gate == "qualification-adversarial",
                ),
                cwd=run.workdir,
                env=python_cache,
                watch=backend_watch,
                timeout=7200 if gate == "backend-full" else 1800,
            )
        elif gate == "desktop-runtime":
            attempt = run.execute(
                gate,
                lambda output: [node, "-e", NODE_IDENTITY, output / "runtime.json"],
                watch=desktop_watch,
            )
        elif gate == "mission-renderer":
            attempt = run.execute(
                gate,
                lambda output: _mission_renderer_command(python, node, output, run.root),
                env=python_cache,
                watch=(*backend_watch, *desktop_watch),
                timeout=3600,
            )
        elif gate in NODE_TOOLS:
            attempt = run.execute(
                gate,
                lambda output: _node_command(gate, node, output, run.root),
                env=fixture_environment if gate == "renderer-full" else None,
                watch=desktop_watch,
            )
        elif gate == "sphinx-strict":
            docs_python = resolve_executable(args.docs_python or python)
            attempt = run.execute(
                gate,
                lambda output: [
                    docs_python,
                    "-B",
                    "-X",
                    "utf8",
                    "-c",
                    DOCS_BUILD,
                    output / "runtime.json",
                    "-W",
                    "-b",
                    "html",
                    run.root / "docs/source",
                    output / "html",
                ],
                watch=(Path(docs_python).resolve(),),
            )
        else:
            if gate == "ruff":
                sibling = Path(python).with_name(
                    "ruff.exe" if os.name == "nt" else "ruff"
                )
                tool = resolve_executable(
                    args.ruff or (sibling if sibling.is_file() else "ruff")
                )
            else:
                tool = resolve_executable(args.actionlint or "actionlint")
            version_flag, command = _tool_options(gate, run.root)
            attempt = run.execute(
                gate,
                lambda output: [
                    python,
                    "-B",
                    "-X",
                    "utf8",
                    "-c",
                    TOOL_CHECK,
                    output / "version.txt",
                    tool,
                    version_flag,
                    *command,
                ],
                watch=(Path(tool).resolve(),),
            )
        results[gate] = attempt
        try:
            verify_source(gate, attempt, run, allow_portable_pending=subset == "desktop")
        except (OSError, ValueError, ET.ParseError) as error:
            failures.append(f"{gate}: {error} ({attempt['attempt_dir']})")
    if failures:
        raise ValueError("Source validation failed\n" + "\n".join(failures))
    return results


def _vitest_terminal_counts(log):
    log = re.sub(r"\x1b\[[0-9;]*m", "", log)
    matches = re.findall(
        r"^\s*Tests\s+(\d+) passed(?:\s*\|\s*(\d+) skipped)?"
        r"(?:\s*\|\s*(\d+) todo)?\s+\((\d+)\)\s*$",
        log, re.M,
    )
    if len(matches) != 1:
        raise ValueError("Missing or ambiguous Vitest terminal summary")
    passed, skipped, todo, total = matches[0]
    return int(passed), int(skipped or 0) + int(todo or 0), int(total)


def _read_vitest(directory):
    """Count real Vitest JUnit cases across test files."""
    path = directory / "junit.xml"
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as error:
        raise ValueError(f"Malformed JUnit evidence: {path}") from error
    suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
    counts = dict(tests=0, passed=0, skipped=0, failures=0, errors=0)
    skips = []
    for suite in suites:
        observed = dict(tests=0, passed=0, skipped=0, failures=0, errors=0)
        for case in suite.findall("testcase"):
            observed["tests"] += 1
            terminal = [
                (element, name)
                for element, name in (
                    ("skipped", "skipped"),
                    ("failure", "failures"),
                    ("error", "errors"),
                )
                if case.find(element) is not None
            ]
            if len(terminal) > 1:
                raise ValueError("Ambiguous JUnit case status")
            element, name = terminal[0] if terminal else (None, "passed")
            observed[name] += 1
            if element == "skipped":
                skips.append(
                    {
                        "classname": case.attrib["classname"],
                        "name": case.attrib["name"],
                        "message": case.find(element).get("message", ""),
                    }
                )
        for key in ("tests", "skipped", "failures", "errors"):
            if observed[key] != int(suite.get(key, 0)):
                raise ValueError(f"JUnit {key} differs from test-case records")
        for key in counts:
            counts[key] += observed[key]
    if not counts["passed"] or counts["failures"] or counts["errors"]:
        raise ValueError(f"JUnit tests did not pass: {counts}")
    for key in ("tests", "failures", "errors"):
        if int(root.attrib[key]) != counts[key]:
            raise ValueError(f"Vitest aggregate JUnit {key} differs from suite records")
    log = (directory / "command.log").read_text(encoding="utf-8", errors="replace")
    if _vitest_terminal_counts(log) != (counts["passed"], counts["skipped"], counts["tests"]):
        raise ValueError("Vitest terminal summary and completed JUnit cases differ")
    counts["skip_cases"] = sorted(
        skips, key=lambda skip: (skip["classname"], skip["name"])
    )
    return counts


def _renderer_pending_evidence(root):
    records = load_json(root / "scripts/renderer_pending_evidence.json")
    fields = {"classname", "name", "message", "reason"}
    if not isinstance(records, list) or any(
        not isinstance(record, dict) or set(record) != fields
        or any(not isinstance(value, str) for value in record.values())
        or not all(record[key] for key in ("classname", "name", "reason"))
        for record in records
    ):
        raise ValueError("Invalid pending renderer evidence registry")
    identities = [(record["classname"], record["name"]) for record in records]
    if len(identities) != len(set(identities)):
        raise ValueError("Duplicate pending renderer evidence cases")
    return sorted(records, key=lambda record: (record["classname"], record["name"]))


def _read_pytest(directory):
    try:
        report = read_pytest_junit(directory / "junit.xml")
    except ET.ParseError as error:
        raise ValueError(f"Malformed pytest evidence in {directory}") from error
    counts = report["statistics"]
    terminal = read_summary(directory / "command.log")
    if (
        not counts["passed"]
        or counts["failures"]
        or counts["errors"]
        or terminal["deselected"]
        or any(
            counts[key] != terminal[name]
            for key, name in (
                ("passed", "passed"),
                ("skipped", "skipped"),
                ("failures", "failed"),
                ("errors", "error"),
            )
        )
    ):
        raise ValueError("Pytest terminal summary and completed JUnit cases differ")
    return {**counts, "skip_cases": report["skips"], "warnings": terminal["warning"]}


def _verify_runtime(gate, attempt, directory, run):
    identity = load_json(directory / "runtime.json")
    command = attempt["command"]
    if gate == "backend-runtime":
        expected = [
            command[0],
            "-B",
            "-X",
            "utf8",
            "-c",
            PYTHON_IDENTITY,
            str(run.root),
            str(directory),
        ]
        if command != expected or command[0] != identity["executable"]:
            raise ValueError("Backend runtime probe mismatch")
        if not identity["dependencies"].get("pytest") or not identity.get("version"):
            raise ValueError("Backend runtime missing required dependencies")
    else:
        expected = [command[0], "-e", NODE_IDENTITY, str(directory / "runtime.json")]
        lock = load_json(run.root / "package-lock.json")["packages"]
        reported = identity["installed"]
        absent = identity["absent_optional"]
        locked = {
            name: item for name, item in lock.items() if name and item.get("version")
        }
        if (
            command != expected
            or Path(command[0]).resolve() != Path(identity["executable"]).resolve()
            or not identity["versions"].get("node")
            or sorted(locked) != sorted([*reported, *absent])
            or any(item != locked[name]["version"] for name, item in reported.items())
            or any(not locked[name].get("optional") for name in absent)
        ):
            raise ValueError(
                "Desktop runtime differs from the locked dependency inventory"
            )
    return identity


def verify_source(gate_id, attempt, run, *, allow_portable_pending=False):
    """Interpret sealed source-only checks without granting packaged claims."""
    if gate_id not in SOURCE_GATES["full"]:
        raise ValueError(f"Unknown source gate: {gate_id}")
    if not process_passed(attempt):
        raise ValueError(f"Unsuccessful source process: {gate_id}")
    directory = Path(attempt["attempt_dir"])
    command = attempt["command"]
    summary = {"scope": "source-only"}
    if gate_id.endswith("-runtime"):
        summary["runtime"] = _verify_runtime(gate_id, attempt, directory, run)
        return summary
    if gate_id in {"backend-full", "qualification-adversarial", "renderer-full", "mission-renderer"}:
        counts = (
            _read_vitest(directory)
            if gate_id in {"renderer-full", "mission-renderer"}
            else _read_pytest(directory)
        )
        if gate_id == "backend-full":
            runtime_attempt = run.latest("backend-runtime")
            if not runtime_attempt:
                raise ValueError("No backend runtime probe")
            runtime = verify_source("backend-runtime", runtime_attempt, run)["runtime"]
            if (
                command[0] != runtime["executable"]
                or runtime_attempt["inputs_before"] != attempt["inputs_before"]
                or any(
                    load_json(directory / name) != runtime
                    for name in ("runtime.json", "runtime-after.json")
                )
            ):
                raise ValueError(
                    "Backend tests ran with a different scientific runtime"
                )
            allow_git = "--qualification-no-git" not in command
            skip_cases = expected_skips(runtime, allow_git=allow_git)
            missing_evidence = pending_evidence_skips(runtime)
            if missing_evidence:
                raise ValueError(f"Required mission or optional-reader evidence is unavailable: {missing_evidence}")
            expected = _pytest_command(
                command[0], directory, run.root, allow_git=allow_git
            )
        elif gate_id == "qualification-adversarial":
            skip_cases = []
            expected = _pytest_command(
                command[0], directory, run.root, allow_git=False, adversarial=True
            )
        elif gate_id == "mission-renderer":
            backend_attempt = run.latest("backend-runtime")
            desktop_attempt = run.latest("desktop-runtime")
            if not backend_attempt or not desktop_attempt:
                raise ValueError("Missing scientific or desktop runtime probe")
            runtime = verify_source("backend-runtime", backend_attempt, run)["runtime"]
            verify_source("desktop-runtime", desktop_attempt, run)
            if (
                any(load_json(directory / name) != runtime
                    for name in ("runtime.json", "runtime-after.json"))
                or {**backend_attempt["inputs_before"], **desktop_attempt["inputs_before"]}
                != attempt["inputs_before"]
            ):
                raise ValueError("Mission renderer tests ran with different runtimes")
            skip_cases = []
            expected = _mission_renderer_command(
                runtime["executable"], desktop_attempt["command"][0], directory, run.root
            )
        else:
            pending = _renderer_pending_evidence(run.root)
            if pending and not allow_portable_pending:
                raise ValueError(f"Required native renderer evidence is pending: {pending}")
            skip_cases = [
                {key: record[key] for key in ("classname", "name", "message")}
                for record in pending
            ]
            summary["pending_evidence"] = pending
            summary["release_qualified"] = False
            expected = _node_command(gate_id, command[0], directory, run.root)
        if command != list(map(os.fspath, expected)):
            raise ValueError(f"Unexpected {gate_id} test selection or options")
        if counts["skip_cases"] != skip_cases:
            raise ValueError(
                f"Unexpected {gate_id} skip cases: observed {counts['skip_cases']}"
            )
        summary.update(counts)
        summary["coverage"] = (
            "qualification tooling"
            if gate_id == "qualification-adversarial"
            else "full measured mission renderer" if gate_id == "mission-renderer" else "full"
        )
    if gate_id in NODE_TOOLS and gate_id != "mission-renderer":
        expected = _node_command(gate_id, command[0], directory, run.root)
        runtime_attempt = run.latest("desktop-runtime")
        if (
            command != list(map(os.fspath, expected))
            or not runtime_attempt
            or runtime_attempt["command"][0] != command[0]
            or runtime_attempt["inputs_before"] != attempt["inputs_before"]
        ):
            raise ValueError(f"{gate_id} is not bound to the desktop runtime")
        verify_source("desktop-runtime", runtime_attempt, run)
    if gate_id == "production-build":
        for relative in PRODUCTION_FILES:
            if not (directory / "build" / relative).is_file():
                raise ValueError(f"Missing production output: {relative}")
        summary["outputs"] = list(PRODUCTION_FILES)
    if gate_id == "sphinx-strict":
        expected = [
            command[0],
            "-B",
            "-X",
            "utf8",
            "-c",
            DOCS_BUILD,
            str(directory / "runtime.json"),
            "-W",
            "-b",
            "html",
            str(run.root / "docs/source"),
            str(directory / "html"),
        ]
        if command != expected or not (directory / "html/index.html").is_file():
            raise ValueError("Missing strict Sphinx build evidence")
        summary["versions"] = load_json(directory / "runtime.json")
        if not summary["versions"].get("sphinx"):
            raise ValueError("Sphinx version missing")
    if gate_id in {"ruff", "workflow-lint"}:
        if len(command) < 9:
            raise ValueError(f"Missing {gate_id} command")
        tool = command[7]
        version_flag, options = _tool_options(gate_id, run.root)
        expected = [
            command[0],
            "-B",
            "-X",
            "utf8",
            "-c",
            TOOL_CHECK,
            str(directory / "version.txt"),
            tool,
            version_flag,
            *options,
        ]
        version = (directory / "version.txt").read_text(encoding="utf-8").strip()
        reported_version = version.splitlines()[0] if version else ""
        pattern = r"ruff \d+\.\d+\.\d+.*" if gate_id == "ruff" else r"v?\d+\.\d+\.\d+.*"
        if (
            command != expected
            or str(Path(tool).resolve()) not in attempt["inputs_before"]
            or not re.fullmatch(pattern, reported_version)
        ):
            raise ValueError(f"Tool binding or version missing for {gate_id}")
        summary["version"] = reported_version
    return summary
