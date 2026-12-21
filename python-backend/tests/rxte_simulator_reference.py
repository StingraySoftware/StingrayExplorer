"""Select the measured fixed recovery captured by the qualified native producer."""

from contextlib import redirect_stdout
import hashlib
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import platform
import sys
import sysconfig

import numpy as np
import scipy
import stingray

from tests.mission_rxte import OBSERVATION, SHA256
from tests.rxte_simulator_cases import generation_request


ROOT = Path(__file__).resolve().parents[2]
HISTORICAL = ROOT / "src/test/rxteSimulator.json"
NATIVE_X64 = ROOT / "src/test/rxteSimulatorWinX64Fixed.json"


def native_x64_fixed_reference(request):
    """Require the actual qualified native ABI, versions and measured inputs."""
    assert sys.platform == "win32" and sysconfig.get_platform() == "win-amd64", (
        "The physical fixed-recovery reference requires native Windows x64 Python"
    )
    # Reuse the qualification runner's actual Win32 PID architecture query.
    spec = spec_from_file_location("simulator_native_qualification", ROOT / "scripts/qualification_evidence.py")
    assert spec is not None and spec.loader is not None
    architecture = module_from_spec(spec)
    spec.loader.exec_module(architecture)
    process_machine, native_machine = architecture.windows_process_architecture(os.getpid())
    fixture = json.loads(NATIVE_X64.read_bytes())
    assert fixture["schema"] == "stingray-explorer.rxte-simulator-fixed-native-reference.v1"
    producer = {
        "platform": sys.platform,
        "sysconfig_platform": sysconfig.get_platform(),
        "python": platform.python_version(),
        "numpy": np.__version__,
        "scipy": scipy.__version__,
        "stingray": stingray.__version__,
        "process_machine": process_machine,
        "native_machine": native_machine,
    }
    assert process_machine == 0 and native_machine == 0x8664
    expected = fixture["producer"]
    # The isolated native runner can omit platform.machine()'s convenience
    # label. Sysconfig and the independent actual Win32 machine pair establish
    # the architecture. Retain the producer's recorded label as provenance,
    # and reject any conflicting nonempty value.
    reported_machine = platform.machine()
    assert reported_machine in ("", expected["machine"]), (
        f"Conflicting fixed-recovery producer machine label: {reported_machine}"
    )
    assert producer == {key: value for key, value in expected.items() if key != "machine"}, (
        f"Unqualified fixed-recovery reference producer: {producer}"
    )
    provenance = fixture["provenance"]
    assert hashlib.sha256(OBSERVATION.read_bytes()).hexdigest() == SHA256 == provenance["observation_sha256"]
    assert hashlib.sha256(HISTORICAL.read_bytes()).hexdigest() == provenance["historical_capture_sha256"]
    assert generation_request() == fixture["generation_request"]
    fixed_request = {key: value for key, value in request.items() if key not in {"expected_observation_id", "background"}}
    assert fixed_request == fixture["fixed_request"], "Fixed recovery request differs from the actual measured reference"
    return fixture["fixed_outcome"]


if __name__ == "__main__":
    # The renderer supplies the actual submitted settings through the private
    # subprocess pipe and uses the same Python/PATH/cwd as its real server.
    request = json.load(sys.stdin)
    with redirect_stdout(sys.stderr):
        reference = native_x64_fixed_reference(request)
    print(json.dumps(reference, allow_nan=False))
