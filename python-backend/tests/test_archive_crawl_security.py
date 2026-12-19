"""Security checks using actual public HEASARC directory indexes."""

from __future__ import annotations

import gzip
from hashlib import sha256
import json
from pathlib import Path
import sys
import time

from bs4 import BeautifulSoup
import httpx
import pytest
from main import BACKEND_SESSION_HEADER, create_app
from routes.archive_routes import router as archive_router
from services.archive_service import (
    MAX_ARCHIVE_CRAWL_DIRECTORIES,
    MAX_ARCHIVE_CRAWL_ENTRIES,
    MAX_ARCHIVE_DIRECTORY_ENTRIES,
    ArchiveCrawlBudget,
    ArchiveService,
)
from services.remote_source import RemoteSourceClient, RemoteSourceError, RemoteSourceTimeout

SESSION_SECRET = "archive-crawl-session-secret-at-least-32-bytes"
FILE_GRANT_SECRET = "archive-crawl-file-grant-secret-at-least-32-bytes"
LIST_ROUTE = "/api/archive/list-files"
OBSID = "0123700401"
NICER_ROOT = "https://heasarc.gsfc.nasa.gov/FTP/nicer/data/obs/2019_12/2300020114/"
NICER_EVENT = "ni2300020114_0mpu7_cl.evt.gz"
INDEX_SHA256 = {
    "root": "db12b275498b158c57d290616b402dc03558cad11fe466e8ea759a0c8123cefa",
    "event_cl": "e0a3449523009662f378940707132f6f01847eb529ed206129477d07842c3c97",
}


@pytest.fixture(scope="module")
def observed_indexes():
    fixtures = Path(__file__).parent / "fixtures"
    provenance = json.loads((fixtures / "nicer_2300020114_index_provenance.json").read_text())
    indexes = {}
    for key, digest in INDEX_SHA256.items():
        record = provenance[key]
        packed = (fixtures / record["file"]).read_bytes()
        assert record["stored_encoding"] == "gzip" and sha256(packed).hexdigest() == record["stored_sha256"]
        raw = gzip.decompress(packed)
        assert len(raw) == record["bytes"] and sha256(raw).hexdigest() == record["sha256"] == digest
        assert record["mission"] == "NICER" and record["observation_id"] == "2300020114"
        assert record["url"] == NICER_ROOT + ("" if key == "root" else "xti/event_cl/")
        indexes[key] = raw.decode("utf-8", errors="strict")
    return indexes


def test_list_files_route_is_registered_exactly_once():
    matching = [
        route
        for route in archive_router.routes
        if route.path == "/list-files" and "POST" in (route.methods or set())
    ]
    assert len(matching) == 1


@pytest.mark.parametrize(
    "hostile_href",
    [
        "https://evil.example/x",
        "//evil.example/x",
        "sub%2Fescape/",
        "%2e%2e/",
        "sub%5cescape/",
        "safe/?token=PUBLIC-MARKER",
        "safe/#frag",
        "%00.evt",
        "%GG",
        "%FF",
        "%252e%252e/",
        "%252fetc/",
    ],
)
def test_non_child_href_in_measured_index_is_refused(hostile_href, state_manager, observed_indexes):
    # Deliberately corrupt one genuine observation directory link while the
    # other real child links and NASA directory metadata remain intact.
    html = observed_indexes["root"].replace('href="auxil/"', f'href="{hostile_href}"', 1)
    assert html != observed_indexes["root"]
    with pytest.raises(RemoteSourceError) as error:
        ArchiveService(state_manager)._parse_archive_directory_html(html)
    assert hostile_href not in str(error.value)
    assert "PUBLIC-MARKER" not in str(error.value)


def test_real_navigation_is_skipped_and_event_file_survives(state_manager, observed_indexes):
    service = ArchiveService(state_manager)
    root = BeautifulSoup(observed_indexes["root"], "lxml")
    # These are actual navigation and image paths in the captured NASA index.
    navigation = [link["href"] for link in root.find_all("a") if link.get("href", "").startswith(("?", "/"))]
    icons = [image["src"] for image in root.find_all("img") if image.get("src", "").startswith("/icons/")]
    assert navigation and icons
    assert all(service._decode_archive_entry_href(href) is None for href in navigation + icons)
    assert service._decode_archive_entry_href("../") is None
    entries = service._parse_archive_directory_html(observed_indexes["root"])
    assert {entry["name"] for entry in entries} == {"auxil", "log", "xti"}
    assert all(entry["is_directory"] and entry["size_bytes"] is None for entry in entries)

    events = service._parse_archive_directory_html(observed_indexes["event_cl"])
    measured = [entry for entry in events if entry["name"] == NICER_EVENT]
    assert len(measured) == 1 and not measured[0]["is_directory"]
    assert measured[0]["size_bytes"] == 1992294
    assert service._classify_file_type(NICER_EVENT, "NICER") == "event"

    # A missing size annotation must retain this same actual event entry.
    event_index = BeautifulSoup(observed_indexes["event_cl"], "lxml")
    link = event_index.find("a", href=NICER_EVENT)
    link.next_sibling.replace_with("  \n")
    events_without_size = service._parse_archive_directory_html(str(event_index))
    retained = [entry for entry in events_without_size if entry["name"] == NICER_EVENT]
    assert len(retained) == 1 and retained[0]["size_bytes"] is None
    assert service._format_size(retained[0]["size_bytes"]) == "Unknown"


def test_crawl_parser_rejects_too_many_links_in_measured_index(state_manager, observed_indexes):
    root = observed_indexes["root"]
    observed_link = str(BeautifulSoup(root, "lxml").find("a", href="auxil/"))
    oversized = root.replace("</body>", observed_link * (MAX_ARCHIVE_DIRECTORY_ENTRIES + 1) + "</body>", 1)
    assert oversized != root
    with pytest.raises(RemoteSourceError, match="too many entries"):
        ArchiveService(state_manager)._parse_archive_directory_html(oversized)


@pytest.mark.asyncio
async def test_shared_directory_budget_fails_closed_before_next_real_hop(state_manager, observed_indexes):
    service = ArchiveService(state_manager)
    children = service._parse_archive_directory_html(observed_indexes["root"])
    assert any(entry["name"] == "xti" and entry["is_directory"] for entry in children)
    budget = ArchiveCrawlBudget(time.monotonic() + 10, directories=MAX_ARCHIVE_CRAWL_DIRECTORIES - 1)
    budget.begin_directory()
    assert budget.directories == MAX_ARCHIVE_CRAWL_DIRECTORIES
    constructed = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is RemoteSourceClient.__init__.__code__:
            constructed.append(True)

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        with pytest.raises(RemoteSourceError, match="too large"):
            await service._list_files_recursive(NICER_ROOT + "xti/", "NICER", True, 3, 1, budget, None)
    finally:
        sys.setprofile(previous)
    assert not constructed


def test_shared_entry_budget_fails_closed_across_measured_directories(state_manager, observed_indexes):
    service = ArchiveService(state_manager)
    root = service._parse_archive_directory_html(observed_indexes["root"])
    child = service._parse_archive_directory_html(observed_indexes["event_cl"])
    assert len(root) == 3 and len(child) == 2
    budget = ArchiveCrawlBudget(time.monotonic() + 10, entries=MAX_ARCHIVE_CRAWL_ENTRIES - len(root))
    budget.add_entries(len(root))
    assert budget.entries == MAX_ARCHIVE_CRAWL_ENTRIES
    with pytest.raises(RemoteSourceError, match="too many entries"):
        budget.add_entries(len(child))


@pytest.mark.asyncio
async def test_expired_crawl_deadline_stops_before_real_directory_hop(state_manager):
    budget = ArchiveCrawlBudget(time.monotonic() - 1)
    constructed = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is RemoteSourceClient.__init__.__code__:
            constructed.append(True)

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        with pytest.raises(RemoteSourceTimeout):
            await ArchiveService(state_manager)._list_files_recursive(NICER_ROOT, "NICER", True, 3, 0, budget, None)
    finally:
        sys.setprofile(previous)
    assert not constructed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"mission": "XMM-Newton", "obsid": OBSID, "max_depth": -1},
        {"mission": "XMM-Newton", "obsid": OBSID, "max_depth": 4},
        {"mission": "XMM-Newton", "obsid": OBSID, "max_depth": True},
        {"mission": "XMM-Newton", "obsid": OBSID, "recursive": "true"},
        {"mission": "XMM-Newton", "obsid": OBSID, "recursive": 1},
        {"mission": "XMM-Newton", "obsid": "../escape"},
        {"mission": "XMM-Newton", "obsid": "x" * 129},
        {"mission": "XMM-Newton", "obsid": OBSID, "obs_time": "x" * 65},
        {"mission": "XMM-Newton", "obsid": OBSID, "extra": True},
        {
            "mission": "RXTE",
            "obsid": "93087-01-02-11",
            "obs_data": {"prnb": "93087", "extra": True},
        },
    ],
)
async def test_list_route_rejects_unbounded_or_coercive_requests(
    payload,
    state_manager,
):
    app = create_app(
        session_secret=SESSION_SECRET,
        file_grant_secret=FILE_GRANT_SECRET,
    )
    app.state.state_manager = state_manager
    app.state.performance_monitor = None
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={BACKEND_SESSION_HEADER: SESSION_SECRET},
    ) as client:
        response = await client.post(LIST_ROUTE, json=payload)

    assert response.status_code == 422
    assert "../escape" not in response.text
    assert "x" * 65 not in response.text
