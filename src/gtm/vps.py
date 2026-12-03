"""The VPS staging host, and the pure logic the demo's nightly and sends steps share (COV-65).

`gtm demo --vps vps` runs the whole storyline against the staging stack on the VPS (docs/vps-staging.md). Nothing here
touches a host: `Vps` names the staging paths and builds the commands, `Tunnel` forwards four loopback ports, and the
rest is clock, config and judgement code that the unit tests run on their own.

Production is never named. `Vps.check` refuses a path that is production's or a path that does not say "staging", the
same rule crm-ops's staging profile applies (nightly/profiles.py), before the first command is built.
"""

from __future__ import annotations

import datetime as dt
import json
import posixpath
import re
import shlex
import socket
import subprocess
import time
from pathlib import Path
from dataclasses import dataclass, field
from typing import Callable
from zoneinfo import ZoneInfo

UTC = dt.timezone.utc
CENTRAL = ZoneInfo("America/Chicago")

#: What production owns on the VPS; a staging path may be none of these, nor live under one.
PRODUCTION_PATHS = ("/opt/leadpipe", "/etc/leadpipe", "/opt/twenty-sync", "/etc/twenty-sync", "/opt/twenty")


@dataclass(frozen=True)
class Vps:
    """Where the staging stack lives on the host (staging/vps/standup.sh, `profile`)."""

    ssh: str = "vps"
    repo: str = "/opt/gtm-staging/gtm-platform"
    world: str = "/opt/gtm-staging/world"
    leadpipe_app: str = "/opt/leadpipe-staging/app"
    leadpipe_env: str = "/etc/leadpipe-staging/env"
    sync_root: str = "/opt/twenty-sync-staging"
    leadpipe_unit: str = "leadpipe-staging-intel"
    db_container: str = "gtm-staging-leadpipe-db"
    twenty_url: str = "http://127.0.0.1:3010"
    intel_port: int = 8197  # on the host; the Mac reaches it through a tunnel (Tunnel, LOCAL_PORTS)

    @property
    def twenty_env(self) -> str:
        return f"/etc/{posixpath.basename(self.sync_root)}/env"

    @property
    def baseline(self) -> str:
        return f"{self.repo}/.state/staging/twenty-baseline.dump"

    def check(self) -> Vps:
        problems = []
        for label, path in (("repo", self.repo), ("world", self.world), ("LeadPipe app", self.leadpipe_app),
                            ("LeadPipe env", self.leadpipe_env), ("sync root", self.sync_root)):
            clean = posixpath.normpath(path)
            if "staging" not in clean:
                problems.append(f"{label} {path} does not say staging")
            for prod in PRODUCTION_PATHS:
                if clean == prod or clean.startswith(prod + "/"):
                    problems.append(f"{label} {path} is production's ({prod})")
        if not self.leadpipe_unit.endswith("-staging-intel") and "staging" not in self.leadpipe_unit:
            problems.append(f"the LeadPipe unit {self.leadpipe_unit} is not a staging unit")
        if not self.db_container.startswith("gtm-staging-"):
            problems.append(f"the database container {self.db_container} is not a gtm-staging container")
        if self.twenty_url.rstrip("/") in ("http://127.0.0.1:3000", "http://localhost:3000"):
            problems.append("the Twenty URL is production's port 3000")
        if self.intel_port in (8097, 8000):
            problems.append(f"the LeadPipe port {self.intel_port} is production's")
        if problems:
            raise ValueError("refusing a host that is not staging: " + "; ".join(problems))
        return self

    def ssh_args(self, command: str) -> list[str]:
        return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", self.ssh, command]

    def python(self, args: list[str], env: dict[str, str] | None = None, pythonpath: str = "src") -> str:
        """The staging install's interpreter with the staging env file loaded, run from the app directory."""

        pairs = " ".join(f"{k}={shlex.quote(v)}" for k, v in {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": pythonpath,
                                                              **(env or {})}.items())
        return (f"set -a; . {shlex.quote(self.leadpipe_env)}; set +a; cd {shlex.quote(self.leadpipe_app)} && "
                f"{pairs} .venv/bin/python " + " ".join(shlex.quote(a) for a in args))

    def leadpipe_cli(self, args: list[str], env: dict[str, str] | None = None) -> str:
        """The LeadPipe CLI from the staging install, as crm-ops's lp_command runs it."""

        return self.python(["-m", "leadpipe", *args], env)

    def twenty_curl(self, method: str, path: str, body: dict | None = None) -> str:
        """A Twenty REST call on the host. The key stays in the sync root's env file; only the response comes back."""

        data = " --data-binary @-" if body is not None else ""
        return (f"set -a; . {shlex.quote(self.twenty_env)}; set +a; curl -s -g -w '\\n%{{http_code}}' -X {method} "
                f"-H 'Content-Type: application/json' -H \"Authorization: Bearer $TWENTY_API_KEY\"{data} "
                f"{shlex.quote(self.twenty_url + '/rest/' + path)}")

    def schema_command(self) -> str:
        """crm-ops's `setup_schema` from the sync root against the staging Twenty (idempotent): the baseline snapshot is as old
        as the day it was taken, and the deployed handoff may write fields added since (COV-65: Opportunity.intake)."""

        return (f"set -a; . {shlex.quote(self.twenty_env)}; set +a; cd {shlex.quote(self.sync_root)} && "
                "PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. .venv/bin/python -m schema.setup_schema")

    def env_command(self) -> str:
        return f"python3 -c {shlex.quote(READ_URLS)} {shlex.quote(self.twenty_env)} {shlex.quote(self.leadpipe_env)}"

    def mailpit_port_command(self) -> str:
        return "docker port gtm-staging-mailpit 1025/tcp"

    def reset_command(self) -> str:
        return (f"cd {shlex.quote(self.repo)} && GTM_LEADPIPE_DIR={shlex.quote(self.leadpipe_app)} "
                f"GTM_CRM_OPS_DIR={shlex.quote(self.sync_root)} GTM_WORLD_DIR={shlex.quote(self.world)} "
                f"GTM_REQUIRE_BASELINE=1 bash staging/bin/reset.sh")


# --- what the host's env files point at -----------------------------------------------------------------------------

#: Read on the host, printing only the parts of each URL that name a place (scheme, host, port, path), never the user or the
#: password, and never any other value. Runs with `python3 -c`; argv: the sync env file, then LeadPipe's.
READ_URLS = r"""
import json, sys
from urllib.parse import urlsplit
KEYS = {1: ("TWENTY_API_URL", "LEADPIPE_API_URL", "LEADPIPE_UI_URL"), 2: ("LEADPIPE_DATABASE_URL", "LEADPIPE_INTEL_DATABASE_URL")}
out = {}
for n in (1, 2):
    values = {}
    for line in open(sys.argv[n], encoding="utf-8"):
        key, sep, value = line.strip().partition("=")
        if sep and not key.startswith("#"):
            values[key.strip()] = value.strip().strip("'\"")
    for key in KEYS[n]:
        if values.get(key):
            try:
                u = urlsplit(values[key])
                out[key] = {"scheme": u.scheme, "host": u.hostname, "port": u.port, "path": u.path}
            except ValueError:
                out[key] = {"scheme": "?", "host": None, "port": None, "path": ""}
print(json.dumps(out))
"""
LOOPBACK = ("127.0.0.1", "localhost", "::1")
STAGING_DB_PORT, STAGING_DB_NAME, STAGING_TWENTY_PORT = 5434, "/leadpipe_staging", 3010


def env_problems(urls: dict[str, dict], intel_port: int = 8197) -> list[str]:
    """Why the host's env files cannot be trusted to point at staging, from `READ_URLS`'s output. Names keys and places, never
    a value. The staging jobs source these files, so a URL that named production (Twenty :3000, LeadPipe's database :5433,
    its API :8097) would make the demo write to production."""

    problems = []

    def want(key: str, port: int, path: str | None = None, required: bool = True) -> None:
        u = urls.get(key)
        if u is None:
            if required:
                problems.append(f"{key} is not set")
            return
        if u.get("host") not in LOOPBACK:
            problems.append(f"{key} is not on the host's loopback")
        if u.get("port") != port:
            problems.append(f"{key} is not on port {port}")
        if path is not None and u.get("path") != path:
            problems.append(f"{key} does not name the {path.lstrip('/')} database")

    want("TWENTY_API_URL", STAGING_TWENTY_PORT)
    want("LEADPIPE_API_URL", intel_port)
    want("LEADPIPE_UI_URL", intel_port, required=False)
    want("LEADPIPE_DATABASE_URL", STAGING_DB_PORT, STAGING_DB_NAME)
    want("LEADPIPE_INTEL_DATABASE_URL", STAGING_DB_PORT, STAGING_DB_NAME, required=False)
    return problems


def live_checkout(path: Path, home: Path | None = None) -> str | None:
    """The live checkout `path` is (or is inside), which the demo must never use: the Mac's production jobs run from them."""

    base = (home or Path.home()) / "covalent-dev"
    resolved = path.expanduser().resolve()
    for name in ("crm-ops", "job-search-automation-agent"):
        live = (base / name).resolve()
        if resolved == live or resolved.is_relative_to(live):
            return str(live)
    return None


# --- the tunnel -------------------------------------------------------------------------------------------------

#: Mac port -> host port. Distinct from the OrbStack stack's (1025, 8025, 8090, 8197) so both can run at once.
LOCAL_PORTS = {"board": (18090, 8090), "intel": (18197, 8197), "smtp": (11025, 1025), "mailpit": (18025, 8025),
               "push": (19191, 9191), "prom": (19190, 9190), "grafana": (13110, 3110)}  # the last three: COV-87 observability


class Tunnel:
    """One `ssh -N -L ...` to the host for the loopback ports above. `ExitOnForwardFailure` makes a port that is already
    taken an error rather than a silent clash with another stack."""

    def __init__(self, host: str, ports: dict[str, tuple[int, int]] | None = None,
                 popen: Callable[..., subprocess.Popen] = subprocess.Popen) -> None:
        self.host, self.ports, self._popen = host, ports or LOCAL_PORTS, popen
        self.process: subprocess.Popen | None = None

    def command(self) -> list[str]:
        forwards = [arg for local, remote in self.ports.values() for arg in ("-L", f"{local}:127.0.0.1:{remote}")]
        return ["ssh", "-N", "-o", "BatchMode=yes", "-o", "ExitOnForwardFailure=yes", "-o", "ConnectTimeout=20",
                "-o", "ServerAliveInterval=15", *forwards, self.host]

    def start(self, wait: float = 20.0) -> str | None:
        """None when every local port answers, else why not."""

        self.process = self._popen(self.command(), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                reason = (self.process.stderr.read() if self.process.stderr else "").strip()
                self.process = None
                return f"the ssh tunnel to {self.host} ended at once: {reason[-200:] or 'no output'}"
            if all(_listening(local) for local, _ in self.ports.values()):
                return None
            time.sleep(0.25)
        self.stop()
        return f"the ssh tunnel to {self.host} did not open its ports in {wait:.0f} s"

    def stop(self) -> None:
        if self.process:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
            self.process = None


def _listening(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(0.5)
        return probe.connect_ex(("127.0.0.1", port)) == 0


# --- the quiet windows --------------------------------------------------------------------------------------------


def busy_windows(day: dt.date) -> list[tuple[dt.datetime, dt.datetime, str]]:
    """What production does on the host around UTC `day`, as (start, end, why), in UTC. The same rules as
    staging/vps/standup.sh (docs/vps-staging.md): 30 minutes either side of the collect timer (04:11 UTC) and the backup
    (03:20 UTC, up to 2 minutes late), the collect window 04:00-05:30 UTC, and the crm-ops nightly, 00:15-03:00 Central.
    This reads the clock only; it asks the host nothing."""

    def at(hour: int, minute: int) -> dt.datetime:
        return dt.datetime.combine(day, dt.time(hour, minute), UTC)

    half = dt.timedelta(minutes=30)
    out = [(at(4, 11) - half, at(4, 11) + half, "production's collect timer (04:11 UTC)"),
           (at(3, 20) - half, at(3, 22) + half, "production's backup timer (03:20 UTC)"),
           (at(4, 0), at(5, 30), "production's collect window (04:00-05:30 UTC)")]
    for offset in (-1, 0):  # the Chicago date whose 00:15-03:00 falls on this UTC day (either side of midnight UTC)
        local = day + dt.timedelta(days=offset)
        start = dt.datetime.combine(local, dt.time(0, 15), CENTRAL).astimezone(UTC)
        end = dt.datetime.combine(local, dt.time(3, 0), CENTRAL).astimezone(UTC)
        out.append((start, end, "the crm-ops nightly (00:15-03:00 Central)"))
    return out


def quiet_window(now: dt.datetime, span: dt.timedelta = dt.timedelta(minutes=90)) -> str | None:
    """Why a run from `now` to `now + span` would overlap one of production's jobs on the host, or None."""

    end = now + span
    day = now.astimezone(UTC).date()
    for d in (day - dt.timedelta(days=1), day, day + dt.timedelta(days=1)):
        for start, stop, why in busy_windows(d):
            if start < end and now < stop:
                return f"{why}: {start:%H:%M}-{stop:%H:%M} UTC on {start:%Y-%m-%d}"
    return None


# --- the clock and the configuration the crm-ops jobs read ----------------------------------------------------


def demo_clock(day: dt.date, hour: int = 0, minute: int = 0) -> str:
    """`CRM_OPS_NOW` for a demo day at a Central time: ISO with the offset (crm-ops refuses a naive time)."""

    return dt.datetime.combine(day, dt.time(hour, minute), CENTRAL).isoformat()


def override_toml(text: str, values: dict[str, int | bool | str]) -> str:
    """`text` with the top-level `key = value` lines of `values` replaced, comments after the value kept. A key that is
    not there is an error: a demo that silently ran with production's pace would be testing the wrong thing."""

    for key, value in values.items():
        rendered = json.dumps(value) if not isinstance(value, bool) else str(value).lower()
        text, count = re.subn(rf"(?m)^({re.escape(key)}\s*=\s*)[^#\n]*?(\s*(?:#.*)?)$", lambda m: f"{m.group(1)}{rendered}{m.group(2)}",
                              text, count=1)
        if not count:
            raise KeyError(f"no top-level `{key} =` line to override")
    return text


PLANNED = re.compile(r"planned for \w{3} (\d\d)-(\d\d) (\d\d):(\d\d) CT")
MOVED = re.compile(r"moved to \w{3} (\d\d)-(\d\d) (\d\d):(\d\d) CT")


def slots_planned(output: str, year: int) -> list[dt.datetime]:
    """The send times (UTC) a sends run's log says it planned or moved, from its `planned for Tue 11-03 08:15 CT` lines."""

    out = []
    for pattern in (PLANNED, MOVED):
        for month, day, hour, minute in pattern.findall(output):
            out.append(dt.datetime(year, int(month), int(day), int(hour), int(minute), tzinfo=CENTRAL).astimezone(UTC))
    return sorted(set(out))


@dataclass
class Tick:
    """One run of the sends job at a simulated time."""

    at: dt.datetime
    why: str
    exit_code: int = 0
    output: str = ""


@dataclass
class Clock:
    """Steps the sends job through the scenario's days. The first tick is the day-0 planning run; after that, one tick a
    day at `daily` Central time (replies and bounces are read, nothing new is due) and one just after each send time
    the job has planned (a send goes at its slot, within `late_hours`, one per opportunity per run)."""

    day0: dt.date
    days: int = 21
    daily: dt.time = dt.time(12, 0)
    after_slot: dt.timedelta = dt.timedelta(minutes=1)
    slots: set[dt.datetime] = field(default_factory=set)
    now: dt.datetime | None = None

    def start(self, at: dt.datetime) -> dt.datetime:
        self.now = at
        return at

    def learn(self, planned: list[dt.datetime]) -> None:
        self.slots.update(planned)

    @property
    def end(self) -> dt.datetime:
        return dt.datetime.combine(self.day0 + dt.timedelta(days=self.days), self.daily, CENTRAL).astimezone(UTC)

    def next(self) -> Tick | None:
        """The next tick after `now`, or None once the last day's daily tick has run."""

        assert self.now is not None
        candidates = [(slot + self.after_slot, "just after a planned send") for slot in self.slots if slot + self.after_slot > self.now]
        day = self.now.astimezone(CENTRAL).date()
        for d in (day, day + dt.timedelta(days=1)):
            daily = dt.datetime.combine(d, self.daily, CENTRAL).astimezone(UTC)
            if daily > self.now:
                candidates.append((daily, "the day's read of replies and bounces"))
                break
        candidates = [c for c in candidates if c[0] <= self.end]
        if not candidates:
            return None
        at, why = min(candidates)
        self.now = at
        return Tick(at, why)


def day_number(day0: dt.date, moment: dt.datetime) -> int:
    return (moment.astimezone(CENTRAL).date() - day0).days
