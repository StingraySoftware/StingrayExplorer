"""Portable remote-source security checks and retained rare failure regressions.

Ordinary transport, redirect and cancellation qualification uses genuine NASA
NICER metadata in tests.check_remote_source_live. The remaining transport
substitutions below exercise specific adverse resolver, peer and server behavior
that the real archive did not expose. They are retained until those exact gates
have a real counterpart.
"""

from __future__ import annotations

import ipaddress
from collections.abc import AsyncIterator, Sequence
import sys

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

PUBLIC_IP = "93.184.216.34"
SECOND_PUBLIC_IP = "1.1.1.1"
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


class StaticResolver:
    def __init__(self, addresses: Sequence[str] = (PUBLIC_IP,)) -> None:
        self.addresses = addresses
        self.calls: list[tuple[str, int]] = []

    async def __call__(self, host: str, port: int) -> Sequence[str]:
        self.calls.append((host, port))
        return self.addresses


class HostResolver:
    def __init__(self, addresses: dict[str, Sequence[str]]) -> None:
        self.addresses = addresses
        self.calls: list[tuple[str, int]] = []

    async def __call__(self, host: str, port: int) -> Sequence[str]:
        self.calls.append((host, port))
        return self.addresses[host]


class PeerStream:
    def __init__(self, address: str | None, port: int = 443) -> None:
        self.address = address
        self.port = port

    def get_extra_info(self, info: str):
        if info == "server_addr" and self.address is not None:
            return (self.address, self.port)
        return None


class ChunkStream(httpx.AsyncByteStream):
    def __init__(self, chunks: Sequence[bytes], on_chunk=None) -> None:
        self.chunks = chunks
        self.on_chunk = on_chunk

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for index, chunk in enumerate(self.chunks):
            if self.on_chunk is not None:
                self.on_chunk(index)
            yield chunk


class FailingReadStream(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        raise httpx.ReadTimeout(
            "read secret",
            request=httpx.Request(
                "GET", "https://example.com/data?secret=must-not-leak"
            ),
        )
        yield b""  # pragma: no cover - keeps this an async generator


def response(
    status: int = 200,
    *,
    body: bytes | httpx.AsyncByteStream = b"ok",
    headers: dict[str, str] | None = None,
    peer: str | None = PUBLIC_IP,
    peer_port: int = 443,
) -> httpx.Response:
    extensions = {}
    if peer is not None:
        extensions["network_stream"] = PeerStream(peer, peer_port)
    if isinstance(body, bytes):
        body = ChunkStream((body,))
    return httpx.Response(status, stream=body, headers=headers, extensions=extensions)


def client_for(
    handler,
    *,
    resolver=None,
    policy=GENERAL_HTTPS_POLICY,
    **kwargs,
) -> RemoteSourceClient:
    return RemoteSourceClient(
        policy,
        resolver=resolver or StaticResolver(),
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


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
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return response(
            302,
            headers={"Location": "https://heasarc.gsfc.nasa.gov/xamin/vo/tap/sync"},
            peer=PUBLIC_IP,
        )

    source = client_for(handler, policy=HEASARC_TAP_POLICY)
    with pytest.raises(RemoteSourceRedirectError, match="not allowed"):
        await source.post_form_bytes(
            "https://heasarc.gsfc.nasa.gov/xamin/vo/tap/sync",
            {"REQUEST": "doQuery", "LANG": "ADQL", "MAXREC": 10, "QUERY": "SELECT 1"},
            max_bytes=100,
        )

    assert len(seen) == 1
    assert seen[0].method == "POST"
    assert seen[0].url.host == PUBLIC_IP
    assert seen[0].headers["host"] == "heasarc.gsfc.nasa.gov"
    assert seen[0].headers["content-type"] == "application/x-www-form-urlencoded"
    assert seen[0].content == b"REQUEST=doQuery&LANG=ADQL&MAXREC=10&QUERY=SELECT+1"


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
    source = client_for(
        lambda request: response(),
        resolver=StaticResolver((PUBLIC_IP, "127.0.0.1")),
    )
    with pytest.raises(RemoteSourceResolutionError, match="non-public"):
        await source.fetch_bytes("https://example.com/data", max_bytes=100)


@pytest.mark.asyncio
async def test_empty_and_invalid_dns_results_fail_closed() -> None:
    empty = client_for(lambda request: response(), resolver=StaticResolver(()))
    with pytest.raises(RemoteSourceResolutionError, match="no addresses"):
        await empty.fetch_bytes("https://example.com/data", max_bytes=100)

    invalid = client_for(
        lambda request: response(), resolver=StaticResolver(("not-an-ip",))
    )
    with pytest.raises(RemoteSourceResolutionError, match="invalid address"):
        await invalid.fetch_bytes("https://example.com/data", max_bytes=100)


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
async def test_actual_peer_must_be_public_and_match_validated_dns() -> None:
    private_peer = client_for(
        lambda request: response(peer="127.0.0.1"),
        resolver=StaticResolver((PUBLIC_IP,)),
    )
    with pytest.raises(RemoteSourcePeerError, match="non-public"):
        await private_peer.fetch_bytes("https://example.com/data", max_bytes=100)

    changed_peer = client_for(
        lambda request: response(peer=SECOND_PUBLIC_IP),
        resolver=StaticResolver((PUBLIC_IP,)),
    )
    with pytest.raises(RemoteSourcePeerError, match="did not match"):
        await changed_peer.fetch_bytes("https://example.com/data", max_bytes=100)

    wrong_port = client_for(
        lambda request: response(peer=PUBLIC_IP, peer_port=8443),
        resolver=StaticResolver((PUBLIC_IP,)),
    )
    with pytest.raises(RemoteSourcePeerError, match="unexpected port"):
        await wrong_port.fetch_bytes("https://example.com/data", max_bytes=100)


@pytest.mark.asyncio
async def test_dns_rebinding_cannot_change_numeric_connection_target() -> None:
    attempted_peers: list[str] = []

    def rebinding_transport(request: httpx.Request) -> httpx.Response:
        # Model a second DNS lookup that has been poisoned after validation.
        # A hostname request would be sent to loopback; a numeric request cannot
        # be rebound and is sent to the already approved address.
        peer = "127.0.0.1" if request.url.host == "example.com" else request.url.host
        attempted_peers.append(peer)
        return response(peer=peer)

    source = client_for(
        rebinding_transport,
        resolver=StaticResolver((PUBLIC_IP,)),
    )
    body, _ = await source.fetch_bytes("https://example.com/data", max_bytes=100)

    assert body == b"ok"
    assert attempted_peers == [PUBLIC_IP]


@pytest.mark.asyncio
async def test_approved_addresses_are_tried_by_numeric_ip_without_new_dns() -> None:
    attempted_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempted_urls.append(request.url.host)
        if request.url.host == SECOND_PUBLIC_IP:
            raise httpx.ConnectError("unavailable", request=request)
        return response(peer=PUBLIC_IP)

    source = client_for(
        handler,
        resolver=StaticResolver((PUBLIC_IP, SECOND_PUBLIC_IP)),
    )
    body, _ = await source.fetch_bytes("https://example.com/data", max_bytes=100)

    assert body == b"ok"
    assert attempted_urls == [SECOND_PUBLIC_IP, PUBLIC_IP]


@pytest.mark.asyncio
async def test_missing_peer_extension_fails_closed() -> None:
    source = client_for(lambda request: response(peer=None))
    with pytest.raises(RemoteSourcePeerError, match="identity was unavailable"):
        await source.fetch_bytes("https://example.com/data", max_bytes=100)


@pytest.mark.asyncio
async def test_peer_extension_without_server_address_fails_closed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        result = response(peer=None)
        result.extensions["network_stream"] = PeerStream(None)
        return result

    source = client_for(handler)
    with pytest.raises(RemoteSourcePeerError, match="identity was unavailable"):
        await source.fetch_bytes("https://example.com/data", max_bytes=100)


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
    source = client_for(
        lambda request: response(
            302,
            headers={"Location": "https://heasarc.gsfc.nasa.gov/cgi-bin/private"},
        ),
        policy=HEASARC_ARCHIVE_POLICY,
    )
    with pytest.raises(RemoteSourcePolicyError, match="path boundary"):
        await source.fetch_bytes(
            "https://heasarc.gsfc.nasa.gov/FTP/start", max_bytes=100
        )


@pytest.mark.asyncio
async def test_every_redirect_is_re_resolved_and_peer_validated() -> None:
    resolver = HostResolver(
        {"first.example": (PUBLIC_IP,), "second.example": (SECOND_PUBLIC_IP,)}
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers["host"] == "first.example":
            return response(
                302,
                headers={"Location": "https://second.example/final?credential=hidden"},
                peer=PUBLIC_IP,
            )
        return response(body=b"final", peer=SECOND_PUBLIC_IP)

    source = client_for(handler, resolver=resolver)
    body, info = await source.fetch_bytes(
        "https://first.example/start?secret=one", max_bytes=100
    )

    assert body == b"final"
    assert info.redirect_count == 1
    assert info.display_url == "https://second.example/final"
    assert resolver.calls == [("first.example", 443), ("second.example", 443)]


@pytest.mark.asyncio
async def test_redirect_to_private_dns_target_is_rejected_before_second_request() -> (
    None
):
    resolver = HostResolver(
        {"first.example": (PUBLIC_IP,), "internal.example": ("127.0.0.1",)}
    )
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.headers["host"])
        return response(
            302,
            headers={"Location": "https://internal.example/admin"},
            peer=PUBLIC_IP,
        )

    source = client_for(handler, resolver=resolver)
    with pytest.raises(RemoteSourceResolutionError, match="non-public"):
        await source.fetch_bytes("https://first.example/start", max_bytes=100)
    assert requests == ["first.example"]


@pytest.mark.asyncio
async def test_redirect_cannot_downgrade_to_http() -> None:
    source = client_for(
        lambda request: response(
            302, headers={"Location": "http://example.com/plaintext"}
        )
    )
    with pytest.raises(RemoteSourcePolicyError, match="HTTPS"):
        await source.fetch_bytes("https://example.com/start", max_bytes=100)


@pytest.mark.asyncio
async def test_redirect_limit_and_missing_location_are_bounded() -> None:
    source = client_for(
        lambda request: response(302, headers={"Location": "/again"}),
        max_redirects=2,
    )
    with pytest.raises(RemoteSourceRedirectError, match="limit"):
        await source.fetch_bytes("https://example.com/start", max_bytes=100)

    missing = client_for(lambda request: response(302))
    with pytest.raises(RemoteSourceRedirectError, match="missing Location"):
        await missing.fetch_bytes("https://example.com/start", max_bytes=100)


@pytest.mark.asyncio
async def test_incremental_cap_applies_without_content_length() -> None:
    source = client_for(
        lambda request: response(body=ChunkStream((b"1234", b"5678"))),
        chunk_size=4,
    )
    with pytest.raises(RemoteSourceSizeError, match="7-byte"):
        await source.fetch_bytes("https://example.com/data", max_bytes=7)


@pytest.mark.asyncio
async def test_non_identity_content_encoding_is_rejected() -> None:
    source = client_for(lambda request: response(headers={"Content-Encoding": "gzip"}))
    with pytest.raises(RemoteSourceError, match="identity encoding"):
        await source.fetch_bytes("https://example.com/data", max_bytes=100)


class MutableClock:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value


@pytest.mark.asyncio
async def test_monotonic_total_deadline_covers_dns() -> None:
    clock = MutableClock()

    async def resolver(host: str, port: int) -> Sequence[str]:
        clock.value = 2.0
        return (PUBLIC_IP,)

    source = client_for(
        lambda request: response(),
        resolver=resolver,
        clock=clock,
        timeouts=RemoteTimeouts(total=1.0),
    )
    with pytest.raises(RemoteSourceTimeout, match="deadline"):
        await source.fetch_bytes("https://example.com/data", max_bytes=100)


@pytest.mark.asyncio
async def test_monotonic_total_deadline_covers_body_iteration() -> None:
    clock = MutableClock()

    def advance_clock(index: int) -> None:
        clock.value = 2.0

    source = client_for(
        lambda request: response(
            body=ChunkStream((b"too-late",), on_chunk=advance_clock)
        ),
        clock=clock,
        timeouts=RemoteTimeouts(total=1.0),
    )
    with pytest.raises(RemoteSourceTimeout, match="deadline"):
        await source.fetch_bytes("https://example.com/data", max_bytes=100)


@pytest.mark.asyncio
async def test_httpx_phase_timeout_is_sanitized() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("secret=must-not-leak", request=request)

    source = client_for(handler)
    with pytest.raises(RemoteSourceTimeout) as exc_info:
        await source.fetch_bytes(
            "https://example.com/data?secret=must-not-leak", max_bytes=100
        )
    assert "must-not-leak" not in str(exc_info.value)
    assert exc_info.value.__cause__ is None


@pytest.mark.asyncio
async def test_httpx_read_timeout_is_sanitized() -> None:
    source = client_for(lambda request: response(body=FailingReadStream()))
    with pytest.raises(RemoteSourceTimeout) as exc_info:
        await source.fetch_bytes(
            "https://example.com/data?secret=must-not-leak", max_bytes=100
        )
    assert "must-not-leak" not in str(exc_info.value)
    assert "read secret" not in str(exc_info.value)
    assert exc_info.value.__cause__ is None


@pytest.mark.asyncio
async def test_dns_failure_is_sanitized_and_query_is_redacted() -> None:
    async def resolver(host: str, port: int) -> Sequence[str]:
        raise OSError("resolver secret")

    source = client_for(lambda request: response(), resolver=resolver)
    with pytest.raises(RemoteSourceResolutionError) as exc_info:
        await source.fetch_bytes(
            "https://example.com/data?credential=never-show", max_bytes=100
        )
    assert "credential" not in str(exc_info.value)
    assert "never-show" not in str(exc_info.value)
    assert "resolver secret" not in str(exc_info.value)
    assert exc_info.value.__cause__ is None


@pytest.mark.asyncio
async def test_bounded_text_helper_rejects_invalid_encoding() -> None:
    source = client_for(lambda request: response(body=b"\xff"))
    with pytest.raises(RemoteSourceError, match="not valid utf-8"):
        await source.fetch_text("https://example.com/listing", max_bytes=1)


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


def test_public_address_fixture_is_really_global() -> None:
    assert ipaddress.ip_address(PUBLIC_IP).is_global
