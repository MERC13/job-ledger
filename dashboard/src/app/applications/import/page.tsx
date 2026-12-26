import { notFound } from "next/navigation";

import { ownerIsHere } from "../../../data/access";
import { openSource } from "../../../data/open";
import { ImportForm } from "../../../ui/import-form";
import Link from "../../../ui/link";
import { NotReady } from "../../../ui/parts";

export const dynamic = "force-dynamic";
export const metadata = { title: "Import from Simplify" };

export default async function ImportPage() {
  if (!(await ownerIsHere())) {
    notFound();
  }
  const opened = await openSource();
  if (opened.state !== "ready") {
    return <NotReady {...opened} />;
  }
  return (
    <>
      <h1>Import from Simplify</h1>
      <ol>
        <li>
          In Simplify&apos;s tracker, open <strong>Options</strong>, then{" "}
          <strong>Export CSV</strong> under <strong>Actions</strong>.
        </li>
        <li>Choose that file here. You see the whole list before anything is saved.</li>
      </ol>
      <p className="quiet">
        You can do this again whenever you like: jobs already here are not added twice, and a stage
        you set here is never changed. Rows you archived in Simplify are left out.
      </p>
      <ImportForm />
      <p>
        <Link href="/applications">Back to your applications</Link>
      </p>
    </>
  );
}
