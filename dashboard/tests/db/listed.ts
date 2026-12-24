// Invented jobs of the public list, and rough scores for them, added to the
// seeded rows by the tests that need them.
import type { Site } from "./site";

/** The list's own ID of its Nth job, 1 to 9. */
export const listId = (n: number) => `55555555-aaaa-4bbb-8ccc-00000000000${n}`;

type Row = Record<string, unknown>;

export function listedJobs(site: Site) {
  const add = async (table: string, row: Row) => {
    const names = Object.keys(row);
    await site.admin.query(
      `insert into job_ledger.${table} (${names.join(", ")}) values (${names.map((_, at) => `$${at + 1}`).join(", ")})`,
      Object.values(row),
    );
  };
  return {
    /** The list's Nth job, "Listed role N" of January N. */
    entry: (n: number, changes: Row = {}) =>
      add("listed_jobs", {
        entry_id: listId(n),
        url: `https://jobs.example.com/${n}?utm_source=list`,
        company_name: "Example Sigma",
        title: `Listed role ${n}`,
        locations: JSON.stringify(["Example City"]),
        kind: "software",
        preferred_location: false,
        posted_at: `2027-01-0${n}T00:00:00Z`,
        first_listed_at: "2027-01-10T13:00:00Z",
        last_listed_at: "2027-01-15T13:35:00Z",
        last_run_id: site.seeded.runs.today,
        ...changes,
      }),
    /** The miss rate's row for an entry on a system this tool reads. */
    reached: (n: number, postingId: string | null) =>
      add("second_source_entries", {
        entry_id: listId(n),
        url: "https://jobs.example.com/x",
        company_name: "Example Sigma",
        title: "x",
        locations: "[]",
        ats: "greenhouse",
        region: "global",
        external_id: listId(n),
        first_listed_at: "2027-01-10T13:00:00Z",
        last_listed_at: "2027-01-15T13:35:00Z",
        last_run_id: site.seeded.runs.today,
        posting_id: postingId,
      }),
    /** An answer for the Nth job's company and title: a score of 4 and 3 unless it says otherwise. */
    scored: (n: number, changes: Row = {}) =>
      add("rough_ratings", {
        run_id: site.seeded.runs.today,
        rated_at: "2027-01-15T13:45:00Z",
        company_name: "Example Sigma",
        title: `Listed role ${n}`,
        rater_version: "q1:example",
        model: "example-model",
        fits: true,
        experience: 4,
        chance: 3,
        reason: `Rough reason ${n}`,
        api_call_id: site.seeded.calls.first,
        ...changes,
      }),
  };
}
