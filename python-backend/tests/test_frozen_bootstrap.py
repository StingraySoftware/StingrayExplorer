"""Observe the real entry-point import order without loading the application.

The production frozen executable is exercised separately by packaged desktop
acceptance. These subprocesses instrument real Python calls/imports, rather
than substituting multiprocessing or the application module.
"""

import json
from pathlib import Path
import subprocess
import sys


ENTRY_POINT = Path(__file__).resolve().parents[1] / "frozen_main.py"


def test_frozen_entry_diverts_multiprocessing_before_application_imports():
    observed = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import json
import os
import runpy
import sys

os.environ.pop('MPL_IGNORE_SYSTEM_FONTS', None)
events = []

class ApplicationBoundary(Exception):
    pass

def profile(frame, event, argument):
    if event == 'call' and frame.f_code.co_name == 'freeze_support':
        events.append('freeze_support')

def audit(event, arguments):
    if event != 'import':
        return
    name = arguments[0]
    if name in ('main', 'fastapi', 'numpy', 'stingray'):
        events.append(name)
    if name == 'main':
        events.append({'bundled_fonts': os.environ.get('MPL_IGNORE_SYSTEM_FONTS')})
        raise ApplicationBoundary

sys.setprofile(profile)
sys.addaudithook(audit)
try:
    runpy.run_path(sys.argv[1], run_name='__main__')
except ApplicationBoundary:
    pass
finally:
    sys.setprofile(None)
print(json.dumps(events))
""",
            str(ENTRY_POINT),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    events = json.loads(observed.stdout)
    assert events[-2:] == ["main", {"bundled_fonts": "1"}]
    assert "freeze_support" in events[:-2]
    assert not {"fastapi", "numpy", "stingray"}.intersection(
        event for event in events if isinstance(event, str)
    )


def test_importing_frozen_entry_does_not_start_a_server_or_import_science():
    observed = subprocess.run(
        [
            sys.executable,
            "-c",
            """
import importlib.util
import json
import sys

spec = importlib.util.spec_from_file_location('packaged_entry', sys.argv[1])
entry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(entry)
print(json.dumps({
    'callable': callable(entry.run),
    'application_modules': sorted(set(sys.modules).intersection(
        {'main', 'fastapi', 'numpy', 'stingray'})),
}))
""",
            str(ENTRY_POINT),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert json.loads(observed.stdout) == {
        "callable": True,
        "application_modules": [],
    }
