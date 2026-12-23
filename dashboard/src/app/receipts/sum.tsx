// The line under a table that adds its parts up and says whether they agree.

import { count } from "../../rules/format";

export function Sum({ parts, total, totalName }: { parts: [string, number][]; total: number; totalName: string }) {
  const sum = parts.reduce((value, [, number]) => value + number, 0);
  return (
    <p className={sum === total ? "sum" : "sum sum-off"}>
      {parts.map(([name, number]) => `${name} ${count(number)}`).join(" + ")} = {count(sum)};{" "}
      {totalName} {count(total)}
      {sum === total ? " (they agree)" : " (they differ)"}
    </p>
  );
}
