"""The stages of an application, in the owner's words, and what each one means for the pipeline (SPEC.md, A123 to A125)."""

from __future__ import annotations

# The stages the owner picks on the dashboard, in its words (A123, A124). The
# dashboard's list is dashboard/src/rules/stages.ts, and a test compares them.
STAGE_LABELS = {
    "interested": "interested",
    "oa_todo": "OA to do",
    "oa_done": "OA complete",
    "interview_upcoming": "upcoming interview",
    "interview_1_done": "interview 1 complete",
    "interview_2_done": "interview 2 complete",
    "interview_3_done": "interview 3 complete",
    "offer_waiting": "waiting for an offer",
    "offer_given": "offer given",
    "offer_accepted": "offer accepted",
    "offer_declined": "offer declined",
    "rejected": "rejected",
    "withdrawn": "withdrawn",
}
# The statuses this tool writes that stay on the list "marked" prints.
MARKED_COUNTS = ("shortlisted", "applied", "dismissed")
# A later status that ends a shortlist's request for a prep packet (A93, A124).
ENDS_PREP = (
    "interested",
    "dismissed",
    "cleared",
    "rejected",
    "withdrawn",
    "offer_accepted",
    "offer_declined",
)
# The statuses in which an application may be drafted (A100, A124).
DRAFTABLE = ("shortlisted", "interested", "applied")
# The owner has neither applied nor put the posting aside, so where to apply
# next is still open: the matches worth rating (A126).
UNDECIDED_STAGES = ("cleared", "interested", "shortlisted")
