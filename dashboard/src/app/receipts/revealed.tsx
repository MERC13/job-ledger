// What the run read of the boards that only the public list named (SPEC.md, A5).

import type { ReceiptsData } from "../../data/receipts";
import { count } from "../../rules/format";
import { Sum } from "./sum";

export function RevealedSection({ data }: { data: ReceiptsData }) {
  const r = data.revealed;
  if (r === null) {
    return (
      <section>
        <h2>Boards the public list revealed</h2>
        <p>None were read in this run.</p>
      </section>
    );
  }
  return (
    <section>
      <h2>Boards the public list revealed</h2>
      <p>
        Boards that are not in the company list, read because the public list named a posting on them. They are not
        part of the coverage above. Only postings that pass the free rules are stored.
      </p>
      <table className="figures">
        <tbody>
          <tr><th>Boards to read</th><td>{count(r.boards)}</td></tr>
          <tr><th>Boards checked</th><td>{count(r.boardsChecked)}</td></tr>
          <tr><th>of which unchanged (HTTP 304)</th><td>{count(r.boardsNotModified)}</td></tr>
          <tr><th>Boards recently read</th><td>{count(r.boardsRecent)}</td></tr>
          <tr><th>Boards failed</th><td>{count(r.boardsFailed)}</td></tr>
          <tr><th>Boards skipped</th><td>{count(r.boardsSkipped)}</td></tr>
          <tr><th>Postings stored and followed</th><td>{count(r.postingsStored)}</td></tr>
          <tr><th>Not stored: the free rules reject them</th><td>{count(r.postingsNotStored)}</td></tr>
          <tr><th>New</th><td>{count(r.postingsNew)}</td></tr>
          <tr><th>Backlog</th><td>{count(r.postingsBacklog)}</td></tr>
          <tr><th>Changed</th><td>{count(r.postingsChanged)}</td></tr>
          <tr><th>Closed</th><td>{count(r.postingsClosed)}</td></tr>
          <tr><th>Reopened</th><td>{count(r.postingsReopened)}</td></tr>
        </tbody>
      </table>
      <Sum
        parts={[
          ["checked", r.boardsChecked],
          ["recently read", r.boardsRecent],
          ["failed", r.boardsFailed],
          ["skipped", r.boardsSkipped],
        ]}
        total={r.boards}
        totalName="boards to read"
      />
      <p className="quiet">The other postings of an unchanged board are not counted again.</p>
    </section>
  );
}
