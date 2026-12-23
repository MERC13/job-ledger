// A link to another page of this site. Next.js would load each linked page
// ahead of time as soon as its link shows, and every page here reads the
// database for each request, so a list of matches would cost dozens of reads.

import NextLink from "next/link";
import type { ComponentProps } from "react";

export default function Link(props: Omit<ComponentProps<typeof NextLink>, "prefetch">) {
  return <NextLink {...props} prefetch={false} />;
}
