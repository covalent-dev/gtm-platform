# Walkthrough script and shot list (COV-34)

A 3-5 minute video for the case study page (`covalent-ai.dev/work/gtm/`). Taxman narrates; everything on screen is
the staging copy on the synthetic world, so nothing needs blurring. Record after a fresh `gtm demo --vps` run (see
`README.md`), so every screen below has the run's data. The page goes live without the video (Taxman 12-03); the video
is added to it later.

## Before recording

- Run `gtm demo --vps ...` and keep its `out/demo/<stamp>/report.md` open; note the checkpoint count it prints.
- Browser at 1920x1080, one window, zoom 100%, no bookmarks bar, no other tabs. Dark theme matches the site.
- Tabs, in order: two of the demo board's twelve sources (`https://staging.covalent-ai.dev/boards/naijatechjobs/jobs/` and
  `https://staging.covalent-ai.dev/boards/naijajobsfeed/feed.xml`), LeadPipe (`https://staging.covalent-ai.dev/intel/`), Twenty
  (`https://crm-staging.covalent-ai.dev`, signed in with the staging demo login from `/root/staging-demo-credentials`),
  Mailpit (`ssh -L 8025:127.0.0.1:8025 vps`, then `http://127.0.0.1:8025`), the status page
  (`https://staging.covalent-ai.dev/status/`), and the run's `report.md` rendered (any Markdown preview).
- Check the address bar never shows a production host (`covalent-ai.dev/intel/`, `crm.covalent-ai.dev`). Staging hosts
  only.

## Script

Times are targets; the whole runs about 4 minutes at a normal pace. Say only what the screen shows.

| # | Time | Screen | Narration (Taxman, in his own words; this is the content to cover) |
|---|---|---|---|
| 1 | 0:00-0:20 | The case study page header | What it is: LeadPipe, the platform Covalent Development runs for outbound: ordinary job postings in, reviewed outreach out. This is a staging copy on a synthetic world, the same code as production. |
| 2 | 0:20-0:45 | Demo board: a board's job list and a feed, both carrying the same posting (Tamarind Grid) | It starts at the boards. Twelve boards, one studio's market: Nigeria and Ghana. Two hundred and forty postings over six weeks, ninety companies, and the edge cases written in — the same job on two boards, a company spelled two ways, an on-site role, a non-tech job, a posting with no employer. |
| 3 | 0:45-1:30 | LeadPipe, Funnel view: filter to the demo; open the on-site role (Ikeja Cloud), then a clean contract role (Marula Ledger) | Collection keeps one record per job (the Tamarind posting is one row). Eleven rules run before any model: the on-site role stops at the clearance and on-site gate with the reason shown. 180 of the 240 survive. What passes gets a two-step model classification; here it is replayed from recorded answers, so the demo makes no model call. |
| 4 | 1:30-2:00 | LeadPipe, Review: the 24 verdicts across six weeks (Ikoyi Mutual corrected to a salaried role, Kola Analytics to rejected) | I review the sort. Twenty four verdicts over the six weeks, six of them corrections. A correction is stored and the closest past corrections go into later prompts. Bulk demo reviews are marked so they do not teach the model. |
| 5 | 2:00-2:35 | LeadPipe, Engagements: open Marula Ledger's research (recommendation, route, catches, drafts) | For the jobs worth acting on, a research run finds the buyer, the way in and the catches. Twenty two of them, eighteen accepted. Its answer has to pass a fixed schema before I can accept it. |
| 6 | 2:35-3:10 | Twenty: Opportunities board at Researched; open Marula Ledger (Point of Contact, Draft note); show Kestrel Path as one company | Accepted research lands in the CRM with the contact and a drafted email. Both spellings of Kestrel Path are one company. Nothing sends from here until I tick Ready. |
| 7 | 3:10-3:45 | Mailpit: the sends in each recipient's working hours, then the two follow-ups; the replies, the auto-replies and the bounces. Back in Twenty: Marula Ledger at Replied, a bounced address marked | Sixty messages over three weeks, two follow-ups each. Replies, auto-replies and bounces come back onto the record by themselves. Four calls came out of it. |
| 8 | 3:45-4:15 | LeadPipe Dashboard: ninety days of collection, the outreach line (sent, replies, auto-replies, bounces, calls booked), then the eleven incidents. Then the status page (Grafana) | The system watches itself: nine weeks of runs, the outreach outcomes on the record, and the eleven incidents written up with what broke and what changed. |
| 9 | 4:15-4:40 | `report.md`: the checkpoint line and a few rows | The run is asserted end to end: every checkpoint above passed in this run. The figures on the page are counts of work done, not outcomes. |

## Shot list

1. Case study header, still (2 s, for the opening line).
2. `/jsonld/jobs/`, scroll to Tamarind Grid; `/feed/feed.xml`, the same posting.
3. LeadPipe Funnel, demo filter; Jacaranda's gate result; Marula Ledger's classification.
4. LeadPipe Review tab with the four verdicts.
5. LeadPipe Engagement for Marula Ledger: research card, drafts.
6. Twenty Opportunities at Researched; Marula Ledger record; Companies list showing one Kestrel Path.
7. Mailpit inbox: the sends with their times, a follow-up in the same thread; the reply, the auto-reply, the bounce.
8. Twenty: Marula Ledger at Replied; a bounced address with Reply type Bounced.
9. The demo Dashboard: the outreach line and the incidents; then Grafana, full.
10. report.md: the "Checkpoints: N passed, 0 failed" line, and the record step's own lines.

## Delivery

Export 1920x1080 MP4 and a poster frame (JPEG, the case study header or the Funnel view). They go in the site's
`public/video/` as `gtm-walkthrough.mp4` and `gtm-walkthrough-poster.jpg`, and `content/gtm.json` gets
`"video": {"src": "/video/gtm-walkthrough.mp4", "poster": "/video/gtm-walkthrough-poster.jpg"}`; the page shows it from
then on.
