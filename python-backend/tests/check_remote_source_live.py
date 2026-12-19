"""Opt-in security qualification using NASA's real NICER archive and TAP service."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import AsyncExitStack, contextmanager
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import ipaddress
import json
import re
from pathlib import Path
import sys
import time
from urllib.parse import urlencode, urljoin

from astropy.io import fits
from astropy.io.votable import parse_single_table
import httpx
from services.remote_source import (
    HEASARC_ARCHIVE_POLICY,
    HEASARC_TAP_POLICY,
    RemoteSourceCancelled,
    RemoteSourceError,
    RemoteSourceClient,
    RemoteSourceHTTPError,
    RemoteSourcePeerError,
    RemoteSourceRedirectError,
    RemoteSourceResolutionError,
    RemoteSourceSizeError,
    RemoteSourceTimeout,
    RemoteTimeouts,
    _content_length,
    default_resolver,
)


HOST = "heasarc.gsfc.nasa.gov"
DIRECTORY_PATH = "/FTP/nicer/data/obs/2019_12/2300020114/xti/event_cl/"
DIRECTORY_URL = f"https://{HOST}:443{DIRECTORY_PATH}"
EVENT = "ni2300020114_0mpu7_cl.evt.gz"
TAP_URL = f"https://{HOST}/xamin/vo/tap/sync"
QUERY_FIELDS = {
    "REQUEST": "doQuery",
    "LANG": "ADQL",
    "MAXREC": 10,
    "QUERY": "SELECT obsid, ra, dec FROM nicermastr WHERE obsid = '2300020114'",
}
QUERY_MARKER = "qualification=PUBLIC-QUALIFICATION-MARKER"


@contextmanager
def expect_failure(exception, *, match=None):
    captured = []
    try:
        yield captured
    except exception as error:
        if match is not None:
            assert re.search(match, str(error)), str(error)
        captured.append(error)
    else:
        raise AssertionError(f"Expected {exception.__name__}")


@contextmanager
def observe_transport():
    """Inspect the actual constructor, resolver, and socket peer without replacing them."""
    calls = {
        "clients": [],
        "resolver": [],
        "requests": [],
        "peers": [],
        "responses": [],
        "validated": [],
        "bodies": [],
        "raw_iterations": [],
    }
    seen = set()

    def observe(frame, event, result):
        if (
            event == "return"
            and frame.f_code is RemoteSourceClient.fetch_bytes.__code__
        ):
            if isinstance(result, tuple):
                calls["bodies"].append(result)
        if event != "call" or frame in seen:
            return
        code = frame.f_code
        if code is httpx.AsyncClient.__init__.__code__:
            seen.add(frame)
            data = frame.f_locals
            calls["clients"].append(
                (
                    data["trust_env"],
                    data["follow_redirects"],
                    data["limits"].max_keepalive_connections,
                    data["transport"],
                )
            )
        elif code is default_resolver.__code__:
            seen.add(frame)
            calls["resolver"].append((frame.f_locals["host"], frame.f_locals["port"]))
        elif code is httpx.AsyncClient.send.__code__:
            seen.add(frame)
            calls["requests"].append(frame.f_locals["request"])
        elif code is RemoteSourceClient._validate_peer.__code__:
            seen.add(frame)
            data = frame.f_locals
            response = data["response"]
            calls["responses"].append(response)
            calls["validated"].append(data["validated"])
            peer = response.extensions["network_stream"].get_extra_info("server_addr")
            calls["peers"].append(
                (
                    peer,
                    data["validated"].addresses,
                    data["pinned_address"],
                    response.status_code,
                )
            )
        elif code is httpx.Response.aiter_raw.__code__:
            seen.add(frame)
            calls["raw_iterations"].append(frame.f_locals["self"])

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        yield calls
    finally:
        sys.setprofile(previous)


def assert_pinned(calls, *, method="GET"):
    assert calls["clients"] == [(False, False, 0, None)]
    assert calls["resolver"] == [(HOST, 443)]
    assert calls["requests"] and len(calls["peers"]) == 1
    peer, approved, pinned, status = calls["peers"][0]
    actual = ipaddress.ip_address(peer[0])
    assert actual.is_global and peer[1] == 443
    assert actual == pinned and pinned in approved
    for request in calls["requests"]:
        address = ipaddress.ip_address(request.url.host)
        assert address in approved and request.method == method
        assert request.headers["host"] == HOST
        assert request.headers["accept-encoding"] == "identity"
        assert request.extensions["sni_hostname"] == HOST
        assert request.extensions["timeout"] == {
            "connect": 10.0,
            "read": 30.0,
            "write": 10.0,
            "pool": 5.0,
        }
    assert ipaddress.ip_address(calls["requests"][-1].url.host) == pinned
    return pinned, status


async def stream_and_text():
    source = RemoteSourceClient(HEASARC_ARCHIVE_POLICY, chunk_size=64)
    with observe_transport() as calls:
        async with source.stream(
            DIRECTORY_URL + "?" + QUERY_MARKER, max_bytes=2048
        ) as stream:
            chunks = [chunk async for chunk in stream.aiter_bytes()]
            body = b"".join(chunks)
            assert len(chunks) > 1 and all(len(chunk) == 64 for chunk in chunks[:-1])
            assert stream.bytes_read == len(body)
            assert stream.info.content_length in (None, len(body))
            assert stream.info.status_code == 200 and stream.info.redirect_count == 0
            assert stream.info.content_type.startswith("text/html")
            assert stream.info.display_url == DIRECTORY_URL
            assert QUERY_MARKER not in repr(stream.info)
            with expect_failure(RuntimeError, match="only be consumed once"):
                await anext(stream.aiter_bytes())
    pinned, status = assert_pinned(calls)
    assert status == 200 and EVENT.encode("ascii") in body
    assert calls["requests"][-1].url.query == QUERY_MARKER.encode("ascii")
    provenance = json.loads(
        (
            Path(__file__).parent
            / "fixtures"
            / "nicer_2300020114_index_provenance.json"
        ).read_text()
    )["event_cl"]
    print(
        "GET real listing:",
        len(body),
        sha256(body).hexdigest(),
        "captured index SHA:",
        provenance["sha256"],
        "status",
        status,
        "public pinned IP",
        pinned,
        flush=True,
    )

    text, info = await source.fetch_text(DIRECTORY_URL, max_bytes=2048)
    assert text.encode("utf-8") == body and info.content_length in (None, len(body))
    assert info.content_type.startswith("text/html")
    print(
        "UTF-8 listing and raw one-shot chunks agree; exact Host/SNI, timeout, DNS, peer and proxy policy verified.",
        flush=True,
    )

    # Verify a real public literal is classified without performing another DNS
    # lookup or contacting the address without its original certificate hostname.
    with observe_transport() as literal_calls:
        address = f"[{pinned}]" if pinned.version == 6 else str(pinned)
        result = await RemoteSourceClient()._validate_url(
            f"https://{address}{DIRECTORY_PATH}",
            time.monotonic() + 10,
        )
    assert result.addresses == {pinned} and not any(literal_calls.values())


async def form():
    source = RemoteSourceClient(HEASARC_TAP_POLICY)
    with observe_transport() as calls:
        body, info = await source.post_form_bytes(
            TAP_URL, QUERY_FIELDS, max_bytes=64 * 1024, max_request_bytes=1024
        )
    pinned, status = assert_pinned(calls, method="POST")
    request = calls["requests"][-1]
    assert status == 200 and info.redirect_count == 0 and info.display_url == TAP_URL
    assert request.headers["content-type"] == "application/x-www-form-urlencoded"
    assert request.content == urlencode(QUERY_FIELDS).encode("ascii")
    rows = parse_single_table(BytesIO(body)).to_table(use_names_over_ids=True)
    columns = {name.casefold(): name for name in rows.colnames}
    assert len(rows) == 1 and str(rows[0][columns["obsid"]]) == "2300020114"
    assert 0 <= float(rows[0][columns["ra"]]) < 360
    assert -90 <= float(rows[0][columns["dec"]]) <= 90
    print(
        "POST real NICER TAP:",
        len(body),
        sha256(body).hexdigest(),
        rows[0],
        "public pinned IP",
        pinned,
        flush=True,
    )


async def cancellation_and_refusal():
    source = RemoteSourceClient(HEASARC_ARCHIVE_POLICY, chunk_size=64)
    received = []

    def cancelled():
        return bool(received)

    with observe_transport() as transfer, expect_failure(RemoteSourceCancelled):
        async with source.stream(
            DIRECTORY_URL, max_bytes=2048, cancellation_check=cancelled
        ) as stream:
            async for chunk in stream.aiter_bytes():
                received.append(chunk)
    assert len(received) == 1 and len(received[0]) == 64
    assert stream.bytes_read == 64
    assert_pinned(transfer)
    response = transfer["responses"][0]
    assert response.is_closed
    original_headers = response.headers
    # Exercise the actual metadata parser on the closed live response. These
    # malicious variants are never substituted into a transport or served body.
    try:
        response.headers = httpx.Headers(original_headers)
        for malformed, match in (
            ("-1", "Content-Length"),
            ("not-a-number", "Content-Length"),
            ("1, 2", "Content-Length"),
            ("9" * 5000, "128-byte"),
        ):
            response.headers["Content-Length"] = malformed
            with expect_failure(RemoteSourceSizeError, match=match):
                _content_length(response, 128, DIRECTORY_URL)
    finally:
        response.headers = original_headers

    async def already_cancelled():
        return True

    with observe_transport() as calls:
        with expect_failure(RemoteSourceCancelled):
            await source.fetch_bytes(
                DIRECTORY_URL, max_bytes=2048, cancellation_check=already_cancelled
            )
    assert not any(calls.values())

    with (
        observe_transport() as limited,
        expect_failure(RemoteSourceSizeError, match="128-byte"),
    ):
        await source.fetch_bytes(DIRECTORY_URL, max_bytes=128)
    assert_pinned(limited)
    limited_response = limited["responses"][0]
    advertised = limited_response.headers.get("content-length")
    if advertised is not None:
        assert int(advertised) > 128 and not limited["raw_iterations"]
    else:
        assert limited["raw_iterations"]
    print(
        "Real advertised Content-Length:",
        advertised,
        "raw iteration started:",
        bool(limited["raw_iterations"]),
        flush=True,
    )
    print(
        "One real metadata chunk delivered before cancellation; async preflight and byte cap refused.",
        flush=True,
    )

    unavailable = DIRECTORY_URL + EVENT + ".not-present"
    with expect_failure(RemoteSourceHTTPError) as failure:
        await source.fetch_bytes(unavailable + "?" + QUERY_MARKER, max_bytes=2048)
    assert failure[0].status_code in {403, 404}
    assert failure[0].display_url == unavailable
    assert QUERY_MARKER not in str(failure[0])
    assert "qualification" not in repr(failure[0])
    print(
        "Actual unavailable mission object status",
        failure[0].status_code,
        "with query redacted from exception and metadata.",
        flush=True,
    )


async def redirect():
    # Apache redirects a genuine directory URL without its trailing slash.
    slashless = DIRECTORY_URL.rstrip("/")
    source = RemoteSourceClient(HEASARC_ARCHIVE_POLICY, max_redirects=0)
    with (
        observe_transport() as limited,
        expect_failure(RemoteSourceRedirectError, match="limit"),
    ):
        await source.fetch_bytes(slashless + "?" + QUERY_MARKER, max_bytes=2048)
    _, status = assert_pinned(limited)
    assert status in {301, 302, 307, 308}
    location = limited["responses"][0].headers["location"]
    assert urljoin(slashless, location).split("?")[0] in {
        DIRECTORY_URL,
        DIRECTORY_URL.replace(":443", ""),
    }
    assert not limited["raw_iterations"]
    with observe_transport() as followed:
        body, info = await RemoteSourceClient(
            HEASARC_ARCHIVE_POLICY, max_redirects=1
        ).fetch_bytes(
            slashless + "?" + QUERY_MARKER,
            max_bytes=2048,
        )
    assert followed["clients"] == [(False, False, 0, None)]
    assert followed["resolver"] == [(HOST, 443), (HOST, 443)]
    assert len(followed["peers"]) == 2
    for peer, approved, pinned, status in followed["peers"]:
        assert ipaddress.ip_address(peer[0]) == pinned and peer[1] == 443
        assert pinned.is_global and pinned in approved
    assert followed["peers"][-1][-1] == 200 and info.redirect_count == 1
    assert info.display_url in {DIRECTORY_URL, DIRECTORY_URL.replace(":443", "")}
    assert QUERY_MARKER not in repr(info) and EVENT.encode("ascii") in body
    assert all(
        request.headers["host"] == HOST and request.extensions["sni_hostname"] == HOST
        for request in followed["requests"]
    )
    print(
        "Actual directory redirect status",
        limited["peers"][0][-1],
        "refused with zero allowance; follow re-resolved and peer-validated both genuine hops.",
        flush=True,
    )


async def deadlines():
    source = RemoteSourceClient(
        HEASARC_ARCHIVE_POLICY, timeouts=RemoteTimeouts(connect=0.000001)
    )
    with observe_transport() as calls, expect_failure(RemoteSourceTimeout) as failure:
        await source.fetch_bytes(DIRECTORY_URL + "?" + QUERY_MARKER, max_bytes=2048)
    assert QUERY_MARKER not in str(failure[0]) and failure[0].__cause__ is None
    assert (
        calls["resolver"] == [(HOST, 443)] and calls["requests"] and not calls["peers"]
    )
    assert all(
        ipaddress.ip_address(request.url.host).is_global
        for request in calls["requests"]
    )
    print(
        "Genuine configured connect timeout; one DNS lookup,",
        len(calls["requests"]),
        "numeric attempts and no peer or leaked query.",
        flush=True,
    )

    source = RemoteSourceClient(
        HEASARC_ARCHIVE_POLICY, timeouts=RemoteTimeouts(total=5), chunk_size=64
    )
    started = time.monotonic()
    with expect_failure(RemoteSourceTimeout, match="deadline") as failure:
        async with source.stream(
            DIRECTORY_URL + "?" + QUERY_MARKER, max_bytes=2048
        ) as stream:
            iterator = stream.aiter_bytes()
            assert len(await anext(iterator)) == 64
            await asyncio.sleep(max(0, started + 5.25 - time.monotonic()))
            await anext(iterator)
    assert stream.bytes_read == 64 and QUERY_MARKER not in str(failure[0])
    print(
        "Actual body deadline after",
        round(time.monotonic() - started, 3),
        "seconds; 64 bytes counted, no later chunk delivered.",
        flush=True,
    )

    # The reserved .invalid hostname cannot refer to a real remote endpoint.
    # Actual default DNS resolution must fail before any transport request.
    invalid_host = HOST + ".invalid"
    source = RemoteSourceClient(timeouts=RemoteTimeouts(total=10))
    with (
        observe_transport() as calls,
        expect_failure(RemoteSourceResolutionError) as failure,
    ):
        await source.fetch_bytes(
            f"https://{invalid_host}{DIRECTORY_PATH}?{QUERY_MARKER}", max_bytes=2048
        )
    assert calls["resolver"] == [(invalid_host, 443)] and not calls["requests"]
    assert failure[0].__cause__ is None and QUERY_MARKER not in str(failure[0])
    print(
        "Real resolver failure for reserved invalid hostname; sanitized error, no transport.",
        flush=True,
    )


async def peer_metadata():
    source = RemoteSourceClient(HEASARC_ARCHIVE_POLICY, chunk_size=64)
    async with AsyncExitStack() as stack:
        with observe_transport() as calls:
            await stack.enter_async_context(
                source.stream(DIRECTORY_URL, max_bytes=2048)
            )
        pinned, status = assert_pinned(calls)
        assert status == 200
        response = calls["responses"][0]
        validated = calls["validated"][0]
        source._validate_peer(response, validated, pinned)
        alternative_addresses = validated.addresses - {pinned}
        assert alternative_addresses, (
            "Peer mismatch qualification requires a second actual DNS address"
        )
        alternative = next(iter(alternative_addresses))
        with expect_failure(RemoteSourcePeerError, match="did not match"):
            source._validate_peer(response, validated, alternative)

        # Deliberately invalidate the expected port and remove the metadata
        # from the real response only for direct peer validation. The actual
        # connection, stream and transport remain unmodified.
        with expect_failure(RemoteSourcePeerError, match="unexpected port"):
            source._validate_peer(response, replace(validated, port=8443), pinned)
        original = response.extensions
        try:
            response.extensions = {
                name: value
                for name, value in original.items()
                if name != "network_stream"
            }
            with expect_failure(
                RemoteSourcePeerError, match="identity was unavailable"
            ):
                source._validate_peer(response, validated, pinned)
        finally:
            response.extensions = original

    assert response.is_closed
    # The actual httpcore stream no longer exposes the remote address after
    # its socket has closed. No manufactured network stream is necessary.
    assert response.extensions["network_stream"].get_extra_info("server_addr") is None
    with expect_failure(RemoteSourcePeerError, match="identity was unavailable"):
        source._validate_peer(response, validated, pinned)
    print(
        "Genuine peer",
        pinned,
        "alternative actual DNS address",
        alternative,
        "refused mismatched expected address and port, absent metadata, and the closed real stream.",
        flush=True,
    )


async def binary_catalog_refusal():
    url = f"https://{HOST}/FTP/nicer/data/obs/2019_12/2300020114/auxil/ni2300020114.cat"
    source = RemoteSourceClient(HEASARC_ARCHIVE_POLICY)
    with (
        observe_transport() as calls,
        expect_failure(RemoteSourceError, match="not valid utf-8"),
    ):
        await source.fetch_text(url, max_bytes=32768)
    _, status = assert_pinned(calls)
    assert status == 200 and len(calls["bodies"]) == 1
    body, info = calls["bodies"][0]
    digest = sha256(body).hexdigest()
    assert info.display_url == url and info.content_length == len(body) == 17280
    assert digest == "0e24368831f94236dae8e91c2d75b2f5014aea9f412752aa543f17b8a8db4b97"
    with fits.open(BytesIO(body)) as hdus:
        assert (
            hdus[0].header["OBS_ID"] == hdus["CATALOG"].header["OBS_ID"] == "2300020114"
        )
        assert len(hdus["CATALOG"].data) == 22
        integrity = [
            (hdu.name, hdu.verify_checksum(), hdu.verify_datasum()) for hdu in hdus
        ]
    # The archive catalog's embedded checksums do not all validate. This
    # actual binary artifact is used exclusively to qualify text rejection,
    # never as a scientific measurement or trusted science event fixture.
    print(
        "Genuine NICER auxiliary binary catalog",
        len(body),
        digest,
        "actual embedded FITS checksum/datasum results",
        integrity,
        "correctly refused by text decoding.",
        flush=True,
    )


async def incremental_tap_cap():
    source = RemoteSourceClient(HEASARC_TAP_POLICY, chunk_size=64)
    with (
        observe_transport() as calls,
        expect_failure(RemoteSourceSizeError, match="128-byte"),
    ):
        await source.post_form_bytes(
            TAP_URL, QUERY_FIELDS, max_bytes=128, max_request_bytes=1024
        )
    _, status = assert_pinned(calls, method="POST")
    response = calls["responses"][0]
    assert status == 200 and response.headers.get("content-length") is None
    assert response.headers["transfer-encoding"].casefold() == "chunked"
    assert calls["raw_iterations"] and response.is_closed
    print(
        "Genuine chunked HEASARC TAP response without Content-Length rejected during raw iteration at 128-byte bound.",
        flush=True,
    )


async def main(section):
    if section in ("all", "stream"):
        await stream_and_text()
    if section in ("all", "form"):
        await form()
    if section in ("all", "refusal"):
        await cancellation_and_refusal()
    if section in ("all", "redirect"):
        await redirect()
    if section in ("all", "deadlines"):
        await deadlines()
    if section in ("all", "peer"):
        await peer_metadata()
    if section in ("all", "binary"):
        await binary_catalog_refusal()
    if section in ("all", "form-cap"):
        await incremental_tap_cap()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "section",
        nargs="?",
        choices=(
            "all",
            "stream",
            "form",
            "refusal",
            "redirect",
            "deadlines",
            "peer",
            "binary",
            "form-cap",
        ),
        default="all",
    )
    asyncio.run(main(parser.parse_args().section))
