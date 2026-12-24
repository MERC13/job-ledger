"""``discover``: the daily run, or a dry run that stores nothing."""

from __future__ import annotations

import argparse
import functools
import sys
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from job_ledger.boards import ADAPTERS
from job_ledger.boards.company_list import listed_keys, parse_list_text, read_list_text
from job_ledger.cli import wiring
from job_ledger.cli.exits import EXIT_RUN_FAILED, EXIT_USAGE
from job_ledger.cli.shared import (
    add_verbose,
    check_output,
    code_version,
    read_database_url,
    read_user_agent,
    refuse_waiting_migrations,
    write_reports,
)
from job_ledger.cli.steps import Steps, prepare
from job_ledger.discovery.discovery import READ_FLOOR, run_discovery
from job_ledger.errors import ConfigError
from job_ledger.models import BoardConfig, BoardRecord
from job_ledger.report import report
from job_ledger.report.boards import board_line
from job_ledger.storage.store import PgStore
from job_ledger.web.http import Limits, request_cap_for
from job_ledger.web.robots import product_token


def add_commands(commands: Any) -> None:
    discover = commands.add_parser(
        "discover", help="read every board in a company list and report coverage"
    )
    discover.add_argument(
        "--companies", required=True, metavar="PATH", help="the company list (TOML)"
    )
    discover.add_argument(
        "--dry-run",
        action="store_true",
        help="read the boards and report, without a database: nothing is stored",
    )
    discover.add_argument(
        "--show-names",
        action="store_true",
        help="show company names and board tokens in output (off by default: the real list is private)",
    )
    discover.add_argument("--report-json", metavar="PATH", help="write the report as JSON")
    discover.add_argument(
        "--summary-file", metavar="PATH", help="append the report as Markdown, for a job summary"
    )
    discover.add_argument(
        "--triggered-by",
        default="manual",
        metavar="NAME",
        help="what started the run (default: manual)",
    )
    discover.add_argument(
        "--max-unread-share",
        type=float,
        default=0.2,
        metavar="SHARE",
        help="exit with an error when more than this share of boards could not be read (default: 0.2)",
    )
    discover.add_argument(
        "--decide",
        action="store_true",
        help="decide the open postings after the boards are read: the free rules, then Claude "
        "within the spending limits (needs a database)",
    )
    discover.add_argument(
        "--prep",
        action="store_true",
        help="before that, make a prep packet for each posting shortlisted since the last one, "
        "within PREP_RUN_CAP_USD (needs --decide)",
    )
    discover.add_argument(
        "--draft",
        action="store_true",
        help="also draft each application the owner asked for since the last run, within "
        "APPLY_RUN_CAP_USD (needs --decide); nothing is ever submitted",
    )
    discover.add_argument(
        "--rate",
        action="store_true",
        help="after the decisions, have Claude estimate the experience and the chance of an "
        "interview for each open match, within RATE_RUN_CAP_USD (needs --decide)",
    )
    discover.add_argument(
        "--miss-rate",
        action="store_true",
        help="first compare the boards with the public list at SECOND_SOURCE_URL and estimate "
        "what discovery misses (needs --decide)",
    )
    discover.add_argument(
        "--rough",
        action="store_true",
        help="last, have Claude estimate the same for each job of the public list from its company "
        "and title, within ROUGH_RUN_CAP_USD (needs --decide and --miss-rate)",
    )
    add_verbose(discover)
    discover.set_defaults(run=_discover)


def _discover(args: argparse.Namespace) -> int:
    if not 0 <= args.max_unread_share <= 1:
        raise ConfigError("--max-unread-share must be between 0 and 1")
    if args.decide and args.dry_run:
        raise ConfigError("--decide stores its decisions, so it cannot be used with --dry-run")
    if args.prep and not args.decide:
        raise ConfigError("--prep uses the settings of --decide, so give both")
    if args.draft and not args.decide:
        raise ConfigError("--draft uses the settings of --decide, so give both")
    if args.rate and not args.decide:
        raise ConfigError("--rate uses the settings of --decide, so give both")
    if args.miss_rate and not args.decide:
        raise ConfigError("--miss-rate uses the settings of --decide, so give both")
    if args.rough and not args.decide:
        raise ConfigError("--rough uses the settings of --decide, so give both")
    if args.rough and not args.miss_rate:
        raise ConfigError("--rough scores the jobs that --miss-rate stores, so give both")
    companies = read_list_text(args.companies)
    boards = parse_list_text(companies)
    user_agent = read_user_agent()
    check_output(args.report_json, "--report-json")
    check_output(args.summary_file, "--summary-file")
    steps = prepare(args, user_agent)
    if args.dry_run:
        return _run(args, companies, boards, steps, None)
    with wiring.connect(read_database_url()) as conn:
        refuse_waiting_migrations(conn)
        return _run(args, companies, boards, steps, wiring.PgStore(conn))


def _run(
    args: argparse.Namespace,
    companies: str,
    boards: Sequence[BoardConfig],
    steps: Steps,
    store: PgStore | None,
) -> int:
    """Read the boards, run the steps that follow them, and write the report."""
    after_boards = sweep = None
    total = len(boards)
    if store is not None and steps.settings is not None:
        after_boards = functools.partial(steps.run_all, store)
        sweep = steps.revealed_boards(store, listed_keys(companies))
        if sweep is not None:
            total += len(sweep.boards)
    position = 0

    def progress(record: BoardRecord) -> None:
        nonlocal position
        position += 1
        line = board_line(record, position, total, show_names=args.show_names)
        print(line, file=sys.stderr, flush=True)

    limits = _limits([*boards, *(sweep.boards if sweep is not None else ())])
    with wiring.PoliteClient(user_agent=steps.user_agent, limits=limits) as client:
        result = run_discovery(
            boards,
            client=client,
            store=store,
            now=lambda: datetime.now(UTC),
            triggered_by=args.triggered_by,
            code_version=code_version(),
            request_cap=request_cap_for(total),
            on_record=progress,
            read_floor=READ_FLOOR,
            robots_agent=product_token(steps.user_agent),
            before_finish=after_boards,
            sweep=sweep,
        )
    shown = {"show_names": args.show_names, **steps.for_report()}
    sys.stdout.write(report.to_text(result, **shown))
    if not write_reports(
        args,
        lambda: report.to_dict(result, **shown),
        lambda: report.to_markdown(result, **shown),
    ):
        return EXIT_USAGE
    if not result.succeeded(args.max_unread_share):
        return EXIT_RUN_FAILED
    return steps.exit_code()


def _limits(boards: Sequence[BoardConfig]) -> Limits:
    """The run's request limits: in all, and for the host with the most boards."""
    hosts = Counter(
        ADAPTERS[board.ats].api_host(board) for board in boards if board.ats in ADAPTERS
    )
    busiest = max(hosts.values(), default=0)
    return Limits(
        max_requests=request_cap_for(len(boards)),
        max_requests_per_host=max(Limits.max_requests_per_host, request_cap_for(busiest)),
    )
