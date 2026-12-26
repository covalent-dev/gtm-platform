"""The synthetic world as plain data: the boards, the companies, the work, the people and the record.

This is one workspace's three months, written down. `Northwind Atlas` is a four-person studio in
Lagos selling contract software into Nigeria and Ghana; the world is what its LeadPipe has collected,
gated, reviewed, researched and sent in the ninety days it has been running.

Everything is invented, but nothing is obviously fake: the domains are real `.com`, `.ng`, `.com.ng`
and `.gh` names checked unregistered (`world/domains.tsv`), the phone numbers are in the carriers'
own ranges, and the people are Nigerian and Ghanaian apart from two Lagos families who came from
Lebanon and India. `fallback_example` in `Build` puts the whole world back on `*.example` and the
fictional phone ranges, which is what the tests use and what the flag is for.

The kinds on a posting are intent: what the world wants the pipeline to do with it. The runner
asserts what the pipeline actually does.
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: Why a posting is in the world. The runner asserts the pipeline treats each one as intended.
KINDS = (
    "clean",  # a remote contract role that should flow all the way to a send
    "cross_board_duplicate",  # the same posting published on two boards
    "org_variant",  # one company under two spellings ("Kestrel Path" / "KestrelPath")
    "on_site",  # an on-site role: the clearance and on-site gates stop it
    "wrong_employment_type",  # labelled contract, described as permanent: corrected in review
    "stale_call_pool",  # too old for email: goes to the call pool and gets a call draft
    "incomplete",  # no employer named: rejected in review
    "non_tech",  # not software work: dropped by the collection relevance filter
    "salaried",  # a permanent salaried role: not pitched as a contract
    "excluded_role",  # a software-adjacent role outside the route (sales, design, support)
    "noise",  # recruiter spam or an agency reposting the same role
    "offshore",  # outside the workspace's market: Kenya, South Africa, a global remote board
)

CONTACT_RESULTS = ("PERSON_EMAIL", "COMPANY_INBOX", "LINKEDIN_ONLY", "FORM_ONLY")

INJECTION_KINDS = ("reply", "auto_reply", "bounce")

SEND_KINDS = ("first", "follow_up", "second_follow_up")

#: What happened to a send. `none` is the common case and says so.
OUTCOMES = ("none", "reply", "auto_reply", "bounce")


@dataclass(frozen=True)
class Person:
    first: str
    last: str
    title: str
    email: str | None = None
    linkedin: str | None = None
    #: Which family name pool the person came from, so the world can show it is not one place.
    origin: str = ""


@dataclass(frozen=True)
class Board:
    """One place postings are published: a board, a company's careers page, or a feed."""

    key: str
    name: str
    kind: str  # board | career page | feed
    homepage: str  # the board's own domain, e.g. `naijatechjobs.com`
    connector: str  # jsonld | feed
    path: str  # where the demo board serves it, e.g. `/boards/naijatechjobs`


@dataclass(frozen=True)
class Company:
    key: str  # slug; also the domain label
    name: str  # the name the company uses for itself
    domain: str  # a checked-unregistered domain, or `<key>.example` under the fallback flag
    country: str  # ISO 3166-1 alpha-2, lowercase
    country_name: str
    city: str
    sector: str
    summary: str  # one sentence about what the company does
    contact_result: str  # which of CONTACT_RESULTS the contact step is scripted to find
    person: Person | None
    inbox: str | None  # a company-wide address, `hello@<domain>`
    phone: str | None  # a mobile number in the local format, for the call pool
    alt_person: Person | None = None  # a second person at the company, when the contact step finds one
    label: str | None = None  # the name one board prints, where it differs from `name`


@dataclass(frozen=True)
class Posting:
    key: str  # stable id, e.g. `p006-tamarind-grid-platform-engineer`
    company_key: str
    kind: str
    title: str
    #: The employer name as the board prints it: a spelling variant, or None when the board omits it.
    company_label: str | None
    boards: tuple[str, ...]  # board keys; two for a cross-board duplicate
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
    #: The day the workspace first saw it; set by the build so the history and the boards agree.
    seen_on: int = 0

    @property
    def board(self) -> str:
        """The board the posting is filed under: the first one it was published on."""

        return self.boards[0]


@dataclass(frozen=True)
class Contact:
    """A person the contact step found, with the route to them and how sure the step was."""

    company_key: str
    posting_key: str
    person: Person
    role: str
    route: str  # email | linkedin | form | inbox
    confidence: str  # high | medium | low
    primary: bool


@dataclass(frozen=True)
class Send:
    """One message that left the workspace, and what came back."""

    posting_key: str
    company_key: str
    kind: str  # one of SEND_KINDS
    day_before_day0: int  # 0 is today; sends run from day -21 to 0
    to: str
    outcome: str  # one of OUTCOMES
    subject: str = ""


@dataclass(frozen=True)
class Injection:
    """A message that arrives in the mailbox some days after the email that caused it went."""

    company_key: str
    posting_key: str
    kind: str  # one of INJECTION_KINDS
    send_kind: str  # which send it answers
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
class Run:
    """One source run, as the record would show it: the day, the source, what it got, and how it went."""

    source_key: str
    day_before_day0: int
    status: str  # ok | failed
    fetched: int
    relevant: int
    new_canonical: int
    duplicates: int
    started_hour: int
    error: str | None = None


@dataclass(frozen=True)
class Incident:
    """One of the eleven incidents the workspace wrote up, in the record's own terms."""

    day_before_day0: int
    title: str
    kind: str  # collection | sending | model | database | host | monitoring
    impact: str
    cause: str
    fix: str
    minutes: int


@dataclass
class World:
    seed: int
    day0: str  # ISO date: the first day of the scenario
    origin: str
    boards: tuple[Board, ...]
    companies: tuple[Company, ...]
    postings: tuple[Posting, ...]
    contacts: tuple[Contact, ...]
    sends: tuple[Send, ...]
    injections: tuple[Injection, ...]
    reviews: tuple[Review, ...]
    runs: tuple[Run, ...]
    incidents: tuple[Incident, ...]
    fallback_example: bool = False
    notes: list[str] = field(default_factory=list)

    def company(self, key: str) -> Company:
        return next(c for c in self.companies if c.key == key)

    def posting(self, key: str) -> Posting:
        return next(p for p in self.postings if p.key == key)

    def board(self, key: str) -> Board:
        return next(b for b in self.boards if b.key == key)

    @property
    def merged_company_keys(self) -> tuple[str, ...]:
        """Companies that carry two spellings and so exist twice until the merge."""

        return tuple(sorted({c.key for c in self.companies if c.label}))

    def counts(self) -> dict[str, int]:
        """The numbers the world claims, so a test can hold the docs and the world to each other."""

        kinds: dict[str, int] = {}
        for posting in self.postings:
            kinds[posting.kind] = kinds.get(posting.kind, 0) + 1
        dropped = sum(kinds.get(k, 0) for k in ("non_tech", "on_site", "excluded_role", "noise", "offshore"))
        researched = len({c.posting_key for c in self.contacts if c.primary})
        return {
            "boards": len(self.boards),
            "companies": len(self.companies),
            "organization_records": len(self.companies) + len(self.merged_company_keys),
            "domains_checked": len(self.boards) + len(self.companies),
            "postings": len(self.postings),
            "listings": sum(len(p.boards) for p in self.postings),
            "kept": len(self.postings) - dropped,
            "dropped": dropped,
            "researched": researched,
            "accepted": researched - 4,
            "reviews": len(self.reviews),
            "corrections": sum(1 for r in self.reviews if r.verdict == "correct"),
            "contacts": len(self.contacts),
            "sends": len(self.sends),
            "replies": sum(1 for s in self.sends if s.outcome == "reply"),
            "auto_replies": sum(1 for s in self.sends if s.outcome == "auto_reply"),
            "bounces": sum(1 for s in self.sends if s.outcome == "bounce"),
            "calls_booked": 4,
            "runs": len(self.runs),
            "failed_runs": sum(1 for r in self.runs if r.status == "failed"),
            "incidents": len(self.incidents),
        }


#: Kinds that are researched and offered: everything a contractor would pursue.
RESEARCHED_KINDS = ("clean", "cross_board_duplicate", "org_variant", "stale_call_pool")
