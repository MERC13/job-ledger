"""The report's other steps that call Claude: prep packets, applications, ratings and rough scores."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from job_ledger.claude.pricing import usd
from job_ledger.discovery.results import RunReport
from job_ledger.report.wording import NOT_COMPUTED, cause_words, counts_words, table_cell

if TYPE_CHECKING:
    from job_ledger.applying.drafts import DraftSummary
    from job_ledger.claude.metered import CallSpending
    from job_ledger.matching.rating import RatingSummary
    from job_ledger.matching.rough import RoughSummary
    from job_ledger.prep.prep import PrepSummary


def prep_data(report: RunReport, prep: PrepSummary | None) -> dict[str, Any]:
    """The run's prep packets (SPEC.md 6.4), as counts."""
    if prep is None:
        reason: str | None = (
            "a dry run stores nothing" if report.dry_run else "--prep was not given"
        )
    else:
        reason = prep.skipped_because
    if prep is None or reason is not None or prep.spending is None:
        return {"computed": False, "skipped_because": reason}
    receipt = prep.spending
    return {
        "computed": True,
        "skipped_because": None,
        "requests": prep.requests,
        "already_made": prep.already_made,
        "made": prep.made,
        "not_made": dict(prep.not_made),
        "waiting": dict(prep.waiting),
        # Of the packets stored in this run.
        "sources": dict(prep.sources),
        "lines": prep.lines,
        "quote_checks": {"passed": prep.quotes_passed, "failed": prep.quotes_failed},
        "second_pass": dict(prep.verdicts),
        "claims": dict(prep.claims),
        "dropped": dict(prep.dropped),
        # Of every packet the run worked on, one that then waited included.
        "spending": call_spending("prep", receipt, prep.api_refused),
    }


def applying_data(report: RunReport, drafts: DraftSummary | None) -> dict[str, Any]:
    """The run's applications (SPEC.md 6.6), as counts."""
    if drafts is None:
        reason: str | None = (
            "a dry run stores nothing" if report.dry_run else "--draft was not given"
        )
    else:
        reason = drafts.skipped_because
    if drafts is None or reason is not None or drafts.spending is None:
        return {"computed": False, "skipped_because": reason}
    return {
        "computed": True,
        "skipped_because": None,
        "requests": drafts.requests,
        "already_made": drafts.already_made,
        "made": drafts.made,
        "not_made": dict(drafts.not_made),
        "waiting": dict(drafts.waiting),
        # Of the applications stored in this run.
        "forms": {"read": drafts.forms_read, "failed": drafts.forms_failed},
        "questions": dict(drafts.questions),
        "outcomes": dict(drafts.outcomes),
        "resume_lines_chosen": drafts.bullets,
        "sentences": {"written": drafts.sentences, "kept": drafts.kept},
        "rejected": dict(drafts.rejected),
        "submitted": 0,
        # Of every application the run worked on, one that then waited included.
        "spending": call_spending("applying", drafts.spending, drafts.api_refused),
    }


def rating_data(report: RunReport, ratings: RatingSummary | None) -> dict[str, Any]:
    """The ratings of the matches, as counts: never a posting, a score of one, or a reason."""
    if ratings is None:
        reason: str | None = (
            "a dry run stores nothing" if report.dry_run else "--rate was not given"
        )
    else:
        reason = ratings.skipped_because
    if ratings is None or reason is not None or ratings.spending is None:
        return {"computed": False, "skipped_because": reason}
    return {
        "computed": True,
        "skipped_because": None,
        "matches_to_rate": ratings.requests,
        "rated": ratings.rated,
        "not_rated": dict(ratings.not_rated),
        "waiting": dict(ratings.waiting),
        "experience": {str(score): count for score, count in ratings.experience.items()},
        "chance": {str(score): count for score, count in ratings.chance.items()},
        "spending": call_spending("rating", ratings.spending, ratings.api_refused),
    }


def rough_data(report: RunReport, roughs: RoughSummary | None) -> dict[str, Any]:
    """The rough scores of the list's jobs, as counts: never a company, a title or a reason."""
    if roughs is None:
        reason: str | None = (
            "a dry run stores nothing" if report.dry_run else "--rough was not given"
        )
    else:
        reason = roughs.skipped_because
    if roughs is None or reason is not None or roughs.spending is None:
        return {"computed": False, "skipped_because": reason}
    return {
        "computed": True,
        "skipped_because": None,
        # Each company and title once: scored, not scored and waiting add up to it.
        "jobs_to_score": roughs.requests,
        "scored": roughs.scored,
        "fits": roughs.fits,
        "other": roughs.other,
        "not_scored": dict(roughs.not_rated),
        "waiting": dict(roughs.waiting),
        "experience": {str(score): count for score, count in roughs.experience.items()},
        "chance": {str(score): count for score, count in roughs.chance.items()},
        "spending": call_spending("rough_rating", roughs.spending, roughs.api_refused),
    }


def call_spending(purpose: str, receipt: CallSpending, api_refused: bool) -> dict[str, Any]:
    """What one purpose's calls cost, for every purpose but matching."""
    return {
        "purpose": purpose,
        "model": receipt.model,
        "prices_checked": receipt.prices_checked,
        "token_counts": receipt.token_counts,
        "calls": receipt.calls,
        "tokens": {
            "input": receipt.input_tokens,
            "output": receipt.output_tokens,
            "cache_write": receipt.cache_write_tokens,
            "cache_read": receipt.cache_read_tokens,
        },
        "cost_usd": usd(receipt.cost),
        "run_cap_usd": usd(receipt.run_cap),
        "refusals": receipt.refusals,
        "cut_off": receipt.cut_off,
        "invalid": receipt.invalid,
        "unavailable": receipt.unavailable,
        "reserve_exceeded": receipt.reserve_exceeded,
        "stopped": receipt.stopped,
        "window_31_days_usd": usd(receipt.window_total),
        "budget_usd": usd(receipt.budget),
        "month_to_date_usd": usd(receipt.month_total),
        "api_refused": api_refused,
    }


def prep_markdown(data: dict[str, Any]) -> list[str]:
    prep = data["prep"]
    lines = ["### Prep packets", ""]
    if not prep["computed"]:
        return [*lines, f"Not computed: {table_cell(prep['skipped_because'])}.", ""]
    checks = prep["quote_checks"]
    lines += [
        "| Prep | Value |",
        "| --- | --- |",
        f"| Shortlisted postings | {prep['requests']} |",
        f"| Packet made in an earlier run | {prep['already_made']} |",
        f"| Packets made | {prep['made']} |",
        f"| Not made | {counts_words(prep['not_made'])} |",
        f"| Waiting for a later run | {counts_words(prep['waiting'])} |",
        f"| Sources | {counts_words(prep['sources'])} |",
        f"| Lines written by the model | {prep['lines']} |",
        f"| Quote checks | passed {checks['passed']}, failed {checks['failed']} |",
        f"| Second pass | {counts_words(prep['second_pass'])} |",
        f"| Claims | {counts_words(prep['claims'])} |",
        f"| Dropped because | {counts_words(prep['dropped'])} |",
        *call_rows(prep["spending"]),
        "",
    ]
    return lines + refused_note(prep["spending"])


def applying_markdown(data: dict[str, Any]) -> list[str]:
    applying = data["applying"]
    lines = ["### Applications", ""]
    if not applying["computed"]:
        return [*lines, f"Not computed: {table_cell(applying['skipped_because'])}.", ""]
    forms, sentences = applying["forms"], applying["sentences"]
    lines += [
        "| Applying | Value |",
        "| --- | --- |",
        f"| Asked for by the owner | {applying['requests']} |",
        f"| Answered in an earlier run | {applying['already_made']} |",
        f"| Applications made | {applying['made']} |",
        f"| Not made | {counts_words(applying['not_made'])} |",
        f"| Waiting for a later run | {counts_words(applying['waiting'])} |",
        f"| Public forms | read {forms['read']}, failed {forms['failed']} |",
        f"| Questions | {counts_words(applying['questions'])} |",
        f"| Outcomes | {counts_words(applying['outcomes'])} |",
        f"| Resume lines chosen | {applying['resume_lines_chosen']} |",
        f"| Sentences | written {sentences['written']}, kept {sentences['kept']} |",
        f"| Rejected because | {counts_words(applying['rejected'])} |",
        "| Submitted | 0: the owner submits every application |",
        *call_rows(applying["spending"]),
        "",
    ]
    return lines + refused_note(applying["spending"])


def rating_markdown(data: dict[str, Any]) -> list[str]:
    rating = data["rating"]
    lines = ["### Ratings of the matches", ""]
    if not rating["computed"]:
        return [*lines, f"Not computed: {table_cell(rating['skipped_because'])}.", ""]
    lines += [
        "| Rating | Value |",
        "| --- | --- |",
        f"| Open matches to rate | {rating['matches_to_rate']} |",
        f"| Rated | {rating['rated']} |",
        f"| Not rated | {counts_words(rating['not_rated'])} |",
        f"| Waiting for a later run | {counts_words(rating['waiting'])} |",
        f"| Experience, by score | {_scores(rating['experience'])} |",
        f"| Chance of an interview, by score | {_scores(rating['chance'])} |",
        *call_rows(rating["spending"]),
        "",
    ]
    return lines + refused_note(rating["spending"])


def rough_markdown(data: dict[str, Any]) -> list[str]:
    rough = data["rough"]
    lines = ["### Rough scores of the list's jobs", ""]
    if not rough["computed"]:
        return [*lines, f"Not computed: {table_cell(rough['skipped_because'])}.", ""]
    lines += [
        "| Rough scores | Value |",
        "| --- | --- |",
        f"| Listed jobs to score | {rough['jobs_to_score']} |",
        f"| Scored | {rough['scored']} |",
        f"| Of the owner's kinds of role | {rough['fits']} |",
        f"| Other work | {rough['other']} |",
        f"| Not scored | {counts_words(rough['not_scored'])} |",
        f"| Waiting for a later run | {counts_words(rough['waiting'])} |",
        f"| Experience, by score | {_scores(rough['experience'])} |",
        f"| Chance of an interview, by score | {_scores(rough['chance'])} |",
        *call_rows(rough["spending"]),
        "",
    ]
    return lines + refused_note(rough["spending"])


def _scores(counts: dict[str, int]) -> str:
    """How many ratings gave each score, the highest first: ``5: 2, 4: 11``."""
    given = [f"{score}: {counts[score]}" for score in sorted(counts, reverse=True) if counts[score]]
    return ", ".join(given) or "none"


def call_rows(spending: dict[str, Any]) -> list[str]:
    stopped = spending["stopped"]
    return [
        f"| Model | {table_cell(spending['model'])} (prices checked {spending['prices_checked']}) |",
        f"| Calls | {spending['calls']}, after {spending['token_counts']} token counts |",
        f"| Tokens | {counts_words(spending['tokens'])} |",
        f"| Cost | ${spending['cost_usd']} of a ${spending['run_cap_usd']} cap |",
        f"| Unusable answers | refused {spending['refusals']}, cut off {spending['cut_off']}, "
        f"invalid {spending['invalid']} |",
        f"| API unavailable | {spending['unavailable']} |",
        f"| Over their reserve | {spending['reserve_exceeded']} |",
        f"| Calls stopped | {cause_words(stopped) if stopped else 'no'} |",
    ]


def refused_note(spending: dict[str, Any]) -> list[str]:
    if spending["api_refused"]:
        return ["The Claude API refused calls, so the run exits 5.", ""]
    return []


def prep_line(data: dict[str, Any]) -> str:
    prep = data["prep"]
    if not prep["computed"]:
        return f"Prep:     {NOT_COMPUTED} ({prep['skipped_because']})"
    return (
        f"Prep:     {prep['requests']} shortlisted, {prep['already_made']} with a packet already, "
        f"{prep['made']} made, not made: {counts_words(prep['not_made'])}, waiting: "
        f"{counts_words(prep['waiting'])}; {cost_line(prep['spending'])}"
    )


def applying_line(data: dict[str, Any]) -> str:
    applying = data["applying"]
    if not applying["computed"]:
        return f"Applying: {NOT_COMPUTED} ({applying['skipped_because']})"
    return (
        f"Applying: {applying['requests']} asked for, {applying['already_made']} answered already, "
        f"{applying['made']} made, not made: {counts_words(applying['not_made'])}, waiting: "
        f"{counts_words(applying['waiting'])}; {cost_line(applying['spending'])}; none submitted"
    )


def rating_line(data: dict[str, Any]) -> str:
    rating = data["rating"]
    if not rating["computed"]:
        return f"Rating:   {NOT_COMPUTED} ({rating['skipped_because']})"
    return (
        f"Rating:   {rating['matches_to_rate']} matches to rate, {rating['rated']} rated, "
        f"not rated: {counts_words(rating['not_rated'])}, waiting: {counts_words(rating['waiting'])}; "
        f"{cost_line(rating['spending'])}"
    )


def rough_line(data: dict[str, Any]) -> str:
    rough = data["rough"]
    if not rough["computed"]:
        return f"Rough:    {NOT_COMPUTED} ({rough['skipped_because']})"
    return (
        f"Rough:    {rough['jobs_to_score']} listed jobs to score, {rough['scored']} scored "
        f"({rough['fits']} of the owner's kinds of role, {rough['other']} other work), not scored: "
        f"{counts_words(rough['not_scored'])}, waiting: {counts_words(rough['waiting'])}; "
        f"{cost_line(rough['spending'])}"
    )


def cost_line(spending: dict[str, Any]) -> str:
    stopped = spending["stopped"]
    return (
        f"{spending['calls']} calls, ${spending['cost_usd']} of a ${spending['run_cap_usd']} cap"
        + (f"; calls stopped: {cause_words(stopped)}" if stopped else "")
    )
