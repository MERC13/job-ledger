"use client";

// Says what was just saved, and undoes it. A saved job often leaves the list
// it was in, so the notice stands apart from the list, on every page.

import {
  createContext,
  useContext,
  useEffect,
  useRef,
  useState,
  useTransition,
  type ReactNode,
} from "react";

import { saveStage } from "../app/actions";
import { stageLabel, undoSteps, type StageState } from "../rules/stages";

export interface Saved {
  postingId: string;
  name: string;
  before: StageState;
  after: StageState;
}

const Notify = createContext<(saved: Saved) => void>(() => undefined);

export function useSavedNotice(): (saved: Saved) => void {
  return useContext(Notify);
}

const NOT_UNDONE = "Not undone: the site did not answer. Try again.";

/** How long to watch for the pressed control leaving the page with its job. */
const WATCH_MS = 2_000;

export function SavedNotice({ children }: { children: ReactNode }) {
  const [saved, setSaved] = useState<Saved | null>(null);
  const [message, setMessage] = useState("");
  const [pending, startTransition] = useTransition();
  const box = useRef<HTMLDivElement>(null);

  // Someone on a keyboard would be sent back to the top of the page when the
  // control they pressed leaves with its job; the notice takes the focus.
  useEffect(() => {
    if (saved === null) {
      return;
    }
    const watch = setInterval(() => {
      if (document.activeElement === null || document.activeElement === document.body) {
        box.current?.focus({ preventScroll: true });
        clearInterval(watch);
      }
    }, 100);
    const end = setTimeout(() => clearInterval(watch), WATCH_MS);
    return () => {
      clearInterval(watch);
      clearTimeout(end);
    };
  }, [saved]);

  function notify(next: Saved): void {
    setSaved(next);
    setMessage(
      next.before.stage === next.after.stage
        ? `Changed the day for ${next.name}.`
        : `${next.name}: ${stageLabel(next.after.stage)}.`,
    );
  }

  function undo({ postingId, name, before, after }: Saved): void {
    startTransition(async () => {
      try {
        for (const step of undoSteps(before, after)) {
          const result = await saveStage({ postingId, ...step });
          if (result.message !== null) {
            setMessage(result.message);
            return;
          }
        }
        setSaved(null);
        setMessage(`Undone. ${name}: ${stageLabel(before.stage)}.`);
      } catch {
        setMessage(NOT_UNDONE);
      }
    });
  }

  const canUndo = saved !== null && undoSteps(saved.before, saved.after).length > 0;
  return (
    <Notify value={notify}>
      {children}
      <div
        ref={box}
        className={message === "" ? "unseen" : "saved"}
        role="status"
        tabIndex={-1}
        aria-busy={pending}
      >
        <p>{message}</p>
        {canUndo ? (
          <button type="button" disabled={pending} onClick={() => undo(saved)}>
            Undo
          </button>
        ) : null}
        {message !== "" ? (
          <button
            type="button"
            aria-label="Close this message"
            onClick={() => {
              setSaved(null);
              setMessage("");
            }}
          >
            Close
          </button>
        ) : null}
      </div>
    </Notify>
  );
}
