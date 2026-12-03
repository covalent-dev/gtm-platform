"""The synthetic world: deterministic, complete, and synthetic all the way down."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ElementTree
from pathlib import Path

import pytest

from gtm.__main__ import main
from gtm.world import build_world, emit_world
from gtm.world.model import CONTACT_RESULTS, INJECTION_KINDS, KINDS


@pytest.fixture(scope="module")
def world():
    return build_world()


@pytest.fixture(scope="module")
def out(tmp_path_factory, world):
    path = tmp_path_factory.mktemp("world")
    emit_world(world, path)
    return path


def read(out: Path, relative: str):
    return json.loads((out / relative).read_text(encoding="utf-8"))


def test_the_same_seed_gives_the_same_bytes(tmp_path):
    first = emit_world(build_world(7), tmp_path / "a")
    second = emit_world(build_world(7), tmp_path / "b")
    assert first == second
    assert (tmp_path / "a" / "manifest.json").read_bytes() == (tmp_path / "b" / "manifest.json").read_bytes()


def test_another_seed_gives_another_world_with_the_same_storyline(tmp_path):
    base = emit_world(build_world(7), tmp_path / "a")
    other_world = build_world(8)
    other = emit_world(other_world, tmp_path / "b")
    assert base["world_sha256"] != other["world_sha256"]
    assert {p.kind for p in other_world.postings} == set(KINDS)
    assert base["postings"] == other["postings"] and base["listings"] == other["listings"]


def test_the_manifest_matches_the_files(out):
    manifest = read(out, "manifest.json")
    import hashlib

    for relative, entry in manifest["files"].items():
        data = (out / relative).read_bytes()
        assert len(data) == entry["bytes"]
        assert hashlib.sha256(data).hexdigest() == entry["sha256"]
    on_disk = {str(p.relative_to(out)) for p in out.rglob("*") if p.is_file()} - {"manifest.json"}
    assert on_disk == set(manifest["files"])


def test_the_size_and_every_edge_case_the_storyline_names(world):
    assert 12 <= len(world.companies) <= 15
    assert {p.kind for p in world.postings} == set(KINDS)
    by_kind = {k: [p for p in world.postings if p.kind == k] for k in KINDS}
    # a cross-board duplicate is published on both boards
    assert all(set(p.boards) == {"jsonld", "feed"} for p in by_kind["cross_board_duplicate"])
    # an org-name variant: two spellings of one company that differ only by spaces
    labels = {p.company_label for p in by_kind["org_variant"]}
    assert len(labels) == 2 and len({label.replace(" ", "") for label in labels}) == 1
    assert len({p.company_key for p in by_kind["org_variant"]}) == 1
    # an on-site role, a wrong employment type, a stale posting, incomplete data
    assert all(p.workplace == "on-site" for p in by_kind["on_site"])
    wrong = by_kind["wrong_employment_type"][0]
    assert wrong.employment_label == "Contract" and "permanent" in wrong.description.lower()
    assert all(p.days_before_day0 > 30 for p in by_kind["stale_call_pool"])
    # fresh enough to stay inside the nightly's 21-day freshness window for the whole scenario
    assert all(p.days_before_day0 <= 10 for p in world.postings if p.kind != "stale_call_pool")
    assert all(p.company_label is None for p in by_kind["incomplete"])


def test_every_contact_result_appears_and_two_companies_have_a_phone(world):
    assert {c.contact_result for c in world.companies} == set(CONTACT_RESULTS)
    phones = [c for c in world.companies if c.phone]
    assert {c.calling_code for c in phones} == {"+1", "+44"}


def test_every_identifier_is_synthetic(out):
    text = "\n".join(
        p.read_text(encoding="utf-8") for p in sorted(out.rglob("*")) if p.is_file()
    )
    for address in re.findall(r"[\w.+-]+@([\w.-]*\w)", text):
        assert address.endswith(".example"), address
    allowed_hosts = {"127.0.0.1", "schema.org"}
    for host in re.findall(r"https?://([\w.-]+)", text):
        assert host in allowed_hosts or host.endswith(".example"), host
    for number in re.findall(r"\+\d[\d ()-]{6,}\d", text):
        assert re.fullmatch(r"\+1 555-01\d\d|\+44 7700 900\d{3}", number), number


def test_the_feed_is_well_formed_rss_with_the_elements_the_registry_maps(out, world):
    root = ElementTree.parse(out / "site/feed/feed.xml").getroot()
    items = root.findall("./channel/item")
    expected = [p for p in world.postings if "feed" in p.boards]
    assert len(items) == len(expected)
    sources = read(out, "registry/sources.json")["sources"]
    feed = next(s for s in sources if s["source_id"] == "demo-feed")["config"]
    for element in feed["field_map"].values():
        assert any(item.find(element) is not None for item in items), element
    titled = [i.findtext("title") for i in items]
    assert all(" at " in t for t, p in zip(titled, sorted(expected, key=lambda p: p.key)) if p.company_label)


def test_the_jsonld_board_links_every_detail_page_and_each_has_a_jobposting(out, world):
    sources = read(out, "registry/sources.json")["sources"]
    config = next(s for s in sources if s["source_id"] == "demo-jsonld")["config"]
    pattern = re.compile(config["detail_pattern"])
    listing = (out / "site/jsonld/jobs/index.html").read_text(encoding="utf-8")
    links = re.findall(r'href="([^"]+)"', listing)
    expected = [p for p in world.postings if "jsonld" in p.boards]
    assert len(links) == len(expected) and all(pattern.search(link) for link in links)
    for link in links:
        page = (out / "site" / link.strip("/") / "index.html").read_text(encoding="utf-8")
        match = re.search(r'<script type="application/ld\+json">\s*(.*?)\s*</script>', page, re.S)
        block = json.loads(match.group(1))
        assert block["@type"] == "JobPosting" and block["title"] and block["description"]
        assert block["datePosted"] and block["jobLocation"]["address"]["addressCountry"].isupper()


def test_the_registry_has_the_two_demo_sources_and_matching_coverage(out):
    registry = read(out, "registry/sources.json")
    coverage = read(out, "registry/coverage.json")["coverage"]
    assert [s["source_id"] for s in registry["sources"]] == ["demo-feed", "demo-jsonld"]
    for source in registry["sources"]:
        assert source["integration_status"] == "integrated" and source["requires_credential"] is None
        rows = {c["country_iso2"] for c in coverage if c["source_id"] == source["source_id"]}
        assert rows == set(source["countries"]) and rows


FORBIDDEN_PRICE = re.compile(r"(?i)[$€£]|\b(?:usd|eur|gbp)\b|\bper\s+hour\b|\b\d+(?:[.,]\d+)?\s?k\b")


def test_research_fixtures_follow_the_research_schema_and_the_draft_rules(out, world):
    required = {
        "position_summary", "facts", "fit", "catches", "motion", "need", "hook", "contact",
        "recommendation", "recommendation_why", "sources", "drafts",
    }
    facts = {
        "employment_type", "location", "on_site", "pay", "paperwork", "language", "posted", "closes",
        "employer", "employer_url",
    }
    files = sorted((out / "fixtures/research").glob("*.json"))
    assert len(files) >= 10
    for path in files:
        result = json.loads(path.read_text(encoding="utf-8"))
        assert set(result) == required, path.name
        assert set(result["facts"]) == facts
        assert result["recommendation"] in ("pursue", "pursue_with_caveats", "pass")
        assert re.match(r"^https?://", result["sources"][0])
        assert any(d["variant"].startswith("conversion-") for d in result["drafts"])
        for draft in result["drafts"]:
            body = draft["body"]
            assert re.match(r"^Hi <name>,$", body.splitlines()[0]) and body.splitlines()[1] == ""
            assert len(body.split()) <= 120 and "`" not in body
            assert not FORBIDDEN_PRICE.search(body) and not FORBIDDEN_PRICE.search(draft["subject"] or "")
            assert [h for h in re.findall(r"<[^<>\n]{1,80}>", body) if h != "<name>"] == []
            assert re.match(r"^[a-z0-9-]+-v\d+$", draft["variant"])
            assert (draft["subject"] is None) == (draft["channel"] == "linkedin")
    researched = {p.key for p in world.postings if p.kind in ("clean", "cross_board_duplicate", "org_variant", "stale_call_pool")}
    assert {p.stem for p in files} == researched


def test_contact_fixtures_say_what_the_contact_step_finds(out, world):
    for company in world.companies:
        entry = read(out, f"fixtures/agent/contact/{company.key}.json")["entry"]
        assert entry["contact_result"] == company.contact_result
        if company.contact_result == "PERSON_EMAIL":
            assert entry["person"]["email"].endswith(f"@{company.domain}")
        if company.contact_result in ("COMPANY_INBOX", "FORM_ONLY"):
            assert "person" not in entry


def test_injections_cover_a_reply_an_auto_reply_and_a_bounce(out, world):
    injections = read(out, "fixtures/injections.json")
    assert {i["kind"] for i in injections} == set(INJECTION_KINDS)
    assert all(1 <= i["after_send_days"] <= 21 for i in injections)
    bounce = next(i for i in injections if i["kind"] == "bounce")
    assert bounce["from_address"].startswith("mailer-daemon@")
    company = world.company(bounce["company"])
    assert company.person.email in bounce["body"]


def test_reviews_are_posted_as_taxman_bulk_and_name_real_postings(out, world):
    reviews = read(out, "fixtures/reviews.json")
    keys = {p.key for p in world.postings}
    assert reviews and all(r["posting"] in keys for r in reviews)
    assert all(r["review"]["reviewer"] == "taxman-bulk" for r in reviews)
    assert all(r["review"]["verdict"] in ("agree", "correct", "unsure") and r["review"]["reason"] for r in reviews)


def test_the_cli_writes_a_world(tmp_path, capsys):
    assert main(["world", "--out", str(tmp_path / "w"), "--seed", "3", "--day0", "2026-12-07"]) == 0
    assert "seed 3" in capsys.readouterr().out
    assert read(tmp_path / "w", "scenario.json")["day0"] == "2026-12-07"


def test_a_bad_day0_fails_early():
    with pytest.raises(ValueError):
        build_world(1, "not-a-date")


def test_every_feed_link_resolves_to_a_page_the_board_serves(out, world):
    root = ElementTree.parse(out / "site/feed/feed.xml").getroot()
    for link in (item.findtext("link") for item in root.findall("./channel/item")):
        path = link.removeprefix(world.boards.origin).strip("/")
        assert (out / "site" / path / "index.html").is_file(), link
    for path in sorted(out.glob("fixtures/research/*.json")):
        source = json.loads(path.read_text(encoding="utf-8"))["sources"][0]
        local = source.removeprefix(world.boards.origin).strip("/")
        assert (out / "site" / local / "index.html").is_file(), source


def test_the_board_host_is_the_one_the_registry_names(out, world):
    from urllib.parse import urlsplit

    for source in read(out, "registry/sources.json")["sources"]:
        assert urlsplit(source["base_url"]).netloc == urlsplit(world.boards.origin).netloc
    assert any("registry" in line for line in read(out, "scenario.json")["requires"])
