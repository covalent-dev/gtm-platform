"""`python -m gtm world --out DIR` writes the synthetic world; `domains` checks and records the domain register; `board-check` checks the served demo board; `metrics` writes aggregated operating metrics."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .board import check as check_board
from .world import DEFAULT_DAY0, DEFAULT_ORIGIN, DEFAULT_SEED, build_world, emit_world
from .world.domains import check_world, register_path, summary, write_register


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gtm", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    world = commands.add_parser("world", help="generate the synthetic world")
    world.add_argument("--out", required=True, type=Path, help="directory to write into")
    world.add_argument("--seed", type=int, default=DEFAULT_SEED)
    world.add_argument("--day0", default=DEFAULT_DAY0, help="first day of the scenario, YYYY-MM-DD")
    world.add_argument("--origin", default=DEFAULT_ORIGIN, help="where the demo board is served")
    world.add_argument("--fallback-example", action="store_true",
                       help="put every domain back on .example and every phone in a fictional range")
    domains = commands.add_parser("domains", help="check every domain in a world is unregistered and record it")
    domains.add_argument("--out", type=Path, default=register_path(), help="the register to write")
    domains.add_argument("--seed", type=int, default=DEFAULT_SEED)
    domains.add_argument("--sleep", type=float, default=0.2, help="seconds between lookups")
    domains.add_argument("--dry-run", action="store_true", help="check but write nothing")
    board = commands.add_parser("board-check", help="check the served demo board against its world")
    board.add_argument("--world", required=True, type=Path, help="the world directory the board serves")
    board.add_argument("--origin", help="where the board answers (default: the world's own origin)")
    demo = commands.add_parser("demo", help="run the storyline on the staging stack and assert every checkpoint")
    demo.add_argument("--world", type=Path, default=Path("out/world"), help="the world the board serves")
    demo.add_argument("--leadpipe-dir", required=True, type=Path, help="a LeadPipe worktree with a .venv")
    demo.add_argument("--crm-ops-dir", type=Path, default=None, help="a crm-ops worktree or clone at origin/main (never the "
                      "live checkout); without it the local handoff, and with --vps the nightly and sends, are reported as not run")
    demo.add_argument("--out", type=Path, default=Path("out/demo"), help="where the report folder goes")
    demo.add_argument("--vps", metavar="SSH_HOST", default=None,
                      help="run every step against the staging stack on this ssh host (the VPS, docs/vps-staging.md) "
                           "instead of the local one; this is what enables the nightly and sends steps")
    demo.add_argument("--state-dir", type=Path, default=os.environ.get("GTM_STATE_DIR") and Path(os.environ["GTM_STATE_DIR"]),
                      help="local stack: the folder holding twenty-baseline.dump (default .state/staging in this checkout)")
    demo.add_argument("--docker-context", default=os.environ.get("GTM_DOCKER_CONTEXT"))
    demo.add_argument("--only", default=None, metavar="STEP[,STEP]",
                      help="run just these steps (comma separated), against the state the stack is in; `--only observe` asserts "
                           "the dashboard and alerts of the last run again without resetting anything")
    metrics = commands.add_parser("metrics", help="write aggregated, read-only operating metrics")
    metrics.add_argument("--out", required=True, type=Path, help="markdown file to write")
    metrics.add_argument("--logs-dir", type=Path, default=Path.home() / "Library" / "Logs",
                         help="holds leadpipe-nightly/ and leadpipe-sends/")
    metrics.add_argument("--evidence-dir", type=Path, default=None,
                         help="a LeadPipe evidence/ directory (export it; never point at a live checkout)")
    metrics.add_argument("--sql-result", type=Path, default=None,
                         help="saved psql output of the metrics query instead of running it")
    metrics.add_argument("--ssh-host", default=None,
                         help="ssh alias of the database host: runs the read-only query there (opt-in; "
                              "give this or --sql-result)")
    metrics.add_argument("--date", default=None, help="date to print (default: today)")
    args = parser.parse_args(argv)

    if args.command == "domains":
        built = build_world(args.seed)
        checks = check_world(built, sleep=args.sleep)
        for check in checks:
            if check.status != "unregistered":
                print(f"  {check.status:13} {check.domain}  ({check.via}: {check.detail})")
        if not args.dry_run:
            written = write_register(built, checks, args.out)
            print(f"gtm domains: wrote {args.out} ({written} unregistered of {len(checks)})")
        print(f"gtm domains: {len(checks)} domains, {summary(checks)}")
        return 0 if all(check.status == "unregistered" for check in checks) else 1

    if args.command == "metrics":
        from . import metrics as m

        if not args.sql_result and not args.ssh_host:
            parser.error("metrics needs --sql-result (saved output) or --ssh-host (run the read-only "
                         "query over ssh); it does not default to any host")
        sql_text = args.sql_result.read_text() if args.sql_result else m.run_query(args.ssh_host)
        text = m.build(args.logs_dir, sql_text, args.evidence_dir, args.date or m.default_today())
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text)
        print(f"gtm metrics: wrote {args.out}")
        return 0

    if args.command == "demo":
        from .demo import Runner

        from .vps import Vps

        try:
            runner = Runner(args.world, args.leadpipe_dir, args.out, args.docker_context, crm_ops_dir=args.crm_ops_dir,
                            vps=Vps(ssh=args.vps) if args.vps else None, state_dir=args.state_dir,
                            steps=tuple(args.only.split(",")) if args.only else None)
        except ValueError as error:
            parser.error(str(error))
        report = runner.run()
        for c in report.checkpoints:
            print(f"  {c.status.upper():8} {c.step:9} {c.name}" + (f"  ({c.detail})" if c.detail else ""))
        print(f"gtm demo: report in {runner.out / 'report.md'}")
        return report.exit_code

    if args.command == "board-check":
        report = check_board(args.world, args.origin)
        for problem in report.problems:
            print(f"  {problem}")
        print(
            f"gtm board-check: {report.fetched} pages, {report.feed_items} feed items, "
            f"{report.postings} JSON-LD postings, {len(report.problems)} problems"
        )
        return 0 if report.ok else 1

    manifest = emit_world(build_world(args.seed, args.day0, args.origin, args.fallback_example), args.out)
    print(
        f"gtm world: seed {manifest['seed']}, day 0 {manifest['day0']}: {manifest['companies']} companies, "
        f"{manifest['postings']} postings ({manifest['listings']} board listings) on {manifest['boards']} boards, "
        f"{manifest['kept']} kept, {manifest['sends']} sends, {manifest['runs']} runs; "
        f"{len(manifest['files'])} files in {args.out}; world {manifest['world_sha256'][:12]}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
