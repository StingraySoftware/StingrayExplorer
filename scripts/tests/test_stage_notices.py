"""Exercise the notice-staging guards with the installed release toolchain."""

from email import policy
from email.parser import BytesParser
import json
from pathlib import Path
import shutil
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import stage_notices  # noqa: E402


@pytest.fixture
def layout(tmp_path):
    source = stage_notices.ROOT.resolve()
    runtime = source / ".pixi/envs/default"
    node_modules = source / "node_modules"
    if not (runtime / "conda-meta").is_dir() or not (node_modules / "electron/dist/LICENSE").is_file():
        pytest.skip("Requires the installed locked release runtime and Electron distribution")
    return source, runtime, node_modules, tmp_path / "notices"


def conda_records(runtime):
    records = {}
    for path in (runtime / "conda-meta").glob("*.json"):
        record = json.loads(path.read_bytes())
        records[record["name"]] = (path, record)
    return records


def test_stages_every_component_and_indexes_it(layout):
    source, runtime, node_modules, output = layout
    result = stage_notices.stage(output, runtime=runtime, node_modules=node_modules, source=source)
    records = conda_records(runtime)
    expected = {
        "stingray-explorer/LICENSE": source / "LICENSE",
        "electron/LICENSE": node_modules / "electron/dist/LICENSE",
        "electron/LICENSES.chromium.html": node_modules / "electron/dist/LICENSES.chromium.html",
        "python/LICENSE.txt": stage_notices.python_licence(runtime),
        "npm/react/LICENSE": node_modules / "react/LICENSE",
    }
    openblas = records.get("libopenblas")
    if openblas:
        _, record = openblas
        licences = Path(record["extracted_package_dir"]) / "info/licenses"
        for file in stage_notices.walk_files(licences):
            expected[f"conda/libopenblas-{record['version']}/{file.relative_to(licences).as_posix()}"] = file
    # Actual installed notice fallback. The locked ptyprocess distribution
    # installs its licence in site-packages and omits the cache licence folder.
    for _, record in records.values():
        if (Path(record["extracted_package_dir"]) / "info/licenses").is_dir():
            continue
        for relative in record.get("files", []):
            file = runtime / relative
            if stage_notices.is_notice(file.name) and file.is_file():
                expected[f"conda/{record['name']}-{record['version']}/{stage_notices.safe(relative)}"] = file
    site = stage_notices.runtime_site_packages(runtime)
    stingray = sorted(site.glob("stingray-*.dist-info"))[-1]
    for file in stage_notices.walk_files(stingray):
        if stage_notices.is_notice(file.name):
            expected[f"sample-data/{file.name}"] = file
    # Preserve the non-conda Python path for any real distributions in the
    # installed release runtime, including installations with no INSTALLER.
    for metadata_path in site.glob("*.dist-info/METADATA"):
        package = metadata_path.parent
        installer = package / "INSTALLER"
        if installer.is_file() and installer.read_text().strip() == "conda":
            continue
        metadata = BytesParser(policy=policy.default).parsebytes(metadata_path.read_bytes())
        name = stage_notices.safe(f"{metadata['Name']}-{metadata['Version']}")
        for file in stage_notices.walk_files(package):
            relative = file.relative_to(package)
            if stage_notices.is_notice(file.name) or "licenses" in relative.parts:
                expected[f"python/{name}/{relative.as_posix()}"] = file

    for relative, original in expected.items():
        assert (output / relative).read_bytes() == original.read_bytes(), relative
    assert not (output / "npm/vitest").exists()
    python_version = records["python"][1]["version"]
    electron_version = json.loads((node_modules / "electron/package.json").read_bytes())["version"]
    index = (output / "THIRD_PARTY_NOTICES.md").read_text()
    assert f"| CPython | {python_version} |" in index
    assert f"| Electron and Chromium | {electron_version} |" in index
    assert "MIT (Stingray project licence; sample-data redistribution review pending)" in index
    assert "Per-file redistribution permissions and\nattribution must be confirmed before public release." in index
    assert len(result["declared_only"]) == sum("*declared licence only*" in row for row in index.splitlines() if row.startswith("| "))


def test_stages_actual_cached_wheel_notice(tmp_path):
    cache = Path.home() / ".cache/uv/archive-v0"
    candidates = sorted(cache.glob("*/stingray-2.2.dist-info")) if cache.is_dir() else []
    package = next((path for path in candidates if (path / "LICENSE.rst").is_file()), None)
    if package is None:
        pytest.skip("Requires an original cached Stingray 2.2 Python wheel distribution")
    components = stage_notices.pip_components(package.parent, tmp_path)
    component = next(entry for entry in components if entry["name"].lower() == "stingray" and entry["version"] == "2.2")
    output = tmp_path / "python/stingray-2.2/LICENSE.rst"
    assert output in component["files"]
    assert output.read_bytes() == (package / "LICENSE.rst").read_bytes()


def test_restaging_removes_stale_notices(layout):
    source, runtime, node_modules, output = layout
    stale = output / "npm/removed-package/LICENSE"
    stale.parent.mkdir(parents=True)
    shutil.copyfile(node_modules / "react/LICENSE", stale)
    stage_notices.stage(output, runtime=runtime, node_modules=node_modules, source=source)
    assert not stale.exists()
    assert (output / "npm/react/LICENSE").read_bytes() == (node_modules / "react/LICENSE").read_bytes()


def test_missing_electron_notice_fails_the_build(layout, tmp_path):
    source, runtime, node_modules, output = layout
    isolated = tmp_path / "node_modules"
    dist = isolated / "electron/dist"
    dist.mkdir(parents=True)
    shutil.copyfile(node_modules / "electron/package.json", isolated / "electron/package.json")
    for name in stage_notices.ELECTRON_NOTICES:
        shutil.copyfile(node_modules / "electron/dist" / name, dist / name)
    (dist / "LICENSES.chromium.html").unlink()
    with pytest.raises(stage_notices.NoticeError, match="Electron distribution notice"):
        stage_notices.stage(output, runtime=runtime, node_modules=isolated, source=source)
    assert (node_modules / "electron/dist/LICENSES.chromium.html").is_file()


def test_a_cleared_package_cache_fails_the_build(layout, tmp_path):
    source, runtime, node_modules, output = layout
    records = conda_records(runtime)
    python_path, _ = records["python"]
    name = "libsqlite" if "libsqlite" in records else next(name for name in records if name != "python")
    record_path, record = records[name]
    isolated = tmp_path / "runtime"
    metadata = isolated / "conda-meta"
    metadata.mkdir(parents=True)
    shutil.copyfile(python_path, metadata / python_path.name)
    licence = stage_notices.python_licence(runtime)
    private_licence = isolated / licence.relative_to(runtime)
    private_licence.parent.mkdir(parents=True)
    shutil.copyfile(licence, private_licence)
    site = stage_notices.runtime_site_packages(runtime)
    private_site = isolated / site.relative_to(runtime)
    private_site.parent.mkdir(parents=True, exist_ok=True)
    private_site.symlink_to(site, target_is_directory=True)

    original_cache = Path(record["extracted_package_dir"])
    cleared = tmp_path / "cache" / name
    cleared.mkdir(parents=True)
    shutil.copyfile(original_cache / "info/about.json", cleared / "about.json")
    record["extracted_package_dir"] = str(cleared)
    (metadata / record_path.name).write_text(json.dumps(record))
    shutil.rmtree(cleared)
    with pytest.raises(stage_notices.NoticeError, match=f"package cache no longer holds {name}"):
        stage_notices.stage(output, runtime=isolated, node_modules=node_modules, source=source)
    assert original_cache.is_dir()
    assert Path(json.loads(record_path.read_bytes())["extracted_package_dir"]) == original_cache


def test_refuses_to_replace_the_project(layout, tmp_path):
    source, runtime, node_modules, _ = layout
    isolated_source = tmp_path / "checkout"
    isolated_source.mkdir()
    shutil.copyfile(source / "LICENSE", isolated_source / "LICENSE")
    shutil.copyfile(source / "package.json", isolated_source / "package.json")
    with pytest.raises(stage_notices.NoticeError, match="build area"):
        stage_notices.stage(isolated_source.parent, runtime=runtime, node_modules=node_modules, source=isolated_source)
    assert (isolated_source / "LICENSE").read_bytes() == (source / "LICENSE").read_bytes()
