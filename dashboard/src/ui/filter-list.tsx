"use client";

// Groups of jobs with tabs and a search box that works while the owner types.
// The rows are made on the server; this only chooses which of them to show.

import { useState, type ReactNode } from "react";

import { holdsWords } from "../rules/search";

export interface FilterGroup {
  key: string;
  title: string;
  items: { id: string; text: string; row: ReactNode }[];
}

const ALL = "all";

export function FilterList({ groups, label }: { groups: FilterGroup[]; label: string }) {
  const [typed, setTyped] = useState("");
  const [chosen, setChosen] = useState(ALL);

  const found = groups.map((group) => ({
    ...group,
    items: group.items.filter((item) => holdsWords(item.text, typed)),
  }));
  const total = found.reduce((sum, group) => sum + group.items.length, 0);
  // A group can empty while it is chosen, when its last job moves on.
  const open = groups.some((group) => group.key === chosen && group.items.length > 0) ? chosen : ALL;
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
              onClick={() => setChosen(tab.key)}
            >
              {tab.title} <span className="number">{tab.items}</span>
            </button>
          ))}
        </div>
        <label className="search">
          <span>Search</span>
          <input
            type="search"
            value={typed}
            placeholder="company, role, place or note"
            onChange={(event) => setTyped(event.target.value)}
          />
        </label>
      </div>
      <p className="unseen" role="status">
        {typed === "" ? "" : `${shown.reduce((sum, group) => sum + group.items.length, 0)} found`}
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
      {shown.length === 0 ? (
        <p>
          No job here has those words. If it is missing, open &quot;Add a job&quot; above.
        </p>
      ) : null}
    </>
  );
}
