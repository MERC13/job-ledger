"""The owner's applications: asking for one, writing its files, and approving them.

SPEC.md, A100 to A106. None of these commands submits anything.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import psycopg

from job_ledger import stages
from job_ledger.applying.questions import read_pasted
from job_ledger.cli.exits import EXIT_OK, EXIT_USAGE
from job_ledger.cli.shared import add_verbose, owner_posting, write_output, write_utf8
from job_ledger.errors import ConfigError
from job_ledger.matching.preferences import read_preferences
from job_ledger.matching.profile import load_resume
from job_ledger.owner import application_view as view
from job_ledger.owner import owner, tailor
from job_ledger.text import read_text_file


def add_commands(commands: Any) -> None:
    posting = {"metavar": "ID", "help": "the posting's ID, system:board:posting"}
    resume = {
        "default": "profile/resume.yaml",
        "metavar": "PATH",
        "help": "the resume in RenderCV's format (default: profile/resume.yaml)",
    }
    out = {
        "default": "profile/applications",
        "metavar": "FOLDER",
        "help": "where applications' files are kept (default: profile/applications)",
    }
    draft = commands.add_parser(
        "draft",
        help="ask the next daily run for a tailored resume and drafted answers "
        f"(reads {owner.URL_NAME}; writes only the owner's request; submits nothing)",
    )
    draft.add_argument("posting_id", **posting)
    draft.add_argument(
        "--questions",
        metavar="FILE",
        help="a text file with the form's questions, one a line, for a job board that does not "
        "publish them (Lever, Ashby)",
    )
    add_verbose(draft)
    draft.set_defaults(run=_draft)

    application = commands.add_parser(
        "application",
        help="write a posting's tailored resume and drafted answers to files on this computer "
        f"and print what they rest on (reads {owner.URL_NAME}; submits nothing)",
    )
    application.add_argument("posting_id", **posting)
    application.add_argument("--resume", **resume)
    application.add_argument(
        "--preferences",
        default="profile/preferences.toml",
        metavar="PATH",
        help="where work-authorization answers are copied from (default: profile/preferences.toml)",
    )
    application.add_argument("--out", **out)
    add_verbose(application)
    application.set_defaults(run=_application)

    approve = commands.add_parser(
        "approve",
        help="record that you approve an application's files exactly as they are, by their "
        f"SHA-256 (reads {owner.URL_NAME}; writes only the approval; submits nothing)",
    )
    approve.add_argument("posting_id", **posting)
    approve.add_argument("--resume", **resume)
    approve.add_argument("--out", **out)
    add_verbose(approve)
    approve.set_defaults(run=_approve)


def _draft(args: argparse.Namespace) -> int:
    pasted = None
    if args.questions is not None:
        pasted = read_pasted(read_text_file(args.questions, "questions"))
    with owner_posting(args.posting_id) as (conn, posting):
        return _ask_for_draft(conn, posting, pasted)


def _ask_for_draft(
    conn: psycopg.Connection, posting: owner.Posting, pasted: tuple[str, ...] | None
) -> int:
    status = owner.current_status(conn, posting.posting_id)
    if status is None or status.status not in stages.DRAFTABLE:
        raise ConfigError(
            "shortlist this posting first: only a posting marked shortlisted, interested or "
            "applied gets an application; nothing was written"
        )
    waiting = view.queued_request(conn, posting.posting_id)
    if waiting is not None:
        asked = None if waiting[2] is None else tuple(waiting[2])
        if asked == pasted:
            print(
                f"{owner.name_of(posting)}\nalready asked for, at {owner.when(waiting[1])}; "
                "nothing was written"
            )
            return EXIT_OK
    view.ask(conn, posting.posting_id, pasted)
    print(owner.name_of(posting))
    print(
        "asked for: the next daily run chooses your resume lines and drafts the answers, if it "
        "fits the limits"
    )
    if pasted is not None:
        print(f"with the {len(pasted)} question(s) of your file")
    elif not posting.posting_id.startswith("greenhouse:"):
        print(
            "warning: this job board does not publish its questions, so only the resume is "
            "tailored. For answers, run draft again with --questions FILE, one question a line",
            file=sys.stderr,
        )
    if not posting.is_open:
        print("warning: this posting is no longer open", file=sys.stderr)
    return EXIT_OK


def _application(args: argparse.Namespace) -> int:
    with owner_posting(args.posting_id) as (conn, posting):
        return _show_application(conn, posting, args)


def _show_application(
    conn: psycopg.Connection, posting: owner.Posting, args: argparse.Namespace
) -> int:
    """Write an application's files where they are missing, and print what they rest on."""
    write_utf8(sys.stdout)
    state = view.load(conn, posting.posting_id)
    if state.shown is None:
        sys.stdout.write(view.render(posting, state))
        return EXIT_OK
    resume = load_resume(args.resume)
    preferences = read_preferences(args.preferences)
    folder = view.folder_for(Path(args.out), posting.posting_id, state.shown.application_id)
    source, pdf = folder / view.RESUME_FILE, folder / view.PDF_FILE
    texts = {folder / view.ANSWERS_FILE: view.answers_text(posting, state.shown, preferences)}
    facts = tailored = None
    try:
        built, facts = tailor.resume_facts(resume, state.shown.row["profile_fp"])
    except tailor.OtherResume:
        # The owner may have corrected resume.yaml since, as approve asks. The
        # tailored file that is there still counts; without it, a new draft must.
        if not source.exists():
            raise
    else:
        tailored = tailor.tailor(resume, built, state.shown.row["bullets"])
        texts[source] = tailor.dump_resume(tailored.data)
    notes = []

    def write_files() -> None:
        folder.mkdir(parents=True, exist_ok=True)
        for path, text in texts.items():
            # A file that is there may hold the owner's edits.
            if path.exists():
                if path.read_bytes() != text.encode("utf-8"):
                    notes.append(f"kept your edited {path.name}")
            else:
                path.write_text(text, encoding="utf-8", newline="\n")

    if not write_output(write_files, "application's files"):
        return EXIT_USAGE
    sys.stdout.write(view.render(posting, state))
    sys.stdout.write(view.details(state.shown, facts, tailored, folder))
    for note in notes:
        print(note)
    made = view.pdf_state(folder)
    if made.exists and not made.is_ours:
        print(
            f"kept your own {pdf.name}: approve takes only the one made from {source.name}, so "
            "delete it and run this again"
        )
    elif not made.is_current:
        # Last, so that a resume RenderCV cannot read still leaves the rest.
        view.record_rendered(folder, tailor.render_pdf(source, pdf, Path(args.resume).parent))
        print(f"rendered {pdf.as_posix()}")
    return EXIT_OK


def _approve(args: argparse.Namespace) -> int:
    with owner_posting(args.posting_id) as (conn, posting):
        return _record_approval(conn, posting, args)


def _record_approval(
    conn: psycopg.Connection, posting: owner.Posting, args: argparse.Namespace
) -> int:
    """Record the hash of the files as they are, once they hold nothing invented (A106)."""
    write_utf8(sys.stdout)
    shown = view.load(conn, posting.posting_id).shown
    if shown is None:
        raise ConfigError("this posting has no application yet; nothing was written")
    folder = view.folder_for(Path(args.out), posting.posting_id, shown.application_id)
    digest, hashes = view.files_digest(folder)
    source, pdf = folder / view.RESUME_FILE, folder / view.PDF_FILE
    answers = read_text_file(folder / view.ANSWERS_FILE, "answers")
    # Everything that is in the way, at once, so that one fix does not lead to the next.
    steps = []
    foreign = tailor.not_from_resume(load_resume(source), load_resume(args.resume))
    if foreign:
        steps.append(
            f"{source.as_posix()} holds text that is not word for word in {args.resume} "
            f"({'; '.join(foreign)}): make the change in {args.resume} too"
        )
    made = view.pdf_state(folder)
    if not made.is_ours:
        steps.append(
            f"{pdf.as_posix()} is not the one made from {view.RESUME_FILE}: delete it and run the "
            "application command"
        )
    elif not made.is_current:
        steps.append(
            f"{pdf.as_posix()} was made before {view.RESUME_FILE} was changed: run the application "
            "command to make it again, and look at it"
        )
    if steps:
        raise ConfigError(f"{'. Then, '.join(steps)}. Nothing was written")
    print(owner.name_of(posting))
    known = {sha256: moment for sha256, moment in shown.approvals}
    if digest in known:
        print(f"already approved, at {owner.when(known[digest])}; nothing was written")
        return EXIT_OK
    at = view.record_approval(conn, shown.application_id, digest)
    print(f"approved application {shown.application_id} at {owner.when(at)}: {digest}")
    for name, sha256 in hashes.items():
        print(f"  {sha256}  {name}")
    left = view.marks_left(answers)
    if left:
        print(
            f"warning: {view.ANSWERS_FILE} still has {left} place(s) marked {view.YOURS}",
            file=sys.stderr,
        )
    print("Nothing was submitted. Apply on the employer's page yourself, then run applied.")
    return EXIT_OK
