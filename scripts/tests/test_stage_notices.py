"""Test that every build stages the notices of the components it bundles."""

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import stage_notices  # noqa: E402


def write(path, text=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def conda_package(runtime, cache, name, version, licence, *, licences=None, files=()):
    extracted = cache / f"{name}-{version}"
    extracted.mkdir(parents=True)
    for relative, text in (licences or {}).items():
        write(extracted / "info" / "licenses" / relative, text)
    for relative in files:
        write(runtime / relative, f"{name} notice")
    write(
        runtime / "conda-meta" / f"{name}-{version}-0.json",
        json.dumps({"name": name, "version": version, "license": licence,
                    "extracted_package_dir": str(extracted), "files": list(files)}),
    )


@pytest.fixture
def layout(tmp_path):
    source = tmp_path / "source"
    runtime = tmp_path / "runtime"
    cache = tmp_path / "cache"
    node_modules = source / "node_modules"
    write(source / "LICENSE", "Stingray Explorer licence")
    site = runtime / "lib/python3.14/site-packages"
    write(runtime / "lib/python3.14/LICENSE.txt", "PSF licence")
    conda_package(runtime, cache, "python", "3.14.10", "Python-2.0", licences={"LICENSE": "PSF"})
    conda_package(runtime, cache, "libopenblas", "0.3.30", "BSD-3-Clause",
                  licences={"LICENSE": "BSD", "lapack-netlib/LICENSE": "LAPACK"})
    conda_package(runtime, cache, "libsqlite", "3.54.1", "blessing")
    conda_package(runtime, cache, "libfreetype", "2.14.3", "FTL",
                  files=["share/licenses/freetype/LICENSE.TXT"])
    conda_package(runtime, cache, "stingray", "2.3.2", "MIT", licences={"LICENSE.rst": "MIT"})
    write(site / "stingray-2.3.2.dist-info/METADATA", "Name: stingray\nVersion: 2.3.2\n")
    write(site / "stingray-2.3.2.dist-info/INSTALLER", "conda")
    write(site / "stingray-2.3.2.dist-info/licenses/LICENSE.rst", "Stingray MIT")
    write(site / "extra-1.0.dist-info/METADATA", "Name: extra\nVersion: 1.0\nLicense-Expression: Apache-2.0\n")
    write(site / "extra-1.0.dist-info/INSTALLER", "uv")
    write(site / "extra-1.0.dist-info/licenses/LICENSE", "Apache")
    write(node_modules / "electron/package.json", json.dumps({"version": "45.2.2"}))
    write(node_modules / "electron/dist/LICENSE", "Electron MIT")
    write(node_modules / "electron/dist/LICENSES.chromium.html", "<html>Chromium</html>")
    write(node_modules / "react/package.json", json.dumps({"name": "react", "version": "19.3.1", "license": "MIT"}))
    write(node_modules / "react/LICENSE", "React MIT")
    write(node_modules / "tiny/package.json", json.dumps({"name": "tiny", "version": "1.0.0", "license": "MIT"}))
    write(node_modules / "vitest/package.json", json.dumps({"name": "vitest", "version": "5.1.0"}))
    write(node_modules / "vitest/LICENSE", "dev only")
    write(source / "package-lock.json", json.dumps({"packages": {
        "": {"name": "stingray-explorer"},
        "node_modules/react": {"version": "19.3.1"},
        "node_modules/tiny": {"version": "1.0.0"},
        "node_modules/vitest": {"version": "5.1.0", "dev": True},
        "node_modules/@esbuild/win32-x64": {"version": "0.27.0", "optional": True},
    }}))
    return source, runtime, node_modules, tmp_path / "build" / "notices"


def test_stages_every_component_and_indexes_it(layout):
    source, runtime, node_modules, output = layout
    result = stage_notices.stage(output, runtime=runtime, node_modules=node_modules, source=source)

    for relative in (
        "stingray-explorer/LICENSE",
        "electron/LICENSE",
        "electron/LICENSES.chromium.html",
        "python/LICENSE.txt",
        "conda/libopenblas-0.3.30/lapack-netlib/LICENSE",
        "conda/libfreetype-2.14.3/share_licenses_freetype_LICENSE.TXT",
        "python/extra-1.0/licenses/LICENSE",
        "npm/react/LICENSE",
        "sample-data/LICENSE.rst",
    ):
        assert (output / relative).is_file(), relative
    assert not (output / "npm/vitest").exists()

    index = (output / "THIRD_PARTY_NOTICES.md").read_text()
    assert "| CPython | 3.14.10 |" in index
    assert "| Electron and Chromium | 45.2.2 |" in index
    assert "| libsqlite | 3.54.1 | blessing | *declared licence only* |" in index
    assert "| tiny | 1.0.0 | MIT | *declared licence only* |" in index
    assert result["declared_only"] == ["libsqlite 3.54.1", "tiny 1.0.0"]


def test_restaging_removes_stale_notices(layout):
    source, runtime, node_modules, output = layout
    write(output / "npm/removed-package/LICENSE", "stale")
    stage_notices.stage(output, runtime=runtime, node_modules=node_modules, source=source)
    assert not (output / "npm/removed-package").exists()


def test_missing_electron_notice_fails_the_build(layout):
    source, runtime, node_modules, output = layout
    (node_modules / "electron/dist/LICENSES.chromium.html").unlink()
    with pytest.raises(stage_notices.NoticeError, match="Electron distribution notice"):
        stage_notices.stage(output, runtime=runtime, node_modules=node_modules, source=source)


def test_a_cleared_package_cache_fails_the_build(layout, tmp_path):
    source, runtime, node_modules, output = layout
    import shutil
    shutil.rmtree(tmp_path / "cache" / "libsqlite-3.54.1")
    with pytest.raises(stage_notices.NoticeError, match="package cache no longer holds libsqlite"):
        stage_notices.stage(output, runtime=runtime, node_modules=node_modules, source=source)


def test_refuses_to_replace_the_project(layout):
    source, runtime, node_modules, _ = layout
    with pytest.raises(stage_notices.NoticeError, match="build area"):
        stage_notices.stage(source.parent, runtime=runtime, node_modules=node_modules, source=source)
