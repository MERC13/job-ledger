"""The owner's marks on postings, the pages a prep packet should read, and printing a packet.

SPEC.md, A69 to A74, A92 and A97. They log in as the owner's role only.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from typing import Any

import psycopg

from job_ledger import stages
from job_ledger.cli.exits import EXIT_OK
from job_ledger.cli.shared import add_verbose, owner_connection, owner_posting, write_utf8
from job_ledger.errors import ConfigError
from job_ledger.owner import owner, packet_view
from job_ledger.prep.sources import MAX_SOURCES, check_source_url


def add_commands(commands: Any) -> None:
    posting = {"metavar": "ID", "help": "the posting's ID, system:board:posting"}
    where = f"(reads {owner.URL_NAME}; writes only the owner's statuses)"

    shortlist = commands.add_parser("shortlist", help=f"mark a posting shortlisted {where}")
    shortlist.add_argument("posting_id", **posting)
    add_verbose(shortlist)
    shortlist.set_defaults(run=_shortlist)

    applied = commands.add_parser("applied", help=f"mark a posting applied {where}")
    applied.add_argument("posting_id", **posting)
    applied.add_argument(
        "--on",
        metavar="YYYY-MM-DD",
        help="the day you applied (default: today on this computer); not a day still to come",
    )
    add_verbose(applied)
    applied.set_defaults(run=_applied)

    dismiss = commands.add_parser("dismiss", help=f"dismiss a posting, with a reason {where}")
    dismiss.add_argument("posting_id", **posting)
    dismiss.add_argument(
        "--reason",
        required=True,
        metavar="TEXT",
        help=f"why, in one line of at most {owner.MAX_REASON} characters",
    )
    add_verbose(dismiss)
    dismiss.set_defaults(run=_dismiss)

    unmark = commands.add_parser(
        "unmark", help=f"end a posting's status; its history stays {where}"
    )
    unmark.add_argument("posting_id", **posting)
    add_verbose(unmark)
    unmark.set_defaults(run=_unmark)

    listing = commands.add_parser(
        "marked",
        help=f"list the postings with a status, or one posting's history (reads {owner.URL_NAME}; "
        "writes nothing)",
    )
    listing.add_argument("posting_id", nargs="?", **posting)
    add_verbose(listing)
    listing.set_defaults(run=_marked)

    source = commands.add_parser(
        "add-source",
        help="add a public page, such as the company's About page, for a posting's prep packet "
        f"to read (reads {owner.URL_NAME}; writes only the owner's addresses; fetches nothing)",
    )
    source.add_argument("posting_id", **posting)
    source.add_argument("url", metavar="ADDRESS", help="the page's address, https only")
    add_verbose(source)
    source.set_defaults(run=_add_source)

    packet = commands.add_parser(
        "packet",
        help=f"print a posting's prep packet (reads {owner.URL_NAME}; writes nothing)",
    )
    packet.add_argument("posting_id", **posting)
    add_verbose(packet)
    packet.set_defaults(run=_show_packet)


# What each command records is checked before any connection.
def _shortlist(args: argparse.Namespace) -> int:
    return _mark(args, owner.Mark("shortlisted"))


def _applied(args: argparse.Namespace) -> int:
    return _mark(
        args, owner.Mark("applied", applied_on=owner.applied_on_from(args.on, owner.today()))
    )


def _dismiss(args: argparse.Namespace) -> int:
    return _mark(args, owner.Mark("dismissed", reason=owner.reason_from(args.reason)))


def _unmark(args: argparse.Namespace) -> int:
    return _mark(args, owner.Mark("cleared"))


def _mark(args: argparse.Namespace, mark: owner.Mark) -> int:
    with owner_posting(args.posting_id) as (conn, posting):
        return _record_mark(conn, posting, mark)


def _record_mark(conn: psycopg.Connection, posting: owner.Posting, mark: owner.Mark) -> int:
    current = owner.current_status(conn, posting.posting_id)
    if mark.status == "cleared" and (current is None or current.status == "cleared"):
        print(f"{owner.name_of(posting)}\nnothing to unmark: it has no status; nothing was written")
        return EXIT_OK
    if current is not None and current.same_as(mark):
        print(
            f"{owner.name_of(posting)}\nalready {owner.describe(current)}, since "
            f"{owner.when(current.recorded_at)}; nothing was written"
        )
        return EXIT_OK
    stored = owner.record(conn, posting.posting_id, mark)
    print(owner.name_of(posting))
    if mark.status == "cleared" and current is not None:
        print(f"unmarked (it was {owner.describe(current)}), at {owner.when(stored.recorded_at)}")
    else:
        print(f"{owner.describe(stored)}, recorded at {owner.when(stored.recorded_at)}")
    for warning in owner.warnings_for(posting, mark):
        print(f"warning: {warning}", file=sys.stderr)
    return EXIT_OK


def _marked(args: argparse.Namespace) -> int:
    if args.posting_id is None:
        with owner_connection() as conn:
            return _list_marked(conn)
    with owner_posting(args.posting_id) as (conn, posting):
        return _show_history(conn, posting)


def _list_marked(conn: psycopg.Connection) -> int:
    rows = owner.marked(conn)
    if not rows:
        print("nothing is marked")
        return EXIT_OK
    for row in rows:
        print(f"{owner.describe(row.status)} (since {owner.when(row.status.recorded_at)})")
        print(f"  {owner.name_of(row.posting)}")
    counts = Counter(row.status.status for row in rows)
    parts = [f"{counts[name]} {name}" for name in stages.MARKED_COUNTS]
    parts += [
        f"{counts[name]} {label}" for name, label in stages.STAGE_LABELS.items() if counts[name]
    ]
    print(f"{len(rows)} posting(s) marked: {', '.join(parts)}")
    return EXIT_OK


def _show_history(conn: psycopg.Connection, posting: owner.Posting) -> int:
    print(owner.name_of(posting))
    print(
        f"open: {'yes' if posting.is_open else 'no'}; current decision: {posting.outcome or 'none'}"
    )
    entries = owner.history(conn, posting.posting_id)
    if not entries:
        print("no status recorded")
    for entry in entries:
        print(f"  {owner.when(entry.recorded_at)}  {owner.describe(entry)}")
    return EXIT_OK


def _add_source(args: argparse.Namespace) -> int:
    address = check_source_url(args.url)
    with owner_posting(args.posting_id) as (conn, posting):
        return _store_source(conn, posting, address)


def _store_source(conn: psycopg.Connection, posting: owner.Posting, address: str) -> int:
    known = owner.sources_of(conn, posting.posting_id)
    if address in known:
        print(f"{owner.name_of(posting)}\nthis address is already added; nothing was written")
        return EXIT_OK
    if len(known) >= MAX_SOURCES:
        raise ConfigError(
            f"this posting has {len(known)} addresses already, the most a packet reads; "
            "nothing was written"
        )
    owner.add_source(conn, posting.posting_id, address)
    print(owner.name_of(posting))
    print(f"added {address} ({len(known) + 1} of at most {MAX_SOURCES} addresses)")
    if packet_view.request_for(conn, posting.posting_id) is None:
        print("warning: no packet is queued until you shortlist this posting", file=sys.stderr)
    return EXIT_OK


def _show_packet(args: argparse.Namespace) -> int:
    with owner_posting(args.posting_id) as (conn, posting):
        # Quotes hold any character, and Git Bash and its files are UTF-8.
        write_utf8(sys.stdout)
        sys.stdout.write(packet_view.render(posting, packet_view.load(conn, posting.posting_id)))
        return EXIT_OK
