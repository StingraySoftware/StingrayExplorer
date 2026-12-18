"""Grant-bound portable configuration and immutable report exports."""

import json
from pathlib import Path

from pydantic import ValidationError

from models.dashboard import DashboardConfig
from .dashboard_service import MAX_REPORT_BYTES
from .secure_publication import open_secure_publication
from .utility_helpers import open_verified_read_grant

MAX_CONFIG_BYTES = 64 * 1024


def _unique_keys(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("Duplicate dashboard configuration field")
        result[key] = value
    return result


def _json_only(path):
    if Path(path).suffix.lower() != ".json":
        raise ValueError("Choose a .json file")


def read_config(path, grant):
    _json_only(path)
    with open_verified_read_grant(path, grant) as source:
        raw = source.stream.read(MAX_CONFIG_BYTES + 1)
    if len(raw) > MAX_CONFIG_BYTES:
        raise ValueError("Dashboard configurations must fit in 64 KiB")
    try:
        document = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_keys)
        return DashboardConfig.model_validate(document)
    except ValidationError as exc:
        # Never echo input data from an unrelated file in the response.
        issue = exc.errors(include_input=False)[0]
        raise ValueError(f"Invalid dashboard configuration. {issue['msg']}") from exc
    except (UnicodeError, RecursionError, json.JSONDecodeError) as exc:
        raise ValueError("Expected a UTF-8 JSON dashboard configuration") from exc


def write_dashboard(path, grant, document):
    _json_only(path)
    config = isinstance(document, DashboardConfig)
    data = document.model_dump(mode="json", exclude_none=True)
    raw = json.dumps(data, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > (MAX_CONFIG_BYTES if config else MAX_REPORT_BYTES):
        raise ValueError(
            "Dashboard configuration exceeds 64 KiB"
            if config
            else "Report exceeds 6 MiB"
        )
    return _publish_bytes(path, grant, raw, ".json")


def _publish_bytes(path, grant, raw, extension):
    with open_secure_publication(path, grant) as publication:
        publication.assert_destination_available()
        publication.reserve_staging(extension)
        with publication.open_writer("wb", encoding=None) as stream:
            stream.write(raw)
        with publication.open_reader("rb", encoding=None) as stream:
            if stream.read(len(raw) + 1) != raw:
                raise ValueError("Dashboard verification failed")
        if publication.verified_size() != len(raw):
            raise ValueError("Dashboard file size changed")
        warnings = publication.publish()
    return len(raw), warnings


def write_replay_script(path, grant, report):
    from .dashboard_replay import fingerprint

    if Path(path).suffix.lower() != ".py":
        raise ValueError("Choose a .py file for the Python replay")
    if report.failures == len(report.observations) * len(report.config.panels):
        raise ValueError("Run at least one successful panel before exporting a replay")
    # Keep paths, object names, plot labels and all report content out of code.
    script = f'''"""Recompute the dashboard in the matching saved Stingray Explorer project.

Run with the project's Python interpreter and a trusted source checkout.
python -I replay.py /path/to/StingrayExplorer/python-backend analysis.srproj
"""
import argparse
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backend", type=Path, help="Trusted python-backend source directory")
    parser.add_argument("project", type=Path, help="Project containing the original dashboard")
    args = parser.parse_args()
    if not (args.backend / "services" / "dashboard_replay.py").is_file():
        parser.error("Choose the matching Stingray Explorer python-backend directory")
    sys.path.insert(0, str(args.backend.resolve()))
    from services.dashboard_replay import replay

    return replay(args.project, "{fingerprint(report)}")


if __name__ == "__main__":
    main()
'''
    return _publish_bytes(path, grant, script.encode("ascii"), ".py")
