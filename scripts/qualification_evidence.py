"""Snapshots, process observation, and immutable-by-convention gate attempts."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import time
from uuid import uuid4


SOURCE_FILES = (
    ".gitattributes", ".gitignore", ".readthedocs.yaml", "README.md", "LICENSE",
    "package.json", "package-lock.json", "pixi.toml", "pixi.lock", "pyproject.toml",
    "parity_manifest.toml", "electron.vite.config.ts", "eslint.config.js", "index.html",
    "vitest.config.ts", "tsconfig.json", "tsconfig.node.json", "docs/requirements.txt",
    "docs/Makefile", "docs/make.bat",
    "platforms/windows-arm64/pixi.toml", "platforms/windows-arm64/pixi.lock",
    "platforms/windows-arm64/requirements-runtime.in",
    "platforms/windows-arm64/requirements-binary.lock",
    "platforms/windows-arm64/requirements-source-build.lock",
    "platforms/windows-arm64/requirements-freeze-tooling.lock",
    "platforms/windows-arm64/requirements-dev.lock",
    "platforms/windows-arm64/requirements-qualification.lock",
    "platforms/windows-arm64/sources.json",
)
SOURCE_TREES = (
    ".github/workflows", "ci", "docs/source", "e2e", "electron", "src", "scripts",
    "python-backend", "resources", "assets/images", "files/data",
)
SOURCE_EXTENSIONS = {
    ".py", ".mjs", ".cjs", ".js", ".ts", ".tsx", ".json", ".toml", ".txt", ".sh", ".yml",
    ".yaml", ".rst", ".md", ".css", ".html", ".spec", ".plist", ".icns", ".ico",
    ".png", ".svg", ".jpg", ".jpeg", ".webp", ".evt", ".fits", ".gz", ".z", ".npz", ".npy",
    ".srproj", ".ecsv", ".csv", ".nsh", ".nsi",
}
SKIP_DIRS = {
    "__pycache__", "build", "dist", "dist-electron", "node_modules", "test-results",
    "release", "coverage",
}
RUN_SCHEMA = "stingray-explorer.qualification-run.v1"
ATTEMPT_SCHEMA = "stingray-explorer.qualification-attempt.v1"
RUNTIME_KEYS = (
    "PATH", "Path", "PATHEXT", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
    "SYSTEMROOT", "SystemRoot", "WINDIR", "SYSTEMDRIVE", "COMSPEC",
    "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "DISPLAY", "WAYLAND_DISPLAY",
    "XAUTHORITY", "XDG_RUNTIME_DIR", "CI", "STINGRAY_REQUIRE_WINDOWS_SECURE_EXPORT",
)


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=True, sort_keys=True, indent=2, allow_nan=False)
            + "\n").encode("utf-8")


def json_digest(value):
    return hashlib.sha256(json_bytes(value)).hexdigest()


def save_json(path, value):
    """Publish complete JSON using an atomic rename on the destination filesystem."""
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(json_bytes(value))
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def load_json(path):
    if path.is_symlink():
        raise ValueError(f"Evidence cannot be a symlink: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def sha256_file(path):
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"Expected a regular file: {path}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def file_identity(path):
    before = path.lstat()
    digest = sha256_file(path)
    after = path.lstat()
    fields = ("st_dev", "st_ino", "st_size", "st_mode", "st_mtime_ns", "st_ctime_ns")
    if any(getattr(before, key) != getattr(after, key) for key in fields):
        raise ValueError(f"File changed while hashing: {path}")
    return {"kind": "file", "bytes": after.st_size, "sha256": digest,
            "mode": stat.S_IMODE(after.st_mode)}


def path_entry(path):
    mode = path.lstat().st_mode
    if stat.S_ISLNK(mode):
        return {"kind": "symlink", "target": os.readlink(path)}
    if stat.S_ISDIR(mode):
        return {"kind": "directory", "mode": stat.S_IMODE(mode)}
    if stat.S_ISREG(mode):
        if (
            path.name.casefold().startswith(".env") or not _public_name(path.name.lstrip("."))
            or path.suffix.lower() in {".pem", ".key", ".p12", ".pfx"}
        ):
            return {"kind": "restricted-file", "mode": stat.S_IMODE(mode), "bytes": path.stat().st_size}
        return file_identity(path)
    raise ValueError(f"Unsupported file type in evidence: {path}")


def tree_entries(root, *, exclude=()):
    """Inventory files, directories (including the root), and link targets."""
    entries = {".": path_entry(root)}
    if entries["."]["kind"] != "directory":
        return entries
    for directory, names, files in os.walk(root, followlinks=False):
        for name in sorted(names + files):
            path = Path(directory) / name
            relative = path.relative_to(root).as_posix()
            if relative in exclude:
                if name in names:
                    names.remove(name)
                continue
            entries[relative] = path_entry(path)
    return entries


def path_identity(path):
    entries = tree_entries(Path(path))
    return {"sha256": json_digest(entries), "entries": len(entries)}


def _public_name(name):
    return not name.startswith(".") and not any(
        word in name.lower() for word in ("credentials", "private_key", "secrets")
    )


def snapshot(root):
    """Hash public build/test inputs without inspecting unlisted or hidden files."""
    root = Path(root)
    entries = {}
    for name in SOURCE_FILES:
        path = root / name
        if path.exists() or path.is_symlink():
            entries[name] = file_identity(path)
    for prefix in SOURCE_TREES:
        base = root / prefix
        if base.is_symlink() or any(parent.is_symlink() for parent in base.parents if parent.is_relative_to(root)):
            raise ValueError(f"Source tree is a symlink: {base}")
        for directory, names, files in os.walk(base, followlinks=False):
            names[:] = sorted(name for name in names if _public_name(name) and name not in SKIP_DIRS)
            for name in names:
                if (Path(directory) / name).is_symlink():
                    raise ValueError(f"Source directory is a symlink: {Path(directory) / name}")
            for name in sorted(files):
                path = Path(directory) / name
                if _public_name(name) and path.suffix.lower() in SOURCE_EXTENSIONS:
                    entries[path.relative_to(root).as_posix()] = file_identity(path)
    return {"sha256": json_digest(entries), "entries": entries}


def source_clocks(root, entries):
    clocks = {}
    for name in entries:
        status = (root / name).lstat()
        clocks[name] = [status.st_dev, status.st_ino, status.st_mtime_ns, status.st_ctime_ns]
    return clocks


def preserved(root):
    """Seal existing validation and release paths before a qualification starts."""
    root = Path(root)
    entries = {}
    for name in ("docs/validation", "release"):
        path = root / name
        if path.exists() or path.is_symlink():
            for relative, identity in tree_entries(path).items():
                key = name if relative == "." else f"{name}/{relative}"
                entries[key] = identity
    return {"sha256": json_digest(entries), "entries": entries}


def clean_environment(overrides=None):
    environment = {key: os.environ[key] for key in RUNTIME_KEYS if key in os.environ}
    environment.update({
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "MPLBACKEND": "Agg",
        "CSC_IDENTITY_AUTO_DISCOVERY": "false",
    })
    if overrides:
        environment.update(overrides)
    return environment


def posix_process_rows():
    """Capture only numeric process IDs, parents, and groups in one snapshot."""
    utility = Path("/bin/ps")
    if os.name == "nt" or not utility.is_file():
        return None
    try:
        listing = subprocess.check_output(
            [utility, "-axo", "pid=,ppid=,pgid="], stderr=subprocess.DEVNULL, timeout=3,
        )
        return [tuple(map(int, line.split())) for line in listing.splitlines() if line.strip()]
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def windows_process_architecture(pid):
    """Query the machine and native OS architecture of an actual Windows PID."""
    import ctypes
    from ctypes import wintypes

    if os.name != "nt":
        raise ValueError("Windows process architecture requires a Windows host")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.IsWow64Process2.argtypes = (
        wintypes.HANDLE, ctypes.POINTER(wintypes.USHORT), ctypes.POINTER(wintypes.USHORT),
    )
    kernel.IsWow64Process2.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        process, native = wintypes.USHORT(), wintypes.USHORT()
        if not kernel.IsWow64Process2(handle, ctypes.byref(process), ctypes.byref(native)):
            raise ctypes.WinError(ctypes.get_last_error())
        return process.value, native.value
    finally:
        kernel.CloseHandle(handle)


def run_process(command, *, cwd, log, env=None, timeout=1800, native_windows=False):
    """Wait for the real root process and check observed descendants after exit."""
    import psutil

    deadline = time.monotonic() + timeout
    started = utc_now()
    observed = {}
    native_observations = {}
    if native_windows and os.name != "nt":
        raise ValueError("Native Windows process observation requires Windows")
    timed_out = False
    interrupted = False
    leaked = []
    surviving = []
    with Path(log).open("xb") as stream:
        try:
            process = subprocess.Popen(
                command, cwd=cwd, env=clean_environment(env), stdout=stream,
                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                start_new_session=os.name != "nt",
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
            )
        except OSError as error:
            stream.write(f"{error}\n".encode("utf-8", errors="replace"))
            return dict(exit_code=None, started_at=started, finished_at=utc_now(),
                        timed_out=False, interrupted=False, observed_children=[],
                        leaked_children=[], surviving_children=[], pid=None, launch_error=str(error))

        def capture(pid):
            try:
                child = psutil.Process(pid)
                identity = (pid, child.create_time())
                observed[identity] = child
                if native_windows and identity not in native_observations:
                    try:
                        executable = child.exe()
                        parent_pid = child.ppid()
                        machine, native = windows_process_architecture(pid)
                        if child.is_running() and psutil.Process(pid).create_time() == identity[1]:
                            native_observations[identity] = {
                                "executable": executable,
                                "parent_pid": parent_pid,
                                "process_machine": machine,
                                "native_machine": native,
                            }
                    except (OSError, psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        def observe():
            rows = posix_process_rows()
            if rows is None:
                try:
                    for child in psutil.Process(process.pid).children(recursive=True):
                        capture(child.pid)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
                return
            by_parent = {}
            for pid, ppid, group in rows:
                if group == process.pid and pid != process.pid:
                    capture(pid)
                by_parent.setdefault(ppid, []).append(pid)
            pending = [process.pid]
            found = {process.pid}
            while pending:
                for pid in by_parent.get(pending.pop(), ()):
                    if pid not in found:
                        found.add(pid)
                        capture(pid)
                        pending.append(pid)

        def owned_alive():
            rows = posix_process_rows()
            if rows is not None:
                for pid, _, group in rows:
                    if pid != process.pid and group == process.pid:
                        capture(pid)
            elif os.name != "nt":
                for child in psutil.process_iter():
                    try:
                        if child.pid != process.pid and os.getpgid(child.pid) == process.pid:
                            observed[(child.pid, child.create_time())] = child
                    except (ProcessLookupError, PermissionError, psutil.Error):
                        continue
            live = []
            for child in observed.values():
                try:
                    if child.is_running() and child.status() != psutil.STATUS_ZOMBIE:
                        live.append(child)
                except psutil.NoSuchProcess:
                    pass
            return live

        try:
            while process.poll() is None:
                observe()
                if time.monotonic() >= deadline:
                    timed_out = True
                    break
                time.sleep(0.075)
        except KeyboardInterrupt:
            interrupted = True
        finally:
            observe()
            if process.poll() is None:
                if os.name != "nt":
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                else:
                    process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
            exit_code = process.wait()
            # Give already-exiting helpers a small grace period to finish.
            for index in range(12):
                live = owned_alive()
                if not live or index == 11:
                    break
                time.sleep(0.25)
            leaked = [child.pid for child in live]
            for child in live:
                try:
                    child.kill()
                except psutil.NoSuchProcess:
                    pass
            if live:
                psutil.wait_procs(live, timeout=3)
                surviving = [child.pid for child in owned_alive()]

    return dict(exit_code=exit_code, started_at=started, finished_at=utc_now(),
                timed_out=timed_out, interrupted=interrupted, pid=process.pid,
                observed_children=[{"pid": pid, "created": created,
                                    **native_observations.get((pid, created), {})}
                                   for pid, created in sorted(observed)],
                leaked_children=leaked, surviving_children=surviving)


def process_passed(receipt):
    return (
        type(receipt.get("exit_code")) is int and receipt["exit_code"] == 0
        and type(receipt.get("pid")) is int and receipt["pid"] > 0
        and receipt.get("timed_out") is False and receipt.get("interrupted") is False
        and receipt.get("leaked_children") == [] and receipt.get("surviving_children") == []
        and isinstance(receipt.get("observed_children"), list)
    )


class QualificationRun:
    def __init__(self, root, output, workdir=None, *, create=True):
        self.root = Path(root).resolve(strict=True)
        self.output = Path(output).resolve()
        if not (self.root / "package.json").is_file():
            raise ValueError(f"Invalid source checkout: {self.root}")
        if self.output.is_relative_to(self.root) and not self.output.is_relative_to(self.root / "test-results"):
            raise ValueError("Output must be outside the checkout or beneath test-results/")
        self.metadata_path = self.output / "run.json"
        if not self.metadata_path.is_file():
            if not create:
                raise ValueError(f"No qualification run at {self.output}")
            if self.output.exists() and any(self.output.iterdir()):
                raise ValueError(f"Output must start empty: {self.output}")
            self.output.mkdir(parents=True, exist_ok=True)
            working = Path(workdir).resolve() if workdir else self.output / "work"
            if working.is_relative_to(self.root) and not working.is_relative_to(self.root / "test-results"):
                raise ValueError("Working directory must be outside the checkout or beneath test-results/")
            working.mkdir(parents=True, exist_ok=True)
            if any(working.iterdir()):
                raise ValueError(f"Working directory must start empty: {working}")
            self.metadata = {
                "schema": RUN_SCHEMA, "run_id": uuid4().hex, "created_at": utc_now(),
                "root": str(self.root), "workdir": str(working),
                "source": snapshot(self.root), "preservation": preserved(self.root),
            }
            self.metadata["source_clocks"] = source_clocks(
                self.root, self.metadata["source"]["entries"],
            )
            save_json(self.metadata_path, self.metadata)
        self.metadata = load_json(self.metadata_path)
        if self.metadata.get("schema") != RUN_SCHEMA or self.metadata.get("root") != str(self.root):
            raise ValueError("Run metadata schema or source root differs")
        self.workdir = Path(self.metadata["workdir"])
        if workdir and self.workdir != Path(workdir).resolve():
            raise ValueError("Working directory differs from the run's original directory")
        for name in ("source", "preservation"):
            entry = self.metadata[name]
            if entry["sha256"] != json_digest(entry["entries"]):
                raise ValueError(f"Run {name} inventory failed digest verification")

    def require_current(self):
        expected = self.metadata["source"]
        current = snapshot(self.root)
        if expected != current:
            changed = sorted(name for name in set(expected["entries"]) | set(current["entries"])
                             if expected["entries"].get(name) != current["entries"].get(name))
            raise ValueError(f"Sources differ from the run baseline: {', '.join(changed[:12])}")
        clocks = source_clocks(self.root, current["entries"])
        changed = sorted(name for name in clocks
                         if clocks[name] != self.metadata["source_clocks"].get(name))
        if changed:
            raise ValueError(f"Sources were touched since the run baseline: {', '.join(changed[:12])}")

    def _gate_dir(self, gate_id):
        if not re.fullmatch(r"[a-z][a-z0-9-]*", gate_id):
            raise ValueError(f"Invalid gate ID: {gate_id}")
        parent = self.output / "gates"
        gate_dir = parent / gate_id
        if parent.is_symlink() or gate_dir.is_symlink():
            raise ValueError(f"Evidence directories must be owned by the run: {gate_dir}")
        return gate_dir

    def attempts(self, gate_id):
        gate_dir = self._gate_dir(gate_id)
        return sorted((path for path in gate_dir.glob("*") if path.name.isdecimal()),
                      key=lambda path: int(path.name))

    def latest(self, gate_id):
        paths = self.attempts(gate_id)
        return self.read_attempt(gate_id, paths[-1]) if paths else None

    def read_attempt(self, gate_id, path):
        if path.is_symlink() or path.parent != self._gate_dir(gate_id):
            raise ValueError("Attempt is not owned by this gate")
        receipt_path = path / "receipt.json"
        sidecar = path / "receipt.sha256"
        if sidecar.is_symlink():
            raise ValueError(f"Receipt digest is not an owned file: {sidecar}")
        receipt = load_json(receipt_path)
        if sha256_file(receipt_path) != sidecar.read_text(encoding="ascii").strip():
            raise ValueError(f"Tampered receipt for {gate_id}/{path.name}")
        if (receipt.get("schema") != ATTEMPT_SCHEMA or receipt.get("gate_id") != gate_id
                or receipt.get("run_id") != self.metadata["run_id"]
                or receipt.get("attempt_dir") != str(path)):
            raise ValueError(f"Stale or mismatched receipt for {gate_id}/{path.name}")
        if receipt.get("outputs") != tree_entries(path, exclude={"receipt.json", "receipt.sha256"}):
            raise ValueError(f"Changed or missing attempt outputs for {gate_id}/{path.name}")
        return receipt

    def execute(self, gate_id, build, *, cwd=None, timeout=1800, env=None, watch=(),
                native_windows=False):
        self.require_current()
        gate_dir = self._gate_dir(gate_id)
        gate_dir.mkdir(parents=True, exist_ok=True)
        lock = gate_dir / ".running"
        lock.mkdir()
        try:
            paths = self.attempts(gate_id)
            index = int(paths[-1].name) + 1 if paths else 1
            attempt_dir = gate_dir / f"{index:03d}"
            attempt_dir.mkdir()
            location = Path(cwd).resolve() if cwd else self.root
            command = []
            watched_before = {}
            log = attempt_dir / "command.log"
            try:
                command = [os.fspath(word) for word in build(attempt_dir)]
                watched_before = {str(Path(path).absolute()): path_identity(path) for path in watch}
            except (OSError, ValueError) as error:
                log.write_text(str(error) + "\n", encoding="utf-8")
                stamp = utc_now()
                result = dict(exit_code=None, started_at=stamp, finished_at=stamp,
                              timed_out=False, interrupted=False, leaked_children=[],
                              surviving_children=[], observed_children=[], pid=None, setup_error=str(error))
            else:
                result = run_process(command, cwd=location, log=log, env=env, timeout=timeout,
                                     native_windows=native_windows)
            watched_after = {}
            for path in watched_before:
                try:
                    watched_after[path] = path_identity(path)
                except (OSError, ValueError):
                    watched_after[path] = None
            try:
                self.require_current()
                source_after = self.metadata["source"]["sha256"]
            except (OSError, ValueError):
                try:
                    source_after = snapshot(self.root)["sha256"]
                    if source_after == self.metadata["source"]["sha256"]:
                        source_after = None
                except (OSError, ValueError):
                    source_after = None
            receipt = {
                "schema": ATTEMPT_SCHEMA, "gate_id": gate_id, "run_id": self.metadata["run_id"],
                "attempt_dir": str(attempt_dir), "command": command, "cwd": str(location),
                "source_before": self.metadata["source"]["sha256"], "source_after": source_after,
                "inputs_before": watched_before, "inputs_after": watched_after,
                "outputs": tree_entries(attempt_dir), **result,
            }
            save_json(attempt_dir / "receipt.json", receipt)
            (attempt_dir / "receipt.sha256").write_text(
                sha256_file(attempt_dir / "receipt.json") + "\n", encoding="ascii",
            )
            return receipt
        finally:
            lock.rmdir()


def resolve_executable(value):
    executable = shutil.which(os.fspath(value))
    if not executable:
        raise ValueError(f"Executable unavailable: {value}")
    # Retain the selected virtual environment's executable link for lookup of pyvenv.cfg.
    return str(Path(executable).absolute())
