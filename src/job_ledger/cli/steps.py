"""The steps of the daily run that follow the boards, and what each one found.

What a new step needs is listed in ARCHITECTURE.md, "Where a change goes".
"""

from __future__ import annotations

import argparse
import functools
import importlib
import os
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from job_ledger.applying import drafts
from job_ledger.cli import wiring
from job_ledger.cli.exits import EXIT_API_REFUSED, EXIT_INTERNAL, EXIT_OK
from job_ledger.cli.shared import annotate, quiet_loggers
from job_ledger.discovery.state import Sweep
from job_ledger.matching import decide, rating, rough
from job_ledger.matching.settings import MatchSettings, empty_secrets, settings_from_env
from job_ledger.prep import prep
from job_ledger.public_list import revealed, second_source
from job_ledger.storage.store import PgStore


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass
class Steps:
    """What each step needs, and then what it found. ``None``: not asked for, or not run yet."""

    user_agent: str
    settings: MatchSettings | None = None
    prep_settings: prep.PrepSettings | None = None
    draft_settings: drafts.DraftSettings | None = None
    rate_settings: rating.RateSettings | None = None
    rough_settings: rating.RateSettings | None = None
    list_url: str | None = None

    miss_rate: second_source.MissRateSummary | None = None
    packets: prep.PrepSummary | None = None
    applications: drafts.DraftSummary | None = None
    decisions: decide.DecisionSummary | None = None
    ratings: rating.RatingSummary | None = None
    roughs: rough.RoughSummary | None = None

    def run_all(self, store: PgStore, run_id: int) -> None:
        """Called after the last board, while the run still holds its lock."""
        # The few postings the owner chose go before the backlog (A94, A107),
        # and the ratings follow it, so that they cover the day's matches (A126).
        # The rough scores go last: a job the run has just judged needs none, and
        # a guess from a title is the first thing to go without when the day's run
        # meets a limit. The month's budget is shared by all of them (A142).
        # A fault in one step still fails the run, after the steps that follow.
        steps = [
            self._check_against_list,
            self._make_packets,
            self._draft_applications,
            self._decide_postings,
            self._rate_matches,
            self._score_listed_jobs,
        ]

        def run_from(position: int) -> None:
            if position == len(steps):
                return
            try:
                steps[position](store, run_id)
            except Exception:
                run_from(position + 1)
                raise
            run_from(position + 1)

        run_from(0)

    def _check_against_list(self, store: PgStore, run_id: int) -> None:
        if self.settings is not None and self.list_url is not None:
            self.miss_rate = second_source.run_miss_rate(
                conn=store.connection,
                run_id=run_id,
                url=self.list_url,
                prefs=self.settings.preferences,
                client_factory=functools.partial(
                    wiring.make_list_client, user_agent=self.user_agent
                ),
                user_agent=self.user_agent,
                now=_now,
            )

    def _make_packets(self, store: PgStore, run_id: int) -> None:
        if self.prep_settings is not None:
            self.packets = prep.run_prep(
                store=store,
                run_id=run_id,
                settings=self.prep_settings,
                transport_factory=wiring.make_transport,
                reader_factory=functools.partial(wiring.make_reader, user_agent=self.user_agent),
                now=_now,
            )

    def _draft_applications(self, store: PgStore, run_id: int) -> None:
        if self.draft_settings is not None:
            self.applications = drafts.run_drafts(
                store=store,
                run_id=run_id,
                settings=self.draft_settings,
                transport_factory=wiring.make_transport,
                form_factory=functools.partial(wiring.make_forms, user_agent=self.user_agent),
                now=_now,
            )

    def _decide_postings(self, store: PgStore, run_id: int) -> None:
        assert self.settings is not None
        self.decisions = decide.run_decisions(
            store=store,
            run_id=run_id,
            settings=self.settings,
            transport_factory=wiring.make_transport,
            now=_now,
        )

    def _rate_matches(self, store: PgStore, run_id: int) -> None:
        if self.rate_settings is not None:
            self.ratings = rating.run_ratings(
                store=store,
                run_id=run_id,
                settings=self.rate_settings,
                transport_factory=wiring.make_transport,
                now=_now,
            )

    def _score_listed_jobs(self, store: PgStore, run_id: int) -> None:
        # The jobs of the newest read that is stored: when the list could not be
        # read today, those still waiting from an earlier day are scored.
        if self.rough_settings is not None:
            self.roughs = rough.run_roughs(
                store=store,
                run_id=run_id,
                settings=self.rough_settings,
                transport_factory=wiring.make_transport,
                now=_now,
            )

    def revealed_boards(self, store: PgStore, listed: Any) -> Sweep | None:
        """The boards that the public list named in earlier runs, or None without the list."""
        if self.settings is None or self.list_url is None:
            return None
        return revealed.boards_to_read(store.connection, listed, self.settings.preferences, _now())

    def for_report(self) -> dict[str, Any]:
        """What each step found, as the report's functions take it."""
        return {
            "decisions": self.decisions,
            "prep": self.packets,
            "drafts": self.applications,
            "ratings": self.ratings,
            "roughs": self.roughs,
            "miss_rate": self.miss_rate,
        }

    def exit_code(self) -> int:
        """The exit code the Claude calls call for, once discovery has succeeded."""
        results = (self.packets, self.applications, self.decisions, self.ratings, self.roughs)
        summaries = [each for each in results if each is not None and each.spending]
        for summary in summaries:
            if summary.request_rejected and summary.spending is not None:
                print(
                    "error: the Claude API rejected a request as faulty "
                    f"({summary.spending.stopped}); model calls stopped for this run",
                    file=sys.stderr,
                )
                return EXIT_INTERNAL
        for summary in summaries:
            if summary.api_refused and summary.spending is not None:
                print(
                    f"error: the Claude API refused calls ({summary.spending.stopped}); the "
                    "postings left wait for a later run",
                    file=sys.stderr,
                )
                return EXIT_API_REFUSED
        return EXIT_OK


def prepare(args: argparse.Namespace, user_agent: str) -> Steps:
    """Check every setting the steps use, or say why they are skipped.

    Called before any request, so a setting that cannot work stops the run
    before a board is read.
    """
    steps = Steps(user_agent)
    if not args.decide:
        return steps
    settings = steps.settings = settings_from_env(os.environ)
    skipped = ""
    if settings is not None:
        # Load the SDK now, though the first call comes after the boards: one
        # that is not installed right stops the run before a board is read.
        # Importing it sets its loggers from ANTHROPIC_LOG.
        importlib.import_module("job_ledger.claude.client")
        quiet_loggers()
    else:
        names = empty_secrets(os.environ)
        skipped = f"{' and '.join(names)} {'is' if len(names) == 1 else 'are'} empty"
        print(f"decisions are skipped: {skipped}", file=sys.stderr)
        annotate("warning", f"Decisions are skipped: {skipped}")
        steps.decisions = decide.DecisionSummary.skipped(skipped)
    if args.prep:
        if settings is not None:
            steps.prep_settings = prep.prep_settings(settings, os.environ)
        else:
            steps.packets = prep.PrepSummary.skipped(skipped)
    if args.draft:
        if settings is not None:
            steps.draft_settings = drafts.draft_settings(settings, os.environ)
        else:
            steps.applications = drafts.DraftSummary.skipped(skipped)
    if args.rate:
        if settings is not None:
            steps.rate_settings = rating.rate_settings(settings, os.environ)
        else:
            steps.ratings = rating.RatingSummary.skipped(skipped)
    if args.miss_rate:
        steps.list_url = second_source.url_from_env(os.environ)
        if settings is not None and steps.list_url is None:
            skipped = f"{second_source.URL_VARIABLE} is not set"
        if skipped:
            steps.miss_rate = second_source.MissRateSummary.skipped(skipped)
    if args.rough:
        # Only with --miss-rate: without an address the list is switched off, and
        # so are the scores of the jobs it named before.
        if settings is not None and steps.list_url is not None:
            steps.rough_settings = rough.rough_settings(settings, os.environ)
        else:
            steps.roughs = rough.RoughSummary.skipped(skipped)
    return steps
