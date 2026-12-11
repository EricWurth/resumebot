import { describe, expect, it } from "vitest";
import {
  dayIsOn, dayWords, emptyGrid, hourIsOn, hourWords, isOn, normal, paint, peakMask, rectangle, ticked, toggleDay, toggleHour,
} from "./gridCells";

// The "When it runs" grid as plain functions (docs/PRD.md 25.10): painting, the day and hour toggles, the peak mask and
// the words of a day's hours. Made-up grids; nothing is drawn.

const PEAK = { mon: [5, 6, 7], tue: [5, 6, 7], sat: [] as number[] };

describe("painting", () => {
  it("ticks and clears cells, keeping each day's hours once and in order", () => {
    const one = paint(emptyGrid(), [{ day: "mon", hour: 9 }, { day: "mon", hour: 3 }, { day: "mon", hour: 9 }], true);
    expect(one.mon).toEqual([3, 9]);
    expect(paint(one, [{ day: "mon", hour: 3 }], false).mon).toEqual([9]);
    expect(one.tue).toEqual([]);
  });

  it("paints the rectangle a drag crosses, in either direction", () => {
    const cells = rectangle({ day: "wed", hour: 10 }, { day: "mon", hour: 8 });
    expect(cells).toHaveLength(9);
    const g = paint(emptyGrid(), cells, true);
    expect(g.mon).toEqual([8, 9, 10]);
    expect(g.tue).toEqual([8, 9, 10]);
    expect(g.wed).toEqual([8, 9, 10]);
    expect(g.thu).toEqual([]);
  });

  it("reads a missing or messy grid as a whole one", () => {
    expect(normal(undefined).sun).toEqual([]);
    expect(normal({ mon: [4, 2, 4] }).mon).toEqual([2, 4]);
  });
});

describe("the day and hour toggles", () => {
  it("tick a whole day, then clear it when every hour of it was ticked", () => {
    const on = toggleDay(emptyGrid(), "fri");
    expect(on.fri).toHaveLength(24);
    expect(dayIsOn(on, "fri")).toBe(true);
    expect(toggleDay(on, "fri").fri).toEqual([]);
  });

  it("tick the rest of a day that was part ticked", () => {
    const part = paint(emptyGrid(), [{ day: "fri", hour: 2 }], true);
    expect(toggleDay(part, "fri").fri).toHaveLength(24);
  });

  it("tick an hour on every day, then clear it", () => {
    const on = toggleHour(emptyGrid(), 5);
    expect(hourIsOn(on, 5)).toBe(true);
    expect(ticked(on)).toBe(7);
    expect(isOn(on, { day: "sun", hour: 5 })).toBe(true);
    expect(ticked(toggleHour(on, 5))).toBe(0);
  });
});

describe("Claude's peak hours", () => {
  const masked = peakMask(PEAK, true);

  it("cannot be painted, and a tick already there is kept", () => {
    const kept = paint(emptyGrid(), [{ day: "mon", hour: 6 }], true); // ticked while the box was off
    const g = paint(kept, [{ day: "mon", hour: 6 }, { day: "mon", hour: 8 }], false, masked);
    expect(g.mon).toEqual([6]);
    expect(paint(emptyGrid(), [{ day: "mon", hour: 6 }, { day: "mon", hour: 8 }], true, masked).mon).toEqual([8]);
  });

  it("are left out by a day or an hour toggle, which takes only the free cells", () => {
    const day = toggleDay(emptyGrid(), "mon", masked);
    expect(day.mon).toHaveLength(21);
    expect(day.mon).not.toContain(6);
    expect(dayIsOn(day, "mon", masked)).toBe(true);
    const hour = toggleHour(emptyGrid(), 6, masked);
    expect(hour.mon).toEqual([]);
    expect(hour.wed).toEqual([6]);
  });

  it("count for nothing in what runs, and mask nothing when the box is off", () => {
    const g = { ...emptyGrid(), mon: [5, 8] };
    expect(ticked(g, masked)).toBe(1);
    expect(ticked(g, peakMask(PEAK, false))).toBe(2);
    expect(peakMask(undefined, true)({ day: "mon", hour: 5 })).toBe(false);
  });
});

describe("a day's hours in words", () => {
  it("joins a run of hours into one block, with the hour it ends", () => {
    expect(dayWords([1, 2, 3, 4, 5, 6])).toBe("1 AM to 7 AM");
    expect(dayWords([23])).toBe("11 PM");
    expect(dayWords([22, 23])).toBe("10 PM to midnight");
  });

  it("lists separate blocks, and says none and all day", () => {
    expect(dayWords([5, 17])).toBe("5 AM and 5 PM");
    expect(dayWords([1, 2, 9, 17, 18])).toBe("1 AM to 3 AM, 9 AM and 5 PM to 7 PM");
    expect(dayWords([])).toBe("none");
    expect(dayWords(Array.from({ length: 24 }, (_, h) => h))).toBe("all day");
  });

  it("leaves out masked hours", () => {
    expect(dayWords([4, 5, 6, 8], (h) => h === 5 || h === 6)).toBe("4 AM and 8 AM");
    expect(hourWords(0)).toBe("12 AM");
    expect(hourWords(12)).toBe("12 PM");
  });
});
