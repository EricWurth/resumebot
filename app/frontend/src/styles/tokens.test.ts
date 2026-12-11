import { describe, expect, it } from "vitest";
import { day, hex, night, ratio, tokens, type Theme } from "./contrast";

// The Focus Inbox's two palettes (focus/tokens.css) held to the contrast the design promises: words 4.5:1 on whatever they sit
// on, the edges a person has to find (a field, a focus ring, a diagram's line) 3:1. Daylight is the :root block; night is the
// dark block laid over it. Nothing here renders: it reads the stylesheet the app ships (./contrast). It took over from the
// listings desk's palette test when the last screen of that design moved.

const THEMES: [string, Theme][] = [["daylight", day], ["night", night]];

// Every colour pair the app's screens rely on, once: foregrounds on backgrounds, with the least ratio each must hold. The
// per-screen style tests (focus/*.test.ts) keep their class and token-name checks and leave the contrast to this table.
const TEXT_INKS = ["teal", "red", "blue", "sun"];
const PAIRS: { what: string; fgs: string[]; bgs: string[]; min: number }[] = [
  { what: "reading ink on the ground, the sheet and the rail, the quietest (faint) included", fgs: ["fi-ink", "fi-text", "fi-soft", "fi-faint"], bgs: ["fi-ground", "fi-surface", "fi-rail"], min: 4.5 },
  { what: "reading ink on the hover, selected and chip fills a row or a badge can take", fgs: ["fi-ink", "fi-text", "fi-soft"], bgs: ["fi-hover", "fi-selected", "fi-chip"], min: 4.5 },
  { what: "each state ink, as words, on the sheet, the ground and its own wash", fgs: TEXT_INKS.map((i) => `fi-${i}-text`), bgs: ["fi-surface", "fi-ground"], min: 4.5 },
  ...TEXT_INKS.map((i) => ({ what: `the ${i} ink's words on its own wash`, fgs: [`fi-${i}-text`], bgs: [`fi-${i}-wash`], min: 4.5 })),
  { what: "ink and soft words on every state wash", fgs: ["fi-ink", "fi-soft"], bgs: TEXT_INKS.map((i) => `fi-${i}-wash`), min: 4.5 },
  { what: "the words on the sun button", fgs: ["fi-on-sun"], bgs: ["fi-sun"], min: 4.5 },
  { what: "the words on a teal, blue, red or slate fill or step", fgs: ["fi-on-dot"], bgs: ["fi-teal", "fi-blue", "fi-red", "fi-soft"], min: 4.5 },
  { what: "a field's edge, and a diagram's line, against the sheet", fgs: ["fi-field"], bgs: ["fi-surface"], min: 3 },
  { what: "the focus ring against the ground and the sheet", fgs: ["fi-focus"], bgs: ["fi-ground", "fi-surface"], min: 3 },
  { what: "the run's place (blue) and a step passed (teal) in the process diagram, and the cost bars, against the sheet", fgs: ["fi-blue", "fi-teal"], bgs: ["fi-surface"], min: 3 },
  { what: "a hairline is a visible step off the sheet", fgs: ["fi-line"], bgs: ["fi-surface"], min: 1.1 },
  { what: "the caption of a step in the diagram (the sheet's colour on ink)", fgs: ["fi-surface"], bgs: ["fi-ink"], min: 4.5 },
];

describe.each(THEMES)("the Focus Inbox palette, %s", (_name, theme) => {
  it.each(PAIRS)("$what is at least $min:1", ({ fgs, bgs, min }) => {
    for (const fg of fgs) for (const bg of bgs) expect(ratio(theme, fg, bg), `--${fg} on --${bg}`).toBeGreaterThanOrEqual(min);
  });
});

describe("night is its own tuned set, not an inversion of daylight", () => {
  it("has a near-black rail darker than its ground, and sheets lighter than the ground", () => {
    const lum = (name: string) => {
      const c = hex(night, name);
      return [1, 3, 5].reduce((n, i) => n + parseInt(c.slice(i, i + 2), 16), 0);
    };
    expect(lum("fi-rail")).toBeLessThan(lum("fi-ground"));
    expect(lum("fi-surface")).toBeGreaterThan(lum("fi-ground"));
    // Daylight runs the other way: the rail is a step darker than the ground, the sheet is the lightest.
    expect(hex(day, "fi-surface")).toBe("#ffffff");
  });

  it("keeps the sun the same colour by day and by night", () => {
    expect(hex(night, "fi-sun")).toBe(hex(day, "fi-sun"));
  });
});

describe("the type, the target and the shape", () => {
  it("is Archivo, with a body of at least 1rem and a smallest size of 0.78rem kept for badges and rail heads", () => {
    expect(tokens).toMatch(/--fi-font:\s*"Archivo Variable"/);
    expect(tokens).toMatch(/--fi-size-base:\s*1rem/);
    expect(tokens).toMatch(/--fi-size-xs:\s*0\.78rem/);
    expect(tokens).toMatch(/--fi-size-s:\s*0\.875rem/);
  });

  it("makes every target 44px and rounds its corners from 6px to 14px", () => {
    expect(tokens).toMatch(/--fi-target:\s*44px/);
    const radii = [...tokens.matchAll(/--fi-r-(?:s|m|l|xl):\s*(\d+)px/g)].map((m) => Number(m[1]));
    expect(radii).toEqual([6, 9, 12, 14]);
  });
});
