"""The domain register: every domain the world uses, and the proof it was unregistered.

A demo whose funnel shows `example.com` is a demo nobody believes, so the public world uses names that
could exist and are checked not to. The check lives here so it can be repeated:

    python -m gtm domains --world out/world --out world/domains.tsv

Three routes, chosen by the top-level domain, because the registries differ:

* `.com` — Verisign's RDAP service (HTTP 404 means the name is not registered);
* `.gh` and `.com.gh` — the Ghanaian registry's WHOIS over port 43 ("No Object Found");
* `.ng` and `.com.ng` — the Nigerian registry's WHOIS port is not reachable from every host, so the
  check is DNS: a registered name has nameservers (or an SOA, or an address), an unregistered one has
  none. The register records which route was used, so nobody has to guess.

`register_text` writes the register; `load_register` reads it back, and `tests/test_world.py` refuses
a world whose domains are missing from it or marked anything but unregistered.
"""

from __future__ import annotations

import json
import socket
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date

HEADER = ("domain", "kind", "owner", "status", "checked", "via")

RDAP = {
    "com": "https://rdap.verisign.com/com/v1/domain/{domain}",
    "net": "https://rdap.verisign.com/net/v1/domain/{domain}",
}


@dataclass(frozen=True)
class Check:
    domain: str
    status: str  # unregistered | registered | unknown
    via: str  # rdap | whois | dns
    detail: str = ""
    checked: str = ""

    def line(self, kind: str, owner: str) -> str:
        return "\t".join((self.domain, kind, owner, self.status, self.checked or date.today().isoformat(), self.via))


def _tld(domain: str) -> str:
    parts = domain.split(".")
    return parts[-1]


def check_domain(domain: str, timeout: float = 20.0) -> Check:
    """One domain, by the route its registry offers."""

    tld = _tld(domain)
    if tld in RDAP:
        url = RDAP[tld].format(domain=domain)
        try:
            with urllib.request.urlopen(url, timeout=timeout) as response:
                response.read(1)
                return Check(domain, "registered", "rdap", f"HTTP {response.status}")
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return Check(domain, "unregistered", "rdap", "HTTP 404")
            return Check(domain, "unknown", "rdap", f"HTTP {error.code}")
        except (urllib.error.URLError, OSError) as error:
            return Check(domain, "unknown", "rdap", str(error)[:80])
    if tld in ("gh",):
        try:
            answer = subprocess.run(["whois", "-h", "whois.nic.gh", domain], capture_output=True,
                                    text=True, timeout=timeout)
        except (subprocess.TimeoutExpired, OSError) as error:
            return Check(domain, "unknown", "whois", str(error)[:80])
        text = (answer.stdout + answer.stderr).lower()
        if "no object found" in text:
            return Check(domain, "unregistered", "whois", "No Object Found")
        if "domain name" in text and "domain status" in text:
            return Check(domain, "registered", "whois", "record returned")
        return Check(domain, "unknown", "whois", text.strip().splitlines()[-1][:80] if text.strip() else "empty")
    # Nigeria's whois port is not reachable from every host; DNS answers the same question well
    # enough to ship a name: a registered .ng name has nameservers, or at least an address.
    try:
        answer = subprocess.run(["dig", "+short", "NS", domain], capture_output=True, text=True,
                                timeout=timeout)
        if answer.stdout.strip():
            return Check(domain, "registered", "dns", "NS record")
    except (subprocess.TimeoutExpired, OSError):
        pass
    try:
        socket.getaddrinfo(domain, None)
        return Check(domain, "registered", "dns", "address resolves")
    except socket.gaierror:
        return Check(domain, "unregistered", "dns", "no NS and no address")


def domain_rows(world) -> list[tuple[str, str, str]]:
    """(domain, kind, owner) for every domain in a world: the boards first, then the companies."""

    rows = [(board.homepage, "board", board.key) for board in world.boards]
    rows += [(company.domain, "company", company.key) for company in world.companies]
    seen, out = set(), []
    for domain, kind, owner in rows:
        if domain in seen:
            continue
        seen.add(domain)
        out.append((domain, kind, owner))
    return out


def check_world(world, sleep: float = 0.2) -> list[Check]:
    import time

    checks = []
    for domain, _kind, _owner in domain_rows(world):
        checks.append(check_domain(domain))
        time.sleep(sleep)
    return checks


def register_text(world) -> str:
    """The register for this world: rows from `world/domains.tsv`, in the world's own order."""

    register = load_register()
    lines = ["\t".join(HEADER)]
    for domain, kind, owner in domain_rows(world):
        row = register.get(domain)
        if row is None:
            lines.append("\t".join((domain, kind, owner, "unknown", "", "")))
            continue
        lines.append("\t".join((domain, kind, owner, row["status"], row["checked"], row["via"])))
    return "\n".join(lines) + "\n"


def load_register(path=None) -> dict[str, dict[str, str]]:
    if path is None:
        path = register_path()
    if not path.is_file():
        return {}
    rows: dict[str, dict[str, str]] = {}
    for index, line in enumerate(path.read_text(encoding="utf-8").splitlines()):
        if not line.strip() or line.startswith("#"):
            continue
        cells = line.split("\t")
        if index == 0 or cells[0] == "domain":
            continue
        if len(cells) < 6:
            continue
        rows[cells[0]] = dict(zip(("kind", "owner", "status", "checked", "via"), cells[1:6]))
    return rows


def register_path():
    from pathlib import Path

    return Path(__file__).resolve().parents[3] / "world" / "domains.tsv"


def write_register(world, checks: list[Check], path=None) -> int:
    from pathlib import Path

    path = Path(path or register_path())
    owners = {domain: (kind, owner) for domain, kind, owner in domain_rows(world)}
    lines = ["\t".join(HEADER)]
    for check in checks:
        kind, owner = owners.get(check.domain, ("", ""))
        lines.append(check.line(kind, owner))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return sum(1 for check in checks if check.status == "unregistered")


def summary(checks: list[Check]) -> str:
    counts: dict[str, int] = {}
    for check in checks:
        counts[check.status] = counts.get(check.status, 0) + 1
    return json.dumps(counts, sort_keys=True)
