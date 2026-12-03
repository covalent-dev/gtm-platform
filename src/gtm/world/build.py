"""Build the synthetic world from a seed.

The structure is fixed and hand-authored: fourteen companies and seventeen postings that between them
cover every edge case the demo storyline names. The seed varies what does not matter to the storyline
(who the contact is, the salary figures, how many days old a posting is, the phone suffix), so two seeds
give two different but equally valid worlds and one seed always gives the same bytes.
"""

from __future__ import annotations

import random
from datetime import date

from .model import Boards, Company, Injection, Person, Posting, Review, World

DEFAULT_SEED = 7
DEFAULT_DAY0 = "2026-11-02"  # a Monday
DEFAULT_ORIGIN = "http://127.0.0.1:8090"

FIRST_NAMES = (
    "Amara", "Kofi", "Zawadi", "Tendai", "Naledi", "Chidi", "Imani", "Sipho", "Adaeze", "Kwame",
    "Lindiwe", "Baraka", "Yaa", "Themba", "Folake", "Jelani", "Nia", "Olu", "Thandiwe", "Kwesi",
)
LAST_NAMES = (
    "Adeyemi", "Mokoena", "Okonkwo", "Banda", "Mwangi", "Dlamini", "Osei", "Nkosi", "Kamau", "Abara",
    "Tembo", "Mensah", "Ndlovu", "Wanjiru", "Eze", "Phiri", "Boateng", "Sithole", "Otieno", "Moyo",
)
TITLES = ("Head of Engineering", "CTO", "Engineering Manager", "Founder", "VP Technology")

COUNTRIES = {
    "ke": ("Kenya", "Nairobi"),
    "ng": ("Nigeria", "Lagos"),
    "gh": ("Ghana", "Accra"),
    "za": ("South Africa", "Cape Town"),
    "tz": ("Tanzania", "Dar es Salaam"),
    "ug": ("Uganda", "Kampala"),
    "zm": ("Zambia", "Lusaka"),
    "sn": ("Senegal", "Dakar"),
    "rw": ("Rwanda", "Kigali"),
    "zw": ("Zimbabwe", "Harare"),
    "bw": ("Botswana", "Gaborone"),
    "et": ("Ethiopia", "Addis Ababa"),
    "mw": ("Malawi", "Lilongwe"),
    "mu": ("Mauritius", "Port Louis"),
}

#: key, display name, country, sector, one-line summary, scripted contact result, phone range
#: (None, "+1" or "+44").
COMPANY_SPECS = (
    ("marula-ledger", "Marula Ledger", "ke", "fintech",
     "reconciles card and mobile-money settlements for mid-sized merchants", "PERSON_EMAIL", None),
    ("savanna-dispatch", "Savanna Dispatch", "ng", "logistics",
     "runs a last-mile courier network and the dispatch software behind it", "PERSON_EMAIL", None),
    ("kestrel-path", "Kestrel Path", "gh", "education technology",
     "builds a learning platform for vocational colleges", "PERSON_EMAIL", None),
    ("baobab-clinic-software", "Baobab Clinic Software", "za", "health technology",
     "supplies appointment and records software to private clinics", "COMPANY_INBOX", "+1"),
    ("tamarind-grid", "Tamarind Grid", "tz", "energy",
     "collects meter data from solar mini-grids and sells analytics on it", "PERSON_EMAIL", None),
    ("nile-harbor-labs", "Nile Harbor Labs", "ug", "machine learning",
     "trains crop-disease models for agricultural cooperatives", "LINKEDIN_ONLY", None),
    ("jacaranda-cloud", "Jacaranda Cloud", "zm", "hosting",
     "operates regional hosting and managed databases for small businesses", "PERSON_EMAIL", None),
    ("kilimani-mutual", "Kilimani Mutual", "rw", "insurance",
     "sells micro-insurance through agents and a mobile app", "PERSON_EMAIL", None),
    ("sahel-signal", "Sahel Signal", "sn", "telecommunications",
     "provides messaging and notification APIs to banks and utilities", "FORM_ONLY", None),
    ("okapi-analytics", "Okapi Analytics", "et", "data services",
     "builds dashboards and data pipelines for development agencies", "COMPANY_INBOX", None),
    ("zambezi-mobility", "Zambezi Mobility", "zw", "mobility",
     "operates a ride-hailing and fleet-management app", "PERSON_EMAIL", None),
    ("cowrie-pay", "Cowrie Pay", "mw", "payments",
     "offers a merchant payments API with settlement in local currency", "PERSON_EMAIL", None),
    ("acacia-learning", "Acacia Learning", "bw", "education technology",
     "publishes interactive maths and science lessons for secondary schools", "PERSON_EMAIL", None),
    ("harmattan-retail", "Harmattan Retail", "mu", "retail technology",
     "runs point-of-sale and stock systems for a chain of supermarkets", "PERSON_EMAIL", "+44"),
)

ROLE_FLAVOUR = {
    "remote": "Fully remote. You work from your own country in Africa, with at least four hours of overlap "
    "with our team in {city}.",
    "on-site": "This role is based on site at our {city} office five days a week; remote work is not available.",
}


def _phone(rng: random.Random, calling_code: str | None) -> str | None:
    if calling_code == "+1":
        return f"+1 555-01{rng.randint(0, 99):02d}"
    if calling_code == "+44":
        return f"+44 7700 900{rng.randint(0, 999):03d}"
    return None


def _company(rng: random.Random, spec: tuple, people: list[tuple[str, str]]) -> Company:
    key, name, country, sector, summary, contact_result, code = spec
    country_name, city = COUNTRIES[country]
    domain = f"{key}.example"
    first, last = people.pop()
    title = rng.choice(TITLES)
    email = f"{first.lower()}.{last.lower()}@{domain}"
    person: Person | None = Person(
        first=first,
        last=last,
        title=title,
        email=email if contact_result == "PERSON_EMAIL" else None,
        linkedin=f"https://linkedin.example/in/{first.lower()}-{last.lower()}"
        if contact_result in ("PERSON_EMAIL", "LINKEDIN_ONLY")
        else None,
    )
    if contact_result in ("COMPANY_INBOX", "FORM_ONLY"):
        person = None
    inbox = f"hello@{domain}" if contact_result == "COMPANY_INBOX" else None
    return Company(
        key=key,
        name=name,
        domain=domain,
        country=country,
        country_name=country_name,
        city=city,
        sector=sector,
        summary=summary,
        contact_result=contact_result,
        person=person,
        inbox=inbox,
        phone=_phone(rng, code),
        calling_code=code,
    )


def _description(company: Company, need: str, terms: str, workplace: str, extra: str = "") -> str:
    flavour = ROLE_FLAVOUR[workplace].format(city=company.city)
    return (
        f"{company.name} {company.summary}. {need} {terms} {flavour} "
        f"You will work with a small team of engineers and a product owner, ship in short cycles and "
        f"document what you build. Experience with production systems and clear written English are "
        f"required. Apply with a short note about similar work you have delivered. {extra}"
    ).strip()


def build_world(
    seed: int = DEFAULT_SEED, day0: str = DEFAULT_DAY0, origin: str = DEFAULT_ORIGIN
) -> World:
    date.fromisoformat(day0)  # fail early on a bad date
    rng = random.Random(seed)
    names = [(first, last) for first in FIRST_NAMES for last in LAST_NAMES]
    rng.shuffle(names)
    companies = tuple(_company(rng, spec, names) for spec in COMPANY_SPECS)
    by_key = {c.key: c for c in companies}

    def salary(low: int, high: int, currency: str = "USD", period: str = "MONTH") -> tuple[int, int, str, str]:
        base = rng.randint(low, high)
        return base, base + rng.randint(5, 12) * 100, currency, period

    def days(base: int) -> int:
        return base + rng.randint(0, 2)

    specs = (
        # key, company, kind, title, label, boards, employment label, workplace, base age, need, salary, extra
        ("p01-marula-ledger-backend-python", "marula-ledger", "clean",
         "Backend Engineer (Python), 6-month contract", None, ("jsonld",), "Contract", "remote", 3,
         "We need a Python engineer to rebuild the settlement matching service that reconciles card and "
         "mobile-money files overnight.", "This is a six-month contract.", salary(4200, 5400)),
        ("p02-savanna-dispatch-devops", "savanna-dispatch", "clean",
         "DevOps Contractor", None, ("feed",), "Contract", "remote", 4,
         "We need a contractor to containerise our dispatch services and set up deployments with monitoring.",
         "This is a four-month contract with a possible extension.", salary(3800, 5000)),
        ("p03-kestrel-path-fullstack", "kestrel-path", "org_variant",
         "Full Stack Developer, contract", "Kestrel Path", ("jsonld",), "Contract", "remote", 4,
         "We need a full-stack developer to build the course-enrolment workflow for partner colleges.",
         "This is a five-month contract.", salary(3600, 4600)),
        ("p04-kestrelpath-qa-automation", "kestrel-path", "org_variant",
         "QA Automation Engineer (contract)", "KestrelPath", ("feed",), "Contract", "remote", 5,
         "We need an automation engineer to build end-to-end tests for the learning platform.",
         "This is a three-month contract.", salary(3000, 3800)),
        ("p05-baobab-clinic-data-engineer", "baobab-clinic-software", "clean",
         "Data Engineer, fixed-term contract", None, ("jsonld",), "Contract", "remote", 3,
         "We need a data engineer to build a pipeline that moves clinic appointment data into a "
         "reporting warehouse.", "This is a six-month contract.", salary(4000, 5200)),
        ("p06-tamarind-grid-platform-engineer", "tamarind-grid", "cross_board_duplicate",
         "Platform Engineer (contract)", None, ("jsonld", "feed"), "Contract", "remote", 5,
         "We need a platform engineer to harden the ingestion pipeline for solar mini-grid meter data.",
         "This is a four-month contract. The same role is advertised on more than one board.",
         salary(4400, 5600)),
        ("p07-nile-harbor-ml-engineer", "nile-harbor-labs", "clean",
         "ML Engineer, short contract", None, ("feed",), "Contract", "remote", 2,
         "We need a machine learning engineer to productionise a crop-disease classifier and its "
         "labelling workflow.", "This is a three-month contract.", salary(4500, 5800)),
        ("p08-jacaranda-devops-onsite", "jacaranda-cloud", "on_site",
         "DevOps Engineer (on site)", None, ("jsonld",), "Contract", "on-site", 3,
         "We need an engineer to look after our data-centre racks and the database fleet.",
         "This is a one-year contract. Security clearance is required for this position.", salary(3000, 3600)),
        ("p09-kilimani-integration-engineer", "kilimani-mutual", "wrong_employment_type",
         "Integration Engineer", None, ("feed",), "Contract", "remote", 5,
         "We are hiring a permanent integration engineer to join our core team.",
         "This is a permanent, full-time position with benefits and a probation period; there is no "
         "fixed end date.", salary(2800, 3400)),
        ("p10-sahel-signal-software", "sahel-signal", "clean",
         "Software Engineer (React and Python), contract", None, ("jsonld",), "Contract", "remote", 4,
         "We need a React engineer to build the customer console for our messaging API.",
         "This is a five-month contract.", salary(3800, 4800)),
        ("p11-okapi-analytics-incomplete", "okapi-analytics", "incomplete",
         "Data Analyst / Engineer", "", ("feed",), "Contract", "remote", 6,
         "Data work for a development agency client.", "", None),
        ("p12-zambezi-mobility-flutter", "zambezi-mobility", "clean",
         "Software Engineer (Flutter), contract", None, ("feed",), "Contract", "remote", 3,
         "We need a Flutter developer to add offline mode to our driver app.",
         "This is a four-month contract.", salary(3500, 4500)),
        ("p13-cowrie-pay-payments-api", "cowrie-pay", "clean",
         "Payments API Engineer (contract)", None, ("jsonld",), "Contract", "remote", 2,
         "We need an API engineer to build webhooks and idempotent settlement endpoints for merchants.",
         "This is a six-month contract.", salary(4600, 5800)),
        ("p14-acacia-learning-backend", "acacia-learning", "clean",
         "Backend Engineer (Go), contract", None, ("jsonld",), "Contract", "remote", 4,
         "We need a backend developer to build the progress-tracking service for our lesson player.",
         "This is a four-month contract.", salary(3200, 4200)),
        ("p15-harmattan-retail-integrator", "harmattan-retail", "stale_call_pool",
         "Integration Engineer (warehouse systems), contract", None, ("jsonld",), "Contract", "remote", 46,
         "We need an engineer to connect the stock system to our point-of-sale tills.",
         "This is a three-month contract.", salary(3600, 4400)),
        ("p16-harmattan-retail-supervisor", "harmattan-retail", "non_tech",
         "Store Supervisor", None, ("feed",), "Full-time", "on-site", 3,
         "We need a store supervisor to manage a team on the shop floor.",
         "This is a permanent shift-based position.", None),
        ("p17-savanna-dispatch-senior-backend", "savanna-dispatch", "salaried",
         "Senior Backend Engineer (permanent)", None, ("jsonld",), "Full-time", "remote", 5,
         "We are hiring a senior backend engineer to lead the routing team.",
         "This is a permanent, salaried position.", salary(5200, 6200)),
    )
    focus = {
        "p01-marula-ledger-backend-python": "rebuilding the overnight settlement matching service",
        "p02-savanna-dispatch-devops": "containerising the dispatch services and their deployments",
        "p03-kestrel-path-fullstack": "the course-enrolment workflow for partner colleges",
        "p04-kestrelpath-qa-automation": "end-to-end tests for the learning platform",
        "p05-baobab-clinic-data-engineer": "a pipeline from clinic appointments into a reporting warehouse",
        "p06-tamarind-grid-platform-engineer": "hardening the meter-data ingestion pipeline",
        "p07-nile-harbor-ml-engineer": "putting the crop-disease classifier and its labelling workflow into production",
        "p10-sahel-signal-software": "the customer console for the messaging API",
        "p12-zambezi-mobility-flutter": "an offline mode for the driver app",
        "p13-cowrie-pay-payments-api": "webhooks and idempotent settlement endpoints",
        "p14-acacia-learning-backend": "the progress-tracking service behind the lesson player",
        "p15-harmattan-retail-integrator": "connecting the stock system to the point-of-sale tills",
    }
    postings: list[Posting] = []
    for key, company_key, kind, title, label, boards, employment, workplace, base, need, extra, pay in specs:
        company = by_key[company_key]
        incomplete = kind == "incomplete"
        description = (
            f"{need} {extra}".strip()
            if incomplete
            else _description(company, need, extra, workplace)
        )
        postings.append(
            Posting(
                key=key,
                company_key=company_key,
                kind=kind,
                title=title,
                company_label=(None if incomplete else (label or company.name)),
                boards=boards,
                employment_label=employment,
                workplace=workplace,
                location=f"{company.city}, {company.country_name}",
                country=company.country,
                days_before_day0=days(base) if kind != "stale_call_pool" else 40 + rng.randint(0, 9),
                description=description,
                salary=pay,
                # the "KestrelPath" variant comes from the feed, which carries no employer site
                publishes_domain=key != "p04-kestrelpath-qa-automation",
                need=need,
                focus=focus.get(key, ""),
            )
        )

    marula = by_key["marula-ledger"]
    acacia = by_key["acacia-learning"]
    cowrie = by_key["cowrie-pay"]
    savanna = by_key["savanna-dispatch"]
    injections = (
        Injection(
            "marula-ledger", "reply", 2, f"{marula.person.first} {marula.person.last}",
            marula.person.email, "Re: ",
            "Thanks for getting in touch. The reconciliation rebuild is still open and your note fits. "
            "Could you do a call on Thursday afternoon, East Africa time? Please bring one example of "
            "similar work.",
        ),
        Injection(
            "savanna-dispatch", "auto_reply", 1, f"{savanna.person.first} {savanna.person.last}",
            savanna.person.email, "Automatic reply: ",
            "I am out of the office with limited access to email until the end of next week. "
            "For anything urgent, please contact hello@savanna-dispatch.example.",
        ),
        Injection(
            "acacia-learning", "bounce", 1, "Mail Delivery System",
            f"mailer-daemon@{acacia.domain}", "Undelivered Mail Returned to Sender: ",
            f"The recipient address {acacia.person.email} could not be found. The mailbox does not exist "
            "or is no longer in use (550 5.1.1 User unknown).",
        ),
        Injection(
            "cowrie-pay", "reply", 6, f"{cowrie.person.first} {cowrie.person.last}",
            cowrie.person.email, "Re: ",
            "Thank you for the note. We have just filled this role internally, so we will not be taking "
            "it further now. Please keep us in mind for later in the year.",
        ),
    )

    reviews = (
        Review("p06-tamarind-grid-platform-engineer", "agree", "a remote contract platform role; the cross-board copy is one posting"),
        Review("p09-kilimani-integration-engineer", "correct",
               "the board says contract but the text says permanent and full-time",
               corrected_bucket="salaried_oe", corrected_ideal_route="normal_application"),
        Review("p11-okapi-analytics-incomplete", "correct",
               "no employer is named, so there is nobody to write to",
               corrected_bucket="rejected"),
        Review("p17-savanna-dispatch-senior-backend", "agree", "permanent role, not for a contractor",
               corrected_bucket=None),
    )

    notes = [
        "Intent, not a promise: the kinds say what each posting is for. The runner asserts what the "
        "pipeline actually does with them.",
        "Every domain ends in .example, every phone number is in a fictional range, every person is invented.",
    ]
    return World(
        seed=seed,
        day0=day0,
        boards=Boards(origin=origin.rstrip("/"), jsonld_prefix="/jsonld", feed_prefix="/feed"),
        companies=companies,
        postings=tuple(postings),
        injections=injections,
        reviews=reviews,
        notes=notes,
    )
