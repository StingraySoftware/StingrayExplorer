"""Opt-in HEASARC qualification with NASA's measured NICER observation.

Run with ``python -m tests.check_heasarc_live browse``, ``rxte``, ``search``, ``search-timeout``, ``name``, ``download``,
``download-contract``, ``disconnect``, ``concurrency``, ``publication`` or
``refusal`` from python-backend. The download checks cancel one genuine
partial transfer, then complete one authenticated SSE download into an isolated
temporary directory. The disconnect check closes a second, larger live transfer
after the first SSE progress event, before publication is possible. Concurrency
holds two measured partial transfers while duplicate and over-capacity requests
are refused. Publication closes an HTTP response at the commit point of a
distinct small NICER orbit product and verifies the retained FITS artifact.
Refusal obtains an actual HEASARC error for an unavailable object and checks
redaction and unrelated-file preservation.
Ordinary pytest runs require no archive network access.
"""

import argparse
import asyncio
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit

import httpx
import numpy as np
import uvicorn
from astropy import units as u
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.time import Time
from starlette.requests import Request
from routes.archive_routes import (
    ARCHIVE_SEARCH_RESPONSE_TIMEOUT_SECONDS,
    MAX_CONCURRENT_ARCHIVE_SEARCHES,
    _execute_archive_search,
)

from services.archive_service import (
    ARCHIVE_CRAWL_HOP_SECONDS,
    ARCHIVE_DOWNLOAD_COORDINATOR,
    ARCHIVE_DOWNLOAD_CHUNK_BYTES,
    ARCHIVE_DOWNLOAD_TIMEOUTS,
    ARCHIVE_SEARCH_TOTAL_SECONDS,
    CDS_SESAME_URL,
    HEASARC_TAP_URL,
    MAX_AGGREGATE_ARCHIVE_DOWNLOAD_BYTES,
    MAX_ARCHIVE_DOWNLOAD_BYTES,
    MAX_ARCHIVE_DIRECTORY_HTML_BYTES,
    MAX_CONCURRENT_ARCHIVE_DOWNLOADS,
    MAX_ARCHIVE_OBSID_REMOTE_ROWS,
    MAX_ARCHIVE_SEARCH_REMOTE_ROWS,
    MAX_ARCHIVE_SEARCH_REQUEST_BYTES,
    MAX_ARCHIVE_SEARCH_RESPONSE_BYTES,
    ArchiveCrawlBudget,
    ArchiveService,
)
from services.remote_source import (
    HEASARC_ARCHIVE_POLICY,
    RemoteSourceClient,
    RemoteSourceSizeError,
    RemoteSourceTimeout,
    RemoteTimeouts,
)
from services.secure_publication import PosixSecurePublication, WindowsSecurePublication, open_secure_publication
from tests.mission_nicer import OBSERVATION, SHA256, checked_observation
from tests.mission_channel_references import channel_reference
from tests.mission_session import _start_session, grant


OBSID = "2300020114"
ARCHIVE_URL = (
    "https://heasarc.gsfc.nasa.gov/FTP/nicer/data/obs/2019_12/"
    f"{OBSID}/xti/event_cl/{OBSERVATION.name}"
)
SIZE = 2_032_317
NUSTAR_NAME = "nu10002007001A01_cl.evt.gz"
NUSTAR_URL = (
    "https://heasarc.gsfc.nasa.gov/FTP/nustar/data/obs/00/1/10002007001/"
    f"event_cl/{NUSTAR_NAME}"
)
NUSTAR_SIZE = 343_254_700
NUSTAR_B_NAME = "nu10002007001B01_cl.evt.gz"
NUSTAR_B_URL = NUSTAR_URL.replace(NUSTAR_NAME, NUSTAR_B_NAME)
NUSTAR_B_SIZE = 329_791_003
ORBIT_NAME = "ni2300020114.orb.gz"
ORBIT_URL = (
    "https://heasarc.gsfc.nasa.gov/FTP/nicer/data/obs/2019_12/"
    f"{OBSID}/auxil/{ORBIT_NAME}"
)
ORBIT_SIZE = 40_712
ORBIT_SHA256 = "b1d0f7c944d9df62372b1eb3c3cbea7375ab4200c6744eaacfc349e5bcb6e94d"
RXTE_OBSID = "93087-01-02-11"
RXTE_BASE_URL = f"https://heasarc.gsfc.nasa.gov/FTP/xte/data/archive/AO12/P93087/{RXTE_OBSID}/"
RXTE_EVENTS = {
    "SE7_1a654a70-1a654ad1.evt.gz": 48_638,
    "SE7_1a654af0-1a654fbe.evt.gz": 2_189_504,
}
GUIDE_EVENT_URLS = {
    # Actual public entries reached through a HEASARC observation directory.
    "ASCA": ("60000000", "https://heasarc.gsfc.nasa.gov/FTP/asca/data/rev2/60000000/screened/ad60000000g200170m.evt.gz"),
    "Suzaku": ("401050020", "https://heasarc.gsfc.nasa.gov/FTP/suzaku/data/obs/4/401050020/xis/event_cl/ae401050020xi0_0_2x2b093a_cl.evt.gz"),
    "XRISM": ("000126000", "https://heasarc.gsfc.nasa.gov/FTP/xrism/data/obs/0/000126000/resolve/event_cl/xa000126000rsl_p0px1000_cl.evt.gz"),
    "Hitomi": ("100040030", "https://heasarc.gsfc.nasa.gov/FTP/hitomi/data/obs/1/100040030/sxs/event_cl/ah100040030sxs_p0px1010_cl.evt.gz"),
}


@asynccontextmanager
async def backend():
    # Only the disposable test process receives these new session credentials.
    _start_session()
    from main import BACKEND_SESSION_HEADER, create_app

    token = secrets.token_hex(32)
    app = create_app(session_secret=token, file_grant_secret=secrets.token_hex(32))
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        address = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(30):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("The test backend failed to start")
                    await asyncio.sleep(0.01)
            async with httpx.AsyncClient(
                base_url=address, headers={BACKEND_SESSION_HEADER: token},
                trust_env=False, timeout=120,
            ) as client:
                yield app, client, address
        finally:
            server.should_exit = True
            await task


def files_beneath(entries):
    for entry in entries:
        if entry["is_directory"]:
            yield from files_beneath(entry.get("children", []))
        else:
            yield entry


async def browse(client):
    response = await client.post("/api/archive/search/obsid", json={"obsid": OBSID, "mission": "NICER"})
    response.raise_for_status()
    search = response.json()
    assert search["success"], search
    observations = search["data"]["observations"]
    assert len(observations) == 1 and observations[0]["obsid"] == OBSID, observations
    observation = observations[0]
    print("HEASARC observation:", observation, flush=True)
    response = await client.post("/api/archive/list-files", json={
        "mission": "NICER", "obsid": OBSID, "obs_time": observation["time"],
        "recursive": True, "max_depth": 3,
    })
    response.raise_for_status()
    listing = response.json()
    assert listing["success"], listing
    files = list(files_beneath(listing["data"]["files"]))
    assert len(files) == listing["data"]["total_files"]
    cleaned = [entry for entry in files if entry["full_url"] == ARCHIVE_URL]
    assert len(cleaned) == 1, files
    assert cleaned[0]["file_type"] == "event" and cleaned[0]["name"] == OBSERVATION.name
    if cleaned[0]["size_bytes"] is not None:
        # Apache directory indices show rounded human-readable file sizes.
        assert abs(cleaned[0]["size_bytes"] - SIZE) <= SIZE * 0.06, cleaned
    print("HEASARC recursive index:", len(files), "files; cleaned event:", cleaned[0], flush=True)


async def browse_rxte(client):
    response = await client.post("/api/archive/search/obsid", json={"mission": "RXTE", "obsid": RXTE_OBSID})
    response.raise_for_status()
    search = response.json()
    assert search["success"], search
    observations = search["data"]["observations"]
    assert len(observations) == 1, observations
    observation = observations[0]
    assert observation["obsid"] == RXTE_OBSID and observation["cycle"] == 12 and observation["prnb"] == "93087", observation
    response = await client.post("/api/archive/list-files", json={
        "mission": "RXTE", "obsid": RXTE_OBSID, "obs_time": observation["time"],
        "obs_data": {"prnb": observation["prnb"], "cycle": observation["cycle"]},
        "recursive": True, "max_depth": 3,
    })
    response.raise_for_status()
    listing = response.json()
    assert listing["success"], listing
    assert listing["data"]["base_url"] == RXTE_BASE_URL
    files = list(files_beneath(listing["data"]["files"]))
    science = {entry["name"]: entry for entry in files if entry["name"] in RXTE_EVENTS}
    assert set(science) == set(RXTE_EVENTS), science
    for name, size in RXTE_EVENTS.items():
        entry = science[name]
        assert entry["full_url"] == RXTE_BASE_URL + "pca/" + name
        assert entry["file_type"] == "event"
        assert entry["size_bytes"] is not None and abs(entry["size_bytes"] - size) <= size * .06
    print("HEASARC RXTE catalog:", observation, "actual AO12 listing:", len(files), "files; events:", science, flush=True)


async def browse_mission(client, mission):
    if mission in GUIDE_EVENT_URLS:
        obsid, url = GUIDE_EVENT_URLS[mission]
        size = None
    else:
        reference = channel_reference(mission)
        obsid = reference["header"]["OBS_ID"]
        url = reference["url"]
        size = reference["compressed_size_bytes"]
    if mission == "Chandra":
        # The independently verified CDA N005 product also exists under
        # HEASARC's archive tree for the same observation and filename.
        url = url.replace("https://cxc.cfa.harvard.edu/cdaftp/", "https://heasarc.gsfc.nasa.gov/FTP/chandra/data/", 1)
    filename = Path(urlsplit(url).path).name
    response = await client.post("/api/archive/search/obsid", json={"mission": mission, "obsid": obsid})
    response.raise_for_status()
    search = response.json()
    assert search["success"], search
    observations = search["data"]["observations"]
    assert len(observations) == 1 and observations[0]["obsid"] == obsid, observations
    response = await client.post("/api/archive/list-files", json={
        "mission": mission, "obsid": obsid, "obs_time": observations[0]["time"],
        "recursive": True, "max_depth": 3,
    })
    response.raise_for_status()
    listing = response.json()
    assert listing["success"], listing
    files = list(files_beneath(listing["data"]["files"]))
    assert len(files) == listing["data"]["total_files"]
    measured = [entry for entry in files if entry["full_url"] == url]
    assert len(measured) == 1 and measured[0]["name"] == filename, measured
    assert measured[0]["file_type"] == "event", measured
    assert measured[0]["size_bytes"] is not None and measured[0]["size_bytes"] > 0
    if size is not None:
        assert abs(measured[0]["size_bytes"] - size) <= size * .06
    print(mission, obsid, "actual listing:", len(files), "files; measured product:", measured[0], flush=True)


async def crawl_contract(client):
    clients = []
    fetches = {}
    sent = []
    raw_clients = []
    budgets = {}

    def observe(frame, event, result):
        if event != "call":
            return
        code = frame.f_code
        if code is RemoteSourceClient.__init__.__code__:
            clients.append((frame.f_locals["policy"], frame.f_locals["timeouts"], frame.f_locals["max_redirects"]))
        elif code is RemoteSourceClient.fetch_bytes.__code__:
            callback = frame.f_locals["cancellation_check"]
            fetches[frame.f_locals["url"]] = (
                frame.f_locals["max_bytes"],
                isinstance(getattr(callback, "__self__", None), Request)
                and getattr(callback, "__func__", None) is Request.is_disconnected,
            )
        elif code is RemoteSourceClient._send.__code__:
            sent.append(frame.f_locals["method"])
        elif code is httpx.AsyncClient.__init__.__code__:
            raw_clients.append((frame.f_back.f_code.co_filename if frame.f_back else ""))
        elif code is ArchiveService._list_directory_with_metadata.__code__:
            budget = frame.f_locals["budget"]
            budgets[id(budget)] = budget

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        response = await client.post("/api/archive/list-files", json={
            "mission": "NICER", "obsid": OBSID, "obs_time": "58827.7332407407",
            "recursive": True, "max_depth": 3,
        })
    finally:
        sys.setprofile(previous)
    response.raise_for_status()
    listing = response.json()
    assert listing["success"], listing
    base = listing["data"]["base_url"]
    expected_directories = {base + suffix for suffix in (
        "", "auxil/", "log/", "xti/", "xti/event_cl/", "xti/event_uf/", "xti/hk/",
    )}
    assert set(fetches) == expected_directories, fetches
    assert all(value == (MAX_ARCHIVE_DIRECTORY_HTML_BYTES, True) for value in fetches.values())
    assert len(clients) == len(expected_directories)
    assert all(policy == HEASARC_ARCHIVE_POLICY and 0 < limits.total <= ARCHIVE_CRAWL_HOP_SECONDS
               and redirects == 3 for policy, limits, redirects in clients)
    assert sent and set(sent) == {"GET"}, sent
    assert len(raw_clients) == len(expected_directories)
    assert all(Path(source).name == "remote_source.py" for source in raw_clients), raw_clients
    files = list(files_beneath(listing["data"]["files"]))
    assert len(files) == listing["data"]["total_files"] == 22
    assert len(budgets) == 1
    budget = next(iter(budgets.values()))
    assert budget.directories == len(expected_directories)
    assert budget.entries == len(files) + len(expected_directories) - 1
    cleaned = [entry for entry in files if entry["full_url"] == ARCHIVE_URL]
    assert len(cleaned) == 1 and cleaned[0]["file_type"] == "event"
    print("Actual NICER recursive archive contract:", len(fetches), "bounded pinned GET hops, no extra navigation, 22 files, actual HTTP cancellation callback bound", flush=True)


async def crawl_limits(app):
    root = ARCHIVE_URL.split("xti/event_cl/")[0]
    remote = RemoteSourceClient(
        HEASARC_ARCHIVE_POLICY,
        timeouts=RemoteTimeouts(connect=10, read=10, write=10, pool=5, total=30),
        max_redirects=3, chunk_size=64 * 1024,
    )
    # The previously captured original root index is 934 bytes. Exercise the
    # true transport's byte rejection on that live response under a lower,
    # explicit client cap, while crawl_contract verifies the production 2 MiB cap.
    try:
        await remote.fetch_bytes(root, max_bytes=128)
    except RemoteSourceSizeError:
        pass
    else:
        raise AssertionError("The real oversized response was accepted")

    budget = ArchiveCrawlBudget(time.monotonic() + 15)
    fetches = set()
    root_received = False

    def observe(frame, event, result):
        nonlocal root_received
        if frame.f_code is RemoteSourceClient.fetch_bytes.__code__:
            url = frame.f_locals["url"]
            if event == "call":
                fetches.add(url)
            elif event == "return" and url == root and isinstance(result, tuple) and len(result) == 2:
                body, info = result
                assert body and info.status_code == 200
                root_received = True
                # Let the actual passed deadline elapse after a genuine root
                # response. The production crawl must recheck it before any
                # subsequent directory fetch without replacing its clock.
                time.sleep(max(0, budget.deadline - time.monotonic() + .01))

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        try:
            await ArchiveService(app.state.state_manager)._list_files_recursive(
                root, "NICER", True, 3, 0, budget, None,
            )
        except RemoteSourceTimeout:
            pass
        else:
            raise AssertionError("The expired actual crawl was allowed to continue")
    finally:
        sys.setprofile(previous)
    assert root_received and fetches == {root}
    print("Actual NICER archive byte cap refused and real elapsed crawl deadline stopped after one root response", flush=True)


async def crawl_disconnect(app, client, address):
    # A list response begins only after traversal. Close a genuine loopback
    # HTTP connection after the first real NASA directory response arrives,
    # without waiting for any JSON body or replacing the request callback.
    from main import BACKEND_SESSION_HEADER

    root = ARCHIVE_URL.split("xti/event_cl/")[0]
    root_received = threading.Event()
    connection_closed = threading.Event()
    release = threading.Event()
    fetches = set()
    result = []

    def observe(frame, event, returned):
        code = frame.f_code
        if code is RemoteSourceClient.fetch_bytes.__code__:
            url = frame.f_locals["url"]
            if event == "call":
                fetches.add(url)
            elif event == "return" and url == root and isinstance(returned, tuple) and len(returned) == 2:
                body, info = returned
                assert body and info.status_code == 200
                root_received.set()
                if not release.wait(10):
                    raise TimeoutError("The listing client did not close")
        elif event == "return" and code is ArchiveService.list_observation_files.__code__ and isinstance(returned, dict):
            result.append(returned)

    def close_listing_client():
        try:
            body = json.dumps({
                "mission": "NICER", "obsid": OBSID, "obs_time": "58827.7332407407",
                "recursive": True, "max_depth": 3,
            }).encode()
            port = urlsplit(address).port
            header = (
                "POST /api/archive/list-files HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{port}\r\n"
                f"{BACKEND_SESSION_HEADER}: {client.headers[BACKEND_SESSION_HEADER]}\r\n"
                "Content-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
            ).encode()
            with socket.create_connection(("127.0.0.1", port), timeout=30) as connection:
                connection.sendall(header + body)
                assert root_received.wait(30), "The actual archive listing did not arrive"
                connection.shutdown(socket.SHUT_RDWR)
            connection_closed.set()
        finally:
            release.set()

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        await asyncio.to_thread(close_listing_client)
        async with asyncio.timeout(30):
            while not result:
                await asyncio.sleep(.01)
    finally:
        release.set()
        sys.setprofile(previous)
    assert connection_closed.is_set() and root_received.is_set()
    assert len(result) == 1 and not result[0]["success"] and result[0]["message"] == "Archive directory listing cancelled", result
    assert fetches == {root}, fetches
    assert not app.state.state_manager.list_event_names()
    print("Actual HTTP directory disconnect after one HEASARC root GET; recursive child fetches cancelled and workspace unchanged", flush=True)


async def search(client, *, by_name=False):
    checked_observation()
    with fits.open(OBSERVATION) as hdus:
        header = hdus["EVENTS"].header
        ra, dec = header["RA_NOM"], header["DEC_NOM"]
        object_ra, object_dec = header["RA_OBJ"], header["DEC_OBJ"]
        date = header["DATE-OBS"].split("T")[0]
    common = {
        "mission": "NICER", "radius": .05, "min_exposure": 1000.,
        "start_date": date, "end_date": date, "max_results": 100,
    }
    position = {**common, "ra": ra, "dec": dec}
    obsid = {"mission": "NICER", "obsid": OBSID}
    no_match = {**common, "ra": object_ra, "dec": object_dec, "radius": .0001}
    name = {**common, "source_name": "HD 20630", "radius": .04}
    methods = {
        ArchiveService.search_by_coordinates.__code__: "coordinates",
        ArchiveService.search_by_obsid.__code__: "obsid",
        ArchiveService.search_by_name.__code__: "name",
    }
    loop_thread = threading.get_ident()
    ready = {key: threading.Event() for key in ("coordinates", "obsid")}
    release = threading.Event()
    workers = []
    clients = []
    tap = {}
    resolver = {}
    astropy_resolver = []

    def observe(frame, event, result):
        if event != "call":
            return
        code = frame.f_code
        if code in methods:
            operation = methods[code]
            workers.append((operation, threading.get_ident()))
            if operation in ready and not ready[operation].is_set():
                ready[operation].set()
                if not release.wait(10):
                    raise TimeoutError("The search worker was not released")
        elif code is RemoteSourceClient.__init__.__code__:
            clients.append((frame.f_locals["policy"].name, frame.f_locals["timeouts"], frame.f_locals["max_redirects"]))
        elif code is RemoteSourceClient.post_form_bytes.__code__:
            fields = frame.f_locals["fields"]
            tap[fields["QUERY"]] = (
                frame.f_locals["url"], fields["MAXREC"], frame.f_locals["max_bytes"],
                frame.f_locals["max_request_bytes"],
            )
        elif code is RemoteSourceClient.fetch_text.__code__:
            resolver[frame.f_locals["url"]] = frame.f_locals["max_bytes"]
        elif code is SkyCoord.from_name.__func__.__code__:
            astropy_resolver.append(True)

    def verify_response(response, operation, center, radius):
        response.raise_for_status()
        result = response.json()
        assert result["success"], (operation, result)
        observations = result["data"]["observations"]
        matching = [row for row in observations if row["obsid"] == OBSID]
        assert len(matching) == 1, (operation, observations)
        assert matching[0]["name"] == "kap01_Cet" and matching[0]["exposure"] == 4910.
        assert matching[0]["ra"] == ra and matching[0]["dec"] == dec
        if radius is not None:
            catalog_coords = SkyCoord([row["ra"] for row in observations], [row["dec"] for row in observations], unit=u.deg)
            assert np.all(center.separation(catalog_coords).deg <= radius)
            assert all(row["exposure"] >= common["min_exposure"] for row in observations)
            date_mjd = Time(date).mjd
            assert all(date_mjd <= float(row["time"]) <= date_mjd + 1 for row in observations)
        print("Actual", operation, "search:", len(observations), "observations; measured event matched", flush=True)
        return result

    previous = threading.getprofile()
    active = []
    try:
        threading.setprofile(observe)
        if by_name:
            name_response = await client.post("/api/archive/search/name", json=name)
            name_data = name_response.json()
            assert name_data["success"], name_data
            name_center = SkyCoord(name_data["data"]["resolved_ra"], name_data["data"]["resolved_dec"], unit=u.deg)
            assert name_center.separation(SkyCoord(ra, dec, unit=u.deg)).deg < .01
            verify_response(name_response, "name", name_center, name["radius"])
        else:
            active = [
                asyncio.create_task(client.post("/api/archive/search/coordinates", json=position)),
                asyncio.create_task(client.post("/api/archive/search/obsid", json=obsid)),
            ]
            async with asyncio.timeout(5):
                while not all(event.is_set() for event in ready.values()):
                    await asyncio.sleep(.01)
            # Two actual route workers are admitted but paused before their real
            # searches. Admission must fail fast and the event loop stay responsive.
            started = time.monotonic()
            await asyncio.sleep(.02)
            assert time.monotonic() - started < .2
            rejected = await client.post("/api/archive/search/obsid", json=obsid)
            assert rejected.json()["message"] == "Too many archive searches are already active"
            assert len(workers) == 2
            release.set()
            coordinate_result, obsid_result = await asyncio.gather(*active)
            verify_response(coordinate_result, "coordinates", SkyCoord(ra, dec, unit=u.deg), common["radius"])
            verify_response(obsid_result, "ObsID", None, None)
            absent_response = await client.post("/api/archive/search/coordinates", json=no_match)
            absent_result = absent_response.json()
            assert absent_result["success"] and absent_result["data"]["observations"] == [] and absent_result["data"]["count"] == 0, absent_result
            print("Actual no-match coordinate aperture returned an empty successful result", flush=True)
    finally:
        release.set()
        if active:
            await asyncio.gather(*active, return_exceptions=True)
        threading.setprofile(previous)
    expected_workers = ["name"] if by_name else ["coordinates", "coordinates", "obsid"]
    assert sorted(operation for operation, _ in workers) == expected_workers
    assert all(thread != loop_thread for _, thread in workers)
    assert not astropy_resolver
    policies = [policy for policy, _, _ in clients]
    assert policies.count("HEASARC TAP") == (1 if by_name else 3)
    assert all(redirects == 0 and limits.total <= ARCHIVE_SEARCH_TOTAL_SECONDS for _, limits, redirects in clients)
    obsid_query = f"SELECT * FROM nicermastr WHERE obsid = '{OBSID}'"
    if by_name:
        assert len(resolver) == 1 and list(resolver.values()) == [64 * 1024]
        assert next(iter(resolver)).startswith(CDS_SESAME_URL + "?")
        assert policies.count("CDS Sesame") == 1
        expected_queries = {
            "SELECT * FROM nicermastr WHERE CONTAINS(POINT('ICRS',ra,dec),"
            f"CIRCLE('ICRS',{name_center.ra.deg:.12g},{name_center.dec.deg:.12g},{name['radius']:.12g}))=1"
        }
    else:
        assert not resolver and set(policies) == {"HEASARC TAP"}
        expected_queries = {
            "SELECT * FROM nicermastr WHERE CONTAINS(POINT('ICRS',ra,dec),"
            f"CIRCLE('ICRS',{ra:.12g},{dec:.12g},{common['radius']:.12g}))=1",
            "SELECT * FROM nicermastr WHERE CONTAINS(POINT('ICRS',ra,dec),"
            f"CIRCLE('ICRS',{object_ra:.12g},{object_dec:.12g},{no_match['radius']:.12g}))=1",
            obsid_query,
        }
    assert set(tap) == expected_queries, tap
    for query, limits in tap.items():
        assert limits == (HEASARC_TAP_URL,
                          MAX_ARCHIVE_OBSID_REMOTE_ROWS if query == obsid_query else MAX_ARCHIVE_SEARCH_REMOTE_ROWS,
                          MAX_ARCHIVE_SEARCH_RESPONSE_BYTES, MAX_ARCHIVE_SEARCH_REQUEST_BYTES), limits
    print("Actual search workers, pinned client and bounded ADQL requests verified", flush=True)


async def search_timeout(client):
    assert MAX_CONCURRENT_ARCHIVE_SEARCHES == 2
    requests = (
        {"mission": "NICER", "obsid": OBSID},
        {"mission": "RXTE", "obsid": RXTE_OBSID},
    )
    entered = {request["obsid"]: threading.Event() for request in requests}
    release = threading.Event()
    completed = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is ArchiveService.search_by_obsid.__code__:
            observation = frame.f_locals["obsid"]
            if observation in entered and not entered[observation].is_set():
                entered[observation].set()
                if not release.wait(ARCHIVE_SEARCH_RESPONSE_TIMEOUT_SECONDS + 15):
                    raise TimeoutError("The admitted search worker was not released")
        elif event == "return" and frame.f_code is _execute_archive_search.__code__:
            completed.append(result)

    previous = threading.getprofile()
    active = []
    try:
        threading.setprofile(observe)
        started = time.monotonic()
        active = [asyncio.create_task(client.post("/api/archive/search/obsid", json=request)) for request in requests]
        async with asyncio.timeout(5):
            while not all(event.is_set() for event in entered.values()):
                await asyncio.sleep(.01)
        # Both genuine worker functions remain admitted. Let the real route's
        # response timeout elapse, without replacing the clock or its deadline.
        responses = await asyncio.gather(*active)
        assert time.monotonic() - started >= ARCHIVE_SEARCH_RESPONSE_TIMEOUT_SECONDS
        assert all(response.json()["message"] == "The archive search timed out" for response in responses)
        assert not completed
        denied = await client.post("/api/archive/search/obsid", json=requests[0])
        assert denied.json()["message"] == "Too many archive searches are already active"
        assert not completed
        release.set()
        async with asyncio.timeout(ARCHIVE_SEARCH_TOTAL_SECONDS + 5):
            while len(completed) < MAX_CONCURRENT_ARCHIVE_SEARCHES:
                await asyncio.sleep(.02)
        assert all(result["success"] for result in completed), completed
        assert {result["data"]["obsid"] for result in completed} == {OBSID, RXTE_OBSID}
        retry = await client.post("/api/archive/search/obsid", json=requests[0])
        assert retry.json()["success"] and retry.json()["data"]["observations"][0]["obsid"] == OBSID
    finally:
        release.set()
        if active:
            await asyncio.gather(*active, return_exceptions=True)
        threading.setprofile(previous)
    print("Actual 35-second HEASARC route timeout retained both search slots until genuine mission queries finished; retry succeeded", flush=True)


async def sse(client, payload):
    async with client.stream("POST", "/api/archive/download-to-disk", json=payload) as response:
        response.raise_for_status()
        assert response.headers["content-type"].startswith("text/event-stream")
        async for line in response.aiter_lines():
            if line.startswith("data: "):
                event = json.loads(line.removeprefix("data: "))
                assert "destination_path" not in event and "destination_grant" not in event
                yield event


def assert_writer_joined():
    assert not any(t.name == "archive-artifact-writer" for t in threading.enumerate())


async def download(app, client, address, directory):
    times, channels, detectors, gtis = checked_observation()
    assert OBSERVATION.stat().st_size == SIZE
    target = directory / OBSERVATION.name
    payload = {
        "url": ARCHIVE_URL, "destination_path": str(target),
        "destination_grant": grant(target, "write"),
    }
    state = app.state.state_manager
    service = ArchiveService(state)
    cancel = asyncio.Event()
    # Deterministic mid-transfer cancellation on measured remote bytes. The
    # complete retry below uses the real HTTP SSE route, including publication.
    async with aclosing(service.download_file_to_disk(
        ARCHIVE_URL, str(target), payload["destination_grant"], cancel.is_set,
    )) as stream:
        first = await anext(stream)
        assert first["type"] == "progress", first
        assert 0 < first["bytes_downloaded"] < SIZE, first
        cancel.set()
        assert [event async for event in stream] == [{"type": "error", "error": "Download cancelled"}]
    assert not list(directory.iterdir()) and not state.list_event_names()
    assert_writer_joined()
    print("Cancelled genuine HEASARC transfer after", first["bytes_downloaded"], "bytes; no staging, destination or state", flush=True)

    payload["destination_grant"] = grant(target, "write")
    events = [event async for event in sse(client, payload)]
    assert len(events) >= 2, events
    progress = events[:-1]
    assert all(event["type"] == "progress" for event in progress), events
    sizes = [event["bytes_downloaded"] for event in progress]
    assert all(begin < end for begin, end in zip(sizes, sizes[1:])) and sizes[-1] == SIZE
    assert events[-1] == {
        "type": "complete", "file_name": target.name, "size_bytes": SIZE,
        "sha256": SHA256, "warnings": [],
    }, events[-1]
    assert target.stat().st_size == SIZE and sha256(target.read_bytes()).hexdigest() == SHA256
    assert list(directory.iterdir()) == [target] and not state.list_event_names()
    assert_writer_joined()
    print("Completed HTTP SSE download:", events[-1], flush=True)

    duplicate = [event async for event in sse(client, payload)]
    assert duplicate == [{"type": "error", "error": "A file already exists at the selected destination"}], duplicate
    other = directory / ("other-" + target.name)
    rejected = [event async for event in sse(client, {**payload, "destination_path": str(other)})]
    assert rejected == [{
        "type": "error", "error": "The save authorization is invalid or expired; choose the destination again",
    }], rejected
    outside_archive = [event async for event in sse(client, {
        "url": "https://heasarc.gsfc.nasa.gov/docs/nicer/", "destination_path": str(other),
        "destination_grant": grant(other, "write"),
    })]
    assert outside_archive == [{"type": "error", "error": "The selected URL is not an approved HEASARC archive download"}], outside_archive
    async with httpx.AsyncClient(base_url=address, trust_env=False, timeout=10) as unauthenticated:
        response = await unauthenticated.post("/api/archive/download-to-disk", json=payload)
        assert response.status_code == 401
    assert list(directory.iterdir()) == [target] and not state.list_event_names()
    assert_writer_joined()

    response = await client.post("/api/data/load", json={
        "name": "nicer_archive", "file_path": str(target), "file_grant": grant(target, "read"),
        "fmt": "ogip", "additional_columns": ["DET_ID"],
    })
    response.raise_for_status()
    assert response.json()["success"], response.json()
    assert state.list_event_names() == ["nicer_archive"]
    loaded = state.get_event_data("nicer_archive")
    for field, measured in (("time", times), ("pi", channels), ("detector_id", detectors),
                            ("det_id", detectors), ("gti", gtis)):
        np.testing.assert_array_equal(getattr(loaded, field), measured)
    assert sha256(target.read_bytes()).hexdigest() == SHA256
    assert list(directory.iterdir()) == [target]
    print("No overwrite, mismatched grant, source-policy and authentication refusals verified.", flush=True)
    print("Loaded", len(times), "photons and", len(gtis), "GTIs; exact time, PI, detector and GTI arrays.", flush=True)


async def download_contract(app, directory):
    # The unfiltered event product was listed for this same genuine NICER
    # observation. Cancel after its first real chunk, without completing or
    # duplicating the larger transfer. Preserve a different verified event file.
    checked_observation()
    unrelated = directory / OBSERVATION.name
    unrelated.write_bytes(OBSERVATION.read_bytes())
    name = "ni2300020114_0mpu7_ufa.evt.gz"
    target = directory / name
    marker = "PUBLIC-QUALIFICATION-MARKER"
    url = ARCHIVE_URL.rsplit("/", 1)[0] + f"/{name}?qualification={marker}"
    cancel = asyncio.Event()
    constructors = []
    streams = []
    seen = set()

    def observe(frame, event, result):
        if event != "call" or frame in seen:
            return
        if frame.f_code is RemoteSourceClient.__init__.__code__:
            seen.add(frame)
            data = frame.f_locals
            constructors.append((data["policy"], data["timeouts"], data["max_redirects"], data["chunk_size"]))
        elif frame.f_code is RemoteSourceClient.stream.__wrapped__.__code__:
            seen.add(frame)
            data = frame.f_locals
            streams.append((data["url"], data["max_bytes"], data["cancellation_check"]))

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        service = ArchiveService(app.state.state_manager)
        with_grant = grant(target, "write")
        async with aclosing(service.download_file_to_disk(url, str(target), with_grant, cancel.is_set)) as stream:
            first = await anext(stream)
            assert first["type"] == "progress" and first["bytes_downloaded"] == ARCHIVE_DOWNLOAD_CHUNK_BYTES, first
            cancel.set()
            terminal = [event async for event in stream]
    finally:
        sys.setprofile(previous)
    assert constructors == [(HEASARC_ARCHIVE_POLICY, ARCHIVE_DOWNLOAD_TIMEOUTS, 5, ARCHIVE_DOWNLOAD_CHUNK_BYTES)]
    assert len(streams) == 1 and streams[0][0:2] == (url, MAX_ARCHIVE_DOWNLOAD_BYTES)
    assert callable(streams[0][2])
    assert terminal == [{"type": "error", "error": "Download cancelled"}], terminal
    serialized = json.dumps([first, *terminal])
    assert all(value not in serialized for value in (marker, str(target), with_grant))
    assert list(directory.iterdir()) == [unrelated] and sha256(unrelated.read_bytes()).hexdigest() == SHA256
    assert not app.state.state_manager.list_event_names()
    assert_writer_joined()
    print("Genuine NICER unfiltered transfer cancelled after", first["bytes_downloaded"],
          "bytes; exact archive policy, timeouts, redirect/chunk/byte bounds and unrelated FITS preservation verified.", flush=True)


async def disconnect(app, client, directory):
    target = directory / NUSTAR_NAME
    payload = {
        "url": NUSTAR_URL, "destination_path": str(target),
        "destination_grant": grant(target, "write"),
    }
    callback_checks = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is ArchiveService.download_file_to_disk.__code__:
            callback = frame.f_locals.get("cancellation_check")
            callback_checks.append(
                isinstance(getattr(callback, "__self__", None), Request)
                and getattr(callback, "__func__", None) is Request.is_disconnected
            )

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        async with aclosing(sse(client, payload)) as stream:
            first = await anext(stream)
            assert first["type"] == "progress", first
            assert 0 < first["bytes_downloaded"] < NUSTAR_SIZE, first
            if first["total_bytes"]:
                assert first["total_bytes"] == NUSTAR_SIZE, first
            assert not target.exists() and list(directory.iterdir())
            # Closing the real HTTP response exercises StreamingResponse's
            # disconnect and generator-close behavior.
        async with asyncio.timeout(30):
            while list(directory.iterdir()) or any(
                thread.name == "archive-artifact-writer" for thread in threading.enumerate()
            ):
                await asyncio.sleep(.05)
    finally:
        sys.setprofile(previous)
    assert callback_checks and all(callback_checks), callback_checks
    # A new genuine native grant for the same path can acquire the exclusive
    # claim immediately after disconnect, without repeating a data transfer.
    with open_secure_publication(str(target), grant(target, "write")) as publication:
        key = sha256(os.fsencode(os.path.normcase(str(publication.path)))).digest()
        with ARCHIVE_DOWNLOAD_COORDINATOR.claim(key):
            publication.assert_destination_available()
    assert not list(directory.iterdir())
    assert not app.state.state_manager.list_event_names()
    print("Closed NuSTAR HTTP SSE after", first["bytes_downloaded"], "bytes; actual request callback bound, claim released, no staging, destination or state", flush=True)


async def concurrency(app, directory):
    assert MAX_CONCURRENT_ARCHIVE_DOWNLOADS == 2
    assert MAX_AGGREGATE_ARCHIVE_DOWNLOAD_BYTES == MAX_CONCURRENT_ARCHIVE_DOWNLOADS * MAX_ARCHIVE_DOWNLOAD_BYTES
    state = app.state.state_manager
    sources = (
        (NUSTAR_URL, directory / NUSTAR_NAME, NUSTAR_SIZE),
        (NUSTAR_B_URL, directory / NUSTAR_B_NAME, NUSTAR_B_SIZE),
    )
    transfers = []
    remote_clients = []

    def observe(frame, event, _):
        if event == "call" and frame.f_code is RemoteSourceClient.__init__.__code__:
            remote_clients.append(frame.f_code.co_name)

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        async with AsyncExitStack() as stack:
            for url, target, size in sources:
                token = grant(target, "write")
                # Each transfer has a distinct service instance and owns its
                # actual remote connection while paused at first progress.
                stream = await stack.enter_async_context(aclosing(
                    ArchiveService(state).download_file_to_disk(url, str(target), token)
                ))
                first = await anext(stream)
                assert first["type"] == "progress", first
                assert 0 < first["bytes_downloaded"] < size, first
                if first["total_bytes"]:
                    assert first["total_bytes"] == size, first
                transfers.append((url, target, token, first["bytes_downloaded"]))
                assert not target.exists()

            url, target, token, _ = transfers[0]
            replay = [event async for event in ArchiveService(state).download_file_to_disk(url, str(target), token)]
            assert replay == [{"type": "error", "error": "A download is already using the selected destination"}], replay
            other = directory / ("other-" + NUSTAR_NAME)
            capacity = [event async for event in ArchiveService(state).download_file_to_disk(
                NUSTAR_URL, str(other), grant(other, "write"),
            )]
            assert capacity == [{"type": "error", "error": "Too many archive downloads are already active"}], capacity
            assert len(remote_clients) == MAX_CONCURRENT_ARCHIVE_DOWNLOADS and not other.exists()
            assert len(list(directory.iterdir())) == MAX_CONCURRENT_ARCHIVE_DOWNLOADS
    finally:
        sys.setprofile(previous)
    assert not list(directory.iterdir()) and not state.list_event_names()
    assert_writer_joined()
    print("Concurrent genuine NuSTAR FPMA/B partial transfers:", [transfer[-1] for transfer in transfers], "bytes; active replay and over-capacity refused; both cleaned", flush=True)


async def publication_boundary(app, client, address, directory):
    target = directory / ORBIT_NAME
    payload = {
        "url": ORBIT_URL, "destination_path": str(target),
        "destination_grant": grant(target, "write"),
    }
    published = threading.Event()
    response_closed = threading.Event()
    release = threading.Event()
    publication_closed = threading.Event()
    completion = []
    receipt_steps = []
    original_request = []
    publish_codes = {PosixSecurePublication.publish.__code__, WindowsSecurePublication.publish.__code__}
    close_codes = {PosixSecurePublication.close.__code__, WindowsSecurePublication.close.__code__}

    def observe(frame, event, result):
        # Coordinate a real HTTP close exactly after the successful native
        # publication, without replacing the publication or any network code.
        if event == "return" and frame.f_code in publish_codes and isinstance(result, list):
            assert target.exists()
            published.set()
            if not release.wait(10):
                raise TimeoutError("The HTTP client did not close at publication")
        elif event == "return" and frame.f_code in close_codes:
            publication_closed.set()
        elif event == "return" and frame.f_code is ArchiveService.download_file_to_disk.__code__:
            product = frame.f_locals.get("completion_event")
            if product and not completion:
                completion.append((product, publication_closed.is_set()))
        elif event == "return" and frame.f_code is Request.is_disconnected.__code__:
            if isinstance(result, bool):
                request_id = id(frame.f_locals["self"])
                if not original_request:
                    original_request.append(request_id)
                if completion and request_id == original_request[0]:
                    receipt_steps.append(("disconnected", result))
        elif event == "call" and frame.f_code is json.dumps.__code__:
            product = frame.f_locals.get("obj")
            if isinstance(product, dict) and product.get("type") == "complete":
                receipt_steps.append(("serialized", True))

    def close_client_after_publication():
        try:
            # The independent client thread can close the real connection
            # while the server is paused at native publication's return.
            with httpx.Client(base_url=address, headers=client.headers, trust_env=False, timeout=60) as connection:
                with connection.stream("POST", "/api/archive/download-to-disk", json=payload) as response:
                    response.raise_for_status()
                    for line in response.iter_lines():
                        if line.startswith("data: "):
                            event = json.loads(line.removeprefix("data: "))
                            assert event["type"] == "progress", event
                            assert published.wait(30), "Native publication was not reached"
                            break
                    else:
                        raise AssertionError("No actual transfer progress was received")
            response_closed.set()
        finally:
            release.set()

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        await asyncio.to_thread(close_client_after_publication)
        async with asyncio.timeout(15):
            while not publication_closed.is_set() or not completion:
                await asyncio.sleep(.01)
        assert response_closed.is_set() and published.is_set()
        product, handles_closed_before_completion = completion[0]
        assert handles_closed_before_completion
        assert product["type"] == "complete" and product["file_name"] == ORBIT_NAME
        assert product["warnings"] == []
        assert target.stat().st_size == product["size_bytes"] == ORBIT_SIZE
        digest = sha256(target.read_bytes()).hexdigest()
        assert digest == product["sha256"] == ORBIT_SHA256
        # A fresh granted retry must fail before network I/O, even when the
        # client never received the successful completion receipt.
        retry = [event async for event in sse(client, {
            **payload, "destination_grant": grant(target, "write"),
        })]
        assert retry == [{"type": "error", "error": "A file already exists at the selected destination"}], retry
        # A TCP close can reach the operating system before the ASGI request
        # notices it. If the route encodes a receipt it must still have seen
        # the request as connected; the closed client cannot receive it.
        if ("serialized", True) in receipt_steps:
            serialization = receipt_steps.index(("serialized", True))
            assert ("disconnected", False) in receipt_steps[:serialization], receipt_steps
            assert ("disconnected", True) not in receipt_steps[:serialization], receipt_steps
    finally:
        release.set()
        sys.setprofile(previous)
    assert list(directory.iterdir()) == [target] and not app.state.state_manager.list_event_names()
    assert_writer_joined()
    assert sha256(target.read_bytes()).hexdigest() == digest
    with fits.open(target) as hdus:
        records = [dict(name=hdu.name, rows=hdu.header.get("NAXIS2"), obsid=hdu.header.get("OBS_ID"),
                        mission=hdu.header.get("TELESCOP"), checksum=hdu.verify_checksum(),
                        datasum=hdu.verify_datasum()) for hdu in hdus]
        print("Closed actual HEASARC HTTP response after publication:", product, "FITS HDUs:", records, flush=True)
        assert all(record["checksum"] == record["datasum"] == 1 for record in records), records
        assert any(record["obsid"] == OBSID and record["mission"] == "NICER" for record in records), records
    print("ASGI receipt decisions:", receipt_steps, flush=True)
    print("Client closed before completion; publication handles closed; no-overwrite retry preserved exact artifact", flush=True)


async def remote_refusal(app, client, directory):
    checked_observation()
    unrelated = directory / OBSERVATION.name
    unrelated.write_bytes(OBSERVATION.read_bytes())
    target = directory / ORBIT_NAME
    marker = "PUBLIC-QUALIFICATION-MARKER"
    # The measured observation exists, but this object is absent from its
    # verified public archive index. Test the actual HTTP error, without a
    # fake response or any private credential in the query.
    unavailable = ORBIT_URL + ".not-present"
    events = [event async for event in sse(client, {
        "url": f"{unavailable}?qualification={marker}",
        "destination_path": str(target), "destination_grant": grant(target, "write"),
    })]
    assert len(events) == 1 and events[0]["type"] == "error", events
    assert events[0]["error"] in (
        "The HEASARC server returned HTTP 403", "The HEASARC server returned HTTP 404",
    ), events
    serialized = json.dumps(events)
    assert all(value not in serialized for value in (marker, unavailable, str(target), ORBIT_NAME))
    assert list(directory.iterdir()) == [unrelated]
    assert sha256(unrelated.read_bytes()).hexdigest() == SHA256
    assert not app.state.state_manager.list_event_names()
    assert_writer_joined()
    print("Actual HEASARC denial:", events[0]["error"], "only; unrelated measured NICER bytes and checksum preserved", flush=True)


async def main(mode, mission):
    async with backend() as (app, client, address):
        if mode == "browse":
            await browse(client)
        elif mode == "rxte":
            await browse_rxte(client)
        elif mode == "mission-browse":
            await browse_mission(client, mission)
        elif mode == "crawl":
            await crawl_contract(client)
        elif mode == "crawl-limits":
            await crawl_limits(app)
        elif mode == "crawl-disconnect":
            await crawl_disconnect(app, client, address)
        elif mode == "search":
            await search(client)
        elif mode == "search-timeout":
            await search_timeout(client)
        elif mode == "name":
            await search(client, by_name=True)
        else:
            with tempfile.TemporaryDirectory(prefix="stingray-heasarc-check.") as temporary:
                directory = Path(temporary).resolve()
                if mode == "download":
                    await download(app, client, address, directory)
                elif mode == "download-contract":
                    await download_contract(app, directory)
                elif mode == "disconnect":
                    await disconnect(app, client, directory)
                elif mode == "concurrency":
                    await concurrency(app, directory)
                elif mode == "publication":
                    await publication_boundary(app, client, address, directory)
                else:
                    await remote_refusal(app, client, directory)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("browse", "rxte", "mission-browse", "crawl", "crawl-limits", "crawl-disconnect", "search", "search-timeout", "name", "download", "download-contract", "disconnect", "concurrency", "publication", "refusal"))
    parser.add_argument("--mission", choices=("XMM-Newton", "IXPE", "Swift", "Chandra", "NuSTAR", *GUIDE_EVENT_URLS))
    arguments = parser.parse_args()
    if (arguments.mode == "mission-browse") != (arguments.mission is not None):
        parser.error("--mission is required only for mission-browse")
    asyncio.run(main(arguments.mode, arguments.mission))
