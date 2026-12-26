"""The synthetic world: deterministic, complete, realistic and checked all the way down."""

from __future__ import annotations

import hashlib
import json
import re
import xml.etree.ElementTree as ElementTree
from pathlib import Path

import pytest

from gtm.__main__ import main
from gtm.world import build_world, emit_world
from gtm.world.domains import load_register
from gtm.world.model import CONTACT_RESULTS, INJECTION_KINDS, KINDS

#: What the world promises, and what the case study and the record repeat. One place.
TARGETS = {
    "boards": 12,
    "companies": 90,
    "postings": 240,
    "kept": 180,
    "researched": 22,
    "accepted": 18,
    "reviews": 24,
    "corrections": 6,
    "contacts": 40,
    "sends": 60,
    "calls_booked": 4,
    "runs": 540,
    "incidents": 11,
}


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
    for key, value in TARGETS.items():
        assert base[key] == other[key] == value, key


def test_the_manifest_matches_the_files(out):
    manifest = read(out, "manifest.json")
    for relative, entry in manifest["files"].items():
        data = (out / relative).read_bytes()
        assert len(data) == entry["bytes"]
        assert hashlib.sha256(data).hexdigest() == entry["sha256"]
    on_disk = {str(p.relative_to(out)) for p in out.rglob("*") if p.is_file()} - {"manifest.json"}
    assert on_disk == set(manifest["files"])


def test_the_counts_are_the_ones_the_documents_repeat(world):
    counts = world.counts()
    for key, value in TARGETS.items():
        assert counts[key] == value, f"{key}: {counts[key]}"
    assert counts["dropped"] == 60
    assert counts["listings"] > counts["postings"], "the duplicate postings are listed twice"
    assert counts["organization_records"] == 92, "two spellings exist until the merge"
    assert counts["failed_runs"] > 0


def test_the_twelve_boards_are_boards_career_pages_and_feeds(world):
    kinds = {}
    for board in world.boards:
        kinds[board.kind] = kinds.get(board.kind, 0) + 1
    assert kinds == {"board": 8, "career page": 2, "feed": 2}
    assert {b.connector for b in world.boards} == {"jsonld", "feed"}
    assert len({b.key for b in world.boards}) == 12


def test_every_edge_case_the_storyline_names(world):
    assert {p.kind for p in world.postings} == set(KINDS)
    by_kind = {k: [p for p in world.postings if p.kind == k] for k in KINDS}
    # a cross-board duplicate is published on two boards
    assert all(len(p.boards) == 2 and len(set(p.boards)) == 2 for p in by_kind["cross_board_duplicate"])
    # an org-name variant: two spellings of one company that differ only in spacing
    labels = {p.company_label for p in by_kind["org_variant"]}
    assert len(labels) == 4
    assert len({p.company_key for p in by_kind["org_variant"]}) == 2
    # an on-site role, a wrong employment type, a stale posting, incomplete data
    assert all(p.workplace == "on-site" for p in by_kind["on_site"])
    wrong = by_kind["wrong_employment_type"][0]
    assert wrong.employment_label == "Contract" and "permanent" in wrong.description.lower()
    assert all(p.days_before_day0 > 40 for p in by_kind["stale_call_pool"])
    assert all(p.company_label is None for p in by_kind["incomplete"])
    # the funnel shows both a stated salary and a posting with none
    assert any(p.salary for p in world.postings) and any(p.salary is None for p in world.postings)
    # every posting landed inside the forty five day window
    assert all(0 < p.days_before_day0 <= 45 for p in world.postings if p.kind != "stale_call_pool")


def test_the_people_are_nigerian_and_ghanaian_apart_from_two_families(world):
    assert {c.country for c in world.companies} == {"ng", "gh"}
    assert {c.contact_result for c in world.companies} == set(CONTACT_RESULTS)
    origins = {c.person.origin for c in world.companies if c.person}
    assert {"lebanese-nigerian", "indian-nigerian"} <= origins
    people = [c.person for c in world.companies if c.person]
    assert len({f"{p.first} {p.last}" for p in people}) == len(people), "no two people share a name"


def test_every_domain_is_in_the_register_and_was_checked_unregistered(out, world):
    register = load_register()
    assert register, "world/domains.tsv is the proof; it must exist"
    for domain in [b.homepage for b in world.boards] + [c.domain for c in world.companies]:
        row = register.get(domain)
        assert row is not None, f"{domain} is not in world/domains.tsv"
        assert row["status"] == "unregistered", f"{domain} is {row['status']}"
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["checked"]), domain
        assert row["via"] in ("rdap", "whois", "dns"), domain
    # and the emitted world carries the same register, so a reader of the output sees it too
    emitted = (out / "domains.tsv").read_text(encoding="utf-8")
    assert "checked" in emitted and "registered\t" not in emitted.replace("unregistered\t", "")


def test_no_example_domain_or_fictional_phone_reaches_the_public_world(out):
    text = "\n".join(p.read_text(encoding="utf-8") for p in sorted(out.rglob("*")) if p.is_file())
    assert ".example" not in text
    assert "+1 555" not in text and "+44 7700" not in text
    for number in re.findall(r"\+\d[\d ()-]{6,}\d", text):
        assert re.fullmatch(r"\+234 \d{3} \d{3} \d{4}|\+233 \d{2} \d{3} \d{4}", number), number
    for host in re.findall(r"https?://([\w.-]+)", text):
        assert host in {"127.0.0.1", "schema.org", "www.linkedin.com"} or host == "www.linkedin.com" \
            or host.endswith((".com", ".ng", ".com.ng", ".gh", ".com.gh")), host


def test_the_fallback_flag_puts_everything_back_on_example(tmp_path):
    fallback = emit_world(build_world(7, fallback_example=True), tmp_path / "f")
    text = "\n".join(p.read_text(encoding="utf-8") for p in sorted((tmp_path / "f").rglob("*")) if p.is_file())
    assert ".example" in text
    assert fallback["fallback_example"] is True
    assert re.search(r"\+1 555-01\d\d", text)


def test_the_feeds_are_well_formed_rss_with_the_elements_the_registry_maps(out, world):
    for board in world.boards:
        if board.connector != "feed":
            continue
        root = ElementTree.parse(out / f"site{board.path}/feed.xml").getroot()
        items = root.findall("./channel/item")
        expected = [p for p in world.postings if board.key in p.boards]
        assert len(items) == len(expected)
        config = next(s for s in read(out, "registry/sources.json")["sources"]
                      if s["source_id"] == board.key)["config"]
        for element in config["field_map"].values():
            assert any(item.find(element) is not None for item in items), element


def test_every_jsonld_board_links_every_detail_page_and_each_has_a_jobposting(out, world):
    sources = {s["source_id"]: s for s in read(out, "registry/sources.json")["sources"]}
    for board in world.boards:
        if board.connector != "jsonld":
            continue
        config = sources[board.key]["config"]
        pattern = re.compile(config["detail_pattern"])
        listing = (out / f"site{board.path}/jobs/index.html").read_text(encoding="utf-8")
        links = re.findall(r'href="([^"]+)"', listing)
        expected = [p for p in world.postings if board.key in p.boards]
        assert len(links) == len(expected)
        assert all(pattern.search(link) for link in links)
        for link in links:
            page = (out / "site" / link.strip("/") / "index.html").read_text(encoding="utf-8")
            match = re.search(r'<script type="application/ld\+json">\s*(.*?)\s*</script>', page, re.S)
            block = json.loads(match.group(1))
            assert block["@type"] == "JobPosting" and block["title"] and block["description"]
            assert block["datePosted"] and block["jobLocation"]["address"]["addressCountry"].isupper()


def test_the_registry_has_twelve_sources_and_matching_coverage(out, world):
    registry = read(out, "registry/sources.json")
    coverage = read(out, "registry/coverage.json")["coverage"]
    assert [s["source_id"] for s in registry["sources"]] == [b.key for b in world.boards]
    for source in registry["sources"]:
        assert source["integration_status"] == "integrated" and source["requires_credential"] is None
        assert source["homepage"].startswith("https://")
        rows = {c["country_iso2"] for c in coverage if c["source_id"] == source["source_id"]}
        assert rows == set(source["countries"]) and rows


FORBIDDEN_PRICE = re.compile(r"(?i)[$€£]|\b(?:usd|eur|gbp)\b|\bper\s+hour\b|\b\d+(?:[.,]\d+)?\s?k\b")


def test_research_fixtures_follow_the_schema_and_the_draft_rules(out, world):
    required = {
        "position_summary", "facts", "fit", "catches", "motion", "need", "hook", "contact",
        "recommendation", "recommendation_why", "sources", "drafts",
    }
    facts = {
        "employment_type", "location", "on_site", "pay", "paperwork", "language", "posted", "closes",
        "employer", "employer_url",
    }
    files = sorted((out / "fixtures/research").glob("*.json"))
    assert len(files) == TARGETS["researched"]
    for path in files:
        result = json.loads(path.read_text(encoding="utf-8"))
        assert set(result) == required, path.name
        assert set(result["facts"]) == facts
        assert result["recommendation"] in ("pursue", "pursue_with_caveats", "pass")
        assert re.match(r"^https?://", result["sources"][0])
        for draft in result["drafts"]:
            body = draft["body"]
            assert re.match(r"^Hi <name>,$", body.splitlines()[0]) and body.splitlines()[1] == ""
            assert len(body.split()) <= 120 and "`" not in body
            assert not FORBIDDEN_PRICE.search(body) and not FORBIDDEN_PRICE.search(draft["subject"] or "")
            assert [h for h in re.findall(r"<[^<>\n]{1,80}>", body) if h != "<name>"] == []
            assert (draft["subject"] is None) == (draft["channel"] == "linkedin")


def test_the_contacts_are_forty_people_with_a_role_a_route_and_a_confidence(out, world):
    assert len(world.contacts) == TARGETS["contacts"]
    assert sum(1 for c in world.contacts if c.primary) == TARGETS["researched"]
    for contact in world.contacts:
        assert contact.role and contact.route in ("email", "linkedin", "form", "inbox")
        assert contact.confidence in ("high", "medium", "low")
        assert contact.person.first and contact.person.last
    emails = [c.person.email for c in world.contacts if c.person.email]
    assert len(emails) == len(set(emails))
    for company in world.companies:
        entry = read(out, f"fixtures/agent/contact/{company.key}.json")
        assert entry["entry"]["contact_result"] == company.contact_result
        if company.contact_result == "PERSON_EMAIL":
            assert entry["entry"]["person"]["email"].endswith(f"@{company.domain}")
        if company.contact_result in ("COMPANY_INBOX", "FORM_ONLY"):
            assert "person" not in entry["entry"]


def test_sixty_sends_over_three_weeks_with_replies_auto_replies_bounces_and_calls(out, world):
    assert len(world.sends) == TARGETS["sends"]
    kinds = {s.kind for s in world.sends}
    assert kinds == {"first", "follow_up", "second_follow_up"}
    assert sorted({s.kind for s in world.sends}).__len__() == 3
    assert all(0 <= s.day_before_day0 <= 21 for s in world.sends)
    assert all(s.to and "@" in s.to for s in world.sends)
    assert {s.outcome for s in world.sends} == {"none", "reply", "auto_reply", "bounce"}
    assert sum(1 for s in world.sends if s.outcome == "reply") == TARGETS["calls_booked"] + 5
    assert sum(1 for s in world.sends if s.outcome == "bounce") == 3
    # the first send of every engagement goes before its follow-ups (a bigger day is earlier)
    for posting_key in {s.posting_key for s in world.sends}:
        mine = sorted((s for s in world.sends if s.posting_key == posting_key),
                      key=lambda s: -s.day_before_day0)
        assert mine[0].kind == "first"
        # a bounced address gets no follow-up; everyone else gets two, in order
        assert [s.kind for s in mine] in (
            ["first", "follow_up", "second_follow_up"], ["first"])


def test_injections_cover_a_reply_an_auto_reply_and_a_bounce(out, world):
    injections = read(out, "fixtures/injections.json")
    assert {i["kind"] for i in injections} == set(INJECTION_KINDS)
    assert len(injections) == sum(1 for s in world.sends if s.outcome != "none")
    assert all(1 <= i["after_send_days"] <= 21 for i in injections)
    bounce = next(i for i in injections if i["kind"] == "bounce")
    assert bounce["from_address"].startswith("mailer-daemon@")
    assert "@" in bounce["body"] and world.company(bounce["company"]).domain in bounce["from_address"]


def test_the_reviews_are_twenty_four_with_six_corrections(out, world):
    reviews = read(out, "fixtures/reviews.json")
    keys = {p.key for p in world.postings}
    assert len(reviews) == TARGETS["reviews"]
    assert sum(1 for r in reviews if r["review"]["verdict"] == "correct") == TARGETS["corrections"]
    assert all(r["posting"] in keys for r in reviews)
    assert all(r["review"]["reviewer"] == "taxman-bulk" for r in reviews)
    assert all(r["review"]["verdict"] in ("agree", "correct", "unsure") and r["review"]["reason"]
               for r in reviews)


def test_the_engagements_carry_the_outcome_layer(out, world):
    engagements = read(out, "fixtures/engagements.json")
    assert len(engagements) == TARGETS["researched"]
    assert {e["stage_key"] for e in engagements} <= {
        "contact.approached", "contact.responded", "contact.scoped", "convert.proposed"}
    outcomes = {e["outcome"] for e in engagements}
    assert {"reply", "auto_reply", "bounce"} <= outcomes
    assert sum(1 for e in engagements if e["outcome"] == "call_booked") == TARGETS["calls_booked"]
    assert all(e["contacts"] for e in engagements)
    assert sum(len(e["contacts"]) for e in engagements) == TARGETS["contacts"]
    assert any(len(e["sends"]) >= 3 for e in engagements)


def test_forty_five_days_of_runs_at_twelve_sources_with_three_failing(out, world):
    runs = read(out, "history/runs.json")
    assert len(runs) == TARGETS["runs"]
    assert {r["source_id"] for r in runs} == {b.key for b in world.boards}
    assert len({r["day"] for r in runs}) == 45
    failed = {r["source_id"] for r in runs if r["status"] == "failed"}
    assert len(failed) == 3, failed
    assert all(r["error"] for r in runs if r["status"] == "failed")


def test_the_eleven_incidents_are_written_up(out, world):
    incidents = read(out, "history/incidents.json")
    assert len(incidents) == TARGETS["incidents"]
    assert all(i["title"] and i["impact"] and i["cause"] and i["fix"] and i["minutes"] > 0
               for i in incidents)
    assert len({i["title"] for i in incidents}) == TARGETS["incidents"]


def test_the_schedule_covers_every_posting_and_send(out, world):
    schedule = read(out, "history/schedule.json")
    assert set(schedule["postings"]) == {p.key for p in world.postings}
    assert len(schedule["calls_booked"]) == TARGETS["calls_booked"]
    for key, days in schedule["send_days"].items():
        assert days and all(0 <= day <= 21 for day in days)


def test_the_cli_writes_a_world_and_checks_domains(tmp_path, capsys):
    assert main(["world", "--out", str(tmp_path / "w"), "--seed", "3", "--day0", "2026-12-07"]) == 0
    output = capsys.readouterr().out
    assert "seed 3" in output
    assert "12 boards" in output
    assert read(tmp_path / "w", "scenario.json")["day0"] == "2026-12-07"


def test_a_bad_day0_fails_early():
    with pytest.raises(ValueError):
        build_world(1, "not-a-date")


def test_every_feed_link_resolves_to_a_page_the_board_serves(out, world):
    for board in world.boards:
        if board.connector != "feed":
            continue
        root = ElementTree.parse(out / f"site{board.path}/feed.xml").getroot()
        for link in (item.findtext("link") for item in root.findall("./channel/item")):
            path = link.removeprefix(world.origin).strip("/")
            assert (out / "site" / path / "index.html").is_file(), link
    for path in sorted(out.glob("fixtures/research/*.json")):
        source = json.loads(path.read_text(encoding="utf-8"))["sources"][0]
        local = source.removeprefix(world.origin).strip("/")
        assert (out / "site" / local / "index.html").is_file(), source


def test_the_board_host_is_the_one_the_registry_names(out, world):
    from urllib.parse import urlsplit

    for source in read(out, "registry/sources.json")["sources"]:
        assert urlsplit(source["base_url"]).netloc == urlsplit(world.origin).netloc
    assert any("registry" in line for line in read(out, "scenario.json")["requires"])
