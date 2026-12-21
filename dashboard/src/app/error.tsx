"use client";

// Shown when a page fails, such as when the database cannot be read. The
// server's message never reaches this page; the digest lets the owner find
// the one-line log entry on Vercel (A88).
export default function PageError({ error }: { error: Error & { digest?: string } }) {
  return (
    <section className="notice">
      <h1>This page could not be read</h1>
      <p>
        The database did not answer, or answered with an error. Reload the page in a minute; if it
        still fails, the function log on Vercel has one line with the error&apos;s code.
      </p>
      {error.digest ? (
        <p className="quiet">
          Reference: <code>{error.digest}</code>
        </p>
      ) : null}
    </section>
  );
}
