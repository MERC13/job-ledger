// The owner's notes on jobs (SPEC.md, A145): the latest row per job, or the
// note its row in outside_jobs came with.
import "server-only";

import { TRACKER_LINK } from "../rules/public-list";
import type { Query } from "./db";

/** Each job's note, by the ID that the pages use for the job (stages.ts). */
export type Notes = ReadonlyMap<string, string>;

// A job from elsewhere can also be known as the posting this tool holds, or as
// the public list's entry, so its note is found under those IDs too. The
// posting's own note comes last, as it is the one to show.
const NOTES = `
select k.id, k.note from (
    select
        unnest(array[
            'outside:' || j.outside_job_id,
            coalesce(j.posting_id, e.posting_id),
            case when j.source = 'simplify' and starts_with(j.source_key, '${TRACKER_LINK}')
                then 'listed:' || substr(j.source_key, ${TRACKER_LINK.length + 1}) end
        ]) as id,
        coalesce(n.note, j.note) as note, j.outside_job_id as place, 1 as turn
    from job_ledger.outside_jobs j
    left join job_ledger.current_job_notes n on n.outside_job_id = j.outside_job_id
    left join job_ledger.second_source_entries e
        on j.source = 'simplify' and j.source_key = '${TRACKER_LINK}' || e.entry_id
    union all
    select n.posting_id, n.note, 0, 2 from job_ledger.current_job_notes n
) k
where k.id is not null and k.note is not null
order by k.turn, k.place`;

export async function readNotes(query: Query): Promise<Notes> {
  const notes = new Map<string, string>();
  for (const { id, note } of await query<{ id: string; note: string }>(NOTES)) {
    // The latest wins; an empty one is a note taken away.
    if (note === "") {
      notes.delete(id);
    } else {
      notes.set(id, note);
    }
  }
  return notes;
}
