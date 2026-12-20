# Stingray Explorer

Stingray Explorer is a desktop application for X-ray spectral-timing analysis.
It puts a graphical interface on [Stingray](https://docs.stingray.science/):
load event lists or light curves, choose photons by energy, detector and time,
and compute power spectra, cross spectra, lags, coherence, dead-time
corrections, power colours and variability-versus-energy spectra. Every result
carries a full record of how it was made, and can be saved to a project file,
reopened later and exported.

PSD modeling includes bounded maximum-likelihood fitting, explicit-prior MCMC
and conditional QPO model assessment. The Simulator generates reproducible
positive photon-counting observations and evaluates a declared fitting/search
rule on independent null and injected observations. Its recorded observing
windows, failures and scientific interpretation are described in the
[simulator guide](docs/source/simulator.rst).

The [Pulsar workflow](docs/source/pulsar.rst) connects constant-frequency
epoch-folding and unbinned Z-squared searches to phase profiles and phaseograms,
with explicit reference epochs, GTI-derived exposure and complete saved products.

The application combines an Electron shell, a React renderer and a FastAPI
service on a private loopback port that runs Stingray.

A self-contained macOS arm64 beta can now be built locally. The application
includes its scientific Python runtime; it does not need a separate Python,
Node.js or Pixi installation to run. Local builds use ad-hoc signatures;
developer-signed, notarized installers are not published.

**Documentation:** <https://stingrayexplorer.readthedocs.io/>, built from
[`docs/source`](docs/source).

## Getting started

You need [Pixi](https://pixi.sh/) and [Git LFS](https://git-lfs.com/).

```bash
git lfs install
git clone https://github.com/StingraySoftware/StingrayExplorer.git
cd StingrayExplorer
pixi install --locked
pixi run --locked setup
pixi run --locked npm run dev
```

The setup task installs npm dependencies from the lockfile and runs the
installed Electron package's binary installer. Electron starts and
authenticates the Python service itself. Running the service as a separate
process is not supported. Small sample files are in
`files/data/`; see `files/data/DATA_README.txt`.

## Development checks

```bash
pixi run -e dev pytest python-backend/tests -q
npx vitest run
npm run typecheck
npm run lint
npx eslint electron
pixi run -e dev ruff check python-backend scripts e2e
npm run build
```

The [development guide](docs/source/development.rst) describes the layout, the
pattern every analysis follows, and the repository rules. The
[compatibility guide](docs/source/compatibility.rst) explains how to run the
backend suite under each of the 13 supported Stingray releases (2.2 to 2.3.2)
and what continuous integration runs.

## Release qualification

Use `scripts/qualify_release.py` to record checks in a fresh work and evidence
directory. It supports preflight, source-only validation and full native macOS
qualification on the corresponding native host. The full run includes the supported Stingray matrix,
frozen-backend checks, the named desktop workflows and startup of the extracted
candidate. The [release qualification guide](docs/source/qualification.rst)
lists the tools, commands and evidence needed for each scope.

## Local packaged beta

On a native macOS arm64 build host with the checkout dependencies installed:

```bash
pixi run --locked npm run package:mac -- --dir
```

This freezes the locked scientific runtime before building the app at
`release/mac-arm64/Stingray Explorer.app`. Each platform and architecture needs
its own native build. The [packaging guide](docs/source/packaging.rst) describes
the Linux and Windows build commands, build receipts, frozen workers, runtime
isolation, and release boundaries. The
[acceptance instructions](e2e/README.md) cover the real packaged workflow and
performance measurements.

## Repository layout

```text
electron/          Electron main process, preload bridge, and backend lifecycle
python-backend/    Authenticated FastAPI routes, services, models, and tests
src/               React renderer, API clients, state, pages, and component tests
scripts/           Compatibility, platform, and repository checks
files/             Small sample data used for development
resources/         Desktop application icons and packaging resources
docs/              Documentation, implementation plans, and validation records
```

## History

Stingray Explorer began as a Panel web application. That runtime, including
its public Docker image and Hugging Face Space, was retired because it accepted
browser-controlled local paths, arbitrary download URLs and unsafe
serialisation formats. Its source is preserved at the `panel-final` tag.

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE).

Stingray Explorer builds on the work of the Stingray, Astropy, HoloViz and
wider X-ray astronomy communities.
