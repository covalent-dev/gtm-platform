"""staging/vps/standup.sh: the dry run, and every refusal it makes before it would touch the VPS.

The script runs on the VPS as root. These tests run it with --dry-run against stand-ins for systemctl, docker, ss,
swapon and the rest (recording every call), a fixed clock and a fake /proc/meminfo, so they prove what it would
print and refuse without a VPS, and that a dry run never starts, stops or removes anything.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "staging" / "vps" / "standup.sh"
UTC = dt.timezone.utc
NOON = dt.datetime(2026, 11, 21, 12, 0, tzinfo=UTC)  # well clear of 04:11 UTC and the nightly window
PRODUCTION_PATHS = re.compile(r"(/etc/leadpipe|/opt/leadpipe|/etc/twenty-sync|/opt/twenty-sync|/var/lib/twenty-sync)(\s|/env|/$|$)")
STAGING_VARIABLES = (  # crm-ops nightly/profiles.py STAGING_VARIABLES
    "CRM_OPS_STAGING_ROOT", "CRM_OPS_STAGING_SSH_HOST", "CRM_OPS_STAGING_LEADPIPE_ROOT",
    "CRM_OPS_STAGING_LEADPIPE_ENV", "CRM_OPS_STAGING_SYNC_ROOT", "CRM_OPS_STAGING_LEADPIPE_URL",
    "CRM_OPS_STAGING_TWENTY_URL", "CRM_OPS_STAGING_NIGHTLY_TOML", "CRM_OPS_STAGING_SENDS_TOML",
    "CRM_OPS_STAGING_MX_FIXTURES",
)


def _bash() -> str | None:
    """The script needs bash 4+ and GNU date (the VPS and CI have them; a Mac's own bash 3.2 does not)."""
    for candidate in (os.environ.get("GTM_TEST_BASH"), shutil.which("bash")):
        if not candidate:
            continue
        probe = subprocess.run([candidate, "-c", 'echo "${BASH_VERSINFO[0]}"; date -d @0 +%s'],
                               capture_output=True, text=True)
        out = probe.stdout.split()
        if probe.returncode == 0 and len(out) == 2 and int(out[0]) >= 4:
            return candidate
    return None


BASH = _bash()
pytestmark = pytest.mark.skipif(BASH is None, reason="needs bash 4+ and GNU date")

STUBS = {
    "systemctl": r'''
case "$1" in
  cat|is-failed) [ "${STUB_NO_GTM_UNITS:-0}" = 1 ] && exit 1; exit 0 ;;
  is-active) [ "$3" = leadpipe-collect.service ] && [ "${STUB_COLLECT_ACTIVE:-0}" = 1 ] && exit 0
             [ "$3" = twenty-backup.service ] && [ "${STUB_BACKUP_ACTIVE:-0}" = 1 ] && exit 0
             exit 3 ;;
  show) case "$2" in
          twenty-backup.timer) case "$*" in *NextElapse*) echo "${STUB_BACKUP_NEXT:-}" ;; *LastTrigger*) echo "${STUB_BACKUP_LAST:-}" ;; esac ;;
          *) case "$*" in *NextElapse*) echo "${STUB_NEXT:-}" ;; *LastTrigger*) echo "${STUB_LAST:-}" ;; esac ;;
        esac ;;
  *) exit 0 ;;
esac''',
    "docker": r'''
case "$1" in
  compose) [ "$2" = version ] && { echo v2; exit 0; }
           for a in "$@"; do [ "$a" = config ] && exec cat "$STUB_COMPOSE_JSON"; done; exit 0 ;;
  ps) case "$*" in *publish=*) echo "${STUB_PS_PUBLISH:-}" ;;
                   *label=*) echo "${STUB_PS_OURS:-}" ;;
                   *"-a"*) echo "${STUB_PS_ALL:-}" ;;
                   *) echo "${STUB_PS:-}" ;; esac ;;
  network) case "$*" in *label=*) echo "${STUB_NETWORK_OURS:-}" ;; *) echo "${STUB_NETWORK_ALL:-}" ;; esac ;;
  volume) case "$*" in *label=*) echo "${STUB_VOLUME_OURS:-}" ;; *) echo "${STUB_VOLUME_ALL:-}" ;; esac ;;
  *) exit 0 ;;
esac''',
    "ss": r'''
p="${2##*:}"
for b in ${STUB_BUSY_PORTS:-}; do [ "$b" = "$p" ] && echo "LISTEN 0 4096 0.0.0.0:$p 0.0.0.0:*"; done
exit 0''',
    "df": 'echo "Filesystem 1048576-blocks Used Available Capacity Mounted on"; '
          'echo "/dev/sda1 197000 43000 ${STUB_DISK_MB:-151000} 23% /"',
    "swapon": 'echo "${STUB_SWAP:-}"',
    "openssl": 'echo stubsecretvalue',
    "curl": "exit 0",
    "rsync": "exit 0",
}


@pytest.fixture(scope="module")
def compose_json(tmp_path_factory) -> Path:
    """The resolved compose config: from GTM_TEST_COMPOSE_JSON, or from the real docker."""
    given = os.environ.get("GTM_TEST_COMPOSE_JSON")
    if given:
        return Path(given)
    if shutil.which("docker") is None:
        pytest.skip("docker is not installed")
    env = {**os.environ, "GTM_STAGING_TWENTY_DB_PASSWORD": "x", "GTM_STAGING_TWENTY_ENCRYPTION_KEY": "x",
           "GTM_STAGING_LEADPIPE_DB_PASSWORD": "x", "GTM_WORLD_DIR": "/opt/gtm-staging/world"}
    out = subprocess.run(["docker", "compose", "-f", str(ROOT / "staging" / "compose.yaml"), "--env-file",
                          "/dev/null", "config", "--format", "json"], capture_output=True, text=True, env=env)
    if out.returncode != 0:
        pytest.skip("docker compose is not available")
    path = tmp_path_factory.mktemp("compose") / "config.json"
    path.write_text(out.stdout)
    return path


@pytest.fixture
def sandbox(tmp_path, compose_json):
    """A copy of staging/ (so the script's own paths are throwaway), stubs on PATH, and a call log."""
    repo = tmp_path / "repo"
    shutil.copytree(ROOT / "staging", repo / "staging", ignore=shutil.ignore_patterns(".env"))
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls.log"
    log.write_text("")
    for name, body in STUBS.items():
        stub = bindir / name
        stub.write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\n{body}\n')
        stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal: 12247040 kB\nMemAvailable: 6370000 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n")
    return {"repo": repo, "bin": bindir, "log": log, "meminfo": meminfo, "tmp": tmp_path, "json": compose_json}


def timers(now: dt.datetime) -> dict[str, str]:
    """Production's two timers as systemd would show them at `now`: the collect at 04:11 UTC, the backup at 03:21."""
    out = {}
    for prefix, hour, minute in (("STUB_", 4, 11), ("STUB_BACKUP_", 3, 21)):
        last = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if last > now:
            last -= dt.timedelta(days=1)
        out[prefix + "LAST"], out[prefix + "NEXT"] = stamp(last), stamp(last + dt.timedelta(days=1))
    return out


def standup(box, *args, now=NOON, **env):
    full = {
        "PATH": f"{box['bin']}:{os.environ['PATH']}",
        "GTM_MEMINFO": str(box["meminfo"]),
        "GTM_STANDUP_NOW": str(int(now.timestamp())),
        "STUB_COMPOSE_JSON": str(box["json"]),
        **timers(now),
        "HOME": str(box["tmp"]),
        "GTM_STANDUP_SWAPFILE": str(box["tmp"] / "swapfile"),  # the runner may have a real /swapfile
    }
    full.update({k: str(v) for k, v in env.items() if v is not None})
    for name, value in env.items():
        if value is None:   # unset: systemd runs a unit without HOME
            full.pop(name, None)
    return subprocess.run([BASH, str(box["repo"] / "staging" / "vps" / "standup.sh"), "--dry-run", *args],
                          capture_output=True, text=True, env=full, timeout=60)


def stamp(when: dt.datetime) -> str:
    return when.strftime("%a %Y-%m-%d %H:%M:%S UTC")


def commands(result) -> list[str]:
    return [line for line in result.stdout.splitlines() if line.startswith("+ ")]


def test_dry_run_up_prints_the_whole_plan_and_changes_nothing(sandbox):
    result = standup(sandbox, "up")
    assert result.returncode == 0, result.stdout + result.stderr
    text = "\n".join(commands(result))
    swapfile = str(sandbox["tmp"] / "swapfile")
    assert f"fallocate -l 4G {swapfile}" in text
    assert f"mkswap {swapfile}" in text and f"swapon {swapfile}" in text and "/etc/fstab" in text
    assert "write /opt/gtm-staging/gtm-platform/staging/.env" not in text  # the copy's own path is printed instead
    assert re.search(r"write \S+/staging/\.env \(root, mode 600; names: GTM_STAGING_TWENTY_DB_PASSWORD", text)
    assert "write /etc/leadpipe-staging/env (root, mode 600" in text
    assert "write /etc/twenty-sync-staging/env (root, mode 600" in text
    assert "install -d -m 700 /etc/leadpipe-staging /etc/twenty-sync-staging" in text
    assert "gtm-staging.service" in text and "twenty-sync-staging.service" in text
    assert re.search(r"GTM_WORLD_DIR=/opt/gtm-staging/world docker compose -p gtm-staging -f \S+ --env-file \S+ up -d --wait", text)
    assert not PRODUCTION_PATHS.search(text), text
    assert "stubsecretvalue" not in result.stdout + result.stderr  # a secret never reaches the output
    # nothing mutating was called: the stubs saw only reads
    calls = sandbox["log"].read_text().splitlines()
    for call in calls:
        assert not re.match(r"docker (compose .*\b(up|down|stop|rm)\b|rm|stop|start|run|exec)\b", call), call
        assert not call.startswith(("systemctl start", "systemctl stop", "systemctl restart", "systemctl enable"))
        assert call in ("swapon --show --noheadings",) or not call.startswith("swapon") or "--show" in call


def test_an_existing_swap_is_left_alone(sandbox):
    result = standup(sandbox, "up", STUB_SWAP="/swapfile file 4G 0B -2")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "fallocate" not in result.stdout and "mkswap" not in result.stdout
    assert "swap is already active" in result.stdout


def test_refuses_while_production_collects(sandbox):
    result = standup(sandbox, "up", STUB_COLLECT_ACTIVE=1)
    assert result.returncode != 0
    assert "leadpipe-collect.service is running" in result.stderr
    assert "up -d --wait" not in result.stdout


def test_refuses_within_30_minutes_before_the_collect_timer(sandbox):
    soon = standup(sandbox, "preflight", STUB_NEXT=stamp(NOON + dt.timedelta(minutes=25)))
    assert soon.returncode != 0 and "collect timer fires in 25 min" in soon.stderr
    later = standup(sandbox, "preflight", STUB_NEXT=stamp(NOON + dt.timedelta(minutes=31)))
    assert later.returncode == 0, later.stdout + later.stderr


def test_refuses_within_30_minutes_after_the_collect_timer(sandbox):
    recent = standup(sandbox, "preflight", STUB_LAST=stamp(NOON - dt.timedelta(minutes=10)))
    assert recent.returncode != 0 and "fired 10 min ago" in recent.stderr


def test_refuses_inside_the_collect_window(sandbox):
    now = dt.datetime(2026, 11, 21, 4, 50, tzinfo=UTC)  # the collect fired 39 min ago, outside its 30-minute guard
    result = standup(sandbox, "preflight", now=now)
    assert result.returncode != 0 and "collect window 04:00-05:30 UTC" in result.stderr


def test_refuses_within_30_minutes_of_the_backup_timer(sandbox):
    soon = standup(sandbox, "preflight", STUB_BACKUP_NEXT=stamp(NOON + dt.timedelta(minutes=10)))
    assert soon.returncode != 0 and "backup timer fires in 10 min" in soon.stderr
    recent = standup(sandbox, "preflight", STUB_BACKUP_LAST=stamp(NOON - dt.timedelta(minutes=5)))
    assert recent.returncode != 0 and "backup timer fired 5 min ago" in recent.stderr


@pytest.mark.parametrize("now, refused", [
    (dt.datetime(2026, 11, 21, 6, 20, tzinfo=UTC), True),   # 00:20 CST: 25 min before the 00:45 CT nightly
    (dt.datetime(2026, 11, 21, 8, 30, tzinfo=UTC), True),   # 02:30 CST: the contact step
    (dt.datetime(2026, 11, 21, 9, 5, tzinfo=UTC), False),   # 03:05 CST
    (dt.datetime(2026, 7, 1, 5, 30, tzinfo=UTC), True),     # 00:30 CDT: the window follows Chicago's daylight time
    (dt.datetime(2026, 7, 1, 8, 30, tzinfo=UTC), False),    # 03:30 CDT
])
def test_refuses_inside_the_crm_ops_nightly_window_in_chicago_time(sandbox, now, refused):
    result = standup(sandbox, "preflight", now=now)
    assert (result.returncode != 0) is refused, result.stdout + result.stderr
    assert ("crm-ops nightly window" in result.stderr) is refused


def test_refuses_without_memory_headroom(sandbox):
    sandbox["meminfo"].write_text("MemTotal: 12247040 kB\nMemAvailable: 1153434 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n")
    result = standup(sandbox, "preflight")
    assert result.returncode != 0 and "only 1126 MiB of memory is available" in result.stderr


def test_unreadable_memory_is_not_a_pass(sandbox):
    sandbox["meminfo"].write_text("MemTotal: 12247040 kB\n")
    result = standup(sandbox, "preflight")
    assert "cannot read MemAvailable" in result.stderr  # a warning in a dry run, a refusal on the VPS
    assert "memory:" not in result.stdout


def test_refuses_without_disk(sandbox):
    result = standup(sandbox, "preflight", STUB_DISK_MB=14000)
    assert result.returncode != 0 and "only 14000 MiB free on /" in result.stderr


def test_refuses_a_port_that_is_not_staging_s(sandbox):
    busy = standup(sandbox, "preflight", STUB_BUSY_PORTS="3010 5434")
    assert busy.returncode != 0 and "port(s) 3010 5434 are in use" in busy.stderr
    ours = standup(sandbox, "preflight", STUB_BUSY_PORTS="3010", STUB_PS_PUBLISH="gtm-staging-twenty-server")
    assert ours.returncode == 0, ours.stdout + ours.stderr
    foreign = standup(sandbox, "preflight", STUB_BUSY_PORTS="3010",
                      STUB_PS_PUBLISH="gtm-staging-twenty-server\ntwenty-server-1")
    assert foreign.returncode != 0


def test_refuses_names_that_belong_to_someone_else(sandbox):
    for kind, var in (("network", "STUB_NETWORK_ALL"), ("volume", "STUB_VOLUME_ALL"), ("container", "STUB_PS_ALL")):
        result = standup(sandbox, "preflight", **{var: f"gtm-staging-{kind}"})
        assert result.returncode != 0, kind
        assert f"{kind} name(s) already taken" in result.stderr
    ok = standup(sandbox, "preflight", STUB_NETWORK_ALL="gtm-staging_default", STUB_NETWORK_OURS="gtm-staging_default")
    assert ok.returncode == 0, ok.stdout + ok.stderr


def test_a_compose_file_that_breaks_the_contract_is_refused(sandbox, tmp_path):
    cfg = json.loads(Path(sandbox["json"]).read_text())
    cfg["services"]["mailpit"]["ports"][0]["host_ip"] = "0.0.0.0"
    cfg["services"]["demo-board"].pop("mem_limit")
    cfg["services"]["twenty-db"]["pull_policy"] = "always"  # would move production's postgres:16 tag
    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps(cfg))
    result = standup(sandbox, "preflight", STUB_COMPOSE_JSON=broken)
    assert result.returncode != 0
    assert "not bound to 127.0.0.1" in result.stdout and "no memory limit" in result.stdout
    assert "twenty-db: pull_policy 'always'" in result.stdout


def test_the_script_s_ports_are_the_compose_files_plus_the_leadpipe_api(sandbox):
    cfg = json.loads(Path(sandbox["json"]).read_text())
    published = {int(p["published"]) for s in cfg["services"].values() for p in s.get("ports", [])}
    declared = re.search(r"^STAGING_PORTS=\(([\d ]+)\)", SCRIPT.read_text(), re.M)
    assert declared and {int(p) for p in declared.group(1).split()} == published | {8197}
    assert not ({3000, 5432, 8097} & published)


def test_stop_and_teardown_touch_only_staging(sandbox):
    (sandbox["repo"] / "staging" / ".env").write_text("GTM_STAGING_TWENTY_DB_PASSWORD=x\n")
    stop = standup(sandbox, "stop")
    assert stop.returncode == 0, stop.stdout + stop.stderr
    assert "compose -p gtm-staging" in " ".join(commands(stop)) and " stop" in " ".join(commands(stop))
    down = standup(sandbox, "teardown", "--volumes", "--purge", "--swap")
    assert down.returncode == 0, down.stdout + down.stderr
    text = "\n".join(commands(down))
    assert "down --remove-orphans --volumes" in text
    removed = re.findall(r"/bin/rm (?:-rf|-f) (?:-- )?(\S+)", text)
    assert set(removed) >= {"/opt/gtm-staging", "/opt/leadpipe-staging", "/opt/twenty-sync-staging",
                            "/etc/leadpipe-staging", "/etc/twenty-sync-staging", str(sandbox["tmp"] / "swapfile")}
    allowed = re.compile(r"^(/opt/(gtm-staging|leadpipe-staging|twenty-sync-staging)|/etc/(leadpipe-staging|twenty-sync-staging)"
                         r"|/var/lib/twenty-sync-staging|/etc/systemd/system/(leadpipe-staging-intel|gtm-staging|twenty-sync-staging)"
                         r"\.service|\S*/swapfile|\S+/\.state/staging/twenty-baseline\.dump)$")
    for path in removed:
        assert allowed.match(path), path
    assert not PRODUCTION_PATHS.search(text), text
    for forbidden in ("image rm", "system prune", "volume rm", "network rm", "rmi"):
        assert forbidden not in text


def test_a_plain_teardown_keeps_data_and_swap(sandbox):
    (sandbox["repo"] / "staging" / ".env").write_text("GTM_STAGING_TWENTY_DB_PASSWORD=x\n")
    result = standup(sandbox, "teardown")
    text = "\n".join(commands(result))
    assert "down --remove-orphans" in text and "--volumes" not in text and "rm" not in text.replace("remove-orphans", "")
    assert "swapfile kept" in result.stdout


def test_profile_has_every_variable_crm_ops_needs_and_no_production_value(sandbox):
    result = standup(sandbox, "profile")
    assert result.returncode == 0
    for name in STAGING_VARIABLES:
        assert name in result.stdout, name
    assert "CRM_OPS_STAGING_SSH_HOST=vps" in result.stdout
    assert "CRM_OPS_STAGING_LEADPIPE_ROOT=/opt/leadpipe-staging/app" in result.stdout
    assert "CRM_OPS_STAGING_SYNC_ROOT=/opt/twenty-sync-staging" in result.stdout
    assert ":8097" not in result.stdout and ":3000" not in result.stdout
    exported = [line for line in result.stdout.splitlines() if line.startswith("export ")]
    assert not PRODUCTION_PATHS.search("\n".join(exported))


def test_the_scripts_run_without_home_as_systemd_runs_them(sandbox):
    """COV-88: gtm-staging-start.service died at lib.sh with 'HOME: unbound variable' every run from 2026-11-26."""
    for command in ("profile", "stop", "retire-schedule"):
        result = standup(sandbox, command, HOME=None)
        assert "unbound variable" not in result.stderr, (command, result.stderr)
        assert result.returncode == 0, (command, result.stdout + result.stderr)


def test_retire_schedule_removes_only_the_two_staging_timers(sandbox):
    result = standup(sandbox, "retire-schedule")
    assert result.returncode == 0, result.stdout + result.stderr
    text = "\n".join(commands(result))
    assert "systemctl disable --now gtm-staging-start.timer" in text
    assert "systemctl disable --now gtm-staging-stop.timer" in text
    assert "systemctl daemon-reload" in text and "systemctl reset-failed gtm-staging-start.service" in text
    removed = re.findall(r"/bin/rm -f -- (\S+)", text)
    assert all(re.fullmatch(r"/etc/systemd/system/gtm-staging-(start|stop)\.(timer|service)", path) for path in removed)
    # staging itself is not stopped, and nothing of production's is named
    assert "compose" not in text and "gtm-staging.service" not in text and not PRODUCTION_PATHS.search(text)


def test_retire_schedule_is_a_no_op_when_the_units_are_gone(sandbox):
    result = standup(sandbox, "retire-schedule", STUB_NO_GTM_UNITS=1)
    assert result.returncode == 0, result.stdout + result.stderr
    assert commands(result) == [] and "already retired" in result.stdout


def test_install_never_creates_a_schedule(sandbox):
    assert "gtm-staging-start" not in (ROOT / "staging" / "vps" / "standup.sh").read_text().split("cmd_retire_schedule() {")[0].replace(
        "gtm-staging-start/stop", "")
    for unit in (ROOT / "staging" / "systemd").glob("*.in"):
        assert "OnCalendar" not in unit.read_text()


def test_an_unknown_command_prints_usage(sandbox):
    result = standup(sandbox, "frobnicate")
    assert result.returncode == 64 and "standup.sh [--dry-run] <command>" in result.stderr


def test_the_script_is_valid_shellcheck(sandbox):
    shellcheck = shutil.which("shellcheck")
    if shellcheck is None:
        pytest.skip("shellcheck is not installed")
    result = subprocess.run([shellcheck, "-x", "-P", "SCRIPTDIR", str(SCRIPT)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout
