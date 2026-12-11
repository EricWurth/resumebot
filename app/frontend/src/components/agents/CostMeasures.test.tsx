import { screen } from "@testing-library/react";
import { api } from "../../api/client";
import type { CostMeasures as Cost } from "../../api/types/measures";
import { render } from "../../test-utils";
import CostMeasures from "./CostMeasures";

const labels = { rank: "Ranking roles" };

function answer(over: Partial<Cost> = {}): Cost {
  return { screen: "cost", day: "2026-12-02", jobs: null, sessions: null, yield: null, ...over };
}

function show(a: Cost | Error) {
  vi.spyOn(api, "measureLines").mockImplementation(() => (a instanceof Error ? Promise.reject(a) : Promise.resolve(a as never)));
  return render(<CostMeasures labels={labels} />);
}

describe("CostMeasures", () => {
  afterEach(() => vi.restoreAllMocks());

  it("words where the day went, with dollars only for a Claude job", async () => {
    show(answer({ jobs: [
      { key: "rank", label: "rank", minutes: 130, usd: 3.4, units: null, unit: null },
      { key: "page_look", label: "page_look", minutes: 48, usd: null, units: null, unit: null },
    ] }));
    expect(await screen.findByText("Where the day went: Ranking roles 2 h 10 min, $3.40; page look 48 min.")).toBeInTheDocument();
  });

  it("never shows a dollar sign for a code-only job", async () => {
    show(answer({ jobs: [{ key: "dedupe", label: "dedupe", minutes: 12, usd: null, units: null, unit: null }] }));
    const line = await screen.findByText(/Where the day went/);
    expect(line.textContent).not.toContain("$");
  });

  it("words the session minutes, the busiest kind and the wait", async () => {
    show(answer({ sessions: { minutes: 380, by_kind: [{ kind: "rank", label: "rank", minutes: 125 }], all_busy_wait_minutes: 35 } }));
    expect(
      await screen.findByText("Claude sessions ran 6 h 20 min; busiest: Ranking roles 2 h 5 min. Every session was busy for 35 min while work waited."),
    ).toBeInTheDocument();
  });

  it("leaves the wait clause out when none is recorded", async () => {
    show(answer({ sessions: { minutes: 60, by_kind: [{ kind: "rank", label: "rank", minutes: 60 }], all_busy_wait_minutes: null } }));
    const line = await screen.findByText(/Claude sessions ran/);
    expect(line.textContent).not.toContain("busy for");
  });

  it("words what a Claude dollar bought", async () => {
    show(answer({ yield: [
      { kind: "rank", label: "rank", usd: 4, units: 100, unit: "role", usd_per_unit: 0.04 },
      { kind: "mail", label: "mail", usd: 1, units: 400, unit: "message", usd_per_unit: 0.0025 },
    ] }));
    expect(await screen.findByText("What a Claude dollar bought: role $0.04 each; message $0.003 each.")).toBeInTheDocument();
  });

  it("renders nothing for null parts", async () => {
    const { container } = show(answer());
    await new Promise((r) => setTimeout(r, 0));
    expect(container.querySelector("p")).toBeNull();
  });

  it("renders nothing when the read fails", async () => {
    const { container } = show(new Error("down"));
    await new Promise((r) => setTimeout(r, 0));
    expect(container.querySelector("p")).toBeNull();
  });
});
