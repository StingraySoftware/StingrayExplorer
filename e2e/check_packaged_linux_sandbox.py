"""Exercise the actual AppImage admission failure on a restricted Linux desktop."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import time

import psutil


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def check(root, output):
    assert platform.system() == 'Linux'
    # The real AppRun heuristic supplies the unsafe switch in this case.
    # Never inject that switch or relax the host's AppArmor policy.
    probe = subprocess.run(['/usr/bin/unshare', '-Ur', 'true'], capture_output=True)
    assert probe.returncode != 0, 'This gate needs actual restricted mapped user namespaces'
    paths = {
        'launcher': root / 'AppRun',
        'application': root / 'stingray-explorer',
        'asar': root / 'resources/app.asar',
        'backend': root / 'resources/python-backend/stingray-backend',
        'receipt': root / 'resources/python-backend/build-receipt.json',
        'desktop': root / 'stingray-explorer.desktop',
    }
    hashes = {name: digest(path) for name, path in paths.items()}
    receipt = json.loads(paths['receipt'].read_text())
    assert receipt['platform'] == 'linux' and receipt['architecture'] == platform.machine()
    assert receipt['executable_sha256'] == hashes['backend']
    desktop = paths['desktop'].read_text()
    assert 'Exec=AppRun %U\n' in desktop
    output.mkdir()
    for directory in ('profile', 'config', 'cache', 'runtime', 'tmp'):
        (output / directory).mkdir(mode=0o700)
    environment = {
        'PATH': '/usr/bin:/bin',
        'XDG_CONFIG_HOME': str(output / 'config'),
        'XDG_CACHE_HOME': str(output / 'cache'),
        'XDG_RUNTIME_DIR': str(output / 'runtime'),
        'TMPDIR': str(output / 'tmp'),
        'XDG_SESSION_TYPE': 'x11',
        'LANG': 'C.UTF-8',
    }
    for name in ('DISPLAY', 'XAUTHORITY', 'DBUS_SESSION_BUS_ADDRESS'):
        if name in os.environ:
            environment[name] = os.environ[name]
    log_path = output / 'application.log'
    picker_path = Path(__file__).with_name('native-linux-workspace-picker.py')
    child = None
    picker = None
    captured = {}
    backend = paths['backend'].resolve()
    try:
        with log_path.open('xb') as log:
            child = subprocess.Popen(
                [str(paths['launcher']), f"--user-data-dir={output / 'profile'}", '--ozone-platform=x11'],
                cwd=output,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            picker = subprocess.Popen(
                ['/usr/bin/python3', str(picker_path), 'dismiss-sandbox-error'],
                env=environment,
            )
            deadline = time.monotonic() + 45
            while child.poll() is None or picker.poll() is None:
                assert time.monotonic() < deadline, 'Native sandbox refusal did not exit'
                try:
                    descendants = psutil.Process(child.pid).children(recursive=True)
                    for process in descendants:
                        identity = (process.pid, process.create_time())
                        executable = Path(process.exe()).resolve()
                        captured[identity] = str(executable)
                        assert executable != backend, 'A refused launch started the scientific backend'
                except psutil.NoSuchProcess:
                    pass
                time.sleep(0.05)
        assert child.returncode == 1, child.returncode
        assert picker.returncode == 0, picker.returncode
        diagnostic = log_path.read_text(errors='replace')
        assert 'Stingray Explorer requires the Chromium sandbox' in diagnostic
        assert 'native DEB or RPM package' in diagnostic
        assert hashes == {name: digest(path) for name, path in paths.items()}
        live = []
        for pid, created in captured:
            try:
                process = psutil.Process(pid)
                if process.create_time() == created and process.status() != psutil.STATUS_ZOMBIE:
                    live.append(pid)
            except psutil.NoSuchProcess:
                pass
        assert not live, f'Owned application children survived: {live}'
        report = {
            'status': 'passed',
            'platform': platform.machine(),
            'mapped_userns_probe_exit': probe.returncode,
            'artifact_hashes': hashes,
            'app_exit': child.returncode,
            'native_error_dismissed': True,
            'scientific_children_observed': 0,
            'owned_children': [
                {'pid': pid, 'created': created, 'executable': image}
                for (pid, created), image in captured.items()
            ],
            'surviving_owned_children': live,
        }
        (output / 'result.json').write_text(json.dumps(report, indent=2) + '\n')
        print('Actual AppImage sandbox refusal and native error dialog passed')
    finally:
        # Failure cleanup targets only the launched processes and descendants
        # whose creation times were observed during this test.
        for process in (picker, child):
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
        for pid, created in captured:
            try:
                process = psutil.Process(pid)
                if process.create_time() == created and process.status() != psutil.STATUS_ZOMBIE:
                    process.kill()
            except psutil.NoSuchProcess:
                pass


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app-root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    arguments = parser.parse_args()
    check(arguments.app_root.resolve(strict=True), arguments.output.resolve())
