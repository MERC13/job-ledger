"use client";

// The owner's note on one job: its lines, and a button that opens a field to
// write or change it. What was typed stays there when a save fails.

import { useId, useOptimistic, useState, useTransition } from "react";

import { saveNote } from "../app/actions";
import { LONGEST_NOTE, noteLines, type NoteResult } from "../rules/notes";
import { ExternalLink } from "./parts";
import { nameOf } from "./use-save-stage";

const NO_ANSWER: NoteResult = {
  saved: false,
  message: "Not saved: the site did not answer. Try again.",
};

export interface NotedJob {
  postingId: string;
  title: string;
  company: string;
  note: string | null;
}

function NoteLines({ note }: { note: string }) {
  return noteLines(note).map((parts, line) => (
    <span key={line} className="note-line">
      {parts.map(({ text, href }, at) =>
        href === null ? (
          text
        ) : (
          <ExternalLink key={at} href={href}>
            {text}
          </ExternalLink>
        ),
      )}
    </span>
  ));
}

export function NoteControl({ postingId, title, company, note }: NotedJob) {
  const [pending, startTransition] = useTransition();
  const [shown, show] = useOptimistic(note);
  /** What is in the field; null while it is closed. */
  const [typed, setTyped] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const field = useId();
  const name = nameOf({ title, company });

  function close(): void {
    setTyped(null);
    setProblem(null);
  }

  function save(text: string): void {
    setProblem(null);
    startTransition(async () => {
      show(text.trim() === "" ? null : text);
      // Nothing is known here about why a call got no answer.
      const result = await saveNote({ postingId, note: text }).catch(() => NO_ANSWER);
      if (result.saved) {
        close();
      } else {
        setProblem(result.message);
      }
    });
  }

  if (typed === null) {
    const words = shown === null ? "Add note" : "Edit note";
    return (
      <div className="note">
        {shown !== null ? <NoteLines note={shown} /> : null}
        <button type="button" className="plain" aria-label={`${words}: ${name}`} onClick={() => setTyped(shown ?? "")}>
          {words}
        </button>
      </div>
    );
  }
  return (
    <form
      className="note"
      aria-busy={pending}
      onSubmit={(event) => {
        event.preventDefault();
        save(typed);
      }}
    >
      <label htmlFor={field}>Your note, seen only by you</label>
      <textarea
        id={field}
        autoFocus
        rows={Math.min(8, Math.max(3, typed.split("\n").length + 1))}
        value={typed}
        maxLength={LONGEST_NOTE}
        placeholder="My applications: https://…"
        onChange={(event) => setTyped(event.target.value)}
      />
      <span className="note-buttons">
        <button type="submit" disabled={pending} aria-label={`Save note: ${name}`}>
          {pending ? "Saving" : "Save note"}
        </button>
        <button type="button" className="plain" disabled={pending} onClick={close}>
          Cancel
        </button>
      </span>
      {problem !== null ? (
        <p className="problem" role="alert">
          {problem}
        </p>
      ) : null}
    </form>
  );
}
