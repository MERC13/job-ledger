// Claude's estimates for a match (SPEC.md, 2.7).
import "server-only";

import type { Query } from "./db";

/** Claude's estimates for a match (SPEC 2.7): from 1 to 5, never a probability. */
export interface Rating {
  experience: number;
  experienceReason: string;
  chance: number;
  chanceReason: string;
  ratedAt: Date;
  /** False when the posting's content changed after it was rated. */
  isCurrent: boolean;
}

/** The columns of a rating r of a posting p, for RatingColumns. */
export const RATING = `
    r.experience, r.experience_reason as "experienceReason", r.chance,
    r.chance_reason as "chanceReason", r.rated_at as "ratedAt",
    r.content_hash = p.content_hash as "ratingIsCurrent"`;

const POSTING_RATING = `
select ${RATING}
from job_ledger.current_ratings r
join job_ledger.postings p on p.posting_id = r.posting_id
where r.posting_id = $1`;

export interface RatingColumns {
  experience: number | null;
  experienceReason: string | null;
  chance: number | null;
  chanceReason: string | null;
  ratedAt: Date | null;
  ratingIsCurrent: boolean | null;
}

/** The rating in a row, or null when the match has none. */
export function ratingOf(row: RatingColumns): Rating | null {
  if (row.experience === null || row.chance === null || row.ratedAt === null) {
    return null;
  }
  return {
    experience: row.experience,
    experienceReason: row.experienceReason ?? "",
    chance: row.chance,
    chanceReason: row.chanceReason ?? "",
    ratedAt: row.ratedAt,
    isCurrent: row.ratingIsCurrent === true,
  };
}

/** The rating of one posting, or null. */
export async function readRating(query: Query, postingId: string): Promise<Rating | null> {
  const [row] = await query<RatingColumns>(POSTING_RATING, [postingId]);
  return row === undefined ? null : ratingOf(row);
}
