"use client";

// Says what was just saved, and undoes it. A saved job often leaves the list
// it was in, so the notice stands apart from the list, on every page.

import { createContext, useContext, useState, useTransition, type ReactNode } from "react";

import { undoStage } from "../app/actions";
import { afterUndo, savedNotice, type NamedChange, type Notice } from "../rules/notice";

const Notify = createContext<(change: NamedChange) => void>(() => undefined);

export function useSavedNotice(): (change: NamedChange) => void {
  return useContext(Notify);
}

export function SavedNotice({ children }: { children: ReactNode }) {
  const [notice, setNotice] = useState<Notice | null>(null);
  const [pending, startTransition] = useTransition();
  const change = notice?.change ?? null;

  function undo(undone: NamedChange): void {
    const { postingId, before, after } = undone;
    startTransition(async () => {
      const result = await undoStage({ postingId, before, after }).catch(() => null);
      setNotice((shown) => afterUndo(shown, undone, result, new Date()));
    });
  }

  return (
    <Notify value={(saved) => setNotice(savedNotice(saved, new Date()))}>
      {children}
      <div className={notice === null ? "unseen" : "saved"} role="status" aria-busy={pending}>
        <p>{notice?.message}</p>
        {change !== null ? (
          <button type="button" disabled={pending} onClick={() => undo(change)}>
            Undo
          </button>
        ) : null}
        {notice !== null ? (
          <button type="button" aria-label="Close this message" onClick={() => setNotice(null)}>
            Close
          </button>
        ) : null}
      </div>
    </Notify>
  );
}
