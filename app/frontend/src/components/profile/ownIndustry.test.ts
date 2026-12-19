// An employer's own industry, apart from the markets it serves (docs/PRD.md 21.4, 30.6): a line on it shows in plain words,
// and the page offers it, with the "is in" comparison a list of words needs.
import { describe, expect, it } from "vitest";
import { employerFactSentence } from "../search/rows";
import { EMPLOYER_FACTS, factName, opsFor } from "./profileSpec";

describe("own industry", () => {
  it("is offered among the employer facts, as Own industry", () => {
    expect(factName(EMPLOYER_FACTS.find(([v]) => v === "own_industry")?.[1] ?? "")).toBe("Own industry");
  });

  it("offers the comparison a list of words needs", () => {
    expect(opsFor("own_industry").map(([v]) => v)).toContain("in");
  });

  it("does not offer a list of words for a number, but keeps the one a saved line has", () => {
    expect(opsFor("employees").map(([v]) => v)).not.toContain("in");
    expect(opsFor("employees", "in").map(([v]) => v)).toContain("in");
  });

  it("reads a saved line in plain words", () => {
    expect(employerFactSentence({ fact: "own_industry", op: "in", value: "health, pharma" })).toBe(
      "The employer's own industry is in health, pharma.",
    );
  });
});
