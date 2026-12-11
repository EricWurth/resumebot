import type { Ask, Group } from "../../api/types/profile";
import { idsOf, isSet, orderKey, tidy, worthMoreBelow } from "./setLogic";

// Made up: no real person's asks, employers or pay.

const ask = (id: string, says: string, points: number, more: Partial<Ask> = {}): Ask => ({
  id, section: "posting", says, points, checked_by: "reader", roles: [], ...more,
});

const LADDER: Group = {
  id: "list-a", kind: "best", section: "posting", roles: [],
  members: [ask("lvl-a", "One", 4), ask("lvl-b", "Two", 3), ask("lvl-c", "Three", 2)],
};
const BOX: Group = {
  id: "box-a", kind: "any", section: "company", roles: [], points: 2,
  members: [ask("part-a", "Part one", 0, { section: "company" }), ask("part-b", "Part two", 0, { section: "company" })],
};

describe("what a row is, and the order a part keeps its rows in", () => {
  it("knows the two kinds the page has and no other", () => {
    expect(isSet(LADDER)).toBe(true);
    expect(isSet(BOX)).toBe(true);
    expect(isSet({ ...BOX, kind: "all" as Group["kind"] })).toBe(false); // an "all of" row was dropped
  });

  it("orders an ask by its points, a first match row by its best statement, and an any-of row by the row's points", () => {
    expect(orderKey(ask("a", "A", 3))).toBe(3);
    expect(orderKey(ask("a", "A", -2))).toBe(-2);
    expect(orderKey(LADDER)).toBe(4);
    expect(orderKey({ ...LADDER, members: [ask("a", "A", 2), ask("b", "B", 5), ask("c", "C", 1)] })).toBe(5); // the largest level
    expect(orderKey({ ...LADDER, members: [ask("a", "A", 1), ask("b", "B", 0), ask("c", "C", -1), ask("d", "D", -2)] })).toBe(1);
    expect(orderKey({ ...LADDER, members: [ask("a", "A", -1), ask("b", "B", -2)] })).toBe(-1); // a row of penalties sits with them
    expect(orderKey(BOX)).toBe(2);
    expect(orderKey({ ...BOX, points: undefined })).toBe(0);
  });
});

describe("the note under a first match row: a statement lower down worth more than the one above it", () => {
  const pts = (...points: number[]) => points.map((p) => ({ points: p }));

  it("is there when a statement lower down earns more than the one above it", () => {
    expect(worthMoreBelow(pts(4, 5))).toBe(true);
    expect(worthMoreBelow(pts(4, 3, 5))).toBe(true);
    expect(worthMoreBelow(pts(0, 2))).toBe(true);
  });

  it("is not there for good, better, best the right way up, equal levels, or a ladder that crosses zero", () => {
    expect(worthMoreBelow(pts(4, 3, 2))).toBe(false);
    expect(worthMoreBelow(pts(1, 1))).toBe(false);
    expect(worthMoreBelow(pts(1, 0, -1, -2))).toBe(false);
    expect(worthMoreBelow(pts(5))).toBe(false);
    expect(worthMoreBelow([])).toBe(false);
  });

  it("is not there for penalties put worst first: the first true level counts, so the worst goes at the top", () => {
    expect(worthMoreBelow(pts(-2, -1))).toBe(false);
    expect(worthMoreBelow(pts(1, -2, -1))).toBe(false);
    expect(worthMoreBelow(pts(-1, 0))).toBe(false);
  });
});

describe("every id of a document", () => {
  it("lists every id there is: the asks', the rows', and every statement's", () => {
    expect(idsOf([ask("x", "X", 1)], [LADDER, BOX]).map((i) => i.id)).toEqual(["x", "list-a", "lvl-a", "lvl-b", "lvl-c", "box-a", "part-a", "part-b"]);
  });
});

describe("what is saved: blank statements dropped, a row left with one sentence saved as an ask", () => {
  it("drops an ask with no sentence and keeps the others as they are", () => {
    const out = tidy([ask("a", "Words", 1), ask("b", "   ", 1)], []);
    expect(out.asks.map((a) => a.id)).toEqual(["a"]);
    expect(out.groups).toEqual([]);
  });

  it("drops blank statements and keeps a row with two or more sentences", () => {
    const list: Group = { ...LADDER, members: [ask("l1", "One", 3), ask("l2", "", 2), ask("l3", "Three", 1)] };
    const out = tidy([], [list]);
    expect(out.groups).toHaveLength(1);
    expect(out.groups[0].members.map((m) => m.id)).toEqual(["l1", "l3"]);
    expect(out.asks).toEqual([]);
  });

  it("saves a first match row left with one sentence as a plain ask: that statement's id, sentence and points, in the row's part and tab", () => {
    const list: Group = {
      ...LADDER, section: "qualifications", roles: ["builders"],
      members: [ask("l1", "", 3), ask("l2", "Only this", 2), ask("l3", " ", 1)],
    };
    const out = tidy([ask("a", "Kept", 1)], [list]);
    expect(out.groups).toEqual([]);
    expect(out.asks.map((a) => a.id)).toEqual(["a", "l2"]);
    expect(out.asks[1]).toMatchObject({ id: "l2", says: "Only this", points: 2, section: "qualifications", roles: ["builders"], checked_by: "reader" });
  });

  it("saves an any-of row left with one sentence as a plain ask worth the row's points", () => {
    const box: Group = { ...BOX, points: 4, members: [ask("p1", "", 0), ask("p2", "The one part", 0)] };
    const out = tidy([], [box]);
    expect(out.groups).toEqual([]);
    expect(out.asks).toEqual([expect.objectContaining({ id: "p2", says: "The one part", points: 4, section: "company", roles: [] })]);
  });

  it("drops a row with no sentence at all", () => {
    const out = tidy([], [{ ...LADDER, members: [ask("a", "", 1), ask("b", "  ", 1)] }, { ...BOX, members: [ask("c", "", 0), ask("d", "", 0)] }]);
    expect(out).toEqual({ asks: [], groups: [] });
  });

  it("sends a row that is as it came back as it came: nothing about it changes", () => {
    const out = tidy([], [LADDER, BOX]);
    expect(out.groups).toEqual([LADDER, BOX]);
  });

  it("keeps a group of a kind the page does not have exactly as it came, shown or not", () => {
    const odd = { ...BOX, id: "odd", kind: "all" } as unknown as Group;
    expect(tidy([], [odd]).groups).toEqual([odd]);
  });
});
