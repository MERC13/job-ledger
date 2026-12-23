import Form from "next/form";

import { openSource } from "../../data/open";
import {
  CATEGORIES,
  CAUSES,
  DECIDERS,
  decisionQueryString,
  OUTCOMES,
  parseDecisionQuery,
  RULE_NAMES,
} from "../../rules/decisions";
import { count, postingPath, short, utcTime } from "../../rules/format";
import { label } from "../../rules/labels";
import { MAX_QUERY_LENGTH, type SearchParams } from "../../rules/params";
import Link from "../../ui/link";
import { NotReady, Pager, Tag } from "../../ui/parts";

export const dynamic = "force-dynamic";
export const metadata = { title: "Decisions" };

function Choice({
  name,
  title,
  values,
  chosen,
}: {
  name: string;
  title: string;
  values: readonly string[];
  chosen: string | null;
}) {
  return (
    <label>
      {title}{" "}
      <select name={name} defaultValue={chosen ?? ""}>
        <option value="">any</option>
        {values.map((value) => (
          <option key={value} value={value}>
            {label(value)}
          </option>
        ))}
      </select>
    </label>
  );
}

export default async function DecisionsPage({
  searchParams,
}: {
  searchParams: Promise<SearchParams>;
}) {
  const opened = await openSource();
  if (opened.state !== "ready") {
    return <NotReady {...opened} />;
  }
  const query = parseDecisionQuery(await searchParams);
  const page = await opened.source.decisions(query);
  const pages = Math.max(1, Math.ceil(page.total / page.pageSize));

  return (
    <>
      <h1>Decisions</h1>
      <p className="quiet">
        Every decision stored, newest first, including no-matches and earlier decisions that a later
        one replaced. The search looks in titles, companies, reasons and posting IDs.
        &quot;Open postings only&quot; keeps postings still open on a board in the list, as
        Apply next counts them.
      </p>
      <Form
        key={decisionQueryString(query, 1)}
        className="filters"
        action="/decisions"
        prefetch={false}
      >
        <label>
          Search{" "}
          <input
            type="search"
            name="q"
            defaultValue={query.q ?? ""}
            maxLength={MAX_QUERY_LENGTH}
          />
        </label>
        <Choice name="outcome" title="Outcome" values={OUTCOMES} chosen={query.outcome} />
        <Choice name="by" title="Decided by" values={DECIDERS} chosen={query.decidedBy} />
        <Choice name="rule" title="Rule" values={RULE_NAMES} chosen={query.rule} />
        <Choice name="cause" title="Not decided because" values={CAUSES} chosen={query.cause} />
        <Choice name="category" title="Reason" values={CATEGORIES} chosen={query.category} />
        <label>
          Run <input type="text" name="run" inputMode="numeric" defaultValue={query.runId ?? ""} size={6} />
        </label>
        <label>
          <input type="checkbox" name="current" value="1" defaultChecked={query.currentOnly} />{" "}
          current only
        </label>
        <label>
          <input type="checkbox" name="open" value="1" defaultChecked={query.openOnly} />{" "}
          open postings only
        </label>
        <button type="submit">Show</button>
        <Link href="/decisions">Clear</Link>
      </Form>
      <p>
        Found: {count(page.total)}
        {page.total > 0 && page.rows.length > 0
          ? `; showing ${count((page.page - 1) * page.pageSize + 1)} to ${count(
              (page.page - 1) * page.pageSize + page.rows.length,
            )}`
          : ""}
        .
      </p>
      {page.rows.length > 0 ? (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>Decided</th>
                <th>Posting</th>
                <th>Company</th>
                <th>Outcome</th>
                <th>By</th>
                <th>Reason</th>
                <th>Tags</th>
                <th>Matcher</th>
                <th>Run</th>
              </tr>
            </thead>
            <tbody>
              {page.rows.map((row) => (
                <tr key={row.decisionId} className={row.isCurrent ? "" : "earlier"}>
                  <td className="nowrap">{utcTime(row.decidedAt)}</td>
                  <td>
                    <Link href={postingPath(row.postingId)}>{row.title}</Link>
                  </td>
                  <td>{row.company}</td>
                  <td>
                    {label(row.outcome)}
                    {row.isCurrent ? <Tag kind="current">current</Tag> : null}
                  </td>
                  <td>{row.decidedBy === "rule" ? `rule: ${label(row.ruleName)}` : label(row.decidedBy)}</td>
                  <td>
                    {row.outcome === "not_decided"
                      ? label(row.notDecidedCause)
                      : `${label(row.reasonCategory)}: ${row.reason ?? ""}`}
                  </td>
                  <td>
                    {row.tags.map((tag) => (
                      <Tag key={tag}>{label(tag)}</Tag>
                    ))}
                  </td>
                  <td>
                    <code>{short(row.matcherVersion)}</code>
                  </td>
                  <td>
                    <Link href={`/receipts?run=${row.runId}`}>{row.runId}</Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p>No decision matches.</p>
      )}
      <Pager
        page={page.page}
        pages={pages}
        hrefFor={(target) => `/decisions${decisionQueryString(query, target)}`}
      />
    </>
  );
}
