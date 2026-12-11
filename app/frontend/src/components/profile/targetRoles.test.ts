import type { TargetRole } from "../../api/types/profile";
import { blankRole, mergeParsed, newRoleId, normalizeRole, ROLE_PARTS, titlesTyped } from "./targetRoles";

const ROLE: TargetRole = {
  ...blankRole("lead", "Lead"),
  titles: ["Team Lead"],
  description: "Leads a team.",
};

describe("target roles", () => {
  it("a new role starts empty, and its parts come in the order a posting reads", () => {
    expect(blankRole("x", "X")).toEqual({
      id: "x", name: "X", titles: [], description: "", responsibilities: "", qualifications: "", preferred: "", compensation: "",
    });
    expect(ROLE_PARTS.map((p) => p.title)).toEqual([
      "Description", "Responsibilities", "Qualifications", "Preferred", "Benefits / Compensation",
    ]);
  });

  it("a new id is a slug of the name, made unique with -2, -3", () => {
    expect(newRoleId("Project Lead!", [])).toBe("project-lead");
    expect(newRoleId("Project Lead", [{ id: "project-lead" }])).toBe("project-lead-2");
    expect(newRoleId("Project Lead", [{ id: "project-lead" }, { id: "project-lead-2" }])).toBe("project-lead-3");
  });

  it("fills in what a stored role leaves out, and keeps anything else stored on it", () => {
    const stored = { id: "a", name: "A", extra: "kept" } as unknown as TargetRole;
    expect(normalizeRole(stored)).toMatchObject({ id: "a", name: "A", titles: [], description: "", compensation: "", extra: "kept" });
  });

  it("a posting fills the parts it spoke of, adds its titles once, and names the role only when it has no name", () => {
    const fields = { name: "Other", titles: ["team lead", " Manager ", ""], description: "New.", preferred: "  " };
    expect(mergeParsed(ROLE, fields)).toEqual({ ...ROLE, titles: ["Team Lead", "Manager"], description: "New." });
    expect(mergeParsed({ ...ROLE, name: " " }, fields).name).toBe("Other");
    expect(mergeParsed(ROLE, {})).toEqual(ROLE);
  });

  it("keeps what a posting says whole: a part has no limit on its length", () => {
    expect(mergeParsed(ROLE, { description: "x".repeat(1500) }).description).toHaveLength(1500);
  });

  it("the parts fall in two groups: Description is the core pair with the example titles, the rest are more detail", () => {
    expect(ROLE_PARTS.map((p) => [p.title, p.group])).toEqual([
      ["Description", "core"],
      ["Responsibilities", "more"],
      ["Qualifications", "more"],
      ["Preferred", "more"],
      ["Benefits / Compensation", "more"],
    ]);
  });
});

describe("what a role holds", () => {
  it("adds every title from a posting, however many the role has already: a role has no most", () => {
    const have = Array.from({ length: 30 }, (_, i) => `Title ${i}`);
    expect(mergeParsed({ ...ROLE, titles: have }, { titles: ["Extra One", "Extra Two"] }).titles).toEqual([...have, "Extra One", "Extra Two"]);
  });

  it("splits typed titles at semicolons, trimmed and without blanks", () => {
    expect(titlesTyped(" A ; ;B;")).toEqual(["A", "B"]);
  });
});
