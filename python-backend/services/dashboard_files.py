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
    with open_secure_publication(path, grant) as publication:
        publication.assert_destination_available()
        publication.reserve_staging(".json")
        with publication.open_writer("wb", encoding=None) as stream:
            stream.write(raw)
        with publication.open_reader("rb", encoding=None) as stream:
            if stream.read(len(raw) + 1) != raw:
                raise ValueError("Dashboard verification failed")
        if publication.verified_size() != len(raw):
            raise ValueError("Dashboard file size changed")
        warnings = publication.publish()
    return len(raw), warnings
