"""The owner's hand labels: drawing a sample, asking for each label, and the figures.

SPEC.md, 6.3 and A108 to A111.
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

import psycopg

from job_ledger.cli.exits import EXIT_OK
from job_ledger.cli.shared import add_verbose, owner_connection, write_utf8
from job_ledger.errors import ConfigError
from job_ledger.owner import labels, owner


def add_commands(commands: Any) -> None:
    sample = commands.add_parser(
        "label-sample",
        help="draw about 100 decided postings at random for you to label by hand "
        f"(reads {owner.URL_NAME}; writes only the sample)",
    )
    sample.add_argument(
        "--anyway",
        action="store_true",
        help="draw even if there are few matches yet, or if the last sample has labels",
    )
    add_verbose(sample)
    sample.set_defaults(run=_draw)

    label = commands.add_parser(
        "label",
        help="show the sample's postings one at a time, with the decision hidden, and save your "
        f"yes or no (reads {owner.URL_NAME}; writes only your labels)",
    )
    add_verbose(label)
    label.set_defaults(run=_label)

    accuracy = commands.add_parser(
        "accuracy",
        help="print how good the matching is by your labels, once all are in "
        f"(reads {owner.URL_NAME}; writes nothing)",
    )
    add_verbose(accuracy)
    accuracy.set_defaults(run=_accuracy)


def _draw(args: argparse.Namespace) -> int:
    write_utf8(sys.stdout)
    with owner_connection() as conn:
        drawn = labels.draw_set(conn, anyway=args.anyway)
        print(
            f"sample {drawn.label_set_id}: {drawn.items} postings drawn from {drawn.matches} "
            f"matches, {drawn.model_rejects} rejected by the model and {drawn.rule_rejects} "
            f"rejected by rules; not decided, so in no group: {drawn.not_decided}"
        )
        print("Now run label. You can stop at any time and go on later.")
    return EXIT_OK


def _newest(conn: psycopg.Connection) -> labels.LabelSet:
    current = labels.newest_set(conn)
    if current is None:
        raise ConfigError("no sample is drawn yet: run label-sample first")
    return current


def _accuracy(args: argparse.Namespace) -> int:
    # Postings hold any character, and Git Bash is UTF-8.
    write_utf8(sys.stdout)
    with owner_connection() as conn:
        current = _newest(conn)
        if not current.is_finished:
            print(
                f"{current.labeled} of {current.items} postings are labeled. The figures wait "
                "for the rest, so that they cannot steer a label."
            )
            return EXIT_OK
        found = labels.labeled_of(conn, current)
        sys.stdout.write(labels.report(current, found, current=labels.is_current(conn, current)))
    return EXIT_OK


def _label(args: argparse.Namespace) -> int:
    # Postings hold any character, and Git Bash is UTF-8.
    write_utf8(sys.stdout)
    with owner_connection() as conn:
        current = _newest(conn)
        if current.is_finished:
            print(f"all {current.items} postings are labeled: run accuracy")
            return EXIT_OK
        items = labels.items_of(conn, current)

    # The connection is closed while the owner reads, which can take an hour;
    # each answer opens one of its own.
    def store(item: labels.Item) -> None:
        with owner_connection() as conn:
            labels.save(conn, item)

    def read() -> str:
        try:
            return sys.stdin.readline()
        except KeyboardInterrupt:
            # Ctrl-C stops like q: every answer so far is saved.
            return ""

    print(labels.RUBRIC)
    missing = labels.ask(items, store=store, read=read, write=lambda text: print(text, flush=True))
    if missing:
        print(f"{missing} of {current.items} still to label: run label again to go on.")
    else:
        print(f"All {current.items} postings are labeled: run accuracy.")
    return EXIT_OK
