"""Execute and collect the real macOS desktop workflows and separate startup smoke."""

import ctypes
from datetime import datetime
import errno
import json
import os
import platform
import sys
from pathlib import Path, PureWindowsPath

from qualification_evidence import (
    load_json, path_identity, process_passed, sha256_file, windows_process_architecture,
)


PLAYWRIGHT_VERSION = "1.65.1"
WINDOWS_PULSAR_SOURCE_SHA256 = "16bb367ef24254782b87a1995da1d217be49ad0726f29d54d411467f9948c80a"
WORKFLOWS = {
    "core": "packaged", "modeling": "modeling", "posterior": "posterior",
    "assessment": "assessment", "simulator": "simulator", "pulsar": "pulsar",
}
FRESH_WORKFLOWS = ("assessment", "simulator", "pulsar")
# These wrappers intentionally run measured source or frozen backend checks;
# their named native desktop controls are still incomplete. The frozen gate
# independently runs each actual checker, so never repeat it as a native gate.
NATIVE_REPORT_SOURCES = {
    "core": {
        "harness_source_sha256": "packaged-workflow.mjs",
        "core_driver_sha256": "core-native-workflow.mjs",
        "reader_source_sha256": "verify_core_exports.py",
    },
    "modeling": {
        "harness_source_sha256": "native-modeling-workflow.mjs",
        "reader_source_sha256": "check_modeling_exports.py",
    },
    "posterior": {
        "harness_source_sha256": "native-posterior-workflow.mjs",
        "reader_source_sha256": "check_posterior_exports.py",
    },
    "assessment": {
        "harness_source_sha256": "assessment-workflow.mjs",
        "native_driver_sha256": "assessment-native-workflow.mjs",
        "reader_source_sha256": "check_assessment_exports.py",
    },
    "simulator": {
        "harness_source_sha256": "simulator-workflow.mjs",
        "reader_source_sha256": "check_simulator_exports.py",
    },
    "pulsar": {
        "harness_source_sha256": "pulsar-workflow.mjs",
        "reader_source_sha256": "verify_pulsar_exports.py",
        "fixture_generator_sha256": "create_pulsar_fixture.py",
    },
}
PENDING_NATIVE_WORKFLOWS = set(WORKFLOWS) - set(NATIVE_REPORT_SOURCES)
NATIVE_GATES = tuple(f"native-{name}" for name in WORKFLOWS) + tuple(
    f"native-{name}-fresh" for name in FRESH_WORKFLOWS
)
REQUIRED_CHECKS = {
    "core": (
        "frozen multiprocessing completes a real dynamical spectrum and renders it",
        "a late diagnostic from the frozen backend cannot attach to a replacement spectrum",
        "cancelling a real frozen background job stops its child process",
        "packaged Save and Save As preserve an existing project byte-for-byte",
        "packaged reload, restart and save-picker cancellation preserve unsaved work",
        "reopened dynamical export retains every scientific cell beyond the bounded display projection",
    ),
    "modeling": (
        "a real frozen constant-noise fit matches the independent mean-power MLE",
        "cancelling an actual frozen fit worker preserves the previous successful fit",
        "restart and reopen preserve exact fit IDs, arrays, parameters, warnings and unsent drafts without recalculation",
        "reopened ECSV, JSON and FITS fit exports pass independent numeric, identity, model and Gamma-likelihood readback",
    ),
    "posterior": (
        "frozen MCMC renders posterior traces, marginals, predictive bands and qualified diagnostics",
        "cancelling a real frozen sampler stops the worker and preserves the prior posterior",
        "clean restart and read-only reopen preserve exact posterior views, source IDs and a separate unsent prior draft without recalculation",
        "reopened ECSV, JSON and FITS exports preserve full chains and metadata with independent posterior and Gamma-density checks",
    ),
    "assessment": (
        "native Model Comparison menu runs a frozen assessment and renders both posterior-predictive distributions",
        "cancelling a real frozen assessment worker preserves the completed calibration",
        "clean restart and native reopen preserve exact assessment views and drafts without recalculation",
        "reopened ECSV, JSON and FITS preserve all trial statistics, fitted parameters and metadata with independent Gamma checks",
    ),
    "simulator": (
        "a real frozen recovery worker retains 544 disjoint calibration, held-out null and injected trials beyond the bounded display",
        "cancelling an actual frozen recovery worker leaves the completed experiment intact without publishing partial results",
        "clean restart and native reopen restore exact full-product views and distinct drafts without scientific recomputation",
        "reopened ECSV, JSON and FITS preserve all observation bins, event times and full recovery trajectories with independent stochastic and FFT checks",
    ),
    "pulsar": (
        "a real background worker completes an epoch-folding frequency search",
        "the native Phaseogram menu and folded-profile handoff share one source and timing solution while preserving the observing gap",
        "cancelling an actual running search preserves the completed search and publishes no partial product",
        "clean backend restart and native reopen restore exact read-only results and drafts without scientific recomputation",
        "independent ECSV, JSON and FITS readers verify complete search statistics, phase counts and exposure matrices against original photon times",
    ),
    "assessment-fresh": ("the read-only restored assessment renders comparison and both calibration distributions",),
    "simulator-fresh": ("read-only restored observations and recovery render their full scientific plots with no active jobs",),
    "pulsar-fresh": ("read-only restored search, pulse profile and phaseogram render with no active jobs",),
}
EXPORT_GROUPS = {
    "modeling": ("exports",), "posterior": ("exports",), "assessment": ("exports",),
    "simulator": ("observationExports", "recoveryExports"),
    "pulsar": ("productExports.search", "productExports.fold", "productExports.phaseogram"),
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def native_macos_architecture():
    """Return the native Mac architecture; a translated process cannot qualify it."""
    machine = platform.machine()
    require(
        platform.system() == "Darwin" and machine in {"arm64", "x86_64"},
        "Qualification requires a native macOS host",
    )
    # Apple's host ABI query distinguishes a real Intel process from Rosetta.
    # The variable is absent on older native Intel macOS versions.
    translated = ctypes.c_int()
    size = ctypes.c_size_t(ctypes.sizeof(translated))
    libc = ctypes.CDLL(None, use_errno=True)
    status = libc.sysctlbyname(
        b"sysctl.proc_translated", ctypes.byref(translated), ctypes.byref(size), None, 0
    )
    if status != 0:
        require(
            ctypes.get_errno() == errno.ENOENT,
            "Unable to determine Rosetta translation status",
        )
    else:
        require(
            size.value == ctypes.sizeof(translated) and translated.value == 0,
            "Rosetta translation cannot qualify native macOS hardware",
        )
    return machine


def native_layout_architecture(layout):
    if layout == "macos":
        return native_macos_architecture()
    from build_backend import runtime_architecture

    if layout == "windows":
        require(sys.platform == "win32", "Windows qualification requires an actual Windows host")
        machine, native = windows_process_architecture(os.getpid())
        architecture = {0x8664: "AMD64", 0xAA64: "ARM64"}.get(native)
        require(machine == 0 and architecture is not None and runtime_architecture() == architecture,
                "Windows qualification requires an untranslated native 64-bit interpreter")
        return architecture
    raise ValueError(f"Unsupported native qualification layout: {layout}")


def fail_if_unavailable(tools_dir, *, layout="macos"):
    native_layout_architecture(layout)
    require(tools_dir is not None, "Native acceptance requires --tools-dir with Playwright")
    for path in playwright_paths(tools_dir):
        package = path / "package.json"
        require(package.is_file(), f"Missing Playwright runtime {package}")
        require(load_json(package).get("version") == PLAYWRIGHT_VERSION,
                f"Use the pinned Playwright {PLAYWRIGHT_VERSION}: {package}")


def playwright_paths(tools_dir):
    return tuple(Path(tools_dir) / "node_modules" / item for item in ("playwright", "playwright-core"))


def app_files(app, *, layout="macos"):
    if layout == "windows":
        resources = app / "resources"
        executable = app / "Stingray Explorer.exe"
        backend = resources / "python-backend/stingray-backend.exe"
        asar = resources / "app.asar"
        paths = (asar, executable, backend, backend.with_name("build-receipt.json"))
        require(all(path.is_file() and path.resolve(strict=True) == path and not path.is_symlink() for path in paths),
                f"Invalid actual {layout} package layout")
        return paths
    require(layout == "macos", "Unknown native application layout")
    asar = app / "Contents/Resources/app.asar"
    backend = app / "Contents/Resources/python-backend/stingray-backend"
    executables = sorted((app / "Contents/MacOS").iterdir())
    require(len(executables) == 1, "Expected exactly one packaged macOS executable")
    return (asar, executables[0], backend, backend.with_name("build-receipt.json"))


def fresh_paths(name, prior):
    output = Path(prior["attempt_dir"]) / "workflow"
    return (
        output / f"{name}-workspace-copy.srproj",
        output / f"expected-{name}-summary.json",
        output / f"expected-{name}-draft{'s' if name != 'assessment' else ''}.json",
    )


def flag(command, name):
    require(isinstance(command, list) and command.count(name) == 1,
            f"Native command is missing a unique {name} option")
    index = command.index(name) + 1
    require(index < len(command) and isinstance(command[index], str), f"No value for {name}")
    return command[index]


def verify_watched(attempt, paths):
    before = attempt.get("inputs_before", {})
    after = attempt.get("inputs_after", {})
    require(before == after, "Native input changed during execution")
    for path in paths:
        require(str(path) in before and before[str(path)] == path_identity(path),
                f"Missing or stale native input binding for {path}")


def windows_helper_inputs(root):
    return tuple(root / "e2e" / name for name in ("native-win32-picker.mjs", "native-win32-picker.py"))


def automation_inputs(command):
    playwright = playwright_paths(Path(flag(command, "--tools-dir")))
    for path in playwright:
        require(load_json(path / "package.json").get("version") == PLAYWRIGHT_VERSION, "Unpinned Playwright runtime")
    return (*playwright, Path(command[0]).resolve(), Path(flag(command, "--python")).resolve())


def checked_report(attempt, output):
    require(process_passed(attempt), "Native automation did not exit zero with observed cleanup")
    report = load_json(output / "result.json")
    require(report.get("status") == "passed", "Native application harness failed or has no success report")
    return report


def verify_exit(attempt, output, report, app, *, worker_required, worker_marker="frozen_worker", layout="macos"):
    process_exit = report.get("process_exit", {})
    require(type(process_exit.get("code")) is int and process_exit == {
        "code": 0, "signal": None, "captured_owned_children_remaining": 0,
    }, "Native Electron process did not exit normally with all captured children gone")
    exit_receipt = load_json(output / "application-exit.json")
    require(exit_receipt == report.get("root_exit_receipt") and type(exit_receipt.get("pid")) is int
            and exit_receipt["pid"] > 0 and type(exit_receipt.get("code")) is int
            and exit_receipt["code"] == 0 and exit_receipt.get("signal", "missing") is None,
            "Electron process-exit receipt does not match the workflow report")
    require(any(item["pid"] == exit_receipt["pid"] for item in attempt["observed_children"]),
            "The qualification runner did not independently observe the reported Playwright launcher PID"
            if layout == "windows" else "The qualification runner did not independently observe the reported Electron PID")
    start = datetime.fromisoformat(attempt["started_at"]).timestamp() * 1000
    stop = datetime.fromisoformat(attempt["finished_at"]).timestamp() * 1000
    require(start <= exit_receipt.get("at_epoch_ms", 0) <= stop,
            "Electron process-exit timestamp falls outside this attempt")
    lifecycle_path = output / "application-lifecycle.jsonl"
    markers = [json.loads(line) for line in lifecycle_path.read_text(encoding="utf-8").splitlines()]
    require(markers == report.get("lifecycle_markers"), "Native lifecycle report differs from its event log")
    final_times = []
    for event in ("will-quit", "quit"):
        times = [item.get("at_epoch_ms", 0) for item in markers if item.get("event") == event and item.get("windows") == 0]
        require(len(times) == 1, f"Missing unambiguous native {event} with zero windows")
        final_times.extend(times)
    require(start <= final_times[0] <= final_times[1] <= exit_receipt["at_epoch_ms"],
            "Native lifecycle times do not match the observed exit sequence")
    for dialog in report.get("javascript_dialogs", []):
        require(dialog.get("type") == "beforeunload" and dialog.get("quit_requested") is True
                and dialog.get("disposition") in {"accepted", "obsolete_after_public_quit", "closed_before_acknowledgement"},
                "Unexpected browser dialog or unresolved quit race")
    inventory = load_json(output / "application-processes.json")
    require(inventory == report.get("process_inventory") and inventory.get("root") == exit_receipt
            and inventory.get("remaining") == [], "Native process inventory is inconsistent or lists live children")
    children = inventory.get("captured")
    require(isinstance(children, list) and children, "No native process descendants were captured")
    require(all(type(child.get("pid")) is int and child["pid"] > 0 and
                type(child.get("created")) in (int, float) and 0 < child["created"] * 1000 <= exit_receipt["at_epoch_ms"]
                and ".." not in Path(child.get("executable", "")).parts for child in children),
            "Native descendant inventory includes invalid identities or an executable outside the App")
    verified_ancestors = {}
    if layout == "windows":
        application_exit = load_json(output / "windows-application-exit.json")
        require(application_exit == report.get("windows_application_exit")
                and type(application_exit.get("code")) is int and application_exit["code"] == 0
                and application_exit.get("signal", "missing") is None
                and type(application_exit.get("at_epoch_ms")) is int
                and final_times[1] <= application_exit["at_epoch_ms"] <= stop,
                "Actual native Electron exit does not match the workflow or normal lifecycle")
        verified_ancestors = verify_windows_processes(attempt, report, app, exit_receipt, application_exit, children,
                                                       worker_required=worker_required, worker_marker=worker_marker)
    for child in children:
        executable = Path(child.get("executable", ""))
        ancestor_path = verified_ancestors.get((child["pid"], child["created"]))
        require(executable == ancestor_path if ancestor_path is not None else executable.is_relative_to(app),
                "Native descendant inventory includes an executable outside the App or verified native process ancestry or console host"
                if layout == "windows" else "Native descendant inventory includes invalid identities or an executable outside the App")
    observed = {(item["pid"], item["created"]) for item in attempt["observed_children"]}
    backend = app_files(app, layout=layout)[2]
    def bundled(child):
        return (Path(child["executable"]) == backend if layout == "windows"
                else child["executable"] == str(backend))
    require(any(bundled(child) and (child["pid"], child["created"]) in observed for child in children),
            "The qualification runner did not observe the actual bundled backend")
    if worker_required:
        require(any(child.get(worker_marker) is True and bundled(child)
                    and (child["pid"], child["created"]) in observed for child in children),
                "No actual frozen scientific worker was independently observed")
    summary = {"pid": exit_receipt["pid"], "code": 0, "signal": None, "captured_children": len(children),
               "captured_owned_children_remaining": 0}
    if layout == "windows":
        summary.update(launcher_pid=exit_receipt["pid"], application_pid=application_exit["pid"],
                       windows_application_exit=application_exit)
    return summary


def windows_process_identity(row):
    require(isinstance(row, dict) and type(row.get("pid")) is int and row["pid"] > 0
            and type(row.get("created")) in (int, float) and row["created"] > 0
            and isinstance(row.get("executable"), str) and PureWindowsPath(row["executable"]).is_absolute()
            and ".." not in PureWindowsPath(row["executable"]).parts,
            "Invalid actual Windows process identity")
    return row["pid"], row["created"]


def verify_windows_application_binding(row, observed, captured, exit_receipt, application_exit, native_machine):
    """Bind the actual Electron process and every launcher edge to the independent census."""
    identity = windows_process_identity(row)
    require(windows_process_identity(application_exit) == identity
            and PureWindowsPath(application_exit["executable"]) == PureWindowsPath(row["executable"])
            and type(application_exit.get("process_machine")) is int and application_exit["process_machine"] == 0
            and type(application_exit.get("native_machine")) is int and application_exit["native_machine"] == native_machine
            and identity[1] * 1000 <= application_exit["at_epoch_ms"],
            "Actual Electron native exit identity differs from independently observed application")
    launcher = row.get("launcher")
    launcher_identity = windows_process_identity(launcher)
    require(launcher_identity[0] == exit_receipt["pid"]
            and launcher_identity[1] * 1000 <= exit_receipt["at_epoch_ms"],
            "The original Playwright launcher does not match its independently bound exit PID")
    ancestry = row.get("ancestry")
    require(isinstance(ancestry, list), "Missing actual Electron launcher ancestry")
    if launcher_identity == identity:
        require(not ancestry and PureWindowsPath(launcher["executable"]) == PureWindowsPath(row["executable"]),
                "Direct Electron launch has a different launcher or unexpected ancestor")
        return {}
    child = captured.get(identity, {})
    require(PureWindowsPath(child.get("executable", "")) == PureWindowsPath(row["executable"]),
            "Actual Electron was not captured as an owned descendant of the distinct launcher")
    require(ancestry and ancestry[-1] == launcher,
            "Actual Electron ancestry does not end at its Playwright launcher")
    seen = {identity[0]}
    verified_ancestors = {}
    for ancestor in ancestry:
        ancestor_identity = windows_process_identity(ancestor)
        actual = observed.get(ancestor_identity, {})
        require(ancestor_identity[0] not in seen and ancestor_identity[1] <= identity[1]
                and PureWindowsPath(actual.get("executable", "")) == PureWindowsPath(ancestor["executable"])
                and type(actual.get("process_machine")) is int and actual["process_machine"] == 0
                and type(actual.get("native_machine")) is int and actual["native_machine"] == native_machine
                and type(observed[identity].get("parent_pid")) is int
                and observed[identity]["parent_pid"] == ancestor_identity[0],
                "Electron launcher ancestry differs from the independently observed native process tree")
        seen.add(ancestor_identity[0])
        verified_ancestors[ancestor_identity] = PureWindowsPath(actual["executable"])
        identity = ancestor_identity
    return verified_ancestors


def windows_application_binding(report, row):
    """Reconcile the two actual native report layouts without substituting identities."""
    if "windows_application_identity" not in report:
        return row
    binding = report["windows_application_identity"]
    core = ("pid", "created", "executable", "process_machine", "native_machine")
    require(isinstance(binding, dict) and set(binding) == {*core, "launcher", "ancestry"}
            and all(key in row and type(binding[key]) is type(row[key]) and binding[key] == row[key]
                    for key in core),
            "Separate Windows application identity differs from its native process receipt")
    if "launcher" in row or "ancestry" in row:
        require(all(key in row and row[key] == binding[key] for key in ("launcher", "ancestry")),
                "Windows application receipt contains conflicting launcher ancestry")
    return binding


def native_windows_console_host():
    """Resolve Windows' own native console host from the OS system directory."""
    require(sys.platform == "win32", "Console host identity requires an actual Windows host")
    system_directory = ctypes.create_unicode_buffer(32768)
    get_system_directory = ctypes.WinDLL("kernel32", use_last_error=True).GetSystemDirectoryW
    get_system_directory.argtypes = [ctypes.POINTER(ctypes.c_wchar), ctypes.c_uint]
    get_system_directory.restype = ctypes.c_uint
    size = get_system_directory(system_directory, len(system_directory))
    require(0 < size < len(system_directory), "Could not resolve the native Windows system directory")
    directory = Path(system_directory.value)
    path = directory / "conhost.exe"
    require(directory.is_absolute() and ".." not in directory.parts
            and directory.resolve(strict=True) == directory and path.is_file()
            and path.resolve(strict=True) == path and not path.is_symlink(),
            "Invalid actual Windows system console host path")
    return PureWindowsPath(path)


def verify_windows_console_hosts(attempt, report, children, observed, captured, application_exit, backend,
                                 console_host, native_machine, worker_marker):
    """Bind captured OS console hosts only to a verified direct bundled backend parent."""
    approved = {}
    app_identity = windows_process_identity(application_exit)
    app_created = app_identity[1]
    backends = [row for row in report["windows_native_processes"] if row["role"] == "backend"]
    for child in children:
        if PureWindowsPath(child["executable"]) != console_host:
            continue
        identity = windows_process_identity(child)
        actual = observed.get(identity, {})
        parent_pid = actual.get("parent_pid")
        parents = [row for row in backends if row["pid"] == parent_pid]
        require(process_passed(attempt) and report["process_inventory"]["captured"] == children
                and report["process_inventory"]["remaining"] == []
                and type(application_exit.get("code")) is int and application_exit["code"] == 0
                and child.get(worker_marker) is False and len(parents) == 1
                and type(parent_pid) is int and parent_pid > 0
                and sum(key[0] == parent_pid for key in observed) == 1
                and sum(key[0] == app_identity[0] for key in observed) == 1
                and PureWindowsPath(actual.get("executable", "")) == console_host
                and type(actual.get("process_machine")) is int and actual["process_machine"] == 0
                and type(actual.get("native_machine")) is int and actual["native_machine"] == native_machine,
                "OS console host lacks a unique independently observed native bundled-backend parent or clean exit")
        parent_identity = windows_process_identity(parents[0])
        parent = observed.get(parent_identity, {})
        parent_child = captured.get(parent_identity, {})
        require(len({identity[0], parent_pid, app_identity[0]}) == 3
                and app_created <= parent_identity[1] <= identity[1]
                and identity[1] * 1000 <= application_exit["at_epoch_ms"]
                and PureWindowsPath(parents[0]["executable"]) == backend
                and PureWindowsPath(parent_child.get("executable", "")) == backend
                and PureWindowsPath(parent.get("executable", "")) == backend
                and parent_child.get(worker_marker) is False
                and type(parent.get("parent_pid")) is int and parent["parent_pid"] == app_identity[0]
                and type(parent.get("process_machine")) is int and parent["process_machine"] == 0
                and type(parent.get("native_machine")) is int and parent["native_machine"] == native_machine,
                "OS console host does not belong to the independently observed Electron/backend process tree")
        approved[identity] = console_host
    return approved


def verify_windows_processes(attempt, report, app, exit_receipt, application_exit, children, *, worker_required, worker_marker):
    _, application, backend, _ = app_files(app, layout="windows")
    native_machine = {"ARM64": 0xAA64, "AMD64": 0x8664}[native_layout_architecture("windows")]
    console_host = native_windows_console_host()
    return verify_windows_process_records(attempt, report, PureWindowsPath(application), PureWindowsPath(backend),
                                          console_host, native_machine, exit_receipt, application_exit, children,
                                          worker_required=worker_required, worker_marker=worker_marker)


def verify_windows_process_records(attempt, report, application, backend, console_host, native_machine,
                                   exit_receipt, application_exit, children, *, worker_required, worker_marker):
    records = report.get("windows_native_processes")
    require(isinstance(records, list) and records, "Missing actual Win32 native process receipts")
    observed = {(row["pid"], row["created"]): row for row in attempt["observed_children"]}
    captured = {(row["pid"], row["created"]): row for row in children}
    identities = set()
    roles = []
    verified_ancestors = {}
    for row in records:
        role = row.get("role")
        identity = (row.get("pid"), row.get("created"))
        require(role in {"application", "backend", "worker"}
                and type(identity[0]) is int and identity[0] > 0
                and type(identity[1]) in (int, float) and identity[1] > 0
                and identity not in identities,
                "Invalid or repeated native Win32 process identity")
        identities.add(identity)
        roles.append(role)
        actual = observed.get(identity, {})
        expected = application if role == "application" else backend
        require(type(row.get("process_machine")) is int and type(row.get("native_machine")) is int
                and row.get("process_machine") == actual.get("process_machine") == 0
                and row.get("native_machine") == actual.get("native_machine") == native_machine
                and PureWindowsPath(row.get("executable", "")) == PureWindowsPath(actual.get("executable", "")) == expected,
                "Win32 process receipt differs from independent native ABI/path observation")
        if role == "application":
            verified_ancestors = verify_windows_application_binding(windows_application_binding(report, row), observed,
                                                                    captured, exit_receipt, application_exit, native_machine)
        else:
            child = captured.get(identity, {})
            require(PureWindowsPath(child.get("executable", "")) == backend
                    and (role != "worker" or child.get(worker_marker) is True),
                    "Win32 backend or scientific worker receipt differs from captured descendants")
    require(roles.count("application") == 1 and "backend" in roles
            and (not worker_required or "worker" in roles),
            "Incomplete actual Windows root/backend/scientific worker receipts")
    approved_hosts = verify_windows_console_hosts(attempt, report, children, observed, captured, application_exit,
                                                 backend, console_host, native_machine, worker_marker)
    require(not (verified_ancestors.keys() & approved_hosts.keys()), "Ambiguous native process ancestry")
    return {**verified_ancestors, **approved_hosts}


def verify_windows_pickers(report, root, *, family):
    require(report.get("windows_picker_sources") == {
        path.name: sha256_file(path) for path in windows_helper_inputs(root)
    }, "Native Windows picker helper identity changed")
    records = report.get("windows_native_pickers")
    require(isinstance(records, list) and records, "Missing actual owned Win32 file picker receipts")
    application = next(row for row in report["windows_native_processes"] if row["role"] == "application")
    for row in records:
        action = row.get("action")
        path = row.get("path")
        require(type(row.get("dialog_hwnd")) is int and row["dialog_hwnd"] > 0
                and type(row.get("owner_hwnd")) is int and row["owner_hwnd"] > 0
                and row["dialog_hwnd"] != row["owner_hwnd"]
                and (row.get("pid"), row.get("created")) == (application["pid"], application["created"])
                and type(row.get("session")) is int and row["session"] > 0
                and row.get("class") == "#32770" and isinstance(row.get("title"), str) and row["title"].strip()
                and row.get("closed") is True and (
                    (action == "cancel" and path is None) or
                    (action == "select" and isinstance(path, str) and Path(path).is_absolute()
                     and ".." not in Path(path).parts)
                ), "Invalid or unresolved actual native Windows picker receipt")
    if family == "core":
        require(any(row["action"] == "cancel" for row in records), "Native Windows save-picker cancellation is missing")


def verify_isolation(shell, isolation, output, app, *, layout="macos"):
    asar, executable, *_ = app_files(app, layout=layout)
    machine = platform.machine() if layout == "macos" else native_layout_architecture(layout)
    expected_architecture = {"aarch64": "arm64", "x86_64": "x64", "ARM64": "arm64", "AMD64": "x64"}.get(machine, machine)
    require(shell.get("isPackaged") is True and shell.get("architecture") == expected_architecture
            and shell.get("appPath") == str(asar) and shell.get("executable") == str(executable),
            "Runtime renderer/executable identity does not match the expected native App")
    cwd = output / ("working-directory" if "profile" in isolation else "isolated-working-directory")
    path = output / "empty-tool-path"
    profile = output / "chromium-profile"
    require(isolation.get("cwd") == str(cwd) and shell.get("cwd") == str(cwd)
            and isolation.get("path") == str(path) and path.is_dir() and not any(path.iterdir()),
            "Native application working directory or executable path is not isolated")
    for key in ("userData", "sessionData"):
        require(Path(shell.get(key, "")).is_relative_to(profile), f"Native profile is not isolated: {key}")
    require(isolation.get("user_data", isolation.get("profile")) == str(profile), "Native profile evidence is inconsistent")


def verify_product(path, output, extension=None):
    require(isinstance(path, str), "Missing native project or full export path")
    actual = Path(path)
    require(actual.is_relative_to(output) and actual.resolve() == actual and actual.is_file() and actual.stat().st_size
            and (extension is None or actual.suffix == extension), f"Missing or invalid native artifact: {path}")
    return actual


def verify_core_readback(report, readback, source_sha, averaged_sha, dynamical_sha):
    require(
        readback.get("status") == "passed" and report.get("independent_readback") == readback
        and readback["observation"]["input_sha256"] == source_sha
        and report["settings"]["sourceDigest"] == source_sha,
        "Independent core reader did not bind the measured source and full exports",
    )
    dynamical = readback["dynamical"]
    full_frequencies, segments = dynamical["full_shape"]
    require(
        full_frequencies > 512 and dynamical["rendered_shape"] == [512, segments]
        and dynamical["exported_cells"] == full_frequencies * segments
        and dynamical["file_sha256"] == dynamical_sha,
        "Independent core reader did not retain the full native dynamical grid",
    )
    averaged = readback["averaged"]
    require(averaged["frequencies"] > 0 and averaged["segments"] > 0
            and averaged["file_sha256"] == averaged_sha,
            "Independent core reader did not bind the averaged scientific export")
    checks = {check["name"]: check for check in report["checks"]}
    require(
        checks[REQUIRED_CHECKS["core"][0]]["result_id"] == dynamical["result_id"]
        and checks[REQUIRED_CHECKS["core"][2]]["retained_result_id"] == dynamical["result_id"]
        and checks[REQUIRED_CHECKS["core"][1]]["replacement"] == averaged["result_id"],
        "Independent core readback did not match the retained native scientific identities",
    )


def verify_modeling_readback(readback):
    copies = readback["exports"]
    require(
        readback.get("status") == "passed" and len(copies) == 3
        and {row["format"] for row in copies} == {"ecsv", "json", "fits"}
        and len({row["rows"] for row in copies}) == 1
        and len({row["result_id"] for row in copies}) == 1
        and len({row["parent_result_id"] for row in copies}) == 1
        and all(row["rows"] > 0 and row["numeric_columns_exact"] is True
                and row["metadata_exact"] is True
                and row["independent_model_and_gamma_likelihood"] is True for row in copies),
        "Independent Modeling reader did not verify every reopened full-format fit export",
    )


def verify_posterior_readback(readback):
    draws = readback["retained_draws"]
    require(
        readback.get("status") == "passed" and draws == 80_000
        and readback["retained_steps"] * readback["walkers"] == draws
        and readback["physical_density_rows_checked"] == draws
        and readback["predictive_noise_distinguished"] is True,
        "Independent Posterior reader did not verify every retained draw and predictive noise",
    )
    copies = readback["exports"]
    require(
        len(copies) == 3 and {row["format"] for row in copies} == {"ecsv", "json", "fits"}
        and all(row["rows"] == draws and row["full_numeric_columns_exact"] is True
                and row["complete_metadata_exact"] is True for row in copies),
        "Independent Posterior reader did not verify every reopened full-format chain export",
    )


def verify_assessment_readback(report):
    readback = next(
        check for check in report["checks"] if check["name"] == REQUIRED_CHECKS["assessment"][-1]
    )
    trials = readback["trials"]
    require(
        readback.get("status") == "passed" and trials == 640 and readback["failed_trials"] == 0
        and all(readback[name] == trials for name in (
            "successful_trials", "gamma_replay_rows_checked", "physical_density_rows_checked",
            "parent_posterior_draws_checked",
        )) and readback["analytic_null_mle_rows_checked"] == trials + 1,
        "Independent Assessment reader did not verify every successful measured trial",
    )
    copies = readback["exports"]
    require(
        len(copies) == 3 and {row["format"] for row in copies} == {"ecsv", "json", "fits"}
        and all(row["rows"] == trials and row["full_numeric_columns_exact"] is True
                and row["complete_metadata_exact"] is True for row in copies),
        "Independent Assessment reader did not verify every reopened full-format export",
    )


def verify_exports(name, report, output, root):
    artifacts = report.get("artifacts", {})
    projects = [verify_product(artifacts.get(key), output, ".srproj") for key in ("project", "projectCopy")]
    require(len(set(projects)) == 2, "Save and Save As must produce distinct projects")
    if name == "core":
        averaged = verify_product(artifacts.get("exported"), output, ".ecsv")
        dynamical = verify_product(artifacts.get("exportedDynamic"), output, ".ecsv")
        readback = load_json(verify_product(str(output / "independent-core-readback.json"), output, ".json"))
        verify_core_readback(
            report, readback, sha256_file(root / "files/data/xte_gx_test.evt.gz"),
            sha256_file(averaged), sha256_file(dynamical),
        )
        protected = verify_product(artifacts.get("protectedProject"), output, ".srproj")
        projects.append(protected)
        require(len(set(projects)) == 3, "Core protected Save must create a distinct project")
        receipts = report["save_receipts"]
        require(len(receipts) == 3 and {row["path"] for row in receipts} == {str(path) for path in projects},
                "Core native save receipts do not identify all three verified projects")
        for row in receipts:
            path = Path(row["path"])
            size = path.stat().st_size
            require(row["sha256"] == sha256_file(path) and row["receipt"]["bytes"] == size
                    and row.get("bytes", size) == size,
                    "Core native save receipt differs from the original project bytes")
    for group in EXPORT_GROUPS.get(name, ()):
        exports = artifacts
        for key in group.split("."):
            exports = exports.get(key, {})
        require(set(exports) == {"ecsv", "json", "fits"}, f"Missing complete export formats for {group}")
        for fmt, path in exports.items():
            verify_product(path, output, f".{fmt}")
    if name == "modeling":
        verify_modeling_readback(next(
            check for check in report["checks"] if check["name"] == REQUIRED_CHECKS["modeling"][-1]
        ))
    if name == "posterior":
        verify_posterior_readback(next(
            check for check in report["checks"] if check["name"] == REQUIRED_CHECKS["posterior"][-1]
        ))
    if name == "assessment":
        verify_assessment_readback(report)
    if name == "pulsar":
        readback_path = verify_product(artifacts.get("independentReadback"), output, ".json")
        readback = load_json(readback_path)
        verification_check = next(
            check for check in report["checks"] if check["name"] == REQUIRED_CHECKS["pulsar"][-1]
        )
        require(readback.get("status") == "passed" and readback == verification_check.get("independent_readback"),
                "Independent Pulsar reader result differs from the native workflow")
        exports = artifacts["productExports"]
        expected = {(kind, fmt) for kind, copies in exports.items() for fmt in copies}
        receipts = readback["exports"]
        observed = {(row["kind"], row["format"]) for row in receipts}
        require(expected == observed and len(receipts) == len(expected),
                "Independent Pulsar reader omitted or duplicated an export")
        for row in receipts:
            file = Path(exports[row["kind"]][row["format"]])
            require(row["receipt"] == {"path": str(file), "bytes": file.stat().st_size, "sha256": sha256_file(file)}
                    and row["full_rows"] > 0, "Independent Pulsar export receipt differs from the actual output")
    if name == "simulator":
        verification_check = next(
            check for check in report["checks"] if check["name"] == REQUIRED_CHECKS["simulator"][-1]
        )
        require(verification_check.get("baseline_json_byte_identical") is True,
                "Simulator native reader did not verify saved full-product continuity")
        continuity = verification_check["observation"]["native_event_export_continuity"]
        require(continuity["native_export_history_available"] is True
                and continuity["source_values_exact"] is True,
                "Simulator native events did not preserve source values and prior export history")
        event_receipts = verification_check["native_event_export_receipts"]
        for role, artifact_group, field in (("original", "relatedBaseline", "reference"),
                                            ("restored", "related", "restored")):
            path = verify_product(artifacts[artifact_group]["events"], output, ".json")
            require(continuity[field] == {"path": str(path), "bytes": path.stat().st_size,
                                          "sha256": sha256_file(path)},
                    "Simulator native event continuity receipt differs from the exported file")
            identity = event_receipts[role]["identity"]
            native_history = load_json(path)["metadata"]["event_export_history"]
            require(set(identity) == {"name", "result_id", "backend_session_id"}
                    and all(isinstance(value, str) and value for value in identity.values())
                    and native_history[-1] == identity
                    and identity["backend_session_id"] == continuity[f"{role}_export_session_id"],
                    "Simulator event export history differs from the live export receipt")
        first, second = (event_receipts[role] for role in ("original", "restored"))
        require(first["identity"]["name"] == second["identity"]["name"]
                and first["identity"]["result_id"] == second["identity"]["result_id"]
                and first["identity"]["backend_session_id"] != second["identity"]["backend_session_id"]
                and type(first["generation"]) is int and type(second["generation"]) is int
                and second["generation"] > first["generation"],
                "Simulator native event receipts do not identify two real backend generations")
        for product in ("observation", "recovery"):
            readback = verification_check[product]
            copies = readback["exports"]
            require(readback.get("status") == "passed" and len(copies) == 3
                    and {row["format"] for row in copies} == {"ecsv", "json", "fits"}
                    and all(row["rows"] > 0 and row["full_numeric_columns_exact"] is True
                            and row["complete_metadata_exact"] is True for row in copies),
                    f"Independent Simulator reader did not verify every reopened {product} export")


def verify_native(gate_id, attempt, run, *, application=None, fresh_inputs=None, layout="macos"):
    require(gate_id in NATIVE_GATES, f"Unknown native gate {gate_id}")
    name = gate_id.removeprefix("native-")
    family = name.removesuffix("-fresh")
    fresh = name != family
    require(fresh_inputs is None or fresh, "External project inputs require a fresh reopen gate")
    if layout != "macos":
        source = run.metadata["source"]["sha256"]
        require(application is not None and attempt.get("source_before") == attempt.get("source_after") == source,
                "Native gate source identity changed or has no explicit package binding")
    app, app_digest = application or qualification_application(run, None)
    output = Path(attempt["attempt_dir"]) / "workflow"
    report = checked_report(attempt, output)
    command = attempt.get("command")
    harness = run.root / "e2e" / f"{WORKFLOWS[family]}-workflow.mjs"
    require(isinstance(command, list) and len(command) >= 2 and command[1] == str(harness)
            and flag(command, "--app") == str(app)
            and flag(command, "--output") == str(output), "Native command does not match this workflow and App")
    suffix = f"{family}-fresh-reopen" if fresh else f"{WORKFLOWS[family]}-workflow"
    require(report.get("schema") == f"stingray-explorer.{suffix}.v1", "Native report has the wrong workflow schema")
    verify_watched(attempt, (app, *automation_inputs(command)))
    if layout == "windows":
        verify_watched(attempt, windows_helper_inputs(run.root))
    checks = report.get("checks")
    require(isinstance(checks, list) and checks and all(check.get("status") == "passed" for check in checks),
            "Missing or failed native workflow checks")
    names = [check.get("name") for check in checks]
    require(len(names) == len(set(names)) and set(REQUIRED_CHECKS[name]) <= set(names),
            f"Missing named check evidence for {gate_id}")
    verify_isolation(checks[0].get("shell", {}), report.get("isolation", {}), output, app, layout=layout)
    exit_summary = verify_exit(
        attempt, output, report, app, worker_required=not fresh,
        worker_marker="scientific_worker" if family == "pulsar" else "frozen_worker", layout=layout,
    )
    if layout == "windows":
        verify_windows_pickers(report, run.root, family=family)
    asar, executable, backend, backend_receipt = app_files(app, layout=layout)
    if family in NATIVE_REPORT_SOURCES:
        binding = {
            "manifest_sha256": app_digest, "asar_sha256": sha256_file(asar), "executable_sha256": sha256_file(executable),
        }
        if family == "pulsar":
            binding["mode"] = "packaged"
        if layout == "windows":
            for option, path in zip(("--package-executable-sha256", "--package-asar-sha256",
                                     "--package-backend-sha256"), (executable, asar, backend), strict=True):
                require(flag(command, option) == sha256_file(path), f"Native Windows argument differs: {option}")
            backend_sha = sha256_file(backend)
            if family in {"modeling", "posterior"}:
                binding.update(backend_sha256=backend_sha, backend_receipt_sha256=sha256_file(backend_receipt))
            else:
                field = "windows_backend_sha256" if family == "pulsar" else "backend_sha256"
                require(report.get(field) == backend_sha, "Windows native report used a different bundled backend")
        require(flag(command, "--app-manifest-sha256") == app_digest
                and report.get("application_binding") == binding,
                "Native harness processed the wrong App manifest or executable bytes")
        for field, filename in NATIVE_REPORT_SOURCES[family].items():
            require(report.get(field) == sha256_file(run.root / "e2e" / filename),
                    f"Native workflow source binding differs: {field}")
        if family == "core":
            require(report.get("backend_sha256") == sha256_file(backend),
                    "Core native workflow used a different bundled backend executable")
        if family == "assessment":
            require(report.get("reader_sources") == {
                "measured": sha256_file(run.root / "e2e/check_assessment_native_parent.py"),
                "trials": sha256_file(run.root / "e2e/check_assessment_exports.py"),
            }, "Measured parent and independent trial reader source bindings differ")
    elif "harness_source_sha256" in report:
        require(report["harness_source_sha256"] == sha256_file(harness), "Native harness version mismatch")
    if layout == "windows" and family == "pulsar" and not fresh:
        mission_source = Path(flag(command, "--fixture-source"))
        require(mission_source.is_absolute() and mission_source.resolve(strict=True) == mission_source
                and sha256_file(mission_source) == WINDOWS_PULSAR_SOURCE_SHA256,
                "Native Windows Pulsar source differs from the original measured FPMA observation")
        verify_watched(attempt, (mission_source,))
        provenance = report.get("fixture", {}).get("source", {})
        require(provenance.get("sha256") == WINDOWS_PULSAR_SOURCE_SHA256
                and provenance.get("mission") == "NuSTAR" and provenance.get("instrument") == "FPMA"
                and provenance.get("observation_id") == "30001023002"
                and provenance.get("archive_hdu_checksums_verified") == 7,
                "Native Windows Pulsar report did not bind the measured original mission observation")
    if fresh:
        if fresh_inputs is None:
            prior = run.latest(f"native-{family}")
            require(prior is not None, "Missing native main workflow for this fresh-profile reopen")
            fresh_inputs = fresh_paths(family, prior)
        project, summary, draft = fresh_inputs
        for option, path in zip(("--reopen-project", "--expected-summary", "--expected-draft"), (project, summary, draft)):
            require(flag(command, option) == str(path), "Fresh workflow input does not match its main workflow")
        verify_watched(attempt, (project, summary, draft))
        require(report.get("source_project_sha256") == sha256_file(project) and
                report.get("api_posts") == ["/api/projects/open"], "Fresh reopen used stale project bytes or submitted extra API POSTs")
        require("--exercise-unsaved-quit" in command and report.get("protected_quit_exercised") is True,
                "Fresh profile did not exercise the unsaved-draft quit guard")
    else:
        verify_exports(family, report, output, run.root)
    return {"kind": "native-fresh-reopen" if fresh else "native-workflow", "workflow": family,
            "architecture": checks[0]["shell"]["architecture"], "checks": len(checks), "check_names": names,
            "application": str(app), "application_manifest_sha256": app_digest,
            "backend_receipt_sha256": sha256_file(backend_receipt), "exit": exit_summary,
            "report": str(output / "result.json"), "report_sha256": sha256_file(output / "result.json")}


def verify_portable(attempt, expected_app, root):
    app = Path(expected_app)
    command = attempt.get("command")
    output = Path(flag(command, "--output"))
    require(output.parent == Path(attempt["attempt_dir"]) and not app.is_relative_to(root)
            and command[1] == str(root / "e2e" / "packaged-portability-smoke.mjs")
            and flag(command, "--app") == str(app), "Portable startup did not run the relocated extracted App")
    report = checked_report(attempt, output)
    require(report.get("schema") == "stingray-explorer.portable-startup.v1" and not report.get("checks")
            and report.get("isolation", {}).get("app_outside_checkout") is True
            and report.get("backend_status", {}).get("phase") == "ready",
            "Portable startup required separate authenticated frozen readiness evidence")
    verify_watched(attempt, (app, *automation_inputs(command)))
    verify_isolation(report.get("shell", {}), report.get("isolation", {}), output, app)
    exit_summary = verify_exit(attempt, output, report, app, worker_required=False)
    return {"kind": "portable-startup", "architecture": report["shell"]["architecture"], "checks": 0,
            "application": str(app), "exit": exit_summary, "report": str(output / "result.json"),
            "report_sha256": sha256_file(output / "result.json")}


def qualification_application(run, args):
    from qualification_candidate import candidate_application

    return candidate_application(run, args)


def execute_native(run, args, gate_id, application, *, fresh_inputs=(), additional_inputs=(),
                   receipt_gate=None, layout="macos"):
    name = gate_id.removeprefix("native-")
    family = name.removesuffix("-fresh")
    require(bool(fresh_inputs) == (name != family), "Fresh reopen requires explicit previous inputs")
    app, digest = application
    harness = run.root / "e2e" / f"{WORKFLOWS[family]}-workflow.mjs"
    watch = (app, *playwright_paths(args.tools_dir), Path(args.node).resolve(),
             Path(args.python).resolve(), *fresh_inputs, *additional_inputs)
    if layout == "windows":
        watch += windows_helper_inputs(run.root)
    arguments = ["--app", app, "--tools-dir", args.tools_dir, "--python", args.python,
                 "--disconnect-inspector-on-quit"]
    if family in NATIVE_REPORT_SOURCES:
        arguments += ["--app-manifest-sha256", digest]
    if layout == "windows":
        asar, executable, backend, _ = app_files(app, layout=layout)
        arguments += ["--package-executable-sha256", sha256_file(executable),
                      "--package-asar-sha256", sha256_file(asar),
                      "--package-backend-sha256", sha256_file(backend)]
        if family == "pulsar" and name == family:
            mission_source = Path(args.pulsar_fixture_source)
            require(mission_source.is_absolute() and mission_source.resolve(strict=True) == mission_source
                    and sha256_file(mission_source) == WINDOWS_PULSAR_SOURCE_SHA256,
                    "Pass the verified original NuSTAR FPMA observation for native Windows Pulsar")
            arguments += ["--fixture-source", mission_source]
            watch += (mission_source,)
    if fresh_inputs:
        project, summary, draft = fresh_inputs
        arguments += ["--reopen-project", project, "--expected-summary", summary,
                      "--expected-draft", draft, "--exercise-unsaved-quit"]
    options = {"native_windows": True} if layout == "windows" else {}
    return run.execute(
        receipt_gate or gate_id,
        lambda path: [args.node, harness, *arguments, "--output", path / "workflow"],
        cwd=run.workdir, watch=watch, timeout=2400, **options,
    )


def run_native(run, args, *, application=None, additional_inputs=(), layout="macos"):
    fail_if_unavailable(args.tools_dir, layout=layout)
    require(layout == "macos" or application is not None, "Native platform requires explicit package binding")
    launch_application = application or qualification_application(run, args)
    failures = []
    passed = {}
    for gate_id in NATIVE_GATES:
        name = gate_id.removeprefix("native-")
        family = name.removesuffix("-fresh")
        previous = ()
        if family != name:
            prior = passed.get(f"native-{family}")
            if not prior:
                print(f"{gate_id}: requires a successful {family} main workflow", flush=True)
                failures.append(gate_id)
                continue
            previous = fresh_paths(family, prior)
        attempt = run.latest(gate_id)
        if attempt and process_passed(attempt):
            try:
                verify_native(gate_id, attempt, run, application=application, layout=layout)
                verify_watched(attempt, additional_inputs)
            except (OSError, ValueError) as error:
                print(f"{gate_id}: retrying after evidence verification: {error}", flush=True)
            else:
                print(f"{gate_id}: verified previous successful attempt", flush=True)
                passed[gate_id] = attempt
                continue
        if family in PENDING_NATIVE_WORKFLOWS:
            print(f"{gate_id}: named native desktop controls remain pending; frozen checks are separate", flush=True)
            failures.append(gate_id)
            continue
        print(f"{gate_id}: running", flush=True)
        attempt = execute_native(run, args, gate_id, launch_application, fresh_inputs=previous,
                                 additional_inputs=additional_inputs, layout=layout)
        print(f"{gate_id}: exit {attempt['exit_code']} ({attempt['attempt_dir']})", flush=True)
        try:
            verify_native(gate_id, attempt, run, application=application, layout=layout)
            verify_watched(attempt, additional_inputs)
        except (OSError, ValueError, KeyError, TypeError) as error:
            print(f"{gate_id}: {error}", flush=True)
            failures.append(gate_id)
        else:
            passed[gate_id] = attempt
    require(not failures, "Native gates need a qualifying attempt: " + ", ".join(failures))
