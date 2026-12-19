"""Portable remote-source security checks and retained rare failure regressions.

Ordinary transport, redirect and cancellation qualification uses genuine NASA
NICER metadata in tests.check_remote_source_live. Unavailable adverse conditions
have individually reported pending gates below. Their original assertions are
preserved as inert text in test_remote_source.legacy-reference.txt.
"""

from __future__ import annotations

import sys

import pytest
import services.remote_source as remote_source_module
from services.remote_source import (
    CDS_SESAME_POLICY,
    GENERAL_HTTPS_POLICY,
    HEASARC_ARCHIVE_POLICY,
    HEASARC_TAP_POLICY,
    RemoteSourceClient,
    RemoteSourcePolicyError,
    RemoteSourceResolutionError,
    RemoteSourceSizeError,
    RemoteTimeouts,
    redact_remote_url,
)

ARCHIVE_HOST = "heasarc.gsfc.nasa.gov"
ARCHIVE_PATH = (
    "/FTP/nicer/data/obs/2019_12/2300020114/xti/event_cl/ni2300020114_0mpu7_cl.evt.gz"
)
ARCHIVE_URL = "https://" + ARCHIVE_HOST + ARCHIVE_PATH
TAP_QUERY = "SELECT * FROM nicermastr WHERE obsid = '2300020114'"


async def refused_before_network(operation, exception, *, match=None):
    calls = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code in (
            remote_source_module.default_resolver.__code__,
            RemoteSourceClient._send.__code__,
        ):
            calls.append(frame.f_code.co_name)

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        with pytest.raises(exception, match=match):
            await operation
    finally:
        sys.setprofile(previous)
    assert not calls, calls


@pytest.mark.parametrize(
    "url",
    [
        f"http://{ARCHIVE_HOST}{ARCHIVE_PATH}",
        f"ftp://{ARCHIVE_HOST}{ARCHIVE_PATH}",
        f"https://public:marker@{ARCHIVE_HOST}{ARCHIVE_PATH}",
        ARCHIVE_URL + "#section",
        ARCHIVE_URL + "#",
        f"https://{ARCHIVE_HOST}:444{ARCHIVE_PATH}",
        f"https://{ARCHIVE_HOST}:0443{ARCHIVE_PATH}",
        f"https://{ARCHIVE_HOST}:{ARCHIVE_PATH}",
        f"https://{ARCHIVE_HOST}\\@evil.test{ARCHIVE_PATH}",
        f"https://{ARCHIVE_HOST}/%0d%0aX-Test:yes",
        " " + ARCHIVE_URL,
        f"https://{ARCHIVE_HOST}/%zz",
        f"https://{ARCHIVE_HOST}.{ARCHIVE_PATH}",
    ],
)
@pytest.mark.asyncio
async def test_invalid_urls_are_rejected_before_transport(url: str) -> None:
    await refused_before_network(
        RemoteSourceClient().fetch_bytes(url, max_bytes=100), RemoteSourcePolicyError
    )


@pytest.mark.asyncio
async def test_remote_url_length_is_bounded_before_resolution_or_transport() -> None:
    await refused_before_network(
        RemoteSourceClient().fetch_bytes(ARCHIVE_URL + "a" * 4096, max_bytes=100),
        RemoteSourcePolicyError,
        match="canonical string",
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://heasarc.gsfc.nasa.gov/xamin/vo/tap/sync/extra",
        "https://heasarc.gsfc.nasa.gov/xamin/vo/tap/%73ync",
        "https://attacker.example/xamin/vo/tap/sync",
    ],
)
@pytest.mark.asyncio
async def test_archive_search_policies_require_exact_host_and_path(url: str) -> None:
    source = RemoteSourceClient(HEASARC_TAP_POLICY)
    await refused_before_network(
        source.post_form_bytes(url, {"QUERY": TAP_QUERY}, max_bytes=100),
        RemoteSourcePolicyError,
    )
    cds = RemoteSourceClient(CDS_SESAME_POLICY)
    await refused_before_network(
        cds.fetch_text(
            "https://cds.unistra.fr/cgi-bin/nph-sesame/SNV/extra?HD%2020630",
            max_bytes=100,
        ),
        RemoteSourcePolicyError,
    )


def test_form_post_is_bounded_pinned_and_does_not_follow_redirects() -> None:
    pytest.skip(
        "Genuine HEASARC TAP POST redirect is unavailable; original assertions retained in test_remote_source.legacy-reference.txt"
    )


@pytest.mark.asyncio
async def test_form_request_size_is_checked_before_dns_or_transport() -> None:
    source = RemoteSourceClient(HEASARC_TAP_POLICY)
    await refused_before_network(
        source.post_form_bytes(
            "https://heasarc.gsfc.nasa.gov/xamin/vo/tap/sync",
            {"QUERY": TAP_QUERY},
            max_bytes=100,
            max_request_bytes=10,
        ),
        RemoteSourceSizeError,
    )


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "169.254.169.254",
        "224.0.0.1",
        "0.0.0.0",
        "192.0.2.1",
        "::1",
        "fc00::1",
        "fe80::1",
        "ff02::1",
        "::",
        "2001:db8::1",
        "::ffff:127.0.0.1",
    ],
)
@pytest.mark.asyncio
async def test_non_public_literal_address_classes_are_rejected(address: str) -> None:
    host = f"[{address}]" if ":" in address else address
    await refused_before_network(
        RemoteSourceClient().fetch_bytes(
            f"https://{host}{ARCHIVE_PATH}", max_bytes=100
        ),
        RemoteSourceResolutionError,
        match="non-public",
    )


def test_dns_rejects_mixed_public_and_private_results() -> None:
    pytest.skip(
        "Genuine mixed public/private DNS answer is unavailable; original assertions retained in test_remote_source.legacy-reference.txt"
    )


def test_empty_and_invalid_dns_results_fail_closed() -> None:
    pytest.skip(
        "Genuine empty or malformed DNS address results are unavailable; original assertions retained in test_remote_source.legacy-reference.txt"
    )


@pytest.mark.asyncio
async def test_real_localhost_resolution_is_rejected() -> None:
    calls = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code in (
            remote_source_module.default_resolver.__code__,
            RemoteSourceClient._send.__code__,
        ):
            calls.append(frame.f_code.co_name)

    # Localhost exercises the real resolver's loopback result without making
    # a request to any service on this machine.
    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        source = RemoteSourceClient()
        with pytest.raises(RemoteSourceResolutionError, match="non-public"):
            await source.fetch_bytes("https://localhost" + ARCHIVE_PATH, max_bytes=100)
    finally:
        sys.setprofile(previous)
    assert calls and set(calls) == {"default_resolver"}


def test_non_public_peer_is_rejected_after_dns_validation() -> None:
    pytest.skip(
        "Genuine non-public connected peer after approved DNS is unavailable; original assertions retained in test_remote_source.legacy-reference.txt"
    )


def test_dns_rebinding_cannot_change_numeric_connection_target() -> None:
    pytest.skip(
        "Genuine hostile DNS rebind after validation is unavailable; original assertions retained in test_remote_source.legacy-reference.txt"
    )


def test_approved_addresses_are_tried_by_numeric_ip_without_new_dns() -> None:
    pytest.skip(
        "Genuine first-approved-address failure followed by alternate-address success is unavailable; original assertions retained in test_remote_source.legacy-reference.txt"
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com" + ARCHIVE_PATH,
        f"https://{ARCHIVE_HOST}" + ARCHIVE_PATH.replace("/FTP/", "/ftp/", 1),
        f"https://{ARCHIVE_HOST}/FTP",
        f"https://{ARCHIVE_HOST}/FTP/../cgi-bin/query",
        f"https://{ARCHIVE_HOST}/FTP/%2e%2e/cgi-bin/query",
        f"https://{ARCHIVE_HOST}" + ARCHIVE_PATH.replace("/FTP/", "/FTP%2f", 1),
        f"https://{ARCHIVE_HOST}.evil.test{ARCHIVE_PATH}",
        f"https://{ARCHIVE_HOST}.{ARCHIVE_PATH}",
    ],
)
@pytest.mark.asyncio
async def test_archive_policy_has_exact_host_port_and_path_boundary(url: str) -> None:
    await refused_before_network(
        RemoteSourceClient(HEASARC_ARCHIVE_POLICY).fetch_bytes(url, max_bytes=100),
        RemoteSourcePolicyError,
    )


def test_archive_policy_accepts_implicit_or_explicit_default_port() -> None:
    for url in (
        ARCHIVE_URL,
        f"https://{ARCHIVE_HOST}:443{ARCHIVE_PATH}",
    ):
        request, display, host, port = remote_source_module._parse_url(
            url, HEASARC_ARCHIVE_POLICY
        )
        assert host == request.host == ARCHIVE_HOST and port == 443
        assert display == url


def test_archive_redirect_cannot_escape_exact_boundary() -> None:
    pytest.skip(
        "Genuine HEASARC redirect outside the archive path is unavailable; original assertions retained in test_remote_source.legacy-reference.txt"
    )


def test_every_redirect_is_re_resolved_and_peer_validated() -> None:
    pytest.skip(
        "Genuine cross-host redirect between authorized public sources is unavailable; original assertions retained in test_remote_source.legacy-reference.txt"
    )


def test_redirect_to_private_dns_target_is_rejected_before_second_request() -> None:
    pytest.skip(
        "Genuine public redirect resolving to private DNS is unavailable; original assertions retained in test_remote_source.legacy-reference.txt"
    )


def test_redirect_cannot_downgrade_to_http() -> None:
    pytest.skip(
        "Genuine HTTPS archive redirect to HTTP is unavailable; original assertions retained in test_remote_source.legacy-reference.txt"
    )


def test_redirect_limit_and_missing_location_are_bounded() -> None:
    pytest.skip(
        "Genuine multiple-hop redirect over the bound and redirect missing Location are unavailable; original assertions retained in test_remote_source.legacy-reference.txt"
    )


def test_non_identity_content_encoding_is_rejected() -> None:
    pytest.skip(
        "Genuine archive response ignoring identity encoding is unavailable; original assertions retained in test_remote_source.legacy-reference.txt"
    )


def test_monotonic_total_deadline_covers_dns() -> None:
    pytest.skip(
        "Genuine total deadline expiry while DNS is in progress is unavailable; original assertions retained in test_remote_source.legacy-reference.txt"
    )


def test_httpx_read_timeout_is_sanitized() -> None:
    pytest.skip(
        "Genuine remote response body stall triggering read timeout is unavailable; original assertions retained in test_remote_source.legacy-reference.txt"
    )


def test_redaction_never_includes_userinfo_query_or_fragment() -> None:
    display = redact_remote_url(
        f"https://public:marker@{ARCHIVE_HOST}:443{ARCHIVE_PATH}?qualification=redact#fragment"
    )
    assert display == f"https://{ARCHIVE_HOST}:443{ARCHIVE_PATH}"
    assert "public" not in display
    assert "marker" not in display
    assert "qualification" not in display
    assert "redact" not in display
    assert "fragment" not in display


def test_unicode_url_is_canonicalized_without_treating_utf8_as_controls() -> None:
    request, display, host, port = remote_source_module._parse_url(
        "https://b\N{LATIN SMALL LETTER U WITH DIAERESIS}cher.example/\N{LATIN SMALL LETTER U WITH DIAERESIS}ber",
        GENERAL_HTTPS_POLICY,
    )
    assert host == request.raw_host.decode("ascii") == "xn--bcher-kva.example"
    assert port == 443
    assert display.endswith("/\N{LATIN SMALL LETTER U WITH DIAERESIS}ber")


def test_timeout_and_client_bounds_validate_configuration() -> None:
    with pytest.raises(ValueError, match="total timeout"):
        RemoteTimeouts(total=0)
    with pytest.raises(ValueError, match="total timeout"):
        RemoteTimeouts(total=float("inf"))
    with pytest.raises(ValueError, match="read timeout"):
        RemoteTimeouts(read=float("nan"))
    with pytest.raises(ValueError, match="connect timeout"):
        RemoteTimeouts(connect=True)
    with pytest.raises(ValueError, match="max_redirects"):
        RemoteSourceClient(max_redirects=-1)
    with pytest.raises(ValueError, match="max_redirects"):
        RemoteSourceClient(max_redirects=True)
    with pytest.raises(ValueError, match="max_redirects"):
        RemoteSourceClient(max_redirects=11)
    with pytest.raises(ValueError, match="chunk_size"):
        RemoteSourceClient(chunk_size=0)
    with pytest.raises(ValueError, match="chunk_size"):
        RemoteSourceClient(chunk_size=True)
    with pytest.raises(ValueError, match="chunk_size"):
        RemoteSourceClient(chunk_size=1024 * 1024 + 1)
