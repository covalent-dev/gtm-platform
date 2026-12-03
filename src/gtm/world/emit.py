"""Write a world to disk: two boards, a demo registry and the fixtures the demo replays.

Output layout (`out` is the directory given to `emit_world`):

    site/                       the demo board's document root (served by nginx in the staging stack)
        robots.txt
        jsonld/jobs/index.html  listing page of the JSON-LD board
        jsonld/job/<key>/index.html   one detail page per posting, with a schema.org JobPosting block
        feed/feed.xml           the RSS board
    registry/sources.json       the two demo sources, in LeadPipe's registry format
    registry/coverage.json      one coverage row per source and country
    fixtures/research/<posting>.json     research results, valid against LeadPipe's research schema
    fixtures/agent/contact/<company>.json  what the contact-finding agent would return
    fixtures/agent/followup/<company>.json what the follow-up drafting agent would return
    fixtures/agent/call/<company>.json     what the call-drafting agent would return (companies with a phone)
    fixtures/reviews.json       scripted human decisions, posted as `taxman-bulk`
    fixtures/injections.json    replies, auto-replies and bounces to inject, by days after the send
    scenario.json               the storyline, in one place, for the runner and for a reader
    manifest.json               seed, counts and a sha256 for every file

Every file is a pure function of (seed, day0, origin): same inputs, same bytes.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, date, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from .model import Company, Posting, World

#: What the pipeline should do with each kind of posting. Intent, written down so the runner and a
#: reader can see why the posting exists; the runner asserts what actually happens.
INTENT = {
    "clean": "collected, gated, classified for a contract, accepted, researched, handed to the CRM and sent",
    "cross_board_duplicate": "published on both boards and collected once (cross-board dedupe)",
    "org_variant": "one company under two spellings; whichever is collected first, the end state is one organization",
    "on_site": "stopped by the clearance gate (the posting requires security clearance); never reaches review",
    "wrong_employment_type": "labelled contract but described as permanent; routed to review and corrected",
    "stale_call_pool": "too old for email; goes to the call pool and gets a call draft",
    "incomplete": "no employer named; routed to review and rejected there",
    "non_tech": "not software work; dropped by the collection relevance filter and never becomes a posting",
    "salaried": "a permanent salaried role; agreed in review, not pitched as a contract",
}

#: Kinds that are researched and offered: everything a contractor would pursue.
RESEARCHED_KINDS = ("clean", "cross_board_duplicate", "org_variant", "stale_call_pool")


def _dump(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _iso(day0: str, days_before: int) -> str:
    return (date.fromisoformat(day0) - timedelta(days=days_before)).isoformat()


def _url(world: World, board: str, posting: Posting) -> str:
    prefix = world.boards.jsonld_prefix if board == "jsonld" else world.boards.feed_prefix
    if board == "jsonld":
        return f"{world.boards.origin}{prefix}/job/{posting.key}/"
    return f"{world.boards.origin}{prefix}/job/{posting.key}/"


def _salary_text(posting: Posting) -> str | None:
    if not posting.salary:
        return None
    low, high, currency, period = posting.salary
    return f"{currency} {low:,} - {high:,} per {period.lower()}"


# --- the boards ---------------------------------------------------------------------------------


def _json_ld(world: World, posting: Posting, company: Company) -> dict[str, Any]:
    block: dict[str, Any] = {
        "@context": "https://schema.org/",
        "@type": "JobPosting",
        "title": posting.title,
        "description": f"<p>{escape(posting.description)}</p>",
        "datePosted": _iso(world.day0, posting.days_before_day0),
        "employmentType": "CONTRACTOR" if posting.employment_label == "Contract" else "FULL_TIME",
        "identifier": {"@type": "PropertyValue", "name": "Demo JSON-LD board", "value": posting.key},
        "jobLocation": {
            "@type": "Place",
            "address": {
                "@type": "PostalAddress",
                "addressLocality": company.city,
                "addressCountry": company.country.upper(),
            },
        },
    }
    if posting.workplace == "remote":
        block["jobLocationType"] = "TELECOMMUTE"
    if posting.company_label:
        organization: dict[str, Any] = {"@type": "Organization", "name": posting.company_label}
        if posting.publishes_domain:
            organization["sameAs"] = f"https://www.{company.domain}"
        block["hiringOrganization"] = organization
    if posting.salary:
        low, high, currency, period = posting.salary
        block["baseSalary"] = {
            "@type": "MonetaryAmount",
            "currency": currency,
            "value": {"@type": "QuantitativeValue", "minValue": low, "maxValue": high, "unitText": period},
        }
    return block


def _detail_page(world: World, posting: Posting, company: Company) -> str:
    block = json.dumps(_json_ld(world, posting, company), indent=2, sort_keys=True, ensure_ascii=False)
    block = block.replace("</", "<\\/")
    employer = escape(posting.company_label or "")
    return (
        "<!doctype html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f"<title>{escape(posting.title)}</title>\n"
        f'<script type="application/ld+json">\n{block}\n</script>\n'
        "</head>\n<body>\n"
        f"<h1>{escape(posting.title)}</h1>\n"
        f"<p class=\"employer\">{employer}</p>\n"
        f"<p class=\"location\">{escape(posting.location)}</p>\n"
        f"<div class=\"description\"><p>{escape(posting.description)}</p></div>\n"
        "</body>\n</html>\n"
    )


def _listing_page(world: World, postings: list[Posting]) -> str:
    rows = "\n".join(
        f'<li><a href="{world.boards.jsonld_prefix}/job/{p.key}/">{escape(p.title)}</a></li>'
        for p in postings
    )
    return (
        "<!doctype html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n<title>Demo board: jobs</title>\n</head>\n'
        f"<body>\n<h1>Demo board</h1>\n<ul>\n{rows}\n</ul>\n</body>\n</html>\n"
    )


def _feed_page(posting: Posting) -> str:
    """The page a feed item links to: plain HTML, so the link in the feed and in research resolves."""

    return (
        "<!doctype html>\n"
        f'<html lang="en">\n<head>\n<meta charset="utf-8">\n<title>{escape(posting.title)}</title>\n</head>\n'
        f"<body>\n<h1>{escape(posting.title)}</h1>\n<p>{escape(posting.company_label or '')}</p>\n"
        f"<p>{escape(posting.location)}</p>\n<p>{escape(posting.description)}</p>\n</body>\n</html>\n"
    )


def _feed(world: World, postings: list[Posting]) -> str:
    items = []
    for p in postings:
        posted = datetime.fromisoformat(_iso(world.day0, p.days_before_day0)).replace(tzinfo=UTC, hour=8)
        title = f"{p.title} at {p.company_label}" if p.company_label else p.title
        parts = [
            f"<title>{escape(title)}</title>",
            f"<link>{escape(_url(world, 'feed', p))}</link>",
            f'<guid isPermaLink="false">{escape(p.key)}</guid>',
            f"<pubDate>{format_datetime(posted)}</pubDate>",
            f"<description>{escape('<p>' + escape(p.description) + '</p>')}</description>",
            f"<location>{escape(p.location)}</location>",
        ]
        if p.company_label:
            parts.append(f"<company>{escape(p.company_label)}</company>")
        parts.append(f"<jobType>{escape(p.employment_label)}</jobType>")
        parts.append(f"<workType>{'remote' if p.workplace == 'remote' else 'onsite'}</workType>")
        if p.salary:
            parts.append(f"<salaryRange>{escape(_salary_text(p) or '')}</salaryRange>")
        items.append("<item>\n  " + "\n  ".join(parts) + "\n</item>")
    body = "\n".join(items)
    last = format_datetime(datetime.fromisoformat(world.day0).replace(tzinfo=UTC, hour=8))
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0">\n<channel>\n'
        "<title>Demo board feed</title>\n"
        f"<link>{escape(world.boards.origin + world.boards.feed_prefix)}/</link>\n"
        "<description>Synthetic job postings for the staging demo</description>\n"
        f"<lastBuildDate>{last}</lastBuildDate>\n"
        f"{body}\n</channel>\n</rss>\n"
    )


# --- the registry -------------------------------------------------------------------------------


def _registry(world: World) -> tuple[dict[str, Any], dict[str, Any]]:
    origin = world.boards.origin
    generated = f"{world.day0}T00:00:00+00:00"

    def countries_of(board: str) -> list[str]:
        return sorted({p.country for p in world.postings if board in p.boards})

    def row(source_id: str, name: str, homepage: str, config: dict[str, Any], board: str) -> dict[str, Any]:
        return {
            "source_id": source_id,
            "name": name,
            "homepage": homepage,
            "base_url": origin,
            "source_type": "regional-board",
            "acquisition_method": "custom-scraper",
            "integration_status": "integrated",
            "cost_model": "free",
            "cost_detail": "A synthetic board served by the staging stack; it costs nothing to read.",
            "free_tier": "Everything.",
            "api_terms": "Synthetic. robots.txt allows all crawlers.",
            "api_docs": None,
            "rate_limit_per_min": 600,
            "requires_proxy": False,
            "requires_solver": False,
            "requires_credential": None,
            "countries": countries_of(board),
            "reason": "Synthetic source for the staging demo.",
            "config": config,
            "verified": True,
            "notes": None,
        }

    sources = [
        row(
            "demo-feed",
            "Demo feed board",
            f"{origin}{world.boards.feed_prefix}/feed.xml",
            {
                "connector": "feed",
                "feed_urls": [f"{origin}{world.boards.feed_prefix}/feed.xml"],
                "title_split": {"separator": " at ", "title": 0, "company": 1},
                "field_map": {
                    "company": "company",
                    "location_text": "location",
                    "employment_type": "jobType",
                    "workplace_type": "workType",
                    "salary_text": "salaryRange",
                },
                "max_items": 200,
                "countries": countries_of("feed"),
                "base_url": origin,
            },
            "feed",
        ),
        row(
            "demo-jsonld",
            "Demo JSON-LD board",
            f"{origin}{world.boards.jsonld_prefix}/jobs/",
            {
                "connector": "jsonld",
                "listing_paths": [f"{world.boards.jsonld_prefix}/jobs/"],
                "detail_pattern": f"^{world.boards.jsonld_prefix}/job/[^/]+/?$",
                "max_details": 30,
                "max_pages": 1,
                "rate_limit_per_min": 600,
                "countries": countries_of("jsonld"),
                "base_url": origin,
            },
            "jsonld",
        ),
    ]
    coverage = [
        {
            "source_id": source["source_id"],
            "country_iso2": country,
            "status": "integrated",
            "evidence": source["homepage"],
            "notes": None,
        }
        for source in sources
        for country in source["countries"]
    ]
    registry = {
        "region": "Synthetic demo",
        "definition": "Two synthetic boards for the staging demo; no real source.",
        "generated_at": generated,
        "generated_by": "gtm.world",
        "note": "Synthetic. `countries: []` would mean the source is not country-scoped.",
        "sources": sources,
    }
    return registry, {
        "note": "Per-country coverage for the synthetic demo sources.",
        "generated_at": generated,
        "coverage": coverage,
    }


# --- fixtures -----------------------------------------------------------------------------------


def _contact_line(company: Company) -> str:
    if company.contact_result == "PERSON_EMAIL" and company.person:
        return f"{company.person.first} {company.person.last}, {company.person.title}: {company.person.email}"
    if company.contact_result == "COMPANY_INBOX":
        return f"the company inbox, {company.inbox}"
    if company.contact_result == "LINKEDIN_ONLY" and company.person:
        return f"{company.person.first} {company.person.last} on LinkedIn: {company.person.linkedin}"
    return "the application form on the posting page"


def _draft_body(posting: Posting, company: Company, channel: str) -> str:
    first = "<name>"
    if channel == "linkedin":
        return (
            f"Hi {first},\n\nI saw the {posting.title.lower()} role at {company.name} and the work on "
            f"{posting.focus}. I take on work like this as a short, bounded contract, so you get a working "
            "piece quickly instead of waiting to fill a seat. Open to a short call this week?"
        )
    return (
        f"Hi {first},\n\n"
        f"Your posting for the {posting.title.lower()} role describes {posting.focus}. I take on work like "
        "this as a short, bounded contract, so you get a working piece of it quickly instead of waiting to "
        "fill a seat.\n\n"
        "If it helps, I can start with one small deliverable from your list and you decide after seeing it. "
        "Would a 20 minute call this week suit you?"
    )


def _research(world: World, posting: Posting, company: Company) -> dict[str, Any]:
    channel = {"PERSON_EMAIL": "email", "COMPANY_INBOX": "email", "LINKEDIN_ONLY": "linkedin"}.get(
        company.contact_result, "form"
    )
    to = {
        "email": company.person.email if company.person and company.person.email else company.inbox,
        "linkedin": company.person.linkedin if company.person else None,
    }.get(channel) or "the application form on the posting page"
    catches: list[str] = []
    recommendation, why = "pursue", "A bounded piece of the stated work fits a short contract."
    if posting.kind == "org_variant":
        recommendation = "pursue_with_caveats"
        catches.append(
            f"The employer is written '{posting.company_label}' on one board and '{company.name}' on another: "
            "one company, so only one approach."
        )
        why = "The work fits a short contract; the two spellings are the same company and get one message."
    if posting.kind == "stale_call_pool":
        recommendation = "pursue_with_caveats"
        catches.append(
            f"Published {posting.days_before_day0} days before the run: confirm the role is still open before "
            "anything is sent."
        )
        why = "The work fits, but the posting is old, so a call is a better first touch than an email."
    drafts = [
        {
            "variant": "conversion-v1",
            "channel": channel,
            "to": to,
            "subject": None if channel == "linkedin" else f"{posting.title}: a bounded way to start",
            "body": _draft_body(posting, company, channel),
            "before_sending": [
                "Read the posting once more and confirm the role is still open.",
                "Check the name in the greeting against the contact record.",
            ],
        }
    ]
    return {
        "position_summary": f"{company.name} ({company.city}, {company.country_name}) needs: {posting.need}",
        "facts": {
            "employment_type": posting.employment_label,
            "location": posting.location,
            "on_site": "No, remote" if posting.workplace == "remote" else "Yes",
            "pay": _salary_text(posting),
            "paperwork": "Independent contractor agreement",
            "language": "English",
            "posted": _iso(world.day0, posting.days_before_day0),
            "closes": None,
            "employer": company.name,
            "employer_url": f"https://www.{company.domain}",
        },
        "fit": [
            f"The work, {posting.focus}, is a bounded piece that can be delivered as a short contract.",
            f"Time-zone overlap with {company.city} is workable.",
        ],
        "catches": catches,
        "motion": {
            "route_key": "posting_to_contract_conversion",
            "why": "A fixed first deliverable addresses the need the posting states.",
        },
        "need": posting.need,
        "hook": f"The posting asks for {posting.focus}.",
        "contact": _contact_line(company),
        "recommendation": recommendation,
        "recommendation_why": why,
        "sources": [_url(world, posting.boards[0], posting), f"https://www.{company.domain}/about"],
        "drafts": drafts,
    }


def _contact_fixture(company: Company, posting: Posting | None) -> dict[str, Any]:
    entry: dict[str, Any] = {"contact_result": company.contact_result, "domain": company.domain}
    if company.person:
        person: dict[str, Any] = {
            "first": company.person.first,
            "last": company.person.last,
            "title": company.person.title,
        }
        if company.person.email:
            person["email"] = company.person.email
        if company.person.linkedin:
            person["linkedin"] = company.person.linkedin
        entry["person"] = person
    entry["note"] = {
        "title": f"Contact: {company.name}",
        "markdown": f"Found by the synthetic contact fixture. Result: {company.contact_result}. "
        f"Mail-server check: {'valid' if company.person and company.person.email else 'not applicable'}.",
    }
    if posting is not None:
        entry["draft"] = {
            "title": f"Draft: conversion-v1 (to {company.person.first if company.person else company.name})",
            "markdown": _draft_body(posting, company, "email").replace(
                "<name>", company.person.first if company.person else "there"
            ),
        }
    phone: dict[str, Any] | None = None
    if company.phone and company.calling_code:
        phone = {
            "number": company.phone.removeprefix(company.calling_code).strip(),
            "country": "US" if company.calling_code == "+1" else "GB",
            "calling_code": company.calling_code,
        }
    return {
        "entry": entry,
        "phone": phone,
        "summary": f"{company.name}: {company.contact_result}.",
    }


def _followup_fixture(company: Company, posting: Posting) -> dict[str, Any]:
    first = company.person.first if company.person else "there"
    return {
        "new_thing": f"One concrete first deliverable for {posting.focus}.",
        "body": (
            f"Hi {first},\n\nA short follow-up to my note about {posting.focus}. To make it easy to say "
            "yes, I can send a one-page outline of a first deliverable you could review before deciding "
            "anything.\n\nShall I send it over?"
        ),
        "checklist": ["Read it against the first email.", "Check nothing new has been published since."],
    }


def _call_fixture(company: Company, posting: Posting) -> dict[str, Any]:
    return {
        "voicemail": (
            f"Hello, this is a short message for {company.person.first if company.person else 'the owner'} at "
            f"{company.name}. I wrote about {posting.focus} and wanted to leave my number in case it is "
            "easier to talk. (Say your number here.) Thank you."
        ),
        "opener": f"I am following up on a note about {posting.focus}.",
        "question": "Is that piece of work still open on your side?",
        "ask": "Would a 20 minute call this week suit you?",
        "receptionist": "Could you tell me who looks after engineering? I will send them a short note.",
        "checklist": ["Read the voicemail out loud once first."],
    }


def _injection(world: World) -> list[dict[str, Any]]:
    return [
        {
            "company": i.company_key,
            "kind": i.kind,
            "after_send_days": i.after_send_days,
            "from_name": i.from_name,
            "from_address": i.from_address,
            "subject_prefix": i.subject_prefix,
            "body": i.body,
        }
        for i in sorted(world.injections, key=lambda x: (x.after_send_days, x.company_key))
    ]


def _reviews(world: World) -> list[dict[str, Any]]:
    out = []
    for r in world.reviews:
        body: dict[str, Any] = {"verdict": r.verdict, "reason": r.reason, "reviewer": "taxman-bulk"}
        if r.corrected_bucket:
            body["corrected_bucket"] = r.corrected_bucket
        if r.corrected_ideal_route:
            body["corrected_ideal_route"] = r.corrected_ideal_route
        out.append({"posting": r.posting_key, "review": body})
    return out


def _scenario(world: World) -> dict[str, Any]:
    return {
        "seed": world.seed,
        "day0": world.day0,
        "origin": world.boards.origin,
        "notes": world.notes,
        "requires": [
            "LeadPipe must load registry/sources.json from this output (LEADPIPE_REGISTRY_DIR, COV-22). Its "
            "normalizer guesses an employer domain from a posting's link unless the link's host is a "
            "registered board host, and a feed item names no domain: without this registry all feed "
            f"postings would be filed under one organization called {world.boards.origin.split('//')[-1].split(':')[0]}.",
            "The runner must pin 'today' to day 0 (CRM_OPS_NOW, COV-19): the nightly ages postings by the real clock.",
        ],
        "companies": [
            {
                "key": c.key,
                "name": c.name,
                "domain": c.domain,
                "country": c.country,
                "contact_result": c.contact_result,
                "contact_email": c.person.email if c.person else None,
                "inbox": c.inbox,
                "phone": c.phone,
            }
            for c in world.companies
        ],
        "postings": [
            {
                "key": p.key,
                "company": p.company_key,
                "kind": p.kind,
                "intent": INTENT[p.kind],
                "title": p.title,
                "boards": list(p.boards),
                "published": _iso(world.day0, p.days_before_day0),
                "board_company_label": p.company_label,
                "employment_label": p.employment_label,
                "workplace": p.workplace,
                "researched": p.kind in RESEARCHED_KINDS,
            }
            for p in world.postings
        ],
        "storyline": {
            "day_0": "Twelve to fifteen companies publish postings on two boards, including every edge case.",
            "pipeline": "collect, gate, classify, review, research, accept, CRM, contact, schedule, send",
            "after_the_first_send": "replies, an auto-reply and a bounce arrive on the days in fixtures/injections.json; "
            "follow-ups go out; the no-reply close fires",
        },
    }


# --- the writer ---------------------------------------------------------------------------------


def emit_world(world: World, out: Path) -> dict[str, Any]:
    """Write every file and return the manifest (also written as `manifest.json`)."""

    out = Path(out)
    files: dict[str, str] = {}

    files["site/robots.txt"] = "User-agent: *\nAllow: /\n"
    jsonld = sorted((p for p in world.postings if "jsonld" in p.boards), key=lambda p: p.key)
    feed = sorted((p for p in world.postings if "feed" in p.boards), key=lambda p: p.key)
    files["site/jsonld/jobs/index.html"] = _listing_page(world, jsonld)
    for p in jsonld:
        files[f"site/jsonld/job/{p.key}/index.html"] = _detail_page(world, p, world.company(p.company_key))
    files["site/feed/feed.xml"] = _feed(world, feed)
    for p in feed:
        files[f"site/feed/job/{p.key}/index.html"] = _feed_page(p)

    registry, coverage = _registry(world)
    files["registry/sources.json"] = _dump(registry)
    files["registry/coverage.json"] = _dump(coverage)

    first_posting: dict[str, Posting] = {}
    for p in world.postings:
        if p.kind in RESEARCHED_KINDS:
            first_posting.setdefault(p.company_key, p)
            files[f"fixtures/research/{p.key}.json"] = _dump(_research(world, p, world.company(p.company_key)))
    for company in world.companies:
        posting = first_posting.get(company.key)
        files[f"fixtures/agent/contact/{company.key}.json"] = _dump(_contact_fixture(company, posting))
        if posting is not None:
            files[f"fixtures/agent/followup/{company.key}.json"] = _dump(_followup_fixture(company, posting))
            if company.phone:
                files[f"fixtures/agent/call/{company.key}.json"] = _dump(_call_fixture(company, posting))
    files["fixtures/reviews.json"] = _dump(_reviews(world))
    files["fixtures/injections.json"] = _dump(_injection(world))
    files["scenario.json"] = _dump(_scenario(world))

    entries = {}
    for relative in sorted(files):
        path = out / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        data = files[relative].encode("utf-8")
        path.write_bytes(data)
        entries[relative] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    manifest = {
        "seed": world.seed,
        "day0": world.day0,
        "origin": world.boards.origin,
        "companies": len(world.companies),
        "postings": len(world.postings),
        "listings": len(jsonld) + len(feed),
        "files": entries,
        "world_sha256": hashlib.sha256(
            "".join(f"{name}:{entry['sha256']}\n" for name, entry in entries.items()).encode()
        ).hexdigest(),
    }
    (out / "manifest.json").write_text(_dump(manifest), encoding="utf-8")
    return manifest
