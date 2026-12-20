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

The builder runs the exact `.pixi/envs/default` Python and installs the pinned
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
