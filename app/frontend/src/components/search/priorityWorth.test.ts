import { describe, expect, it } from "vitest";
import type { Ask, Group, Profile } from "../../api/types/profile";
import { ALL_TAB } from "../profile/scope";
import { profileOf } from "../../state/searchFixtures";
import { pointWorth, priorityRows, worthNumber, worthSays } from "./priorityRows";

// What a point of a row's weight is worth in the queue (docs/PRD.md 30.12). Nobody's real data.

const ask = (id: string, points: number, more: Partial<Ask> = {}): Ask => ({ id, section: "description", says: id, points, checked_by: "reader", roles: [], ...more });
const tiers = (id: string, points: number[], more: Partial<Group> = {}): Group => ({
  id, kind: "best", section: "company", roles: [], points: 0, on: true,
  members: points.map((p, i) => ask(`${id}-${i}`, p, { checked_by: "app", fact: "employees", op: ">=", value: 10 * (i + 1) })), ...more,
});

function worths(asks: Ask[], groups: Group[], weight: number, tab = ALL_TAB) {
  const base = profileOf();
  const profile = { ...base, criteria: { ...base.criteria, target_roles: [{ id: "r1", name: "One" }] }, scoring: { ...base.scoring, asks, groups, match_weight: weight } } as Profile;
  const rows = priorityRows(profile, tab, new Set(["r1"]));
  const per = pointWorth(rows, weight);
  return { rows, per, says: Object.fromEntries(rows.map((r) => [r.key, worthSays(r, per)])) };
}

describe("the rough worth of a row", () => {
  it("shares the rows' part of the 100 over the most the ticked rows can earn: +3 of 11 at half is about 14, +1 about 4.5", () => {
    const { says } = worths([ask("a", 3), ask("b", 1), ask("c", 7)], [], 0.5);
    expect(says["ask:a"]).toBe("+3 · about 14 of 100");
    expect(says["ask:b"]).toBe("+1 · about 4.5 of 100");
  });

  it("counts only the rows of the tab", () => {
    const { says } = worths([ask("a", 5), ask("only", 5, { roles: ["r1"] })], [], 0.5, "r1");
    expect(says["ask:only"]).toBe("+5 · about 50 of 100");
  });

  it("leaves an unticked row out of the total and shows it nothing", () => {
    const { says } = worths([ask("a", 5), ask("off", 5, { on: false })], [], 0.5);
    expect(says["ask:a"]).toBe("+5 · about 50 of 100");
    expect(says["ask:off"]).toBe("");
  });

  it("counts a tier group by its best level and says the best level's worth", () => {
    const { says } = worths([ask("a", 4)], [tiers("t", [2, 4, 1])], 0.5);
    expect(says["group:t"]).toBe("best level +4 · about 25 of 100");
    expect(says["ask:a"]).toBe("+4 · about 25 of 100");
  });

  it("shows 0 when the match takes the whole of the queue", () => {
    expect(worths([ask("a", 3)], [], 1).says["ask:a"]).toBe("+3 · about 0 of 100");
  });

  it("says nothing of worth when no ticked row can earn anything, and says the graded rows count in the fit only", () => {
    const { says } = worths([ask("off", 3, { on: false })], [], 0.5);
    expect(says["ask:off"]).toBe("");
    expect(says.required).toBe("counts in the fit, not the queue order");
  });

  it("writes whole numbers from 10 up and one decimal below", () => {
    expect([worthNumber(9.96), worthNumber(3), worthNumber(4.46), worthNumber(10.4), worthNumber(0)]).toEqual(["10", "3", "4.5", "10", "0"]);
  });
});
