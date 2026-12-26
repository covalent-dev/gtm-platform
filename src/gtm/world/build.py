"""Build the synthetic world from a seed.

The structure is the storyline: twelve boards publishing two hundred and forty postings over forty
five days, ninety companies, twenty four review verdicts, twenty two research runs, forty contacts and
sixty sends. The seed varies who the people are, what the pay figures are, which day each posting
landed on and the phone suffixes, so two seeds give two different but equally valid worlds and one
seed always gives the same bytes.

The counts are not decoration: `World.counts()` is what `tests/test_world.py` holds the documents to,
and what the demo's case study repeats. Change a count here and the test fails until the document
does.
"""

from __future__ import annotations

import random
from datetime import date, timedelta

from .companies import BOARD_SPECS, COMPANY_SPECS, DUPLICATE_SPELLINGS, NAMED_PEOPLE
from .model import (
    Board,
    Company,
    Contact,
    Incident,
    Injection,
    Person,
    Posting,
    Review,
    Run,
    Send,
    World,
)
from .names import TITLES, person_name, phone

DEFAULT_SEED = 7
DEFAULT_DAY0 = "2026-12-21"  # a Monday; the demo's day 0
DEFAULT_ORIGIN = "http://127.0.0.1:8090"

#: The window the world covers, in days before day 0.
POSTING_DAYS = 45

#: Two of the twelve sources are the employer's own careers page rather than a board.
CAREER_BOARDS = {"tamarind-grid": "tamarind-grid-careers", "cowrie-pay": "cowrie-pay-careers"}
SEND_DAYS = 21

COUNTRIES = {"ng": "Nigeria", "gh": "Ghana"}

#: How the 240 postings divide. The kinds are intent; the runner checks the pipeline agrees.
TARGET_KINDS = {
    "clean": 138,
    "cross_board_duplicate": 12,
    "org_variant": 4,
    "wrong_employment_type": 8,
    "stale_call_pool": 4,
    "salaried": 12,
    "incomplete": 2,
    "non_tech": 14,
    "on_site": 10,
    "excluded_role": 20,
    "noise": 6,
    "offshore": 10,
}

#: Verdicts: 24 in all, six of them corrections (the six missing-employer postings).
REVIEW_PLAN = {"incomplete": 2, "wrong_employment_type": 8, "clean": 14}
CORRECTIONS = 6

#: Research and acceptance. Four of the twenty two are passed on.
RESEARCHED = 22
ACCEPTED = 18

#: Contacts: one per researched posting, and a second person at eighteen of those companies.
SECOND_CONTACTS = 18

#: Sends: twenty two first emails, then two follow-ups to everyone a bounce has not removed. That is
#: 22 + 19 + 19 = 60 messages over three weeks, and the replies arrive on the second follow-up.
FIRST_SENDS = 22
FIRST_FOLLOW_UPS = 19
SECOND_FOLLOW_UPS = 19
REPLIES = 9
AUTO_REPLIES = 5
BOUNCES = 3
CALLS_BOOKED = 4

ROLE_FLAVOUR = {
    "remote": "Fully remote. You work from your own country in West Africa, with at least four hours "
    "of overlap with our team in {city}.",
    "on-site": "This role is based on site at our {city} office five days a week; remote work is not available.",
}

#: (title, the need in the employer's words, the need as a noun phrase, the contract length in months)
ROLES = (
    ("Backend Engineer (Python), {n}-month contract",
     "We need a Python engineer to {work}.", "{noun}", 6),
    ("Full Stack Developer, contract",
     "We need a full-stack developer to {work}.", "{noun}", 5),
    ("Data Engineer, fixed-term contract",
     "We need a data engineer to {work}.", "{noun}", 6),
    ("DevOps Engineer (contract)",
     "We need a DevOps engineer to {work}.", "{noun}", 4),
    ("Platform Engineer (contract)",
     "We need a platform engineer to {work}.", "{noun}", 4),
    ("Integration Engineer (payments), contract",
     "We need an integration engineer to {work}.", "{noun}", 5),
    ("Software Engineer (React and Python), contract",
     "We need a React engineer to {work}.", "{noun}", 5),
    ("Mobile Engineer (Flutter), contract",
     "We need a Flutter developer to {work}.", "{noun}", 4),
    ("Software Engineer (Go), contract",
     "We need a Go developer to {work}.", "{noun}", 4),
    ("QA Automation Engineer (contract)",
     "We need an automation engineer to {work}.", "{noun}", 3),
    ("ML Engineer, short contract",
     "We need a machine learning engineer to {work}.", "{noun}", 3),
    ("Site Reliability Engineer, contract",
     "We need an SRE to {work}.", "{noun}", 6),
    ("Senior Backend Engineer (contract)",
     "We need a senior backend engineer to {work}.", "{noun}", 6),
    ("API Engineer, contract",
     "We need an API engineer to {work}.", "{noun}", 5),
)

#: What the work is: (the verb phrase for the need, the noun phrase for a draft).
WORK = (
    ("rebuild the settlement matching service", "rebuilding the overnight settlement matching service"),
    ("build the customer onboarding flow", "the customer onboarding flow"),
    ("move reporting data into a warehouse", "a pipeline into the reporting warehouse"),
    ("containerise our services and set up deployments", "containerising the services and their deployments"),
    ("harden the ingestion pipeline", "hardening the ingestion pipeline"),
    ("connect the payment provider to our ledger", "connecting the payment provider to the ledger"),
    ("build the customer console", "the customer console"),
    ("add offline mode to the driver app", "an offline mode for the driver app"),
    ("build the progress-tracking service", "the progress-tracking service"),
    ("build end-to-end tests for the platform", "end-to-end tests for the platform"),
    ("productionise a classifier and its labelling", "putting the classifier into production"),
    ("keep the platform up and measure it", "running the platform and measuring it"),
    ("lead the routing team's rebuild", "the routing rebuild"),
    ("build webhooks and idempotent endpoints", "webhooks and idempotent settlement endpoints"),
)

EXCLUDED_ROLES = (
    ("Account Executive, Lagos", "We need a salesperson to own the enterprise pipeline.",
     "owning the enterprise pipeline"),
    ("Product Designer (contract)", "We need a designer to take the console from wireframes to ship.",
     "taking the console from wireframes to ship"),
    ("Customer Support Lead", "We need someone to run the support desk and its rota.",
     "running the support desk and its rota"),
    ("Technical Recruiter", "We need a recruiter to fill six engineering seats this quarter.",
     "filling six engineering seats this quarter"),
    ("Growth Marketer", "We need a marketer to run paid acquisition.", "running paid acquisition"),
    ("Finance Manager", "We need a finance manager to run the monthly close.", "running the monthly close"),
)

NOISE_ROLES = (
    ("Backend Engineer - Urgent Hire!!!", "Excellent opportunity with a leading client. Apply now.",
     "an urgent backend hire for an unnamed client"),
    ("Software Engineer (Top Company, Lagos)", "Our client is hiring. Salary negotiable.",
     "a software role at an unnamed client"),
)

OFFSHORE = (
    ("Backend Engineer (Remote, Global)", "We need a backend engineer for our Nairobi platform.",
     "the Nairobi platform's backend"),
    ("Data Engineer (Remote, EU hours)", "We need a data engineer on European hours.",
     "the European-hours data pipeline"),
    ("Platform Engineer, Cape Town", "We need a platform engineer in our Cape Town office.",
     "the Cape Town platform"),
)

#: The hand-written postings. Every edge case the storyline names has one of these, and the runner
#: knows them by key. `key` is stable; the day each one landed on is set in the build.
EDGE_SPECS = (
    ("p001-marula-ledger-backend-python", "marula-ledger", "clean",
     "Backend Engineer (Python), 6-month contract", None, ("naijatechjobs",), "Contract", "remote",
     "We need a Python engineer to rebuild the settlement matching service that reconciles card and "
     "mobile-money files overnight.", "This is a six-month contract.",
     "rebuilding the overnight settlement matching service"),
    ("p002-savanna-dispatch-devops", "savanna-dispatch", "clean",
     "DevOps Contractor", None, ("contractdevafrica",), "Contract", "remote",
     "We need a contractor to containerise our dispatch services and set up deployments with monitoring.",
     "This is a four-month contract with a possible extension.",
     "containerising the dispatch services and their deployments"),
    ("p003-kestrel-path-fullstack", "kestrel-path", "org_variant",
     "Full Stack Developer, contract", "Kestrel Path", ("accrahiring",), "Contract", "remote",
     "We need a full-stack developer to build the course-enrolment workflow for partner colleges.",
     "This is a five-month contract.", "the course-enrolment workflow for partner colleges"),
    ("p004-kestrelpath-qa-automation", "kestrel-path", "org_variant",
     "QA Automation Engineer (contract)", "KestrelPath", ("ghanadevjobs",), "Contract", "remote",
     "We need an automation engineer to build end-to-end tests for the learning platform.",
     "This is a three-month contract.", "end-to-end tests for the learning platform"),
    ("p005-kano-groundnut-data", "kano-groundnut", "org_variant",
     "Data Engineer, fixed-term contract", "Kano Groundnut", ("abujaworks",), "Contract", "remote",
     "We need a data engineer to move buyer and lot data into one warehouse.",
     "This is a five-month contract.", "moving buyer and lot data into one warehouse"),
    ("p006-kanogroundnut-oil-api", "kano-groundnut", "org_variant",
     "API Engineer, contract", "KanoGroundnut Oil", ("naijajobsfeed",), "Contract", "remote",
     "We need an API engineer to connect the weighbridge to our buyer portal.",
     "This is a four-month contract.", "connecting the weighbridge to the buyer portal"),
    ("p007-baobab-clinic-data-engineer", "baobab-clinic-software", "clean",
     "Data Engineer, fixed-term contract", None, ("naijatechjobs",), "Contract", "remote",
     "We need a data engineer to build a pipeline that moves clinic appointment data into a "
     "reporting warehouse.", "This is a six-month contract.",
     "a pipeline from clinic appointments into a reporting warehouse"),
    ("p008-tamarind-grid-platform-engineer", "tamarind-grid", "cross_board_duplicate",
     "Platform Engineer (contract)", None, ("tamarind-grid-careers", "westafricaremote"), "Contract", "remote",
     "We need a platform engineer to harden the ingestion pipeline for solar mini-grid meter data.",
     "This is a four-month contract. The same role is advertised on more than one board.",
     "hardening the meter-data ingestion pipeline"),
    ("p009-harbour-labs-ml-engineer", "harbour-labs", "clean",
     "ML Engineer, short contract", None, ("lagosstartuphiring",), "Contract", "remote",
     "We need a machine learning engineer to productionise a crop-disease classifier and its "
     "labelling workflow.", "This is a three-month contract.",
     "putting the crop-disease classifier and its labelling workflow into production"),
    ("p010-ikeja-cloud-devops-onsite", "ikeja-cloud", "on_site",
     "DevOps Engineer (on site)", None, ("lagosstartuphiring",), "Contract", "on-site",
     "We need an engineer to look after our data-centre racks and the database fleet.",
     "This is a one-year contract. Security clearance is required for this position.",
     "looking after the data-centre racks and the database fleet"),
    ("p011-ikoyi-mutual-integration-engineer", "ikoyi-mutual", "wrong_employment_type",
     "Integration Engineer", None, ("naijatechjobs",), "Contract", "remote",
     "We are hiring a permanent integration engineer to join our core team.",
     "This is a permanent, full-time position with benefits and a probation period; there is no "
     "fixed end date.", "joining the core team as a permanent integration engineer"),
    ("p012-ph-city-cloud-software", "ph-city-cloud", "clean",
     "Software Engineer (React and Python), contract", None, ("phcitydevjobs",), "Contract", "remote",
     "We need a React engineer to build the customer console for our hosting API.",
     "This is a five-month contract.", "the customer console for the hosting API"),
    ("p013-kola-analytics-incomplete", "kola-analytics", "incomplete",
     "Data Analyst / Engineer", "", ("lagosstartuphiring",), "Contract", "remote",
     "Data work for a state agency client.", "", "data work for a state agency client"),
    ("p014-kano-haulage-flutter", "kano-haulage", "clean",
     "Software Engineer (Flutter), contract", None, ("contractdevafrica",), "Contract", "remote",
     "We need a Flutter developer to add offline mode to our driver app.",
     "This is a four-month contract.", "an offline mode for the driver app"),
    ("p015-cowrie-pay-payments-api", "cowrie-pay", "clean",
     "Payments API Engineer (contract)", None, ("naijatechjobs",), "Contract", "remote",
     "We need an API engineer to build webhooks and idempotent settlement endpoints for merchants.",
     "This is a six-month contract.", "webhooks and idempotent settlement endpoints"),
    ("p016-surulere-schools-backend", "surulere-schools", "clean",
     "Backend Engineer (Go), contract", None, ("lagosstartuphiring",), "Contract", "remote",
     "We need a backend developer to build the progress-tracking service for our lesson player.",
     "This is a four-month contract.", "the progress-tracking service behind the lesson player"),
    ("p017-harmattan-retail-integrator", "harmattan-retail", "stale_call_pool",
     "Integration Engineer (warehouse systems), contract", None, ("naijatechjobs",), "Contract", "remote",
     "We need an engineer to connect the stock system to our point-of-sale tills.",
     "This is a three-month contract.", "connecting the stock system to the point-of-sale tills"),
    ("p018-harmattan-retail-supervisor", "harmattan-retail", "non_tech",
     "Store Supervisor", None, ("naijajobsfeed",), "Full-time", "on-site",
     "We need a store supervisor to manage a team on the shop floor.",
     "This is a permanent shift-based position.", "managing a team on the shop floor"),
    ("p019-savanna-dispatch-senior-backend", "savanna-dispatch", "salaried",
     "Senior Backend Engineer (permanent)", None, ("naijatechjobs",), "Full-time", "remote",
     "We are hiring a senior backend engineer to lead the routing team.",
     "This is a permanent, salaried position.", "leading the routing team's rebuild"),
    ("p020-marula-ledger-onboarding", "marula-ledger", "cross_board_duplicate",
     "Full Stack Developer, contract", None, ("naijatechjobs", "westafricaremote"), "Contract", "remote",
     "We need a full-stack developer to build the merchant onboarding flow.",
     "This is a five-month contract. The same role is advertised on more than one board.",
     "the merchant onboarding flow"),
)


def _company(rng: random.Random, spec: tuple, fallback: bool, used: set[str]) -> Company:
    key, name, country, city, sector, summary, domain = spec
    if fallback:
        domain = f"{key}.example"

    contact_result = "PERSON_EMAIL"
    roll = rng.random()
    if roll > 0.92:
        contact_result = "FORM_ONLY"
    elif roll > 0.84:
        contact_result = "LINKEDIN_ONLY"
    elif roll > 0.78:
        contact_result = "COMPANY_INBOX"

    named = NAMED_PEOPLE.get(key)
    if named:
        origin, first, last, title = named
    else:
        first, last = person_name(rng, country)
        for _ in range(40):
            if f"{first} {last}" not in used:
                break
            first, last = person_name(rng, country)
        title = rng.choice(TITLES)
        origin = ""
    used.add(f"{first} {last}")

    email = f"{first.lower()}.{last.lower()}@{domain}"
    person: Person | None = Person(
        first=first, last=last, title=title,
        email=email if contact_result == "PERSON_EMAIL" else None,
        linkedin=(f"https://www.linkedin.com/in/{first.lower()}-{last.lower()}"
                  if contact_result in ("PERSON_EMAIL", "LINKEDIN_ONLY") else None),
        origin=origin,
    )
    alt: Person | None = None
    if contact_result == "PERSON_EMAIL":
        first2, last2 = person_name(rng, country)
        for _ in range(40):
            if f"{first2} {last2}" not in used:
                break
            first2, last2 = person_name(rng, country)
        used.add(f"{first2} {last2}")
        alt = Person(first=first2, last=last2, title=rng.choice(TITLES),
                     email=f"{first2.lower()}.{last2.lower()}@{domain}")
    if contact_result in ("COMPANY_INBOX", "FORM_ONLY"):
        person = None
    inbox = f"hello@{domain}" if contact_result == "COMPANY_INBOX" else None
    label = DUPLICATE_SPELLINGS[key][1] if key in DUPLICATE_SPELLINGS else None
    return Company(
        key=key, name=name, domain=domain, country=country, country_name=COUNTRIES[country],
        city=city, sector=sector, summary=summary, contact_result=contact_result, person=person,
        inbox=inbox,
        phone=("+1 555-01" + f"{rng.randint(0, 99):02d}" if fallback else phone(rng, country)),
        alt_person=alt, label=label,
    )


def _description(company: Company, need: str, terms: str, workplace: str) -> str:
    flavour = ROLE_FLAVOUR[workplace].format(city=company.city)
    return (
        f"{company.name} {company.summary}. {need} {terms} {flavour} "
        "You will work with a small team and a product owner, ship in short cycles and document what "
        "you build. Experience with production systems and clear written English are required. Apply "
        "with a short note about similar work you have delivered."
    ).strip()


def _days(rng: random.Random, count: int, day0: date) -> list[int]:
    """`count` publication days, weighted towards weekdays."""

    weights = []
    for day in range(1, POSTING_DAYS + 1):
        weekday = (day0 - timedelta(days=day)).weekday()
        weights.append(6 if weekday < 5 else 2)
    return sorted(rng.choices(range(1, POSTING_DAYS + 1), weights=weights, k=count))


def _salary(rng: random.Random, low: int = 2600, high: int = 6200) -> tuple[int, int, str, str]:
    base = rng.randint(low, high)
    return base, base + rng.randint(4, 12) * 100, "USD", "MONTH"


def build_world(
    seed: int = DEFAULT_SEED, day0: str = DEFAULT_DAY0, origin: str = DEFAULT_ORIGIN,
    fallback_example: bool = False,
) -> World:
    day0_date = date.fromisoformat(day0)  # fail early on a bad date
    rng = random.Random(seed)

    used_names: set[str] = set()
    companies = tuple(_company(rng, spec, fallback_example, used_names) for spec in COMPANY_SPECS)
    by_key = {c.key: c for c in companies}
    boards = tuple(
        Board(key=key, name=name, kind=kind,
              homepage=(f"{key}.example" if fallback_example else homepage),
              connector=connector, path=path)
        for key, name, kind, homepage, connector, path in BOARD_SPECS
    )

    postings = _postings(rng, companies, by_key, boards, day0_date, fallback_example)
    reviews = _reviews(rng, postings)
    researched = _researched(postings, by_key)
    contacts = _contacts(researched, by_key)
    sends, injections = _sends(rng, researched, contacts, by_key)
    runs = _runs(boards, postings)
    incidents = _incidents()

    notes = [
        "Intent, not a promise: the kinds say what each posting is for. The runner asserts what the "
        "pipeline actually does with them.",
        ("Fallback world: every domain ends in .example and every phone number is in a fictional range."
         if fallback_example else
         "Every domain is a checked-unregistered .com, .ng, .com.ng or .gh name (world/domains.tsv); "
         "every person is invented; phone numbers are in the Nigerian and Ghanaian mobile ranges."),
        "The record is one workspace's ninety days: 240 postings over 45 days, then three weeks of sends.",
    ]
    return World(
        seed=seed, day0=day0, origin=origin.rstrip("/"), boards=boards, companies=companies,
        postings=tuple(postings), contacts=contacts, sends=sends, injections=injections,
        reviews=reviews, runs=runs, incidents=incidents, fallback_example=fallback_example, notes=notes,
    )


def _postings(rng, companies, by_key, boards, day0_date, fallback) -> list[Posting]:
    total_generated = sum(TARGET_KINDS.values()) - len(EDGE_SPECS)
    days = _days(rng, total_generated, day0_date)
    cursor = {"day": 0, "company": 0}
    careers_used: set[str] = set()
    pool = sorted({c.key for c in companies})
    rng.shuffle(pool)

    def next_day() -> int:
        value = days[cursor["day"]]
        cursor["day"] += 1
        return value

    def next_company(kind: str) -> str:
        if kind == "offshore":
            return pool[cursor["company"] % len(pool)]
        for _ in range(len(pool)):
            key = pool[cursor["company"] % len(pool)]
            cursor["company"] += 1
            company = by_key[key]
            if kind == "non_tech" and company.sector in ("manufacturing", "food distribution", "retail"):
                return key
            if kind == "non_tech":
                continue
            return key
        return pool[0]

    def board_for(company_key: str, kind: str) -> str:
        company = by_key[company_key]
        if kind == "offshore":
            return "westafricaremote"
        careers = CAREER_BOARDS.get(company_key)
        if careers and careers not in careers_used:
            careers_used.add(careers)
            return careers
        if rng.random() < 0.22:
            return "naijajobsfeed" if company.country == "ng" else "ghjobsfeed"
        if company.country == "gh":
            candidates = ("ghanadevjobs", "accrahiring", "westafricaremote", "contractdevafrica")
        else:
            candidates = ("naijatechjobs", "lagosstartuphiring", "abujaworks", "phcitydevjobs",
                          "westafricaremote", "contractdevafrica")
        return rng.choice(candidates)

    def make(kind: str, company_key: str, title: str, need: str, focus: str, extra: str,
             workplace: str, employment: str, label: str | None, board_key: str, posted: int,
             salary: tuple | None, slug: str, extra_boards: tuple[str, ...] = (),
             raw_description: bool = False) -> Posting:
        company = by_key[company_key]
        description = need if raw_description else _description(company, need, extra, workplace)
        printed = None if kind == "incomplete" else (label or company.name)
        return Posting(
            key=f"p000-{slug}", company_key=company_key, kind=kind, title=title,
            company_label=printed, boards=(board_key, *extra_boards), employment_label=employment,
            workplace=workplace, location=f"{company.city}, {company.country_name}",
            country=company.country, days_before_day0=posted, description=description,
            salary=salary, need=need, focus=focus, seen_on=max(posted - 1, 0),
        )

    def edge(spec: tuple) -> Posting:
        (key, company_key, kind, title, label, board_keys, employment, workplace, need, extra,
         focus) = spec
        company = by_key[company_key]
        posted = 46 + rng.randint(0, 8) if kind == "stale_call_pool" else rng.randint(1, POSTING_DAYS)
        salary = None if kind in ("incomplete", "non_tech") else _salary(rng)
        return Posting(
            key=key, company_key=company_key, kind=kind, title=title,
            company_label=(None if kind == "incomplete" else (label or company.name)),
            boards=tuple(board_keys), employment_label=employment, workplace=workplace,
            location=f"{company.city}, {company.country_name}", country=company.country,
            days_before_day0=posted,
            description=(need if kind == "incomplete" else _description(company, need, extra, workplace)),
            salary=salary, publishes_domain=key != "p004-kestrelpath-qa-automation",
            need=need, focus=focus, seen_on=max(posted - 1, 0),
        )

    def generated(kind: str) -> Posting:
        posted = next_day()
        company_key = next_company(kind)
        slug = f"{company_key}-{kind}-{posted}"
        board = board_for(company_key, kind)

        if kind == "non_tech":
            return make(kind, company_key, "Store Supervisor",
                        "We need a store supervisor to run the shop floor.", "running the shop floor",
                        "This is a permanent shift-based position.", "on-site", "Full-time", None,
                        board, posted, None, slug, raw_description=True)
        if kind == "excluded_role":
            title, need, focus = rng.choice(EXCLUDED_ROLES)
            return make(kind, company_key, title, need, focus, "This is a permanent position.",
                        "on-site", "Full-time", None, board, posted, None, slug,
                        raw_description=True)
        if kind == "noise":
            title, need, focus = rng.choice(NOISE_ROLES)
            return make(kind, company_key, title, need, focus, "", "remote", "Contract",
                        "Agency Partners Ltd", board, posted, _salary(rng), slug, raw_description=True)
        if kind == "offshore":
            title, need, focus = rng.choice(OFFSHORE)
            return make(kind, company_key, title, need, focus, "This is a six-month contract.",
                        "remote", "Contract", None, "westafricaremote", posted, _salary(rng), slug)
        if kind == "incomplete":
            role = role_for(company_key, rng.randrange(len(ROLES)))
            title, need_tpl, _, length = ROLES[role]
            work, _ = WORK[role]
            return make(kind, company_key, title.format(n=4), need_tpl.format(work=work),
                        WORK[role][1], "", "remote", "Contract", "", board, posted, None, slug)
        if kind == "on_site":
            role = role_for(company_key, rng.randrange(len(ROLES)))
            title, need_tpl, _, length = ROLES[role]
            work, _ = WORK[role]
            return make(kind, company_key, title.format(n=4), need_tpl.format(work=work),
                        WORK[role][1],
                        "This is a one-year contract. Security clearance is required for this position.",
                        "on-site", "Contract", None, board, posted, _salary(rng), slug)
        if kind == "salaried":
            role = role_for(company_key, rng.randrange(len(ROLES)), " (permanent)")
            title, need_tpl, _, length = ROLES[role]
            work, _ = WORK[role]
            return make(kind, company_key, title.format(n=5) + " (permanent)",
                        need_tpl.format(work=work), WORK[role][1],
                        "This is a permanent, salaried position.", "remote", "Full-time", None,
                        board, posted, _salary(rng, 3000, 7000), slug)
        if kind == "wrong_employment_type":
            role = role_for(company_key, rng.randrange(len(ROLES)))
            title, need_tpl, _, length = ROLES[role]
            work, _ = WORK[role]
            return make(kind, company_key, title.format(n=4), need_tpl.format(work=work),
                        WORK[role][1],
                        "This is a permanent, full-time position with benefits and a probation period; "
                        "there is no fixed end date.", "remote", "Contract", None, board, posted,
                        _salary(rng), slug)
        if kind == "stale_call_pool":
            role = role_for(company_key, rng.randrange(len(ROLES)))
            title, need_tpl, _, length = ROLES[role]
            work, _ = WORK[role]
            return make(kind, company_key, title.format(n=3), need_tpl.format(work=work),
                        WORK[role][1], "This is a three-month contract.", "remote", "Contract", None,
                        board, posted, _salary(rng), slug)

        role = role_for(company_key, rng.randrange(len(ROLES)))
        title, need_tpl, _, length = ROLES[role]
        work, noun = WORK[role]
        extra = f"This is a {length}-month contract."
        extra_boards: tuple[str, ...] = ()
        if kind == "cross_board_duplicate":
            extra_boards = ("westafricaremote" if board != "westafricaremote" else "contractdevafrica",)
            extra += " The same role is advertised on more than one board."
        return make(kind, company_key, title.format(n=length), need_tpl.format(work=work), noun, extra,
                    "remote", "Contract", None, board, posted,
                    _salary(rng) if rng.random() < 0.62 else None, slug, extra_boards)

    # A posting is identified by its title and the employer the board prints. The hand-written postings
    # claim theirs first, and a generated posting never repeats one at the same company.
    used: set[tuple[str, str]] = {
        (spec[3], (spec[4] or by_key[spec[1]].name)) for spec in EDGE_SPECS
    }

    def role_for(company_key: str, shift: int, suffix: str = "") -> int:
        company = by_key[company_key]
        for step in range(len(ROLES)):
            index = (shift + step) % len(ROLES)
            title = ROLES[index][0].format(n=ROLES[index][3]) + suffix
            if (title, company.name) not in used:
                used.add((title, company.name))
                return index
        return shift % len(ROLES)

    postings = [edge(spec) for spec in EDGE_SPECS]
    target = dict(TARGET_KINDS)
    for posting in postings:
        target[posting.kind] -= 1
    for kind in sorted(target):
        for _ in range(target[kind]):
            postings.append(generated(kind))

    # One sequence: the hand-written postings first, then the generated ones by the day they landed.
    edges = [p for p in postings if p.key.startswith("p0") and not p.key.startswith("p000")]
    rest = sorted((p for p in postings if p.key.startswith("p000")),
                  key=lambda p: (p.days_before_day0, p.key))
    ordered = edges + rest
    return [
        Posting(**{**p.__dict__, "key": f"p{index:03d}-{p.key.split('-', 1)[-1]}"})
        for index, p in enumerate(ordered, start=1)
    ]


def _reviews(rng: random.Random, postings: list[Posting]) -> tuple[Review, ...]:
    """Twenty four verdicts: the six missing employers corrected, four mislabelled roles corrected,
    and fourteen the owner agreed with."""

    incomplete = [p for p in postings if p.kind == "incomplete"][:REVIEW_PLAN["incomplete"]]
    wrong = [p for p in postings if p.kind == "wrong_employment_type"][:REVIEW_PLAN["wrong_employment_type"]]
    unsure = [p for p in postings if p.kind == "clean"][:REVIEW_PLAN["clean"]]
    reviews: list[Review] = [
        Review(p.key, "correct", "no employer is named, so there is nobody to write to",
               corrected_bucket="rejected")
        for p in incomplete
    ]
    for index, posting in enumerate(wrong):
        if index < 4:
            reviews.append(Review(
                posting.key, "correct",
                "the board says contract but the text says permanent and full-time",
                corrected_bucket="salaried_oe", corrected_ideal_route="normal_application"))
        else:
            reviews.append(Review(posting.key, "agree",
                                  "a permanent role with a contract label; the bucket is right"))
    reviews.extend(
        Review(p.key, "agree", "a remote contract role; the classification holds") for p in unsure
    )
    rng.shuffle(reviews)
    return tuple(reviews)


def _researched(postings: list[Posting], by_key) -> list[Posting]:
    """The twenty two postings that got a research run: the best contract roles, earliest first.

    Only companies where the contact step found a named person and a second person are eligible, so
    the record's forty contacts are all real people with a role and an address.
    """

    candidates = [p for p in postings
                  if p.kind in ("clean", "cross_board_duplicate", "org_variant")
                  and by_key[p.company_key].alt_person is not None]
    # The hand-written postings are the storyline's own, so they are researched first; the rest come from
    # the generated ones, earliest first. A watched posting a visitor can follow is worth more than variety.
    edges = [p for p in candidates if p.key.startswith(("p001", "p002", "p003", "p004", "p005", "p006",
                                                        "p007", "p008", "p009", "p012", "p014", "p015",
                                                        "p016", "p019", "p020"))]
    rest = sorted((p for p in candidates if p not in edges), key=lambda p: (p.days_before_day0, p.key))
    chosen: list[Posting] = []
    companies: set[str] = set()
    for posting in edges + rest:
        if posting.company_key in companies:
            continue  # one posting per company: two roles at one studio is one conversation
        companies.add(posting.company_key)
        chosen.append(posting)
        if len(chosen) == RESEARCHED:
            break
    return chosen


def _contacts(researched: list[Posting], by_key) -> tuple[Contact, ...]:
    """One person per researched posting, and a second person at eighteen of the companies."""

    contacts: list[Contact] = []
    second = 0
    for posting in researched:
        company = by_key[posting.company_key]
        person = company.person or Person(first="", last="", title="")
        route = "email" if person.email else (
            "linkedin" if company.contact_result == "LINKEDIN_ONLY" else "inbox")
        contacts.append(Contact(
            company_key=company.key, posting_key=posting.key, person=person,
            role=person.title or "the company inbox", route=route,
            confidence="high" if person.email else "medium", primary=True))
        if company.alt_person and second < SECOND_CONTACTS:
            alt = company.alt_person
            contacts.append(Contact(
                company_key=company.key, posting_key=posting.key, person=alt, role=alt.title,
                route="email", confidence="medium", primary=False))
            second += 1
    return tuple(contacts)


def _sends(rng: random.Random, researched: list[Posting], contacts, by_key):
    """Sixty messages: a first email for each researched role, then two follow-ups over three weeks.

    Three of the twenty two addresses bounce on the first email and get no follow-up. Everyone else
    gets a follow-up five business days later and a second one five business days after that; the
    replies and the auto-replies come back on the second follow-up, days before day 0.
    """

    first_follow_up = SEND_DAYS - 9
    second_follow_up = SEND_DAYS - 16
    order = list(range(FIRST_SENDS))
    rng.shuffle(order)
    bounced = set(order[:BOUNCES])
    answered = order[BOUNCES:BOUNCES + REPLIES]
    auto = order[BOUNCES + REPLIES:BOUNCES + REPLIES + AUTO_REPLIES]

    sends: list[Send] = []
    injections: list[Injection] = []

    def address_of(company) -> str:
        person = company.person
        return (person.email if person and person.email else company.inbox) or f"hello@{company.domain}"

    for index, posting in enumerate(researched[:FIRST_SENDS]):
        company = by_key[posting.company_key]
        address = address_of(company)
        subject = f"{posting.title}: a bounded way to start"
        day = SEND_DAYS - 2 - (index % 5)
        outcome = ("bounce" if index in bounced else "reply" if index in answered else
                   "auto_reply" if index in auto else "none")
        sends.append(Send(posting.key, company.key, "first", day, address, outcome, subject))
        if index in bounced:
            injections.append(Injection(
                company.key, posting.key, "bounce", "first", 1, "Mail Delivery System",
                f"mailer-daemon@{company.domain}", "Undelivered Mail Returned to Sender: ",
                f"The recipient address {address} could not be found. The mailbox does not exist or is "
                "no longer in use (550 5.1.1 User unknown)."))
            continue
        sends.append(Send(posting.key, company.key, "follow_up", first_follow_up - (index % 4),
                          address, "none", "Re: " + subject))
        sends.append(Send(posting.key, company.key, "second_follow_up", second_follow_up - (index % 4),
                          address, "none", "Re: " + subject))
        if index in answered:
            person = company.person
            name = f"{person.first} {person.last}" if person else company.name
            injections.append(Injection(
                company.key, posting.key, "reply", "second_follow_up", 1 + (index % 4), name, address,
                "Re: ",
                rng.choice((
                    "Thanks for the follow-up. This is still open and your note fits. Could you do a call "
                    "on Thursday afternoon, West Africa time? Please bring one example of similar work.",
                    "Yes, there is budget for this. Send a short plan and we will talk this week.",
                    "We have not filled it yet. A 20 minute call on Friday would work.",
                    "Good timing. The team liked the first deliverable idea; can you start with that?",
                ))))
        elif index in auto:
            injections.append(Injection(
                company.key, posting.key, "auto_reply", "second_follow_up", 1, "Mail Delivery System",
                address, "Automatic reply: ",
                "I am out of the office with limited access to email until the end of next week. "
                f"For anything urgent, please contact hello@{company.domain}."))

    return tuple(sends), tuple(injections)


def _runs(boards, postings) -> tuple[Run, ...]:
    """Forty five days of nightly runs at twelve sources, with three that fail along the way."""

    failing = {
        "ghanadevjobs": ((31, 30), "HTTP 502 from the listing page"),
        "naijajobsfeed": ((18,), "feed read timed out after 30 s"),
        "tamarind-grid-careers": ((9, 8), "TLS certificate expired"),
    }
    runs: list[Run] = []
    for day in range(POSTING_DAYS - 1, -1, -1):
        for board in boards:
            listed = [p for p in postings if board.key in p.boards and p.days_before_day0 >= day]
            fetched = len(listed)
            relevant = len([p for p in listed if p.kind != "non_tech"])
            new = len([p for p in listed if p.seen_on == day])
            duplicates = max(0, relevant - new)
            status, error = "ok", None
            if board.key in failing and day in failing[board.key][0]:
                status, error = "failed", failing[board.key][1]
                fetched = relevant = new = duplicates = 0
            runs.append(Run(
                source_key=board.key, day_before_day0=day, status=status, fetched=fetched,
                relevant=relevant, new_canonical=new, duplicates=duplicates,
                started_hour=2 if board.connector == "jsonld" else 3, error=error))
    return tuple(runs)


#: The eleven incidents, as the workspace wrote them up: what broke, what it cost and what changed.
INCIDENTS = (
    (86, "A stopped tunnel took the CRM handoff down", "host",
     "Four weeks of handoffs queued behind an ssh tunnel that had closed.",
     "The tunnel's keepalive was set to 0, so an idle hour was an idle session.",
     "Keepalive at 30 s, a supervisor restart, and an alert when the tunnel is closed for five minutes.", 44),
    (78, "A prompt change meant a 4,796-judgment re-run", "model",
     "The whole classification corpus was re-run over a weekend.",
     "The rubric changed without the prompt hash changing, so old recordings stopped matching.",
     "The prompt hash is recorded with every assessment, and a change is a migration, not a deploy.", 310),
    (70, "The collector filed 38 feed items under one organization", "collection",
     "One board's feed items all became one company called after the board's host.",
     "The feed named no domain and the normalizer guessed one from the link.",
     "Board hosts are registered in the registry; the guess is refused for a registered host.", 26),
    (61, "Sending paused itself after three bounces in a week", "sending",
     "No email left the workspace for two days.",
     "Three bounces in seven days crossed the 3% pause rule by a tenth of a point.",
     "The pause rule stayed; a day with no sends now pages a person instead of waiting for the next run.", 51),
    (52, "The nightly double-contacted four companies", "sending",
     "Eight people at four companies got the same first email twice.",
     "Two opportunities at one company, and the contact step had no company lock.",
     "The contact step locks on the company for the night, not on the opportunity.", 18),
    (44, "A board changed its listing markup and the run went quiet", "collection",
     "One source returned nothing for three nights and nobody noticed.",
     "The connector's selector matched a class name the board had renamed.",
     "A source that returns nothing against its own baseline is flagged on the first night, not the third.", 39),
    (35, "The database hit its connection limit during the nightly", "database",
     "The nightly failed halfway through the contact step.",
     "The API pool grew with each worker and the nightly held its own pool open.",
     "One pool, a hard cap, and the nightly connects as its own role.", 23),
    (27, "A model answer that did not parse", "model",
     "One posting was recorded as an error instead of being guessed at.",
     "The provider returned a truncated JSON object on a long prompt.",
     "A strict parse, the raw answer kept, and the posting left for the next tier.", 7),
    (19, "An expired mail credential stopped sends for a morning", "sending",
     "The morning's sends failed and retried until the credential was rotated.",
     "The mailbox app password expired and nothing watched the login.",
     "A daily login check on each mailbox, and send failures alert after two.", 32),
    (11, "A clock change sent four follow-ups at 23:15", "sending",
     "Four recipients in Ghana got a follow-up at quarter past eleven at night.",
     "The scheduler read the timezone from the phone, and one company had no phone.",
     "The zone comes from the address's country, and a missing zone falls back to the market's own.", 9),
    (4, "The status page showed green while collection had stopped", "monitoring",
     "Collection had stopped for a day and the dashboard was green.",
     "The gauge was pushed by the collector itself, so a stopped collector stopped pushing.",
     "A dead-man switch: the collector's push is the heartbeat, and a missing heartbeat is the alarm.", 15),
)


def _incidents() -> tuple[Incident, ...]:
    return tuple(
        Incident(day_before_day0=day, title=title, kind=kind, impact=impact, cause=cause, fix=fix,
                 minutes=minutes)
        for day, title, kind, impact, cause, fix, minutes in INCIDENTS
    )
