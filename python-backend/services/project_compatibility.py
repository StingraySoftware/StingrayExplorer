"""Explicit project compatibility policy and lossless runtime-default migration.

Saved scientific values win over runtime defaults. No calculations are rerun and
no historical result identity or software-version provenance is rewritten.
"""

from copy import deepcopy
from datetime import datetime, timezone
import warnings

from packaging.version import Version, InvalidVersion
import stingray
from stingray.bispectrum import Bispectrum

SUPPORTED = frozenset(
    [Version(f"2.2.{patch}") for patch in (*range(8), 9, 10)]
    + [Version(f"2.3.{patch}") for patch in range(3)]
)
POLICY = "stingray-explorer.project-compatibility.v1"


# Earlier readers accept up to 1000 dictionaries and retain each one
# verbatim. Keep small histories flat. For long histories use a single
# level of bounded pages so older clients also retain the full provenance.
_HISTORY_PAGE = "stingray-explorer.compatibility-page.v1"
_PAGE_SIZE = 1000


def _check_entries(entries):
    if not isinstance(entries, list) or any(
        not isinstance(item, dict) for item in entries
    ):
        raise ValueError("Invalid project compatibility history")
    if len(entries) > _PAGE_SIZE**2:
        raise ValueError("Project compatibility history exceeds the supported limit")


def pack_history(reports):
    _check_entries(reports)
    if len(reports) < _PAGE_SIZE:
        # Metadata is serialized after releasing the workspace lock.
        return list(reports)
    return [
        {"schema": _HISTORY_PAGE, "reports": reports[i : i + _PAGE_SIZE]}
        for i in range(0, len(reports), _PAGE_SIZE)
    ]


def unpack_history(entries):
    _check_entries(entries)
    # Older writers could save oversized flat lists that their own reader
    # then rejected. Recover those only for actual v1 report structures,
    # within the existing project byte limits. Never expand nested pages.
    if len(entries) > _PAGE_SIZE and not all(
        item.get("policy") == POLICY
        and isinstance(item.get("opened_at"), str)
        and isinstance(item.get("actions"), list)
        and isinstance(item.get("source_stingray_version"), str)
        and isinstance(item.get("runtime_stingray_version"), str)
        and "schema" not in item
        for item in entries
    ):
        raise ValueError("Project compatibility history exceeds the supported limit")
    reports = []
    for item in entries:
        if item.get("schema") != _HISTORY_PAGE:
            reports.append(item)
            continue
        page = item.get("reports")
        _check_entries(page)
        if (
            set(item) != {"schema", "reports"}
            or not 1 <= len(page) <= _PAGE_SIZE
            or any(report.get("schema") == _HISTORY_PAGE for report in page)
        ):
            raise ValueError("Invalid project compatibility history page")
        reports.extend(page)
    return reports


def checked_version(value):
    if not isinstance(value, str):
        raise ValueError("Project Stingray version is missing or invalid")
    try:
        version = Version(value)
    except InvalidVersion as error:
        raise ValueError("Invalid project Stingray version") from error
    if (
        version.is_prerelease
        or version.is_devrelease
        or version.local
        or version not in SUPPORTED
    ):
        raise ValueError(
            f"Unsupported Stingray version '{value}'; supported project versions are released 2.2 through 2.2.10 (excluding 2.2.8), and 2.3.0 through 2.3.2"
        )
    return version


def compatibility(source, runtime=None):
    runtime = stingray.__version__ if runtime is None else runtime
    checked_version(source)
    checked_version(runtime)
    return {
        "policy": POLICY,
        "source_stingray_version": source,
        "runtime_stingray_version": runtime,
        "cross_version": Version(source) != Version(runtime),
        "opened_at": datetime.now(timezone.utc).isoformat(),
        "actions": [],
    }


def migrate_defaults(state, report, classes):
    """Supply newly introduced defaults without overwriting a saved attribute.

    Visit nested light curves and spectra too. Bispectrum has no empty
    constructor; its complete saved numerical state is retained verbatim.
    """
    seen = set()
    templates = {}

    def visit(value):
        if id(value) in seen:
            return
        seen.add(id(value))
        if type(value) in classes.values():
            cls = type(value)
            if cls is not Bispectrum:
                if cls not in templates:
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore")
                        templates[cls] = vars(cls())
                missing = sorted(set(templates[cls]) - set(vars(value)))
                for name in missing:
                    vars(value)[name] = deepcopy(templates[cls][name])
                if missing:
                    report["actions"].append(
                        {"object_type": cls.__name__, "added_defaults": missing}
                    )
            for child in list(vars(value).values()):
                visit(child)
        elif isinstance(value, dict):
            for child in value.values():
                visit(child)
        elif isinstance(value, (list, tuple)):
            for child in value:
                visit(child)

    visit(state)
    return report
