"""Remote-source policy and controlled operational failure regressions.

Ordinary transport qualification uses genuine NASA NICER metadata in
tests.check_remote_source_live. The controlled cases below use only in-process
resolver results, response metadata and HTTPX's non-network transport. They
verify failure handling without contacting any service or substituting mission
data. The original assertions remain in test_remote_source.legacy-reference.txt.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator, Sequence
from urllib.parse import parse_qs

import httpx
import pytest
import services.remote_source as remote_source_module
from services.remote_source import (
    CDS_SESAME_POLICY,
    GENERAL_HTTPS_POLICY,
    HEASARC_ARCHIVE_POLICY,
    HEASARC_TAP_POLICY,
    RemoteSourceClient,
    RemoteSourceError,
    RemoteSourcePeerError,
    RemoteSourcePolicyError,
    RemoteSourceRedirectError,
    RemoteSourceResolutionError,
    RemoteSourceSizeError,
    RemoteSourceTimeout,
    RemoteTimeouts,
    redact_remote_url,
)

ARCHIVE_HOST = "heasarc.gsfc.nasa.gov"
ARCHIVE_PATH = (
    "/FTP/nicer/data/obs/2019_12/2300020114/xti/event_cl/ni2300020114_0mpu7_cl.evt.gz"
)
ARCHIVE_URL = "https://" + ARCHIVE_HOST + ARCHIVE_PATH
TAP_QUERY = "SELECT * FROM nicermastr WHERE obsid = '2300020114'"
# Addresses below are inert metadata for the in-process transport only. The
# controlled resolver and explicit MockTransport never open a socket.
PUBLIC_ADDRESS = "93.184.216.34"
SECOND_ADDRESS = "1.1.1.1"
CONTROL_URL = "https://source.example.invalid/data"


class ControlledResolver:
    def __init__(self, addresses: Sequence[str] = (PUBLIC_ADDRESS,)) -> None:
        self.addresses = addresses
        self.calls: list[tuple[str, int]] = []

    async def __call__(self, host: str, port: int) -> Sequence[str]:
        self.calls.append((host, port))
        return self.addresses


class ControlledPeer:
    def __init__(self, address: str) -> None:
        self.address = address

    def get_extra_info(self, name: str):
        return (self.address, 443) if name == "server_addr" else None


class OperationalBody(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b"ok"


class TimedOutBody(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        raise httpx.ReadTimeout("controlled internal diagnostic")
        yield b""  # pragma: no cover - async iterator protocol


def controlled_response(status=200, *, headers=None, address=PUBLIC_ADDRESS, stream=None):
    return httpx.Response(
        status, headers=headers,
        stream=stream if stream is not None else OperationalBody(),
        extensions={"network_stream": ControlledPeer(address)},
    )


def controlled_client(handler, *, resolver=None, policy=GENERAL_HTTPS_POLICY, **kwargs):
    return RemoteSourceClient(
        policy,
        resolver=resolver if resolver is not None else ControlledResolver(),
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


def unexpected_request(request: httpx.Request) -> httpx.Response:
    pytest.fail("A rejected operational request reached the controlled transport")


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


@pytest.mark.asyncio
async def test_form_post_is_bounded_pinned_and_does_not_follow_redirects() -> None:
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return controlled_response(302, headers={"Location": "/xamin/vo/tap/sync"})

    source = controlled_client(handler, policy=HEASARC_TAP_POLICY)
    with pytest.raises(RemoteSourceRedirectError, match="not allowed"):
        await source.post_form_bytes(
            "https://heasarc.gsfc.nasa.gov/xamin/vo/tap/sync",
            {"REQUEST": "doQuery", "LANG": "ADQL", "MAXREC": 10, "QUERY": TAP_QUERY},
            max_bytes=100,
        )
    request, = seen
    assert request.method == "POST"
    assert request.url.host == PUBLIC_ADDRESS
    assert request.headers["host"] == ARCHIVE_HOST
    assert request.headers["content-type"] == "application/x-www-form-urlencoded"
    assert parse_qs(request.content.decode("ascii")) == {
        "REQUEST": ["doQuery"], "LANG": ["ADQL"], "MAXREC": ["10"], "QUERY": [TAP_QUERY],
    }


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


@pytest.mark.asyncio
async def test_dns_rejects_mixed_public_and_private_results() -> None:
    for rejected in ("10.0.0.1", "192.0.2.1"):
        resolver = ControlledResolver((PUBLIC_ADDRESS, rejected))
        source = controlled_client(unexpected_request, resolver=resolver)
        with pytest.raises(RemoteSourceResolutionError, match="non-public"):
            await source.fetch_bytes(CONTROL_URL, max_bytes=100)
        assert resolver.calls == [("source.example.invalid", 443)]


@pytest.mark.asyncio
async def test_empty_and_invalid_dns_results_fail_closed() -> None:
    for addresses, message in (((), "no addresses"), (("not-an-address",), "invalid address")):
        source = controlled_client(unexpected_request, resolver=ControlledResolver(addresses))
        with pytest.raises(RemoteSourceResolutionError, match=message):
            await source.fetch_bytes(CONTROL_URL, max_bytes=100)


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


@pytest.mark.asyncio
async def test_non_public_peer_is_rejected_after_dns_validation() -> None:
    source = controlled_client(lambda request: controlled_response(address="192.0.2.1"))
    with pytest.raises(RemoteSourcePeerError, match="non-public"):
        await source.fetch_bytes(CONTROL_URL, max_bytes=100)


@pytest.mark.asyncio
async def test_dns_rebinding_cannot_change_numeric_connection_target() -> None:
    # Verify the invariant from the actual constructed request. The controlled
    # transport only receives the already resolved, approved numeric address.
    resolver = ControlledResolver()
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return controlled_response()

    body, _ = await controlled_client(handler, resolver=resolver).fetch_bytes(CONTROL_URL, max_bytes=100)
    assert body == b"ok"
    request, = requests
    assert resolver.calls == [("source.example.invalid", 443)]
    assert request.url.host == PUBLIC_ADDRESS
    assert request.headers["Host"] == "source.example.invalid"
    assert request.extensions["sni_hostname"] == "source.example.invalid"


@pytest.mark.asyncio
async def test_approved_addresses_are_tried_by_numeric_ip_without_new_dns() -> None:
    resolver = ControlledResolver((PUBLIC_ADDRESS, SECOND_ADDRESS))
    hosts = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.host == SECOND_ADDRESS:
            raise httpx.ConnectError("controlled connection unavailable", request=request)
        return controlled_response()

    body, _ = await controlled_client(handler, resolver=resolver).fetch_bytes(CONTROL_URL, max_bytes=100)
    assert body == b"ok"
    assert hosts == [SECOND_ADDRESS, PUBLIC_ADDRESS]
    assert resolver.calls == [("source.example.invalid", 443)]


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


@pytest.mark.asyncio
async def test_archive_redirect_cannot_escape_exact_boundary() -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return controlled_response(302, headers={"Location": "/outside-archive"})

    source = controlled_client(handler, policy=HEASARC_ARCHIVE_POLICY)
    with pytest.raises(RemoteSourcePolicyError, match="path boundary"):
        await source.fetch_bytes(ARCHIVE_URL, max_bytes=100)
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_every_redirect_is_re_resolved_and_peer_validated() -> None:
    hosts = []
    resolution_calls = []

    async def resolve(host: str, port: int) -> Sequence[str]:
        resolution_calls.append((host, port))
        return (PUBLIC_ADDRESS,) if host == "source.example.invalid" else (SECOND_ADDRESS,)

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append((request.headers["Host"], request.url.host))
        if len(hosts) == 1:
            return controlled_response(302, headers={"Location": "https://next.example.invalid/final?marker=hidden"})
        return controlled_response(address=SECOND_ADDRESS)

    body, info = await controlled_client(handler, resolver=resolve).fetch_bytes(CONTROL_URL, max_bytes=100)
    assert body == b"ok"
    assert hosts == [("source.example.invalid", PUBLIC_ADDRESS), ("next.example.invalid", SECOND_ADDRESS)]
    assert resolution_calls == [("source.example.invalid", 443), ("next.example.invalid", 443)]
    assert info.redirect_count == 1
    assert info.display_url == "https://next.example.invalid/final"

    # A missing or mismatched peer on a subsequent response is rejected by
    # the same production verification, using only in-process metadata.
    hosts.clear()
    resolution_calls.clear()

    def invalid_peer(request: httpx.Request) -> httpx.Response:
        if not hosts:
            hosts.append(request.headers["Host"])
            return controlled_response(302, headers={"Location": "https://next.example.invalid/final"})
        hosts.append(request.headers["Host"])
        return controlled_response(address=PUBLIC_ADDRESS)

    with pytest.raises(RemoteSourcePeerError, match="pinned address"):
        await controlled_client(invalid_peer, resolver=resolve).fetch_bytes(CONTROL_URL, max_bytes=100)
    assert hosts == ["source.example.invalid", "next.example.invalid"]


@pytest.mark.asyncio
async def test_redirect_to_private_dns_target_is_rejected_before_second_request() -> None:
    requests = []

    async def resolve(host: str, port: int) -> Sequence[str]:
        # A non-public address is only a validation input, never a connection.
        return (PUBLIC_ADDRESS,) if host == "source.example.invalid" else ("192.0.2.1",)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return controlled_response(302, headers={"Location": "https://next.example.invalid/final"})

    with pytest.raises(RemoteSourceResolutionError, match="non-public"):
        await controlled_client(handler, resolver=resolve).fetch_bytes(CONTROL_URL, max_bytes=100)
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_redirect_cannot_downgrade_to_http() -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return controlled_response(302, headers={"Location": "http://source.example.invalid/plaintext"})

    with pytest.raises(RemoteSourcePolicyError, match="HTTPS"):
        await controlled_client(handler).fetch_bytes(CONTROL_URL, max_bytes=100)
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_redirect_limit_and_missing_location_are_bounded() -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return controlled_response(302, headers={"Location": "/again"})

    with pytest.raises(RemoteSourceRedirectError, match="limit"):
        await controlled_client(handler, max_redirects=2).fetch_bytes(CONTROL_URL, max_bytes=100)
    assert len(requests) == 3

    source = controlled_client(lambda request: controlled_response(302))
    with pytest.raises(RemoteSourceRedirectError, match="missing Location"):
        await source.fetch_bytes(CONTROL_URL, max_bytes=100)


@pytest.mark.asyncio
async def test_non_identity_content_encoding_is_rejected() -> None:
    source = controlled_client(lambda request: controlled_response(headers={"Content-Encoding": "gzip"}))
    with pytest.raises(RemoteSourceError, match="identity encoding"):
        await source.fetch_bytes(CONTROL_URL, max_bytes=100)


@pytest.mark.asyncio
async def test_monotonic_total_deadline_covers_dns() -> None:
    elapsed = 0.0

    def clock() -> float:
        return elapsed

    async def resolve(host: str, port: int) -> Sequence[str]:
        nonlocal elapsed
        elapsed = 2.0
        return (PUBLIC_ADDRESS,)

    source = controlled_client(unexpected_request, resolver=resolve, clock=clock, timeouts=RemoteTimeouts(total=1.0))
    with pytest.raises(RemoteSourceTimeout, match="deadline"):
        await source.fetch_bytes(CONTROL_URL, max_bytes=100)


@pytest.mark.asyncio
async def test_httpx_read_timeout_is_sanitized() -> None:
    source = controlled_client(lambda request: controlled_response(stream=TimedOutBody()))
    with pytest.raises(RemoteSourceTimeout, match="Remote read timed out") as caught:
        await source.fetch_bytes(CONTROL_URL + "?marker=hidden", max_bytes=100)
    assert "marker" not in str(caught.value)
    assert "hidden" not in str(caught.value)
    assert "controlled internal diagnostic" not in str(caught.value)
    assert caught.value.__cause__ is None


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
