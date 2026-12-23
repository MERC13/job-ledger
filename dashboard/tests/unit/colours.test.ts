// Every pair of colours the site uses can be read, light and dark: the contrast
// of WCAG 2.2, 4.5 to 1 for text and 3 to 1 for the edge of a control.
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const css = readFileSync(new URL("../../src/styles/tokens.css", import.meta.url), "utf8");
const [light = "", dark = ""] = css.split("@media (prefers-color-scheme: dark)");

function colours(block: string): Record<string, string> {
  return Object.fromEntries(
    [...block.matchAll(/--([a-z-]+): (#[0-9a-f]{6});/g)].map((match) => [match[1], match[2]]),
  );
}

function luminance(hex: string): number {
  const [red = 0, green = 0, blue = 0] = [1, 3, 5].map((at) => {
    const share = Number.parseInt(hex.slice(at, at + 2), 16) / 255;
    return share <= 0.04045 ? share / 12.92 : ((share + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * red + 0.7152 * green + 0.0722 * blue;
}

function contrast(one: string, other: string): number {
  const [low = 0, high = 0] = [luminance(one), luminance(other)].sort((a, b) => a - b);
  return (high + 0.05) / (low + 0.05);
}

describe.each([
  ["light", colours(light)],
  ["dark", colours(dark)],
])("the %s colours", (_, colour) => {
  const pairs: [string, string, number][] = [
    ...["ink", "ink-soft", "act", "act-over", "good", "warn", "bad"].flatMap(
      (text): [string, string, number][] => [
        [text, "paper", 4.5],
        [text, "sheet", 4.5],
      ],
    ),
    ["on-act", "act", 4.5],
    ["on-act", "act-over", 4.5],
    ["edge", "sheet", 3],
    ["edge", "paper", 3],
    ["margin-line", "sheet", 3],
  ];

  it.each(pairs)("%s on %s have a contrast of %d or more", (one, other, least) => {
    expect(contrast(colour[one] ?? "", colour[other] ?? "")).toBeGreaterThanOrEqual(least);
  });
});
