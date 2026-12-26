"""Check a served demo board against the world that generated it (COV-28).

`python -m gtm board-check --world DIR` fetches robots.txt, the feed, the JSON-LD listing, every page either
one links to, and every page the world's manifest lists under site/, from the origin the world was built for.
It reports what is missing, what differs from the file on disk, and any JSON-LD page without a JobPosting.
It reads only the demo board: the origin must be a loopback address.
"""

from __future__ import annotations

import hashlib
import json
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlsplit

LOOPBACK = ("127.0.0.1", "localhost", "::1")
HREF = re.compile(r'href="([^"]+)"')
JSON_LD = re.compile(r'<script type="application/ld\+json">(.*?)</script>', re.S)


@dataclass
class Report:
    fetched: int = 0
    postings: int = 0
    feed_items: int = 0
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def _get(url: str, timeout: float) -> tuple[int | str, str, bytes]:
    """(status, content type, body); the status is the error's text when nothing answered."""

    request = urllib.request.Request(url, headers={"User-Agent": "gtm-board-check"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.headers.get("Content-Type", ""), response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers.get("Content-Type", ""), b""
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        return f"no answer ({getattr(error, 'reason', error)})", "", b""


def _site_file(world: Path, path: str) -> Path:
    """The file on disk a URL path serves: a directory URL serves its index.html."""

    local = world / "site" / path.lstrip("/")
    return local / "index.html" if path.endswith("/") else local


def check(world: Path, origin: str | None = None, timeout: float = 5.0) -> Report:
    scenario = json.loads((world / "scenario.json").read_text(encoding="utf-8"))
    manifest = json.loads((world / "manifest.json").read_text(encoding="utf-8"))
    # Links are judged against the origin the world was built for; `origin` only changes where pages are fetched.
    built = scenario["origin"].rstrip("/")
    origin = (origin or built).rstrip("/")
    for where in {built, origin}:
        if urlsplit(where).hostname not in LOOPBACK:
            raise ValueError(f"{where} is not the local demo board (loopback only)")
    report = Report()
    seen: set[str] = set()

    def fetch(path: str) -> bytes | None:
        if path in seen:
            return None
        seen.add(path)
        status, ctype, body = _get(origin + path, timeout)
        report.fetched += 1
        if status != 200:
            report.problems.append(f"{path}: HTTP {status}" if isinstance(status, int) else f"{path}: {status}")
            return None
        on_disk = _site_file(world, path)
        if not on_disk.is_file():
            report.problems.append(f"{path}: served, but the world has no {on_disk.relative_to(world)}")
        elif on_disk.read_bytes() != body:
            report.problems.append(f"{path}: the served bytes differ from {on_disk.relative_to(world)}")
        if path.endswith(".xml") and "xml" not in ctype:
            report.problems.append(f"{path}: Content-Type {ctype!r} is not XML")
        if path.endswith("/") and "text/html" not in ctype:
            report.problems.append(f"{path}: Content-Type {ctype!r} is not HTML")
        return body

    def local_path(url: str, base: str) -> str | None:
        parts = urlsplit(urljoin(built + base, url))
        if f"{parts.scheme}://{parts.netloc}" != built:
            report.problems.append(f"{base}: links off the board to {url}")
            return None
        return parts.path or "/"

    fetch("/robots.txt")
    for board in scenario["boards"]:
        if board["connector"] == "feed":
            feed_path = f"{board['path']}/feed.xml"
            feed = fetch(feed_path)
            if feed is None:
                continue
            try:
                items = ET.fromstring(feed).findall("./channel/item")
            except ET.ParseError as error:
                report.problems.append(f"{feed_path}: not XML ({error})")
                items = []
            report.feed_items += len(items)
            for item in items:
                path = local_path(item.findtext("link") or "", feed_path)
                if path:
                    fetch(path)
            continue
        listing_path = f"{board['path']}/jobs/"
        listing = fetch(listing_path)
        if listing is None:
            continue
        for href in HREF.findall(listing.decode("utf-8")):
            path = local_path(href, listing_path)
            if not path or "/job/" not in path:
                continue
            body = fetch(path)
            if body is None:
                continue
            kinds = []
            for block in JSON_LD.findall(body.decode("utf-8")):
                try:
                    kinds.append(json.loads(block).get("@type"))
                except json.JSONDecodeError:
                    report.problems.append(f"{path}: a JSON-LD block is not JSON")
            if "JobPosting" in kinds:
                report.postings += 1
            else:
                report.problems.append(f"{path}: no JobPosting block")
    for name in manifest["files"]:
        if name.startswith("site/"):
            rel = name.removeprefix("site")
            fetch(rel.removesuffix("index.html") if rel.endswith("/index.html") else rel)
    return report


def digest(world: Path) -> str:
    return hashlib.sha256((world / "manifest.json").read_bytes()).hexdigest()[:12]
