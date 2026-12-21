"""Compare supplemental notices with the actual locked packages and source texts."""

import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import stage_notices  # noqa: E402


def tree_digest(directory):
    return {
        path.relative_to(directory): hashlib.sha256(path.read_bytes()).digest()
        for path in directory.rglob("*") if path.is_file()
    }


def test_locked_notice_supplements(tmp_path):
    source = stage_notices.ROOT
    runtime = source / ".pixi/envs/default"
    node_modules = source / "node_modules"
    if not (runtime / "conda-meta").is_dir() or not (node_modules / "electron/dist/LICENSE").is_file():
        pytest.skip("Requires the installed locked release runtime and npm packages")
    output = tmp_path / "notices"
    resources = stage_notices.NOTICE_RESOURCES
    result = stage_notices.stage(output, source=source, runtime=runtime, node_modules=node_modules)
    lock = json.loads((source / "package-lock.json").read_bytes())["packages"]
    rules = json.loads((resources / "reviewed_npm.json").read_bytes())
    checked = set()
    for key, entry in lock.items():
        if not key or entry.get("dev") or entry.get("devOptional"):
            continue
        package = source / key
        if not (package / "package.json").is_file():
            continue
        manifest = json.loads((package / "package.json").read_bytes())
        identity = f"{manifest.get('name')}@{manifest.get('version')}"
        rule = rules.get(identity)
        if not rule or rule["integrity"] != entry.get("integrity"):
            continue
        checked.add(identity)
        component = f"{manifest['name']} {manifest['version']}"
        target = output / "npm" / stage_notices.safe(key.replace("node_modules/", "").replace("/", "__"))
        if not ("file" in rule or "resource" in rule):
            assert component in result["declared_only"]
            assert component in result["review_required"]
            continue
        original = (package / rule["file"]).read_bytes()
        assert hashlib.sha256(original).hexdigest() == rule["sha256"]
        assert component not in result["declared_only"]
        if "resource" in rule:
            resource = resources / rule["resource"]
            assert (target / resource.name).read_bytes() == resource.read_bytes()
        elif "lines" in rule:
            first, last = rule["lines"]
            expected = b"".join(original.splitlines(keepends=True)[first - 1:last])
            assert (target / f"{Path(rule['file']).name}-notice.txt").read_bytes() == expected
        else:
            assert (target / Path(rule["file"]).name).read_bytes() == original
        if "terms" in rule:
            assert (output / "standard-licence-terms" / rule["terms"]).read_bytes() == (resources / "standard" / rule["terms"]).read_bytes()
        assert (component in result["review_required"]) == ("review" in rule)
    if not checked:
        pytest.skip("No previously reviewed npm versions in this dependency lock")

    records = {}
    for path in (runtime / "conda-meta").glob("*.json"):
        record = json.loads(path.read_bytes())
        records[record["name"]] = record
    credit = "Stingray Explorer is based in part on the work of the FreeType Team (https://freetype.org/)."
    assert (credit in (output / "THIRD_PARTY_NOTICES.md").read_text()) == bool(
        {"freetype", "libfreetype", "libfreetype6"}.intersection(records)
    )
    for name in ("libfreetype", "libfreetype6"):
        record = records.get(name, {})
        parent = records.get("freetype", {})
        if record.get("version") == parent.get("version") == "2.14.3":
            original = Path(parent["extracted_package_dir"]) / "info/licenses"
            target = output / "conda" / f"{name}-2.14.3"
            for relative in ("docs/FTL.TXT", "docs/GPLv2.TXT"):
                assert (target / relative).read_bytes() == (original / relative).read_bytes()
            assert f"{name} 2.14.3" in result["review_required"]
    for name in ("libgcc", "libgfortran", "libgfortran5"):
        if records.get(name, {}).get("version") == "16.2.0":
            target = output / "conda" / f"{name}-16.2.0"
            for filename in ("COPYING.RUNTIME", "COPYING3"):
                assert (target / filename).read_bytes() == (resources / "gcc-16.2.0" / filename).read_bytes()
            assert f"{name} 16.2.0" in result["review_required"]
    sqlite = records.get("libsqlite", {})
    if sqlite.get("version") == "3.54.1":
        headers = [path for path in sqlite["files"] if path in {"include/sqlite3.h", "Library/include/sqlite3.h"}]
        assert len(headers) == 1
        header = Path(sqlite["extracted_package_dir"]) / headers[0]
        expected = b"".join(header.read_bytes().splitlines(keepends=True)[:9])
        assert hashlib.sha256(expected).hexdigest() == "fa1f26185c2210e7b6e333829a03b8ca6a4180b36381d4b1b6dc1c09077c2f87"
        assert (output / "conda/libsqlite-3.54.1/sqlite3.h-notice.txt").read_bytes() == expected
        assert "libsqlite 3.54.1" not in result["declared_only"]
    assert (output / "NOTICE_PROVENANCE.md").is_file()
    before = tree_digest(output)
    assert stage_notices.stage(output, source=source, runtime=runtime, node_modules=node_modules) == result
    assert tree_digest(output) == before
