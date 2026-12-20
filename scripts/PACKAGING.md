# Native beta builds

The package commands build the frozen scientific backend before building
Electron. A packaged application uses that backend exclusively; the receiving
machine does not need Node, Python or Pixi.

Build prerequisites are the repository's locked Pixi environment, installed npm
dependencies, and native platform build tools. Build on the platform and
architecture being distributed: a macOS arm64 Python runtime cannot be placed
inside an x64 or Linux Electron package.

```sh
pixi install --locked
pixi run --locked setup
pixi run --locked npm run package:mac -- --dir
```

The native macOS arm64 app is written to
`release/mac-arm64/Stingray Explorer.app`. Omit `--dir` to also create the
configured DMG/ZIP targets. On their native hosts, `package:linux` and
`package:win` use the same pipeline, but they need separate platform acceptance.
`package:all` builds all configured distribution formats for the current
native operating system and architecture. Use a separate matching native
host for each platform; explicit foreign-platform or architecture requests
are refused.

These commands create local beta artifacts. macOS uses ad-hoc signing, signing
identity discovery is disabled, and publication is disabled. They do not create
a Developer ID signed, notarized public release. Release signing and publishing
are separate operations.

To rebuild only the frozen backend:

```sh
pixi run --locked npm run python:build
```

On the existing macOS, Linux and Windows x64 targets, the builder runs the exact
`.pixi/envs/default` Python and installs the pinned
`python-backend/requirements-build.txt` tools into the ignored
`python-backend/build/tooling` directory. It does not install build tools into or
change the scientific runtime. PyInstaller creates one directory containing the
launcher and `_internal` libraries. Electron copies that directory's contents to
`Contents/Resources/python-backend`, outside the JavaScript archive.
The application includes an explicit allowlist of documented sample data.
Ignored loaded data and additional local observation files are not copied into
the application by a broad directory glob.

`build-receipt.json` records source and runtime versions, native architecture,
the entry point, and a digest of every bundled file, symlink and executable
mode. Cache reuse checks that full digest. Dangling symlinks and symlinks outside
the bundle are refused. A macOS build also audits every Mach-O dependency and
run path: required libraries must resolve inside the bundle or to macOS system
libraries. Optional Arrow Flight, Gandiva and Numba TBB plugins are probed in the
source runtime. Only plugins already unavailable there are omitted; their
failure classes are recorded. NumPy, Numba JIT, available threading providers and
the valid data-format libraries remain bundled.

The receipt covers the raw PyInstaller stage; subsequent
Electron signing may change Mach-O bytes. Preserve the whole application when
moving or archiving it, including internal symlinks.

Sources changing during freezing cause a failed build rather than a receipt
for mixed source revisions. Re-run once the source is stable. `--force` bypasses
cache reuse and rebuilds the backend. An explicit `--arch=arm64` or `--arch=x64`
must match both the build host and the resulting Python receipt.

See `e2e/README.md` and the development documentation for authenticated frozen
worker and packaged desktop acceptance. A successful build alone is not an
acceptance result.

## Native Windows ARM64 dependency setup

The Windows ARM64 scientific stack uses its dedicated locked workspace at
`platforms/windows-arm64`. Its native Conda prefix supplies Python, Node.js,
CMake, Ninja and the HDF5/compression build prerequisites. The exact official
PyPI wheel hashes and official PyERFA, HDF5 and PyTables source archive hashes
are recorded separately because the corresponding conda-forge Windows ARM64
scientific packages are unavailable in the main lock.

Use native Windows ARM64 Pixi, the official Microsoft C++ ARM64 build tools
and Windows 11 SDK, and an initialized ARM64 Visual Studio developer command
prompt. From the project root, run:

```bat
pixi install --manifest-path platforms/windows-arm64/pixi.toml --locked --no-config
pixi run --manifest-path platforms/windows-arm64/pixi.toml --locked --no-config python "%CD%\scripts\setup_windows_arm64.py"
pixi run --manifest-path platforms/windows-arm64/pixi.toml --locked --no-config npm --prefix "%CD%" ci
pixi run --manifest-path platforms/windows-arm64/pixi.toml --locked --no-config node "%CD%\scripts\package.mjs" win --unsigned
```

The setup verifies the native interpreter and Node executable, installs the
exact compatible official binary wheels, builds the two missing Python wheels
from their official source releases, and retains the HDF5 and other upstream
native-source notices. It creates a setup receipt bound to native package and
compiler inputs, the installed distribution RECORD hashes, and the actual
ARM64 scientific and PyInstaller images. Source build stages may be resumed
individually with `prepare`, `pyerfa`, `hdf5`, `tables`, `repair`, `notices` and
`complete`. The `verify` command checks the completed setup. Preserve verified
source wheel output when diagnosing an interrupted build.

For source development, launch with the same native workspace after verified setup:

```bat
pixi run --manifest-path platforms/windows-arm64/pixi.toml --locked --no-config npm --prefix "%CD%" run dev
```

The development desktop selects the native interpreter from that workspace.
The package runner selects the dedicated native Python prefix and dedicated
freeze tooling, validates the completed setup receipt and actual native images,
and binds the setup receipt and declared native dependency inputs into the
frozen backend receipt. Each architecture's locked runtime must match its
Electron process. A verified native package still requires actual Windows
ARM64 installation, portable startup, measured scientific workflows, project
restoration/export/cancellation, native protection and release acceptance.
The [native Windows packaged scientific qualification](../e2e/README.md#native-windows-packaged-scientific-qualification)
describes the strict desktop runner and supporting native lifecycle and
supplemental mission-data checks.
``--unsigned`` creates only local beta artifacts; signing and publishing
remain separate operations.
