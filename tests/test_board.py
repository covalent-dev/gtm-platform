"""The demo board check (COV-28), against a generated site served by a stand-in HTTP server."""

from __future__ import annotations

import functools
import http.server
import shutil
import threading
from pathlib import Path

import pytest

from gtm.board import check
from gtm.world import build_world, emit_world


@pytest.fixture
def board(tmp_path: Path):
    """A world built for a stand-in server's port, so every link it writes is on that board."""

    world = tmp_path / "world"
    world.mkdir()
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(world / "site"))
    handler.log_message = lambda *a, **k: None
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    emit_world(build_world(7, "2026-11-02", f"http://127.0.0.1:{server.server_address[1]}"), world)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield world
    server.shutdown()
    server.server_close()


def test_a_faithful_board_passes(board: Path):
    import json

    report = check(board)
    assert report.ok, report.problems
    scenario = json.loads((board / "scenario.json").read_text(encoding="utf-8"))
    jsonld = {b["key"] for b in scenario["boards"] if b["connector"] == "jsonld"}
    feeds = {b["key"] for b in scenario["boards"] if b["connector"] == "feed"}
    pages = sum(1 for p in scenario["postings"] for board in p["boards"] if board in jsonld)
    items = sum(1 for p in scenario["postings"] for board in p["boards"] if board in feeds)
    assert report.postings == pages
    assert report.feed_items == items
    assert report.fetched >= 1 + len(scenario["boards"]) + pages + items  # robots, listings, pages


def test_a_missing_page_is_reported(board: Path):
    page = sorted((board / "site/boards/naijajobsfeed/job").iterdir())[0]
    path = f"/boards/naijajobsfeed/job/{page.name}/"
    shutil.rmtree(page)
    report = check(board)
    assert any(p.startswith(f"{path}: HTTP 404") for p in report.problems), report.problems


def test_a_board_serving_another_world_is_reported(board: Path, tmp_path: Path):
    other = tmp_path / "other"
    shutil.copytree(board, other)
    page = sorted((other / "site/boards/naijatechjobs/job").iterdir())[0] / "index.html"
    page.write_text(page.read_text(encoding="utf-8") + "<!-- edited -->", encoding="utf-8")
    report = check(other)
    assert any("differ" in p and page.parent.name in p for p in report.problems), report.problems


def test_only_a_loopback_board_is_checked(board: Path):
    with pytest.raises(ValueError, match="loopback"):
        check(board, "https://jobs.example.com")


def test_a_board_that_is_down_is_a_problem_not_a_crash(tmp_path: Path):
    world = tmp_path / "w"
    emit_world(build_world(7, "2026-11-02", "http://127.0.0.1:9"), world)  # port 9: nothing listens
    report = check(world)
    assert not report.ok and all("no answer" in p for p in report.problems)
