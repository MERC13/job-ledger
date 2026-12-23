"""The two commands that prepare what the daily run reads: the company list and the profile."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from job_ledger.boards.company_list import parse_list_text, read_list_text
from job_ledger.boards.links import board_from_link, entry_text
from job_ledger.cli.exits import EXIT_OK, EXIT_USAGE
from job_ledger.cli.shared import add_verbose, append, check_output, write_output
from job_ledger.errors import ConfigError
from job_ledger.matching.preferences import preferences_fingerprint, read_preferences
from job_ledger.matching.profile import (
    build_profile,
    contact_details_in,
    load_resume,
    profile_fingerprint,
    upload_command,
)
from job_ledger.matching.rules import rule_status
from job_ledger.owner import tailor


def add_commands(commands: Any) -> None:
    add_board = commands.add_parser(
        "add-board",
        help="turn a job-board or job-posting link into a company-list entry (nothing is requested)",
    )
    add_board.add_argument("link", help="the address of a company's job board or of one posting")
    add_board.add_argument(
        "--company",
        metavar="NAME",
        help="your name for the company (default: the board's name in the link)",
    )
    add_board.add_argument(
        "--to",
        metavar="PATH",
        help="append the entry to this company list, after checking that it is not there already",
    )
    add_verbose(add_board)

    add_board.set_defaults(run=_add_board)

    build = commands.add_parser(
        "build-profile",
        help="build the profile text for matching from the resume, on this computer "
        "(nothing is sent)",
    )
    build.add_argument(
        "--resume",
        default="profile/resume.yaml",
        metavar="PATH",
        help="the resume in RenderCV's format (default: profile/resume.yaml)",
    )
    build.add_argument(
        "--preferences",
        default="profile/preferences.toml",
        metavar="PATH",
        help="the preferences, checked here (default: profile/preferences.toml)",
    )
    build.add_argument(
        "--out",
        default="profile/profile_for_matching.md",
        metavar="PATH",
        help="where to write the profile text (default: profile/profile_for_matching.md)",
    )
    add_verbose(build)
    build.set_defaults(run=_build_profile)


def _add_board(args: argparse.Namespace) -> int:
    link = board_from_link(args.link)
    company = args.company.strip() if args.company is not None else link.token
    entry = entry_text(link, company)
    if not args.to:
        sys.stdout.write(entry)
        return EXIT_OK
    path = Path(args.to)
    text = read_list_text(path) if path.exists() else ""
    eol = "\r\n" if "\r\n" in text else "\n"
    addition = ("\n" if text and not text.endswith("\n") else "") + ("\n" if text.strip() else "")
    addition += entry
    # The whole list must still be valid: no repeated board, no unknown key.
    try:
        boards = parse_list_text(text + addition)
    except ConfigError as error:
        raise ConfigError(f"nothing was added: {error}") from None
    if not write_output(lambda: append(path, addition.replace("\n", eol)), "company list"):
        return EXIT_USAGE
    sys.stdout.write(entry)
    print(
        f"added to {path}, which now lists {len(boards)} enabled boards. Nothing was "
        "requested: a dry run of discover shows whether the board can be read.",
        file=sys.stderr,
    )
    return EXIT_OK


def _build_profile(args: argparse.Namespace) -> int:
    """Write the profile text and check the preferences, printing counts only.

    Nothing from the resume or the preferences is printed: the owner reads
    the written file itself.
    """
    built = build_profile(load_resume(args.resume))
    # Found now, since the daily run would only find it after paying for a draft.
    tailor.numbered_lines(built)
    left = contact_details_in(built.text)
    if left:
        raise ConfigError(
            f"the profile text would still hold {' and '.join(left)}; nothing was written"
        )
    prefs = read_preferences(args.preferences)
    check_output(args.out, "--out")
    out = Path(args.out)
    if not write_output(
        lambda: out.write_text(built.text, encoding="utf-8", newline="\n"), "profile text"
    ):
        return EXIT_USAGE
    lines = built.text.count("\n")
    print(f"wrote {out.as_posix()}: {lines} lines, {profile_fingerprint(built.text)[:15]}")
    header = sorted(k.removeprefix("header:") for k in built.left_out if k.startswith("header:"))
    others = sorted((k, n) for k, n in built.left_out.items() if not k.startswith("header:"))
    dropped = [f"the resume's {', '.join(header)}"] if header else []
    dropped += [f"{kind} x{count}" for kind, count in others]
    if dropped:
        print(f"left out: {'; '.join(dropped)}")
    print(f"the preferences are valid: {preferences_fingerprint(prefs)[:15]}")
    for rule, off in rule_status(prefs):
        print(f"rule {rule}: " + (f"off ({off})" if off else "on"))
    print(
        f"\nRead all of {out.as_posix()} before uploading it. This command removes contact\n"
        'details, links and names in "(w/ ...)" notes, but it cannot find a person\'s\n'
        "name in an ordinary sentence.\n"
        "Then upload both, in Git Bash from the repository folder:\n"
        f"  {upload_command(out, 'PROFILE_TEXT')}\n"
        f"  {upload_command(args.preferences, 'PREFERENCES_TOML')}"
    )
    return EXIT_OK
