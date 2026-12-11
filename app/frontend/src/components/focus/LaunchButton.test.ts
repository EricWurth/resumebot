import { describe, expect, it } from "vitest";
import type { ApplyGo } from "../../api/types/pipeline";
import { launchWords } from "./LaunchButton";

// A press the page recorded and the engine has not begun reads as a run that goes. Everything is made up.

const run = (phase: ApplyGo["phase"], done = false): ApplyGo => ({
  phase, total: 0, built: 0, opened: [], skipped: [], notes: [], done,
});

describe("launchWords", () => {
  it("says an asked run is being checked", () => {
    expect(launchWords(run("asked"))).toBe("Checking today's roles");
  });
  it("says nothing when no run ever began", () => {
    expect(launchWords(run("idle", true))).toBeNull();
  });
  it("names the role being written and its step with the count", () => {
    const went: ApplyGo = {
      ...run("building"), total: 15, built: 14,
      current: { id: "r1", title: "Widget Planner", company: "Example Co", step: "waiting for the writer" },
    };
    expect(launchWords(went)).toBe("Packets 14 of 15 · Widget Planner at Example Co: waiting for the writer");
  });
  it("says which role is being checked and how far the run is", () => {
    const went: ApplyGo = {
      ...run("checking"), total: 15, check_total: 15, checked: 3,
      opened: [{ id: "r0", title: "Widget Lead", company: "Other Co", url: "https://example.test/0" }],
      current: { id: "r1", title: "Widget Planner", company: "Example Co", step: "checking whether the posting is still open" },
    };
    expect(launchWords(went)).toBe(
      "Checking 3 · Widget Planner at Example Co: checking whether the posting is still open");
  });
  it("says how many tabs are being opened, and says one tab for one", () => {
    expect(launchWords({ ...run("opening"), total: 4, built: 4 })).toBe("Opening 4 tabs");
    expect(launchWords({ ...run("opening"), total: 1, built: 1 })).toBe("Opening 1 tab");
  });
  it("promises no total while checking, since the list may grow by lap", () => {
    expect(launchWords({ ...run("checking"), total: 8, check_total: 8, checked: 9 })).toBe("Checking 9");
    expect(launchWords({ ...run("checking"), total: 8 })).toBe("Checking 0");
  });
  it("gives only the count when no role is being written", () => {
    expect(launchWords({ ...run("building"), total: 15, built: 14, current: null })).toBe("Packets 14 of 15");
    expect(launchWords({ ...run("building"), total: 15, built: 14 })).toBe("Packets 14 of 15");
  });
  it("says the last note of a stopped run, where the stop is written", () => {
    expect(launchWords({ ...run("stopped"), notes: ["Pulled forward: x", "The app stopped while writing"] }))
      .toBe("The app stopped while writing");
    expect(launchWords({ ...run("stopped"), notes: ["The app stopped"] })).toBe("The app stopped");
    expect(launchWords(run("stopped"))).toBe("Launch stopped");
  });
});
