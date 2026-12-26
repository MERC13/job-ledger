// Whether the owner is looking, or a visitor (SPEC.md, A144). Every page asks
// before it shows a control or a note, and every Server Function before it
// does anything: a control that is not shown can still be called.
import "server-only";

import { headers } from "next/headers";

import { isOwnerHost } from "../rules/access";
import { readPlace } from "./settings";

export async function ownerIsHere(): Promise<boolean> {
  return isOwnerHost((await headers()).get("host"), readPlace());
}

/** Where the owner signs in to edit, or null when Vercel names no such address. */
export function ownerAddress(): string | null {
  const { ownerHost } = readPlace();
  return ownerHost === null ? null : `https://${ownerHost}/`;
}
