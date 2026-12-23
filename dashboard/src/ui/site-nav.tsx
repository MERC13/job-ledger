"use client";

// The links to every page: the three used daily, then the records behind them.
// It runs in the browser only to mark the page that is open.

import { usePathname } from "next/navigation";

import Link from "./link";

const DAILY = [
  { href: "/", title: "Apply next" },
  { href: "/listed", title: "Simplify list" },
  { href: "/applications", title: "Applications" },
];
const RECORDS = [
  { href: "/decisions", title: "Decisions" },
  { href: "/receipts", title: "Receipts" },
  { href: "/companies", title: "Companies" },
];

export function SiteNav() {
  const path = usePathname();
  const open = (href: string) => (href === "/" ? path === "/" : path.startsWith(href));
  return (
    <nav className="site-nav" aria-label="Pages">
      {[...DAILY, ...RECORDS].map(({ href, title }, index) => (
        <Link
          key={href}
          href={href}
          aria-current={open(href) ? "page" : undefined}
          className={[
            index >= DAILY.length ? "record" : "",
            index === DAILY.length ? "record-first" : "",
          ]
            .join(" ")
            .trim()}
        >
          {title}
        </Link>
      ))}
    </nav>
  );
}
