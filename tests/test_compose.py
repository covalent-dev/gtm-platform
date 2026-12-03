"""Every staging service keeps the isolation rules: a gtm-staging- name, loopback ports, a memory limit."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "staging" / "compose.yaml"
PRODUCTION_PORTS = {3000, 5432, 8097}
#: Stand-ins for staging/.env, which only bootstrap.sh writes; `config` refuses to run without them.
DUMMY_SECRETS = {
    "GTM_STAGING_TWENTY_DB_PASSWORD": "test",
    "GTM_STAGING_TWENTY_ENCRYPTION_KEY": "test",
    "GTM_STAGING_LEADPIPE_DB_PASSWORD": "test",
}
WORLD = ROOT / "out" / "world"  # GTM_WORLD_DIR's default; the test runs with the variable unset  # production Twenty, Postgres and LeadPipe on the VPS


@pytest.fixture(scope="module")
def config() -> dict:
    if shutil.which("docker") is None:
        pytest.skip("docker is not installed")
    probe = subprocess.run(["docker", "compose", "version"], capture_output=True, text=True)
    if probe.returncode != 0:
        pytest.skip("docker compose is not available")
    env = {k: v for k, v in os.environ.items() if k != "GTM_WORLD_DIR"}
    env.update(DUMMY_SECRETS)
    out = subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE), "--env-file", "/dev/null", "config", "--format", "json"],
        capture_output=True, text=True, check=True, env=env,
    )
    return json.loads(out.stdout)


def test_the_project_is_gtm_staging(config):
    assert config["name"] == "gtm-staging"


def test_every_service_is_isolated(config):
    assert config["services"], "no services defined"
    for name, service in config["services"].items():
        assert service.get("container_name", "").startswith("gtm-staging-"), name
        assert int(service.get("mem_limit") or 0) > 0, f"{name} has no memory limit"
        for port in service.get("ports", []):
            assert port.get("host_ip") == "127.0.0.1", f"{name} publishes {port} beyond loopback"
            assert int(port["published"]) not in PRODUCTION_PORTS, f"{name} takes a production port"
        assert service.get("network_mode") not in ("host",), f"{name} shares the host network"
        assert not service.get("privileged"), f"{name} is privileged"
        for volume in service.get("volumes", []):
            if volume.get("type") == "volume":
                real = config.get("volumes", {}).get(volume["source"], {}).get("name", volume["source"])
                assert real.startswith("gtm-staging-"), f"{name} uses volume {real}"
            elif volume.get("type") == "bind":
                source = Path(volume["source"]).resolve()
                assert source.is_relative_to(ROOT) or source.is_relative_to(WORLD), (
                    f"{name} binds {source}, outside the repo and the world"
                )
                assert volume.get("bind", {}).get("create_host_path") is not True, f"{name}: {source} may be created"


def test_the_board_serves_the_world_read_only_on_8090(config):
    board = config["services"]["demo-board"]
    assert [(p["host_ip"], str(p["published"]), p["target"]) for p in board["ports"]] == [
        ("127.0.0.1", "8090", 8090)
    ]
    site = next(v for v in board["volumes"] if v["target"] == "/usr/share/nginx/html")
    assert site["read_only"] is True and site["source"].endswith("/site")
    assert board["read_only"] is True


def test_the_plan_s_ports(config):
    published = sorted(
        (name, int(p["published"]), p["target"])
        for name, service in config["services"].items()
        for p in service.get("ports", [])
    )
    assert published == [
        ("demo-board", 8090, 8090),
        ("grafana", 3110, 3000),
        ("leadpipe-db", 5434, 5432),
        ("mailpit", 1025, 1025),
        ("mailpit", 8025, 8025),
        ("prometheus", 9190, 9090),
        ("pushgateway", 9191, 9091),
        ("twenty-server", 3010, 3000),
    ]


def test_observability_is_staging_s_own_and_small(config):
    """COV-87: Pushgateway, Prometheus and Grafana join the project with their own names and limits, on tags the host already runs
    (but the Pushgateway), and add 448 MiB of limit to the stack, a quarter of Twenty's own."""

    services = config["services"]
    added = {n: int(services[n]["mem_limit"]) // 2**20 for n in ("pushgateway", "prometheus", "grafana")}
    assert added == {"pushgateway": 32, "prometheus": 160, "grafana": 256}
    assert {n: services[n]["container_name"] for n in added} == {n: f"gtm-staging-{n}" for n in added}
    assert services["grafana"]["image"] == "grafana/grafana:11.6.16" and services["prometheus"]["image"] == "prom/prometheus:v2.55.1"
    env = services["grafana"]["environment"]
    assert env["GF_SECURITY_DISABLE_INITIAL_ADMIN_CREATION"] == "true"  # no login, so no password to keep or leak
    assert env["GF_AUTH_ANONYMOUS_ORG_ROLE"] == "Viewer"
    assert not any("PASSWORD" in k or "SECRET" in k or "KEY" in k for k in env)
    for name in added:  # the configuration is mounted read-only from this repo
        for volume in services[name].get("volumes", []):
            if volume["type"] == "bind":
                assert volume["read_only"] is True and Path(volume["source"]).resolve().is_relative_to(ROOT / "staging" / "observability")


def test_the_twenty_version_is_productions_and_its_database_is_staging_only(config):
    services = config["services"]
    assert services["twenty-server"]["image"] == services["twenty-worker"]["image"] == "twentycrm/twenty:v2.46.0"
    assert services["twenty-db"]["environment"]["POSTGRES_DB"] == "twenty_staging"
    # LeadPipe refuses a demo registry unless the database name says staging (COV-22)
    assert "staging" in services["leadpipe-db"]["environment"]["POSTGRES_DB"]


def test_every_named_volume_is_staging_s(config):
    assert config["volumes"]
    assert all(v["name"].startswith("gtm-staging-") for v in config["volumes"].values())


def test_the_stack_will_not_start_without_bootstrap_secrets():
    if shutil.which("docker") is None:
        pytest.skip("docker is not installed")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GTM_STAGING_")}
    # --env-file /dev/null: a bootstrapped checkout has staging/.env, which compose would read on its own
    out = subprocess.run(["docker", "compose", "-f", str(COMPOSE), "--env-file", "/dev/null", "config", "--quiet"],
                         capture_output=True, text=True, env=env)
    assert out.returncode != 0 and "bootstrap.sh" in out.stderr


def test_the_scripts_parse_and_guard():
    scripts = sorted((ROOT / "staging" / "bin").glob("*.sh"))
    assert [s.name for s in scripts] == ["bootstrap.sh", "lib.sh", "reset.sh", "teardown.sh"]
    for script in scripts:
        subprocess.run(["bash", "-n", str(script)], check=True)
        if script.name != "lib.sh":
            text = script.read_text(encoding="utf-8")
            assert "\nguard\n" in text, f"{script.name} does not run the guard"


@pytest.mark.parametrize("variable", ["GTM_LEADPIPE_DIR", "GTM_CRM_OPS_DIR", "GTM_WORLD_DIR"])
@pytest.mark.parametrize("path", ["/opt/leadpipe/app", "/etc/twenty-sync", "~/covalent-dev/crm-ops",
                                  "~/covalent-dev/job-search-automation-agent/src"])
def test_the_guard_refuses_production_paths(tmp_path, variable, path):
    if shutil.which("docker") is None:
        pytest.skip("docker is not installed")
    path = os.path.expanduser(path)
    env = {**os.environ, **DUMMY_SECRETS, variable: path}
    script = f". {ROOT / 'staging/bin/lib.sh'}; ENV_FILE=/dev/null; guard"
    out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env)
    assert out.returncode != 0 and "production's" in out.stderr, out.stderr


def test_the_units_name_the_staging_project_and_nothing_of_production():
    for unit in (ROOT / "staging" / "systemd").glob("*.in"):
        text = unit.read_text(encoding="utf-8")
        for production in ("/etc/twenty-sync/env", "/etc/leadpipe/env", "/opt/leadpipe", " -p twenty", " -p deploy"):
            assert production not in text, f"{unit.name} names {production}"
        assert "\n[Install]" not in text and "\n[Timer]" not in text, f"{unit.name} would start on its own"
    stack = (ROOT / "staging" / "systemd" / "gtm-staging.service.in").read_text(encoding="utf-8")
    assert stack.count("-p gtm-staging") == 2 and "leadpipe-collect.service" in stack


def test_the_public_status_page_caps_queries_and_comes_back(config) -> None:  # COV-114 review
    services = config["services"]
    assert "--query.max-samples=1000000" in services["prometheus"]["command"]
    assert "--query.timeout=15s" in services["prometheus"]["command"]
    assert services["prometheus"]["restart"] == services["grafana"]["restart"] == "unless-stopped"
    assert services["grafana"]["environment"]["GF_SNAPSHOTS_ENABLED"] == "false"
    assert services["grafana"]["environment"]["GF_AUTH_ANONYMOUS_ORG_ROLE"] == "Viewer"


def test_the_public_demo_is_read_only_and_hides_what_is_not_synthetic() -> None:  # COV-114
    site = (ROOT / "staging/vps/nginx/staging.covalent-ai.dev").read_text()
    conf = (ROOT / "staging/vps/nginx/gtm-demo-public.conf").read_text()
    assert "auth_basic " not in site and "if ($gtm_demo_refuse) { return 403" in site
    assert '~^(GET|HEAD):                0;' in conf and '"POST:/status/api/ds/query"  0;' in conf
    for path in ("/intel/api/pipeline/documents", "/intel/docs", "/intel/redoc", "/intel/openapi.json", "/status/api/datasources/"):
        assert f"{path} {{ return 404" in site, path
    crm = (ROOT / "staging/vps/nginx/crm-staging.covalent-ai.dev").read_text()
    assert "auth_basic_user_file /etc/nginx/.htpasswd-staging;" in crm
