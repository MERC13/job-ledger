// How much the run's reading misses, by comparison with the public list (SPEC.md, 6.2).

import type { ReceiptsData } from "../../data/receipts";
import { count, percent, utcTime } from "../../rules/format";
import { Sum } from "./sum";

export function MissRateSection({ data }: { data: ReceiptsData }) {
  const found = data.missRate;
  if (found === null || found.counts === null) {
    return (
      <section>
        <h2>Estimated miss rate</h2>
        <p>
          {found === null
            ? "Not computed: this run was not compared with a public list."
            : `Not computed: the public list could not be read (${found.listError}).`}
        </p>
      </section>
    );
  }
  const { counts: c, figures: f } = found;
  return (
    <section>
      <h2>Estimated miss rate</h2>
      {f !== null ? (
        <p>
          The feeds missed at least about {percent(f.missedByFeeds)} of the jobs in scope on the systems this tool reads
          (range {percent(f.missedByFeedsLow)} to {percent(f.missedByFeedsHigh)}). The feeds and the list are not
          independent, so the real share is probably higher; the range covers chance only.
        </p>
      ) : (
        <p>
          {found.status === "not_enough_data"
            ? `Not enough data: ${count(c.foundByBoth)} found both ways, and 7 are needed.`
            : "Not estimable: no job was found both ways."}
        </p>
      )}
      <table className="figures">
        <tbody>
          <tr><th>Found by the feeds</th><td>{count(c.foundByFeeds)}</td></tr>
          <tr><th>Found by the public list</th><td>{count(c.foundByList)}</td></tr>
          <tr><th>Found by both</th><td>{count(c.foundByBoth)}</td></tr>
          <tr><th>On the list only</th><td>{count(c.missed)}</td></tr>
          <tr><th>Boards those are on, not read</th><td>{count(c.missedBoards)}</td></tr>
          <tr><th>Left out: their board was read without them</th><td>{count(c.notOnBoard)}</td></tr>
          {f !== null ? (
            <>
              <tr>
                <th>Jobs in scope, estimated</th>
                <td>
                  {count(Math.round(f.total))} ({count(Math.round(f.totalLow))} to {count(Math.round(f.totalHigh))})
                </td>
              </tr>
              <tr><th>Missed by the feeds and the list</th><td>{percent(f.missedByBoth)}</td></tr>
            </>
          ) : null}
          <tr><th>Entries listed</th><td>{count(c.entriesListed)}</td></tr>
          <tr><th>Outside reach</th><td>{count(c.entriesOutside)}</td></tr>
          <tr><th>of which in scope</th><td>{count(c.outsideInScope)}</td></tr>
          <tr><th>Entries that could not be read</th><td>{count(c.entriesMalformed)}</td></tr>
        </tbody>
      </table>
      <Sum
        parts={[
          ["on systems read", c.entriesInReach],
          ["elsewhere", c.entriesOutside],
          ["no posting in the link", c.entriesUnlinked],
        ]}
        total={c.entriesListed}
        totalName="entries listed"
      />
      <p>
        Window: {utcTime(c.windowStart)} to {utcTime(found.computedAt)}. Jobs outside reach are not part of the estimate.
        The postings on the list only are in the database view <code>missed_postings</code>.
      </p>
    </section>
  );
}
