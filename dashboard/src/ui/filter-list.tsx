"use client";

// Groups of jobs with tabs and a search box that works while the owner types.
// The rows are made on the server; this only chooses which of them to show.

import { useSearchParams } from "next/navigation";
import { useState, type ReactNode } from "react";

import { chosenFrom, chosenQuery, holdsWords, type Chosen } from "../rules/search";

export interface FilterGroup {
  key: string;
  title: string;
  items: { id: string; text: string; row: ReactNode }[];
}

const ALL = "all";

export function FilterList({ groups, label }: { groups: FilterGroup[]; label: string }) {
  const [chosen, setChosen] = useState<Chosen>(chosenFrom(useSearchParams()));

  function choose(change: Partial<Chosen>): void {
    const next = { ...chosen, ...change };
    setChosen(next);
    window.history.replaceState(null, "", `${window.location.pathname}${chosenQuery(next)}`);
  }

  const found = groups.map((group) => ({
    ...group,
    items: group.items.filter((item) => holdsWords(item.text, chosen.words)),
  }));
  const total = found.reduce((sum, group) => sum + group.items.length, 0);
  // A group can empty while it is chosen, when its last job moves on.
  const open = groups.find((group) => group.key === chosen.group && group.items.length > 0)?.key ?? ALL;
  const shown = found.filter((group) => (open === ALL || group.key === open) && group.items.length > 0);
  const tabs = [{ key: ALL, title: "All", items: total }].concat(
    found
      .filter((_, index) => (groups[index]?.items.length ?? 0) > 0)
      .map((group) => ({ key: group.key, title: group.title, items: group.items.length })),
  );

  return (
    <>
      <div className="toolbar stays">
        <div className="tabs" role="group" aria-label={label}>
          {tabs.map((tab) => (
            <button
              key={tab.key}
              type="button"
              aria-pressed={tab.key === open}
              onClick={() => choose({ group: tab.key === ALL ? null : tab.key })}
            >
              {tab.title} <span className="number">{tab.items}</span>
            </button>
          ))}
        </div>
        <label className="search">
          <span>Search</span>
          <input
            type="search"
            value={chosen.words}
            placeholder="company, role, place or note"
            onChange={(event) => choose({ words: event.target.value })}
          />
        </label>
      </div>
      <p className="unseen" role="status">
        {chosen.words === "" ? "" : `${shown.reduce((sum, group) => sum + group.items.length, 0)} found`}
      </p>
      {shown.map((group) => (
        <section key={group.key} aria-label={group.title}>
          {open === ALL ? <h2>{group.title}</h2> : null}
          <ul className="ledger">
            {group.items.map((item) => (
              <li key={item.id} className="entry">
                {item.row}
              </li>
            ))}
          </ul>
        </section>
      ))}
      {shown.length === 0 && total > 0 ? (
        <p>
          No job in this group has those words, but {total} in other groups {total === 1 ? "does" : "do"}.{" "}
          <button type="button" className="plain" onClick={() => choose({ group: null })}>
            Show {total === 1 ? "it" : "them"}
          </button>
        </p>
      ) : null}
      {total === 0 ? (
        <p>
          No job here has those words. If it is missing, open &quot;Add a job&quot; above.
        </p>
      ) : null}
    </>
  );
}
