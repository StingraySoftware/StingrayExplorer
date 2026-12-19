"""Validate semantic release versions and their numeric macOS bundle version."""

import re


# Same SemVer form accepted by release_tag.mjs, without build metadata.
_NUMBER = r"(?:0|[1-9][0-9]*)"
_PRERELEASE = r"(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)"
_RELEASE = re.compile(rf"{_NUMBER}\.{_NUMBER}\.{_NUMBER}(?:-{_PRERELEASE}(?:\.{_PRERELEASE})*)?", re.ASCII)


def require_release_version(value):
    if not isinstance(value, str) or not _RELEASE.fullmatch(value):
        raise ValueError("Invalid application version in distribution evidence")
    return value


def macos_application_version(info):
    """Use the full release label while checking Apple's numeric bundle version.

    Older stable bundles recorded just the numeric version in their plist.
    Preview bundles additionally retain the exact packaged application version.
    """
    numeric = info.get("CFBundleShortVersionString")
    release = require_release_version(info.get("StingrayExplorerVersion", numeric))
    if numeric != release.partition("-")[0]:
        raise ValueError("The macOS bundle version disagrees with the application version")
    return release
