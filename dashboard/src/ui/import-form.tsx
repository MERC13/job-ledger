"use client";

// Imports Simplify's tracker export (SPEC.md, A131). The file is read in the
// browser; only the jobs in it are sent, first for a preview, then to be saved.

import { useState, useTransition } from "react";

import { importJobs } from "../app/actions";
import type { PlannedJob } from "../rules/same-job";
import {
  changeLabel,
  MAX_JOBS,
  simplifyJobs,
  type ImportResult,
  type SimplifyFile,
} from "../rules/simplify";
import Link from "./link";

/** Far above any real export, and under what a Server Function takes. */
const MAX_BYTES = 700_000;

const NO_ANSWER = "The site did not answer. Nothing may have been saved; try again.";

function plural(count: number, one: string, many: string): string {
  return `${count} ${count === 1 ? one : many}`;
}

function LeftOut({ file }: { file: SimplifyFile }) {
  const parts = [
    file.archived > 0 ? `${plural(file.archived, "row", "rows")} you archived` : null,
    file.unreadable > 0 ? `${plural(file.unreadable, "row", "rows")} without a company or title` : null,
  ].filter((part) => part !== null);
  return (
    <>
      {parts.length > 0 ? <p className="quiet">Left out: {parts.join(", ")}.</p> : null}
      {file.unknownStatus > 0 ? (
        <p className="quiet">
          {plural(file.unknownStatus, "row has", "rows have")} a status this site does not know;
          shown as applied, or as interested when there is no date. Correct them on Applications.
        </p>
      ) : null}
    </>
  );
}

function Plan({ jobs }: { jobs: PlannedJob[] }) {
  return (
    <div className="scroll">
      <table>
        <thead>
          <tr>
            <th>Job</th>
            <th>Applied</th>
            <th>What happens</th>
          </tr>
        </thead>
        <tbody>
          {jobs.map((job) => (
            <tr key={job.key}>
              <td>
                {job.title}
                <div className="quiet">{job.company}</div>
              </td>
              <td className="nowrap">{job.appliedOn ?? ""}</td>
              <td>
                {changeLabel(job)}
                {job.posting !== null && job.change === "add" ? (
                  <div className="quiet">Same job as &quot;{job.posting.title}&quot; here</div>
                ) : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function ImportForm() {
  const [pending, startTransition] = useTransition();
  const [file, setFile] = useState<SimplifyFile | null>(null);
  const [result, setResult] = useState<ImportResult | null>(null);

  function ask(chosen: SimplifyFile, save: boolean): void {
    startTransition(async () => {
      let answer: ImportResult = { state: "refused", message: NO_ANSWER };
      try {
        answer = await importJobs(chosen.jobs, save);
      } catch {
        // The message above says it; nothing about the failure is known here.
      }
      setResult(answer);
    });
  }

  async function choose(picked: File | undefined): Promise<void> {
    setFile(null);
    setResult(null);
    if (picked === undefined) {
      return;
    }
    const refuse = (message: string) => setResult({ state: "refused", message });
    if (picked.size > MAX_BYTES) {
      refuse("This file is too large to be a Simplify export.");
      return;
    }
    const read = simplifyJobs(await picked.text(), new Date());
    if (read === null) {
      refuse("This is not a Simplify tracker export: its first row has other column names.");
    } else if (read.jobs.length === 0) {
      refuse("The file has no jobs to import, apart from archived ones.");
    } else if (read.jobs.length > MAX_JOBS) {
      refuse(`The file has more than ${MAX_JOBS} jobs. Filter by date in Simplify and export again.`);
    } else {
      setFile(read);
      ask(read, false);
    }
  }

  const changes = result === null || result.state === "refused" ? [] : result.jobs.filter((job) => job.change !== "none");
  return (
    <div aria-busy={pending}>
      <p>
        <label>
          Simplify export:{" "}
          <input
            type="file"
            accept=".csv,text/csv"
            disabled={pending}
            onChange={(event) => void choose(event.target.files?.[0])}
          />
        </label>
      </p>
      {pending ? <p role="status">Working...</p> : null}
      {result?.state === "refused" ? (
        <p className="problem" role="alert">
          {result.message}
        </p>
      ) : null}
      {file !== null ? <LeftOut file={file} /> : null}
      {result?.state === "saved" ? (
        <p role="status">
          Saved {plural(changes.length, "job", "jobs")}. See{" "}
          <Link href="/applications">your applications</Link>.
        </p>
      ) : null}
      {result?.state === "planned" && file !== null ? (
        <>
          <p>
            {changes.length === 0
              ? "Every job in this file is already here."
              : `${plural(changes.length, "job", "jobs")} to save, ${result.jobs.length - changes.length} already here.`}
          </p>
          {changes.length > 0 ? (
            <p>
              <button type="button" className="main" disabled={pending} onClick={() => ask(file, true)}>
                Save {plural(changes.length, "job", "jobs")}
              </button>
            </p>
          ) : null}
          <Plan jobs={[...changes, ...result.jobs.filter((job) => job.change === "none")]} />
        </>
      ) : null}
    </div>
  );
}
