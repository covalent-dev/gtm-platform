import subprocess
from pathlib import Path

import pytest

from gtm import metrics
from gtm.__main__ import main

FIX = Path(__file__).parent / "fixtures" / "metrics"
PSQL = (FIX / "psql.txt").read_text()


def _build(sql: str = PSQL) -> str:
    return metrics.build(FIX / "logs", sql, FIX / "evidence", "2026-01-05")


def test_query_is_one_read_only_transaction():
    metrics.check_read_only(metrics.QUERY)
    bad = [
        "BEGIN;\nselect 1;\nCOMMIT;",
        "BEGIN READ ONLY;\ndelete from sources;\nROLLBACK;",
        "BEGIN READ ONLY;\nselect 1;\nCOMMIT;\nROLLBACK;",
        "BEGIN READ ONLY;\nselect 1;\nSET TRANSACTION READ WRITE;\nROLLBACK;",
        "BEGIN READ ONLY;\n\\! echo hi\nselect 1;\nROLLBACK;",
        "BEGIN READ ONLY;\n\\o /tmp/x\nselect 1;\nROLLBACK;",
        "BEGIN READ ONLY;\nselect 1 into t;\nROLLBACK;",
        "BEGIN READ ONLY;\nselect nextval('s');\nROLLBACK;",
        "BEGIN READ ONLY;\nselect 1;\nVACUUM;\nROLLBACK;",
        "BEGIN READ ONLY;\nselect 1;\n",
        "BEGIN READ ONLY;\nselect 1 \\! id\n;\nROLLBACK;",
        "BEGIN READ ONLY;\nselect 1 \\gexec\n;\nROLLBACK;",
    ]
    for query in bad:
        with pytest.raises(ValueError):
            metrics.check_read_only(query)


def test_remote_session_is_read_only_and_stops_on_error(monkeypatch):
    seen = {}

    def fake(cmd, **kw):
        seen.update(cmd=cmd, input=kw["input"])
        return subprocess.CompletedProcess(cmd, 0, stdout=PSQL, stderr="")

    monkeypatch.setattr(subprocess, "run", fake)
    assert metrics.run_query("example-host") == PSQL
    assert seen["cmd"][:2] == ["ssh", "example-host"] and seen["input"] == metrics.QUERY
    assert "ON_ERROR_STOP=1" in seen["cmd"][2] and "default_transaction_read_only=on" in seen["cmd"][2]


def test_query_failure_raises_with_the_first_error_line(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        cmd, 3, stdout="", stderr="ERROR: relation x does not exist\nLINE 1: ...\n"))
    with pytest.raises(RuntimeError, match="exit 3.*relation x does not exist"):
        metrics.run_query("example-host")


def test_parse_psql_ignores_chatter_and_result_must_be_complete():
    rows = metrics.parse_psql(PSQL)
    assert rows["source_status"] == [["integrated", "8"], ["planned", "12"]]
    assert rows["run_status"][0] == ["failed", "4"]
    assert "BEGIN" not in rows and "ROLLBACK" not in rows and "Field separator is " not in rows
    metrics.check_result(rows)
    for tag in ("engagements", "end"):  # a failed or truncated run is refused
        broken = {k: v for k, v in rows.items() if k != tag}
        with pytest.raises(ValueError, match=tag):
            metrics.check_result(broken)
    with pytest.raises(ValueError, match="incomplete"):
        _build(PSQL.replace("end|1\n", ""))


def test_log_aggregates():
    nightly = metrics.nightly_stats(FIX / "logs" / "leadpipe-nightly")
    assert nightly["reports"] == 2 and nightly["collect_success"] == 1 and nightly["collect_failed"] == 1
    assert nightly["nights_without_report"] == 1  # 01-02 and 01-04 exist, 01-03 does not
    assert (nightly["records_emailed"], nightly["records_bounced"], nightly["classify_logs"]) == (8, 1, 1)
    history = metrics.history_stats(FIX / "logs" / "leadpipe-nightly" / "collection-history.csv")
    assert history["nights"] == 3 and history["source_failures"] == 3 and history["source_skipped"] == 1
    assert history["new_median"] == 20 and history["source_runs"] == 32
    assert history["source_succeeded"] == 28  # skipped runs are not successes
    sends = metrics.sends_stats(FIX / "logs" / "leadpipe-sends")
    assert (sends["first_sends"], sends["follow_up_sends"], sends["follow_ups_planned"]) == (2, 1, 1)
    assert sends["ssh_failures"] == 1


def test_missing_stats_line_is_an_error(tmp_path):
    (tmp_path / "2026-01-02.md").write_text("Collect: inactive, success, last exit\nno stats here\n")
    with pytest.raises(ValueError, match="Stats"):
        metrics.nightly_stats(tmp_path)


def test_blank_and_null_values_do_not_crash(tmp_path):
    (tmp_path / "h.csv").write_text("night,sources,succeeded,failed,skipped,relevant,new,opportunities,"
                                    "tier2,act\n2026-01-02,0,0,0,0,,,,,\n")
    assert metrics.history_stats(tmp_path / "h.csv")["source_runs"] == 0
    (tmp_path / "funnel").mkdir()
    (tmp_path / "funnel" / "classify-20260101T000000Z.json").write_text(
        '{"reports": [{"assessed": 1, "failed": null, "cost_usd": null}], "gates": null}')
    ev = metrics.evidence_stats(tmp_path)
    assert ev["assessed"] == 1 and ev["cost_usd"] == 0 and ev["gate"]["seen"] == 0


def test_evidence_skips_fixture_runs():
    ev = metrics.evidence_stats(FIX / "evidence")
    assert ev["classify_runs"] == 1 and ev["assessed"] == 10 and ev["gate"]["seen"] == 20
    assert ev["with_reports"] == 1 and ev["largest_gate"] == 20 and ev["first"] == "2026-01-01"
    assert ev["collection_summaries"] == 1


def test_rendered_numbers():
    text = _build()
    assert "Registry: 20 sources (8 integrated, 12 planned)" in text
    assert "4 failed, 10 skipped, 86 succeeded (86.0% of all runs succeeded" in text
    assert "Model calls: 140, of which 3 failed" in text
    assert "Judgments: 137, of which 80 current and 57 superseded" in text
    assert "Total model cost $4.00" in text
    assert "deepseek-flash 137, $4.00" in text
    assert ("tier 0 rejected 30; tier 1 classified 20; tier 1 review 10. "
            "Current assessments with no bucket: tier 0 30; tier 1 30.") in text
    assert "(3 nights, 2026-01-02 to 2026-01-04)" in text and "87.5% of 32 source runs succeeded" in text
    assert "3 failed, 1 skipped" in text
    assert "1 runs (1 with per-assessor reports, 0 gate-only); 10 assessed, 1 failed, $0.50" in text
    assert "saw 20 (largest single run 20;" in text
    assert "9 done, 1 failed; 7 accepted by the operator for drafting" in text
    assert "contracts): 10." in text
    assert "3 sends logged (2 first sends, 1 follow-ups), 1 follow-up plans logged" in text
    assert "8 opportunity records emailed" in text and "1 bounced (12.5% of records emailed)" in text
    assert "nights in that span without a report: 1" in text and "1 log lines report an ssh failure" in text
    assert "$0.00 means none was recorded" in text


def test_no_personal_data_in_output():
    text = _build()
    for leak in ("acme", "beta", "gamma", "pat", "kim", "@", "example", "sender", "http", "by hand"):
        assert leak not in text.lower()
    assert "positive" not in text and "mature" not in text  # reply and outcome counters are not read


def test_hostile_label_from_the_database_is_refused():
    for label in ("Acme Corp, Ltd", "box.example.com", "x@y.example", "a b"):
        with pytest.raises(ValueError):
            _build(PSQL.replace("deepseek-flash", label))
    assert metrics._label("gpt-4.1-mini") == "gpt-4.1-mini"


def test_assert_clean_refuses_leaks():
    for bad in ("mail pat@acme.example", "see https://x", "host 10.0.0.1", "box.example.com"):
        with pytest.raises(ValueError):
            metrics.assert_clean(bad)


def test_cli_writes_file(tmp_path):
    out = tmp_path / "m" / "x.md"
    code = main(["metrics", "--out", str(out), "--logs-dir", str(FIX / "logs"),
                 "--evidence-dir", str(FIX / "evidence"), "--sql-result", str(FIX / "psql.txt"),
                 "--date", "2026-01-05"])
    assert code == 0 and out.read_text().startswith("# Operating metrics, 2026-01-05")


def test_cli_does_not_default_to_any_host(tmp_path, monkeypatch):
    def boom(*a, **kw):
        raise AssertionError("must not reach for ssh")

    monkeypatch.setattr(subprocess, "run", boom)
    with pytest.raises(SystemExit) as stopped:
        main(["metrics", "--out", str(tmp_path / "x.md"), "--logs-dir", str(FIX / "logs")])
    assert stopped.value.code == 2
    assert not (tmp_path / "x.md").exists()


def test_only_neutral_bucket_outcomes_are_printed():
    with pytest.raises(ValueError, match="bucket outcome"):
        _build(PSQL.replace("bucket|1|review|10", "bucket|1|some_private_bucket|10"))


def test_ssh_host_cannot_be_an_option():
    for host in ("-oProxyCommand=x", " "):
        with pytest.raises(ValueError):
            metrics.run_query(host)
