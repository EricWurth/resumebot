import type { Ask } from "../../api/types/profile";

const down = (a: Pick<Ask, "above">) => a.above === false || String(a.above) === "false";

/** The words of a pay line's direction: over or under its amount, or "at least" / "at most" when the line says so
 * (`op` ">=" on an above line, "<=" on a line that is not: it counts its own amount, docs/PRD.md 30.6). */
export const payWay = (a: Pick<Ask, "above" | "op">): string => {
  if (down(a)) return a.op === "<=" ? "at most" : "under";
  return a.op === ">=" ? "at least" : "over";
};
