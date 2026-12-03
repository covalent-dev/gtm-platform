# world

The synthetic world generator (plan ticket B4-1, COV-27). Everything in it is invented: `*.example` domains,
phone numbers in the fictional ranges (+1 555-01xx, +44 7700 900xxx), made-up people and companies. One seed
gives the same bytes every time.

```bash
python -m gtm world --out out/world                     # seed 7, day 0 = 2026-11-02, board at http://127.0.0.1:8090
python -m gtm world --out out/world --seed 11 --day0 2026-12-07
```

Fourteen companies publish seventeen postings on two boards (eighteen listings, one posting appears on both).
The structure is fixed and covers every edge case the storyline names; the seed varies the people, the pay
figures, the posting ages and the phone suffixes.

| Kind | What it is for |
|---|---|
| `clean` | a remote contract software role that should flow all the way to a send |
| `cross_board_duplicate` | the same posting on both boards: collected once |
| `org_variant` | one company under two spellings (`Kestrel Path` / `KestrelPath`): one organization in the end, whichever spelling is collected first |
| `on_site` | stopped by the clearance gate (the posting requires security clearance) |
| `wrong_employment_type` | the board says contract, the text says permanent: corrected in review |
| `stale_call_pool` | too old for email: goes to the call pool and gets a call draft |
| `incomplete` | no employer named: rejected in review |
| `non_tech` | not software work: dropped by the collection relevance filter |
| `salaried` | a permanent role: not pitched as a contract |

The kinds are intent. The demo runner (COV-29) asserts what the pipeline actually does with each one.

## What it writes

```
site/                 the demo board's document root: robots.txt, jsonld/ (listing + one detail page each,
                      with a schema.org JobPosting block) and feed/feed.xml (RSS 2.0)
registry/             sources.json and coverage.json for the two demo sources, `demo-jsonld` and `demo-feed`,
                      in LeadPipe's registry format
fixtures/research/    one research result per researched posting, valid against LeadPipe's research schema
fixtures/agent/       what the contact, follow-up and call agents would return, by company
fixtures/reviews.json scripted human decisions, posted as `taxman-bulk` so they do not teach the classifier
fixtures/injections.json  replies, an auto-reply and a bounce, by days after the first send
scenario.json         the storyline in one file; manifest.json lists every file with its sha256
```

Classification fixtures are not generated here: LeadPipe records them from the real prompts against a database
(`scripts/record_funnel_fixtures.py`, keyed by prompt hash), so the runner records them after collection and
gates, and compares the result with `scenario.json`.

The files were checked against the real consumers, offline: LeadPipe's `FeedConnector` and JSON-LD mapping and
`scope_posting` accept all eighteen listings, `leadpipe.research.validate` accepts every research fixture, and
crm-ops's `sync.record_contact.parse` accepts every contact entry.

## Two things the stack must do for this world to behave

- **Install this registry.** LeadPipe's normalizer guesses an employer domain from a posting's link unless the
  link's host is a registered board host, and a feed item names no domain. With the stock registry, every feed
  posting would be filed under one organization called `127.0.0.1`. Point `LEADPIPE_REGISTRY_DIR` at
  `registry/` (COV-22) so the board host is registered.
- **Pin the clock.** Postings are dated relative to day 0 and the nightly ages them by the real clock, so the
  runner sets "today" to day 0 (`CRM_OPS_NOW`, COV-19). Fresh postings are one to eight days old at day 0, so they
  stay inside the nightly's 21-day freshness window for the whole scenario; the stale call-pool posting is 40 or
  more days old.

## Titles and the collection filter

LeadPipe drops a posting at collection unless its title (or, for most titles, its description) carries one of
the terms in `normalization.RELEVANCE_TERMS` (`backend engineer`, `data engineer`, `devops`, `full stack`,
`integration engineer`, `software engineer`, ...), and a title such as `frontend` or `design` is excluded unless
the body mentions Python, automation or similar. The generated titles are chosen to pass it, which is also why
they read a little uniform. Run the real collector over the generated `site/` to check a change:
`LEADPIPE_REGISTRY_DIR=<out>/registry leadpipe run --source demo-feed` and `--source demo-jsonld`: 16 of the 17
postings are collected (the `non_tech` one is the one that is not), and the cross-board duplicate is counted once.
