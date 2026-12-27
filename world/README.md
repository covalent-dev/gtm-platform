# world

The synthetic world generator (plan ticket B4-1, COV-27; rebuilt for realism in COV-227). Everything in it
is invented: made-up companies, people and domains, and phone numbers in the Nigerian and Ghanaian mobile
ranges. One seed gives the same bytes every time.

```bash
python -m gtm world --out out/world --day0 2026-12-26      # seed 7, board at http://127.0.0.1:8090
python -m gtm world --out out/world --seed 11 --day0 2026-12-07
python -m gtm domains --out world/domains.tsv              # check every domain is unregistered, and record it
```

The world is one workspace's ninety days: **Northwind Atlas**, a four-person studio in Lagos selling
contract software into Nigeria and Ghana. What it holds is the point of the ticket — a demo whose numbers
are a fraction of the case study's platform totals, but not a toy:

| | |
|---|---|
| Boards | 12: eight job boards, two company careers pages, two feeds |
| Postings | 240 published over 45 days (252 board listings: twelve are on two boards) |
| Kept | 180 after collection and the gates; 60 dropped (non-tech, on-site, excluded roles, recruiter noise, offshore) |
| Companies | 90 studios, agencies and operators; two carry two spellings, so 92 organization records until the merge |
| Contacts | 40 people with a role, a route and a confidence: one per researched posting, and a second person at eighteen |
| Research | 22 runs, 18 accepted by the owner |
| Reviews | 24 verdicts, six of them corrections |
| Sends | 60 over three weeks: 22 first emails, then two follow-ups; 9 replies, 5 auto-replies, 3 bounces, 4 calls booked |
| Runs | 45 days × 12 sources = 540, three of the sources failing at some point |
| History | 90 days of workspace life, eleven incidents written up |
| Domains | 100 `.com`, `.ng`, `.com.ng`, `.gh` and `.com.gh` names, every one checked unregistered (`world/domains.tsv`) |

The counts are not decoration. `World.counts()` is what `tests/test_world.py` holds this file and the
case study to: change a count in the generator and the test fails until the documents change with it.

## The kinds, and what each one is for

The kinds are intent: what the world wants the pipeline to do with a posting. The demo runner asserts what
the pipeline actually does.

| Kind | What it is for |
|---|---|
| `clean` | a remote contract software role that should flow all the way to a send |
| `cross_board_duplicate` | the same posting on two boards: collected once, with two sightings |
| `org_variant` | one company under two spellings (`Kestrel Path` / `KestrelPath`, `Kano Groundnut` / `KanoGroundnut Oil`): one organization in the end |
| `on_site` | stopped by the clearance gate (the posting requires security clearance) |
| `wrong_employment_type` | the board says contract, the text says permanent: corrected in review |
| `stale_call_pool` | too old for email: goes to the call pool and gets a call draft |
| `incomplete` | no employer named: rejected in review |
| `non_tech` | not software work: dropped by the collection relevance filter |
| `salaried` | a permanent role: not pitched as a contract |
| `excluded_role` | software-adjacent work outside the route (sales, design, support): dropped at the role gate |
| `noise` | an agency reposting a role under its own name: dropped by the noise rules |
| `offshore` | outside the workspace's market: dropped at the geography gate |

The hand-written postings (`p001`–`p020`) are the ones the storyline names: Marula Ledger's Python
contract, Tamarind Grid's role on two boards, the two Kestrel Path spellings, Ikeja Cloud's on-site
DevOps seat, Ikoyi Mutual's permanent role labelled contract, Kola Analytics' posting with no employer,
Harmattan Retail's store supervisor and its 50-day-old integration role. The other 220 are generated from
the ninety companies' own sectors, and a posting never repeats a title at the same company.

## What it writes

```
site/boards/<board>/jobs/index.html      the listing page of a JSON-LD board or careers page
site/boards/<board>/job/<key>/index.html one detail page per posting, with a schema.org JobPosting block
site/boards/<board>/feed.xml             an RSS board
registry/sources.json                    the twelve sources, in LeadPipe's registry format
registry/coverage.json                   one coverage row per source and country
fixtures/research/<posting>.json         one research result per researched posting, valid against LeadPipe's schema
fixtures/agent/contact/<company>.json    what the contact-finding agent found, with every person it found
fixtures/agent/followup/<company>.json   what the follow-up drafting agent would return
fixtures/agent/call/<company>.json       what the call-drafting agent would return
fixtures/reviews.json                    scripted human decisions, posted as `taxman-bulk` so they do not teach the classifier
fixtures/injections.json                 replies, auto-replies and bounces, by days after the send that caused them
fixtures/engagements.json                the 22 engagements: contacts, sends, outcomes, follow-up days, calls booked
history/runs.json                        45 days of source runs: the day, the source, what it got and how it went
history/schedule.json                    which day each posting arrived, was reviewed, was researched and was sent
history/incidents.json                   the eleven incidents, each with its impact, cause and fix
domains.tsv                              the register of every domain and the day it was checked
scenario.json                            the storyline and the counts, in one file
manifest.json                            seed, day0, counts and a sha256 for every file
```

Classification fixtures are not generated here: LeadPipe records them from the real prompts against a
database (`scripts/record_funnel_fixtures.py`, keyed by prompt hash), so the runner records them after
collection and gates, and compares the result with `scenario.json`.

## Realism, and the flag that turns it off

The public demo uses real-looking domains because `example.com` in a funnel is the tell that gives the whole
world away. `world/domains.tsv` is the proof: one row per domain, with the day it was checked and the route
used (Verisign's RDAP for `.com`, Ghana's WHOIS for `.gh`, and DNS for `.ng` and `.com.ng`, whose registry's
WHOIS port is not reachable from every host). A domain that turns out registered is replaced in
`src/gtm/world/companies.py` and the register re-run. Re-run `python -m gtm domains` with each quarterly record
refresh even when nothing changed: a name that was free in December can be registered in March, and the register's
value is the date on every row.

`--fallback-example` puts the whole world back on `*.example` domains and fictional phone ranges
(+1 555-01xx), which is what `tests/` uses where a real-looking domain would only add noise.

A posting's identity is its title and the employer the board prints, not the title alone: ninety studios
publish "Data Engineer, fixed-term contract", and two of them are two different jobs.

## Two things the stack must do for this world to behave

- **Install this registry.** LeadPipe's normalizer guesses an employer domain from a posting's link unless the
  link's host is a registered board host, and a feed item names no domain. With the stock registry, every feed
  posting would be filed under one organization called `127.0.0.1`. Point `LEADPIPE_REGISTRY_DIR` at
  `registry/` (COV-22) so the board host is registered.
- **Set the clock where the record says.** A demo run happens in an afternoon; the world is forty five days of
  collection and three weeks of sends. The runner's `record` step puts every row's date where
  `history/schedule.json` says it happened, and writes the outcome layer the pipeline keeps in Twenty rather
  than in LeadPipe. Without it the charts show one day.

## Titles and the collection filter

LeadPipe drops a posting at collection unless its title (or, for most titles, its description) carries one of
the terms in `normalization.RELEVANCE_TERMS`, and drops an excluded role at the funnel's role gate. The
generated titles are chosen to pass the first, which is also why they read a little uniform. Run the real
collector over the generated `site/` to check a change:

```bash
LEADPIPE_REGISTRY_DIR=<out>/registry leadpipe run --source <board>   # once per source in registry/sources.json
```

## The record layer

`fixtures/engagements.json` is the part of the record the pipeline does not hold: what came back from each
send, the calls that were booked, the follow-up schedule and the second person found at eighteen companies.
The demo runner's `record` step writes it into the staging database, dated by `history/schedule.json`, and
then asserts the whole record against the world: 540 runs over 45 days, 240 postings first seen across the
window, 24 verdicts with six corrections, 22 engagements with replies, auto-replies, bounces and four calls,
and eleven incidents. A count that drifts from the world is a failed checkpoint, not a footnote.
