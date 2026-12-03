"""The synthetic world as plain data: companies, people, postings and the correspondence to inject.

Everything here is invented. Domains end in `.example` (RFC 2606), phone numbers sit in the ranges
reserved for fiction (+1 555-01xx, +44 7700 900xxx) and names are made up, so nothing can reach a real
person even if a fixture leaks into a real send path.
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: Why a posting is in the world. The runner asserts the pipeline treats each one as intended.
KINDS = (
    "clean",  # a remote contract software role that should flow all the way to a send
    "cross_board_duplicate",  # the same posting published on both boards
    "org_variant",  # the same company under two spellings ("Kestrel Path" / "KestrelPath")
    "on_site",  # an on-site role: LeadPipe's clearance gate must stop it
    "wrong_employment_type",  # labelled contract, described as a permanent job
    "stale_call_pool",  # older than the fresh window: goes to the call pool, not to email
    "incomplete",  # no employer named
    "non_tech",  # not software work: classification must reject it
    "salaried",  # a permanent salaried role: the conversion pitch does not fit
)

CONTACT_RESULTS = ("PERSON_EMAIL", "COMPANY_INBOX", "LINKEDIN_ONLY", "FORM_ONLY")

INJECTION_KINDS = ("reply", "auto_reply", "bounce")


@dataclass(frozen=True)
class Person:
    first: str
    last: str
    title: str
    email: str | None = None
    linkedin: str | None = None


@dataclass(frozen=True)
class Company:
    key: str  # slug; also the domain label
    name: str  # the name the company uses for itself
    domain: str  # always `<key>.example`
    country: str  # ISO 3166-1 alpha-2, lowercase
    country_name: str
    city: str
    sector: str
    summary: str  # one sentence about what the company does
    contact_result: str  # which of CONTACT_RESULTS the contact step is scripted to find
    person: Person | None
    inbox: str | None  # a company-wide address, `hello@<domain>`
    phone: str | None  # fictional, in a free-call range, for the call pool
    calling_code: str | None


@dataclass(frozen=True)
class Posting:
    key: str  # stable id, e.g. `p06-tamarind-grid-platform-engineer`
    company_key: str
    kind: str
    title: str
    #: The employer name as the board prints it: a spelling variant, or None when the board omits it.
    company_label: str | None
    boards: tuple[str, ...]  # `jsonld`, `feed` or both
    #: What the board says the employment type is. May disagree with the description on purpose.
    employment_label: str
    workplace: str  # `remote` or `on-site`
    location: str
    country: str
    days_before_day0: int  # how long before day 0 it was published
    description: str
    salary: tuple[int, int, str, str] | None  # min, max, ISO currency, period
    #: Whether the JSON-LD block names the employer's site (so the pipeline learns a domain).
    publishes_domain: bool = True
    need: str = ""  # the employer's stated need, in its own words
    focus: str = ""  # that need as a noun phrase, for a sentence that quotes it back


@dataclass(frozen=True)
class Injection:
    """A message that arrives in the mailbox some days after the first email went."""

    company_key: str
    kind: str  # one of INJECTION_KINDS
    after_send_days: int
    from_name: str
    from_address: str
    subject_prefix: str
    body: str


@dataclass(frozen=True)
class Review:
    """A scripted human decision, posted as `taxman-bulk` so it does not teach the classifier."""

    posting_key: str
    verdict: str  # agree | correct | unsure
    reason: str
    corrected_bucket: str | None = None
    corrected_ideal_route: str | None = None


@dataclass(frozen=True)
class Boards:
    origin: str
    jsonld_prefix: str
    feed_prefix: str


@dataclass
class World:
    seed: int
    day0: str  # ISO date: the first day of the scenario
    boards: Boards
    companies: tuple[Company, ...]
    postings: tuple[Posting, ...]
    injections: tuple[Injection, ...]
    reviews: tuple[Review, ...]
    notes: list[str] = field(default_factory=list)

    def company(self, key: str) -> Company:
        return next(c for c in self.companies if c.key == key)

    def posting(self, key: str) -> Posting:
        return next(p for p in self.postings if p.key == key)
