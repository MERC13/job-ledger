// The owner's note on a job. A visitor is sent nothing of it, not even that
// there is one (SPEC.md, A144 and A145).

import { NoteControl, type NotedJob } from "./note-control";

export function NoteOf({ owner, job }: { owner: boolean; job: NotedJob }) {
  if (!owner) {
    return null;
  }
  const { postingId, title, company, note } = job;
  // Only these parts of the job reach the browser.
  return <NoteControl postingId={postingId} title={title} company={company} note={note} />;
}
