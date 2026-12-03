# Staging observability: the demo watching itself (COV-87)

Prometheus and Grafana join the `gtm-staging` Compose project so the demo can show the system noticing what it does,
not only the pipeline doing it: a heartbeat per job, the numbers at every stage, the mail Mailpit caught, and two alerts
that fire on the demo's own storyline. Everything on it is synthetic.

This is a public-safe counterpart of the private production status page (a different stack, a different host name, a
different repository). Nothing here reads, names or reuses production's containers, ports, hostname or secrets.

## What runs

| Container | Image | Port (127.0.0.1) | Memory limit | Settled use |
|---|---|---|---|---|
| `gtm-staging-pushgateway` | `prom/pushgateway:v1.11.0` | 9191 | 32 MiB | 9 to 18 MiB |
| `gtm-staging-prometheus` | `prom/prometheus:v2.55.1` | 9190 | 160 MiB | 45 to 65 MiB |
| `gtm-staging-grafana` | `grafana/grafana-oss:11.4.0` | 3110 | 256 MiB | 95 to 157 MiB |

Added to the stack: **448 MiB of limit, 160 to 235 MiB measured at rest** (`docker stats`, two readings, 2026-11-27) (the stack's own limits already total ~4 GiB;
its settled use is ~1.7 GiB, so this is about 9 to 14 % on top). Prometheus keeps 7 days or 256 MB, whichever is smaller. Two
named volumes, `gtm-staging-prometheus` and `gtm-staging-grafana`, hold their data; `standup.sh teardown` removes them with the rest.
Prometheus and Grafana use the image tags the private status stack already runs, so only the Pushgateway is a new pull
(~30 MB).

Grafana has **no login at all**: no admin user is created, so there is no password to keep, and everyone it serves is a
read-only viewer. The dashboard and the alert rules are provisioned from files and cannot be edited in the UI. Since
COV-114 `/status/` is public: nginx lets through only GET/HEAD and the panel query (`POST /status/api/ds/query`).

## How the data gets there

The demo runner stands in for the scheduler. After every step it recomputes what the step changed, from the pipeline's
own state (LeadPipe's database, the staging Twenty, Mailpit), and pushes it to the Pushgateway together with a heartbeat for
the job. The sends job also beats after each of its runs, which come at every planned send and once a day to day 21.
Prometheus scrapes the Pushgateway every 5 s.

| Metric | What it holds |
|---|---|
| `gtm_collect_*{source}` | each source's latest run: fetched, relevant, filtered out, new, duplicates, success; and the canonical postings |
| `gtm_funnel_opportunities{status,bucket}` | the funnel's opportunities |
| `gtm_research_engagements{stage}`, `gtm_research_accepted` | research |
| `gtm_handoff_opportunities{stage}` | what the staging Twenty holds after the handoff, the nightly and the sends |
| `gtm_mail_messages{kind}` | what Mailpit caught: `sent`, `reply`, `auto-reply`, `bounce` (always all four) |
| `gtm_job_last_run_timestamp_seconds{task}`, `gtm_job_last_run_ok{task}` | the heartbeat per job |
| `gtm_job_expected_interval_seconds{task}` | only for a job meant to keep running (the sends job: 60 s) |
| `gtm_demo_*` | the last push, the checkpoints so far, the scenario day |

`reset` deletes the group, so each run starts from an empty dashboard and the page fills as the steps run.
A push is a POST: it replaces only the metric names it carries.

## The dashboard

`staging/observability/grafana/dashboards/gtm-demo.json`, built from code: five rows, 1 Is it running (scrape, last push,
checkpoints, job heartbeat table, the alert list, stalled jobs, bounces, scenario day), 2 Collection, 3 Funnel,
4 Research and handoff, 5 Outreach caught by Mailpit (sends, replies, auto-replies, bounces, mail over time, the sends
job's heartbeat age against the alert threshold).

![The dashboard: heartbeat, alerts, collection](images/staging-dashboard-top.png)
![Research and handoff, and the mail Mailpit caught](images/staging-dashboard-bottom.png)

(Screenshots from the live staging stack, 2026-11-29, right after a full `gtm demo --vps vps` run: 82 checkpoints passed,
0 failed, both alerts firing as the run leaves them. Grafana is dark-themed; nothing in them but synthetic counts.)

`python -m gtm.dashboard` rewrites it and the rules file; `python -m gtm.dashboard --check` is a test that the committed
files are what the code builds. Change the builder, never the JSON.

## The alerts

Provisioned in `grafana/provisioning/alerting/gtm-demo-rules.yaml` (JSON, which is YAML), evaluated every 10 s, firing at once:

| Alert | Fires when |
|---|---|
| A send bounced | Mailpit holds a bounce: the demo injects one on day 1 |
| A scheduled job stopped checking in | a job with an expected interval has been silent for 3 of them (the sends job: 3 min). It fires on its own once the demo's last tick has passed |

No notification goes anywhere: the state is on the dashboard and in the rules API. Mail to Mailpit was left out on purpose:
the sends assertions read Mailpit, and an alert mail in it is noise for them.

## What `gtm demo` asserts (step `observe`, the last step)

1. Prometheus is ready and Grafana is healthy;
2. the runner's fresh snapshot is pushed and Prometheus holds it, and no read or push failed during the run;
3. Prometheus holds the same numbers the pipeline holds now (collection, funnel, research, handoff, mail);
4. those numbers are the storyline's: canonical postings, sends, replies, auto-reply, bounce;
5. the provisioned dashboard is served, and **every query of every panel returns data** through Grafana's own datasource proxy;
6. the bounce alert is firing, and the stalled-job alert fires once the sends job has been silent for its three intervals.

On a stack with no sends step (the local one) there is nothing to fire an alert on, and the two alert checkpoints are
reported as blocked, with the reason. `python -m gtm demo ... --only observe` runs this step again, without resetting,
against whatever the last run left; the alerts stay firing until the next run's reset.

## Looking at it

From the Mac, through the demo's ssh tunnel ports (the runner opens them), or by hand:

    ssh -N -L 13110:127.0.0.1:3110 -L 19190:127.0.0.1:9190 vps        # then http://127.0.0.1:13110/status/

Publicly, once nginx is set up (below), at `https://staging.covalent-ai.dev/status/`, open and read-only (COV-114).

## Install (Taxman's step: nginx is never changed by an agent)

The containers come up with the rest of the stack (`staging/vps/standup.sh start`, which runs `compose up -d --wait`).
The ports 3110, 9190 and 9191 are in `standup.sh`'s `STAGING_PORTS`, so its preflight and the compose contract accept them.
Publishing `/status/` is one `location` block in `staging/vps/nginx/staging.covalent-ai.dev`, which the stand-up does
not install:

    sudo cp staging/vps/nginx/staging.covalent-ai.dev /etc/nginx/sites-available/staging.covalent-ai.dev
    sudo nginx -t && sudo systemctl reload nginx
    curl -sI -u demo:<password> https://staging.covalent-ai.dev/status/ | head -1       # HTTP/2 200 after the redirect

Rollback: put the previous file back, `nginx -t`, reload. The block reuses the `$staging_connection_upgrade` map and the
site's certificate and its read-only rules (COV-114); nothing else on nginx changes.
