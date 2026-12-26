"""Write a world to disk: the boards, the registry, the fixtures and the record.

Output layout (`out` is the directory given to `emit_world`):

    site/boards/<board>/jobs/index.html      listing page of a JSON-LD board
    site/boards/<board>/job/<key>/index.html one detail page per posting, with a schema.org JobPosting
    site/boards/<board>/feed.xml             an RSS board
    registry/sources.json                    the twelve sources, in LeadPipe's registry format
    registry/coverage.json                   one coverage row per source and country
    fixtures/research/<posting>.json         research results, valid against LeadPipe's research schema
    fixtures/agent/contact/<company>.json    what the contact-finding agent would return
    fixtures/agent/followup/<company>.json   what the follow-up drafting agent would return
    fixtures/agent/call/<company>.json       what the call-drafting agent would return
    fixtures/reviews.json                    scripted human decisions, posted as `taxman-bulk`
    fixtures/injections.json                 replies, auto-replies and bounces, by days after the send
    fixtures/engagements.json                the twenty two engagements, their contacts and their sends
    history/runs.json                        forty five days of runs at twelve sources
    history/schedule.json                    which day each posting arrived, was reviewed, was sent
    history/incidents.json                   the eleven incidents, written up
    domains.tsv                              the register of every domain and when it was checked
    scenario.json                            the storyline in one file; manifest.json lists every file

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
    "excluded_role": "a software-adjacent role outside the route; dropped at the funnel's excluded-role gate",
    "noise": "an agency reposting a role under its own name; dropped by the noise rules",
    "offshore": "outside the workspace's market; dropped at the geography gate",
}

#: Kinds that are researched and offered: everything a contractor would pursue.
RESEARCHED_KINDS = ("clean", "cross_board_duplicate", "org_variant", "stale_call_pool")


def _dump(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _iso(day0: str, days_before: int) -> str:
    return (date.fromisoformat(day0) - timedelta(days=days_before)).isoformat()


def _url(world: World, board: str, posting: Posting) -> str:
    return f"{world.origin}{world.board(board).path}/job/{posting.key}/"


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
        "identifier": {"@type": "PropertyValue", "name": world.board(posting.board).name,
                       "value": posting.key},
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
            "value": {"@type": "QuantitativeValue", "minValue": low, "maxValue": high,
                      "unitText": period},
        }
    return block


def _detail_page(world: World, posting: Posting, company: Company) -> str:
    block = json.dumps(_json_ld(world, posting, company), indent=2, sort_keys=True, ensure_ascii=False)
    block = block.replace("</", "<\\/")
    employer = escape(posting.company_label or "")
    board = world.board(posting.board)
    return (
        "<!doctype html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f"<title>{escape(posting.title)}</title>\n"
        f"<link rel=\"canonical\" href=\"https://{board.homepage}/job/{posting.key}\">\n"
        f'<script type="application/ld+json">\n{block}\n</script>\n'
        "</head>\n<body>\n"
        f"<h1>{escape(posting.title)}</h1>\n"
        f"<p class=\"employer\">{employer}</p>\n"
        f"<p class=\"location\">{escape(posting.location)}</p>\n"
        f"<div class=\"description\"><p>{escape(posting.description)}</p></div>\n"
        "</body>\n</html>\n"
    )


def _listing_page(world: World, board_key: str, postings: list[Posting]) -> str:
    board = world.board(board_key)
    rows = "\n".join(
        f'<li><a href="{board.path}/job/{p.key}/">{escape(p.title)}</a>'
        f' <span class="company">{escape(p.company_label or "")}</span></li>'
        for p in postings
    )
    return (
        "<!doctype html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f"<title>{escape(board.name)}</title>\n</head>\n"
        f"<body>\n<h1>{escape(board.name)}</h1>\n<p>{len(postings)} open roles.</p>\n"
        f"<ul>\n{rows}\n</ul>\n</body>\n</html>\n"
    )


def _feed_page(posting: Posting) -> str:
    return (
        "<!doctype html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f"<title>{escape(posting.title)}</title>\n</head>\n"
        f"<body>\n<h1>{escape(posting.title)}</h1>\n<p>{escape(posting.company_label or '')}</p>\n"
        f"<p>{escape(posting.location)}</p>\n<p>{escape(posting.description)}</p>\n</body>\n</html>\n"
    )


def _feed(world: World, board_key: str, postings: list[Posting]) -> str:
    board = world.board(board_key)
    items = []
    for p in postings:
        posted = datetime.fromisoformat(_iso(world.day0, p.days_before_day0)).replace(tzinfo=UTC, hour=8)
        title = f"{p.title} at {p.company_label}" if p.company_label else p.title
        parts = [
            f"<title>{escape(title)}</title>",
            f"<link>{escape(_url(world, board_key, p))}</link>",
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
        f"<title>{escape(board.name)}</title>\n"
        f"<link>{escape('https://' + board.homepage)}</link>\n"
        "<description>Synthetic job postings for the staging demo</description>\n"
        f"<lastBuildDate>{last}</lastBuildDate>\n"
        f"{body}\n</channel>\n</rss>\n"
    )


# --- the registry -------------------------------------------------------------------------------


def _registry(world: World) -> tuple[dict[str, Any], dict[str, Any]]:
    origin = world.origin
    generated = f"{world.day0}T00:00:00+00:00"

    def countries_of(board_key: str) -> list[str]:
        return sorted({p.country for p in world.postings if board_key in p.boards})

    sources = []
    for board in world.boards:
        countries = countries_of(board.key)
        if board.connector == "feed":
            config: dict[str, Any] = {
                "connector": "feed",
                "feed_urls": [f"{origin}{board.path}/feed.xml"],
                "title_split": {"separator": " at ", "title": 0, "company": 1},
                "field_map": {
                    "company": "company",
                    "location_text": "location",
                    "employment_type": "jobType",
                    "workplace_type": "workType",
                    "salary_text": "salaryRange",
                },
                "max_items": 400,
                "countries": countries,
                "base_url": origin,
            }
            homepage = f"{origin}{board.path}/feed.xml"
        else:
            config = {
                "connector": "jsonld",
                "listing_paths": [f"{board.path}/jobs/"],
                "detail_pattern": f"^{board.path}/job/[^/]+/?$",
                "max_details": 400,
                "max_pages": 1,
                "rate_limit_per_min": 600,
                "countries": countries,
                "base_url": origin,
            }
            homepage = f"{origin}{board.path}/jobs/"
        sources.append({
            "source_id": board.key,
            "name": board.name,
            "homepage": f"https://{board.homepage}" if not world.fallback_example else f"https://{board.homepage}",
            "base_url": origin,
            "source_type": "career-page" if board.kind == "career page" else "regional-board",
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
            "countries": countries,
            "reason": "Synthetic source for the staging demo.",
            "config": config,
            "verified": True,
            "notes": None,
            "_demo_homepage": homepage,
        })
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
        "region": "West Africa",
        "definition": "Twelve synthetic boards and career pages for the staging demo; no real source.",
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


def _research(world: World, posting: Posting, company: Company) -> dict[str, Any]:
    channel = {"PERSON_EMAIL": "email", "COMPANY_INBOX": "email", "LINKEDIN_ONLY": "linkedin"}.get(
        company.contact_result, "form")
    to = {
        "email": company.person.email if company.person and company.person.email else company.inbox,
        "linkedin": company.person.linkedin if company.person else None,
    }.get(channel) or "the application form on the posting page"
    catches: list[str] = []
    recommendation, why = "pursue", "A bounded piece of the stated work fits a short contract."
    if posting.kind == "org_variant":
        recommendation = "pursue_with_caveats"
        catches.append(
            f"The employer is written '{posting.company_label}' on one board and '{company.name}' on "
            "another: one company, so only one approach."
        )
        why = "The work fits a short contract; the two spellings are the same company and get one message."
    if posting.kind == "stale_call_pool":
        recommendation = "pursue_with_caveats"
        catches.append(
            f"Published {posting.days_before_day0} days before the run: confirm the role is still open "
            "before anything is sent."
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
        "motion": {"route_key": "posting_to_contract_conversion",
                   "why": "A fixed first deliverable addresses the need the posting states."},
        "need": posting.need,
        "hook": f"The posting asks for {posting.focus}.",
        "contact": _contact_line(company),
        "recommendation": recommendation,
        "recommendation_why": why,
        "sources": [_url(world, posting.board, posting), f"https://www.{company.domain}/about"],
        "drafts": drafts,
    }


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
            f"{posting.focus}. I take on work like this as a short, bounded contract, so you get a "
            "working piece quickly instead of waiting to fill a seat. Open to a short call this week?"
        )
    return (
        f"Hi {first},\n\n"
        f"Your posting for the {posting.title.lower()} role describes {posting.focus}. I take on work "
        "like this as a short, bounded contract, so you get a working piece of it quickly instead of "
        "waiting to fill a seat.\n\n"
        "If it helps, I can start with one small deliverable from your list and you decide after seeing "
        "it. Would a 20 minute call this week suit you?"
    )


def _contact_fixture(world: World, company: Company, posting: Posting | None,
                     contacts: list[dict[str, Any]]) -> dict[str, Any]:
    entry: dict[str, Any] = {"contact_result": company.contact_result, "domain": company.domain}
    if company.person:
        person: dict[str, Any] = {
            "first": company.person.first, "last": company.person.last, "title": company.person.title,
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
    if company.phone:
        code = company.phone.split(" ")[0]
        phone = {
            "number": company.phone.removeprefix(code).strip(),
            "country": company.country.upper(),
            "calling_code": code,
        }
    return {
        "entry": entry,
        "contacts": contacts,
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
            f"Hello, this is a short message for {company.person.first if company.person else 'the owner'} "
            f"at {company.name}. I wrote about {posting.focus} and wanted to leave my number in case it is "
            "easier to talk. (Say your number here.) Thank you."
        ),
        "opener": f"I am following up on a note about {posting.focus}.",
        "question": "Is that piece of work still open on your side?",
        "ask": "Would a 20 minute call this week suit you?",
        "receptionist": "Could you tell me who looks after engineering? I will send them a short note.",
        "checklist": ["Read the voicemail out loud once first."],
    }


def _engagements(world: World) -> list[dict[str, Any]]:
    """The twenty two engagements: who was found, what was sent and what came back.

    The stage each one ends on follows from the outcome: a booked call is a call held, a reply is a
    conversation, a bounce is lost, an auto-reply or silence stays at approached.
    """

    by_posting = {c.posting_key: [] for c in world.contacts}
    for contact in world.contacts:
        by_posting[contact.posting_key].append(contact)
    sends_by_posting: dict[str, list[dict[str, Any]]] = {}
    for send in world.sends:
        sends_by_posting.setdefault(send.posting_key, []).append({
            "kind": send.kind, "day": send.day_before_day0, "to": send.to,
            "outcome": send.outcome, "subject": send.subject,
        })
    calls = [p for p in world.postings
             if any(s.posting_key == p.key and s.outcome == "reply" for s in world.sends)][:4]
    call_keys = {p.key for p in calls}
    out = []
    for posting in world.postings:
        contacts = by_posting.get(posting.key) or []
        if not contacts:
            continue
        sends = sends_by_posting.get(posting.key) or []
        outcomes = {s["outcome"] for s in sends}
        if "bounce" in outcomes:
            stage, status = "contact.approached", "lost"
        elif posting.key in call_keys:
            stage, status = "contact.scoped", "active"
        elif "reply" in outcomes:
            stage, status = "contact.responded", "active"
        else:
            stage, status = "contact.approached", "active"
        company = world.company(posting.company_key)
        out.append({
            "posting": posting.key,
            "company": company.key,
            "title": f"{posting.title} at {company.name}",
            "stage_key": stage,
            "status": status,
            "accepted": posting.key != (world.postings[-1].key if False else ""),
            "outcome": ("call_booked" if posting.key in call_keys else
                        "reply" if "reply" in outcomes else
                        "bounce" if "bounce" in outcomes else
                        "auto_reply" if "auto_reply" in outcomes else "no_reply"),
            "contacts": [
                {
                    "name": f"{c.person.first} {c.person.last}".strip() or company.name,
                    "role": c.role, "email": c.person.email, "route": c.route,
                    "confidence": c.confidence, "primary": c.primary,
                }
                for c in contacts
            ],
            "sends": sends,
            "follow_up_days": sorted({s["day"] for s in sends if s["kind"] != "first"}),
            "review_days": sorted({s["day"] for s in sends}),
        })
    return out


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


def _injections(world: World) -> list[dict[str, Any]]:
    return [
        {
            "company": i.company_key,
            "posting": i.posting_key,
            "kind": i.kind,
            "send_kind": i.send_kind,
            "after_send_days": i.after_send_days,
            "from_name": i.from_name,
            "from_address": i.from_address,
            "subject_prefix": i.subject_prefix,
            "body": i.body,
        }
        for i in sorted(world.injections, key=lambda x: (x.after_send_days, x.company_key))
    ]


def _runs(world: World) -> list[dict[str, Any]]:
    return [
        {
            "source_id": r.source_key,
            "day": r.day_before_day0,
            "date": _iso(world.day0, r.day_before_day0),
            "started_hour": r.started_hour,
            "status": r.status,
            "fetched": r.fetched,
            "relevant": r.relevant,
            "new_canonical": r.new_canonical,
            "duplicates": r.duplicates,
            "error": r.error,
        }
        for r in world.runs
    ]


def _schedule(world: World) -> dict[str, Any]:
    """Which day each thing happened on, so the runner and the loader cannot disagree."""

    research_days = {}
    for posting in world.postings:
        if any(c.posting_key == posting.key for c in world.contacts):
            research_days[posting.key] = max(posting.seen_on - 1, 0)
    review_days = {}
    reviews = {r.posting_key for r in world.reviews}
    for posting in world.postings:
        if posting.key in reviews:
            review_days[posting.key] = max(posting.seen_on - 1, 0)
    send_days: dict[str, list[int]] = {}
    for send in world.sends:
        send_days.setdefault(send.posting_key, []).append(send.day_before_day0)
    return {
        "postings": {p.key: {"days_before_day0": p.days_before_day0, "seen_on": p.seen_on}
                     for p in world.postings},
        "research_days": research_days,
        "review_days": review_days,
        "send_days": {k: sorted(v) for k, v in send_days.items()},
        "calls_booked": sorted({s.posting_key for s in world.sends if s.outcome == "reply"})[:4],
        "note": "Every date is days before day 0. The loader backdates the staging rows to these.",
    }


def _scenario(world: World) -> dict[str, Any]:
    counts = world.counts()
    return {
        "seed": world.seed,
        "day0": world.day0,
        "origin": world.origin,
        "fallback_example": world.fallback_example,
        "counts": counts,
        "notes": world.notes,
        "requires": [
            "LeadPipe must load registry/sources.json from this output (LEADPIPE_REGISTRY_DIR, COV-22). "
            "Its normalizer guesses an employer domain from a posting's link unless the link's host is a "
            "registered board host, and a feed item names no domain: without this registry all feed "
            f"postings would be filed under one organization called "
            f"{world.origin.split('//')[-1].split(':')[0]}.",
            "The runner must pin 'today' to day 0 (CRM_OPS_NOW, COV-19): the nightly ages postings by the real clock.",
            "The loader sets every row's timestamp from history/schedule.json, because a demo run cannot "
            "spend forty five days waiting for the clock.",
        ],
        "boards": [
            {"key": b.key, "name": b.name, "kind": b.kind, "homepage": b.homepage,
             "connector": b.connector, "path": b.path}
            for b in world.boards
        ],
        "companies": [
            {
                "key": c.key, "name": c.name, "domain": c.domain, "country": c.country,
                "city": c.city, "contact_result": c.contact_result,
                "contact_email": c.person.email if c.person else None, "inbox": c.inbox,
                "phone": c.phone, "label": c.label,
            }
            for c in world.companies
        ],
        "postings": [
            {
                "key": p.key, "company": p.company_key, "kind": p.kind, "intent": INTENT[p.kind],
                "title": p.title, "boards": list(p.boards),
                "published": _iso(world.day0, p.days_before_day0),
                "board_company_label": p.company_label, "employment_label": p.employment_label,
                "workplace": p.workplace, "salary": p.salary is not None,
                "researched": any(c.posting_key == p.key for c in world.contacts),
            }
            for p in world.postings
        ],
        "storyline": {
            "day_0": "Ninety companies publish 240 postings on twelve boards over forty five days; the "
                     "gates keep 180 of them and the owner reviews 24.",
            "pipeline": "collect, gate, classify, review, research, accept, CRM, contact, schedule, send",
            "after_the_first_send": "sixty messages over three weeks: replies, auto-replies and bounces "
                                    "arrive on fixtures/injections.json's days; four calls are booked; the "
                                    "rest wait for the no-reply close",
        },
    }


# --- the writer ---------------------------------------------------------------------------------


def emit_world(world: World, out: Path) -> dict[str, Any]:
    """Write every file and return the manifest (also written as `manifest.json`)."""

    out = Path(out)
    files: dict[str, str] = {}

    files["site/robots.txt"] = "User-agent: *\nAllow: /\n"
    for board in world.boards:
        mine = sorted((p for p in world.postings if board.key in p.boards), key=lambda p: p.key)
        if board.connector == "feed":
            files[f"site{board.path}/feed.xml"] = _feed(world, board.key, mine)
            for p in mine:
                files[f"site{board.path}/job/{p.key}/index.html"] = _feed_page(p)
        else:
            files[f"site{board.path}/jobs/index.html"] = _listing_page(world, board.key, mine)
            for p in mine:
                files[f"site{board.path}/job/{p.key}/index.html"] = _detail_page(
                    world, p, world.company(p.company_key))

    registry, coverage = _registry(world)
    files["registry/sources.json"] = _dump(registry)
    files["registry/coverage.json"] = _dump(coverage)

    first_posting: dict[str, Posting] = {}
    for posting in world.postings:
        first_posting.setdefault(posting.company_key, posting)
    researched = [p for p in world.postings if any(c.posting_key == p.key for c in world.contacts)]
    for posting in researched:
        files[f"fixtures/research/{posting.key}.json"] = _dump(
            _research(world, posting, world.company(posting.company_key)))

    contacts_by_company: dict[str, list[dict[str, Any]]] = {}
    for contact in world.contacts:
        company = world.company(contact.company_key)
        contacts_by_company.setdefault(company.key, []).append({
            "name": f"{contact.person.first} {contact.person.last}".strip() or company.name,
            "role": contact.role, "email": contact.person.email, "route": contact.route,
            "confidence": contact.confidence, "primary": contact.primary,
        })
    for company in world.companies:
        posting = first_posting.get(company.key)
        files[f"fixtures/agent/contact/{company.key}.json"] = _dump(
            _contact_fixture(world, company, posting, contacts_by_company.get(company.key, [])))
        if posting is not None:
            files[f"fixtures/agent/followup/{company.key}.json"] = _dump(
                _followup_fixture(company, posting))
            if company.phone:
                files[f"fixtures/agent/call/{company.key}.json"] = _dump(_call_fixture(company, posting))

    files["fixtures/reviews.json"] = _dump(_reviews(world))
    files["fixtures/injections.json"] = _dump(_injections(world))
    files["fixtures/engagements.json"] = _dump(_engagements(world))
    files["history/runs.json"] = _dump(_runs(world))
    files["history/schedule.json"] = _dump(_schedule(world))
    files["history/incidents.json"] = _dump([
        {"day": i.day_before_day0, "title": i.title, "kind": i.kind, "impact": i.impact,
         "cause": i.cause, "fix": i.fix, "minutes": i.minutes}
        for i in sorted(world.incidents, key=lambda x: -x.day_before_day0)
    ])
    files["domains.tsv"] = _domains(world)
    files["scenario.json"] = _dump(_scenario(world))

    entries = {}
    for relative in sorted(files):
        path = out / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        data = files[relative].encode("utf-8")
        path.write_bytes(data)
        entries[relative] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    counts = world.counts()
    manifest = {
        "seed": world.seed,
        "day0": world.day0,
        "origin": world.origin,
        "fallback_example": world.fallback_example,
        **counts,
        "files": entries,
        "world_sha256": hashlib.sha256(
            "".join(f"{name}:{entry['sha256']}\n" for name, entry in entries.items()).encode()
        ).hexdigest(),
    }
    (out / "manifest.json").write_text(_dump(manifest), encoding="utf-8")
    return manifest


def _domains(world: World) -> str:
    """The register of every domain the world uses, so a reader can see it was checked."""

    from .domains import register_text

    return register_text(world)
