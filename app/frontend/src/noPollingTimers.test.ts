// The page polls nothing on a timer (R-ARC-04): the engine's notices and one resync keep it current. The only
// setInterval left in the source is a clock's own tick: the job poll's one-second "now" and the Schedule tab's minute
// hand. A new one is a poll, and fails here. Timers that wait once (setTimeout) are not scanned.
const files = import.meta.glob("./**/*.{ts,tsx}", { query: "?raw", import: "default", eager: true }) as Record<
  string,
  string
>;

const CLOCKS = ["./lib/useJobPoll.ts", "./components/search/SchedulePart.tsx"];
const LEFT_OUT = /(^|\/)(test-live\.ts|test-utils\.tsx)$|\.test\.(ts|tsx)$/;

describe("no polling timers in the page", () => {
  it("scans the source", () => {
    expect(Object.keys(files).length).toBeGreaterThan(20);
    for (const clock of CLOCKS) expect(Object.keys(files)).toContain(clock);
  });

  it("starts no setInterval outside the two clocks", () => {
    const hits: string[] = [];
    for (const [path, text] of Object.entries(files)) {
      if (LEFT_OUT.test(path) || CLOCKS.includes(path)) continue;
      text.split("\n").forEach((line, i) => {
        if (/\bsetInterval\s*\(/.test(line)) hits.push(`${path}:${i + 1}: ${line.trim().slice(0, 100)}`);
      });
    }
    expect(hits).toEqual([]);
  });
});
