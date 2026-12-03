"""Preserve source capabilities while omitting unusable optional native plugins."""

import json
import subprocess
import sys

OPTIONAL_PLUGINS = {
    "pyarrow.flight": ("pyarrow/_flight", "pyarrow/libarrow_python_flight"),
    "pyarrow.gandiva": ("pyarrow/gandiva",),
    "numba.np.ufunc.tbbpool": ("numba/np/ufunc/tbbpool",),
}


def optional_native_capabilities():
    capabilities = {}
    for module in OPTIONAL_PLUGINS:
        code = (
            "import importlib,json\n"
            "try:\n"
            f" importlib.import_module({module!r})\n"
            "except Exception as error:\n"
            " print(json.dumps({'available':False,'failure_type':type(error).__name__}))\n"
            "else:\n"
            " print(json.dumps({'available':True,'failure_type':None}))\n"
        )
        probe = subprocess.run(
            [sys.executable, "-c", code], text=True, capture_output=True, check=True
        )
        capabilities[module] = json.loads(probe.stdout.splitlines()[-1])
    return capabilities


def omitted_plugin_entry(name, capabilities):
    normalized = name.replace("\\", "/")
    return any(
        normalized.startswith(prefix)
        for module, prefixes in OPTIONAL_PLUGINS.items()
        if not capabilities[module]["available"]
        for prefix in prefixes
    )
