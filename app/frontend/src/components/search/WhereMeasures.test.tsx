import { screen } from "@testing-library/react";
import { api } from "../../api/client";
import type { WhereMeasures as Where } from "../../api/types/measures";
import { render } from "../../test-utils";
import WhereMeasures from "./WhereMeasures";

function answer(over: Partial<Where> = {}): Where {
  return { screen: "where", day: "2026-12-02", site_learning: null, refusals: null, ...over };
}
const learning = (o: Partial<NonNullable<Where["site_learning"]>> = {}) =>
  ({ started: 4, learned: 3, given_up: 1, waiting: 5, usd_per_learned: 0.42, days_to_readable: 2, ...o });
const refusals = (o: Partial<NonNullable<Where["refusals"]>> = {}) =>
  ({ newly_stopped: 2, lifted: 0, waiting_behind_stop: 14, robots_unread: 6, ...o });

function show(a: Where | Error) {
  vi.spyOn(api, "measureLines").mockImplementation(() => (a instanceof Error ? Promise.reject(a) : Promise.resolve(a as never)));
  return render(<WhereMeasures />);
}

describe("WhereMeasures", () => {
  afterEach(() => vi.restoreAllMocks());

  it("words what learning sites came to and cost", async () => {
    show(answer({ site_learning: learning() }));
    const line = await screen.findByText("Learning sites today: 3 learned, 1 given up, 5 waiting; $0.42 for each site it worked on, about 2 days from adding to readable.");
    expect(line).toHaveClass("fi-ss-measure");
  });

  it("drops a zero clause and a missing dollar or day figure", async () => {
    show(answer({ site_learning: learning({ given_up: 0, waiting: 0, usd_per_learned: null, days_to_readable: null }) }));
    expect(await screen.findByText("Learning sites today: 3 learned.")).toBeInTheDocument();
  });

  it("words what refusals held back", async () => {
    show(answer({ refusals: refusals() }));
    expect(await screen.findByText("Held back by refusals: 2 sites newly stopped, 14 reads waiting behind a stop, 6 boards left unread by robots.txt.")).toBeInTheDocument();
  });

  it("says one site in the singular and leaves out zero clauses", async () => {
    show(answer({ refusals: refusals({ newly_stopped: 1, waiting_behind_stop: 0, robots_unread: 0 }) }));
    expect(await screen.findByText("Held back by refusals: 1 site newly stopped.")).toBeInTheDocument();
  });

  it("leaves the line out when every clause is zero or the part is null", async () => {
    const { container } = show(answer({ site_learning: learning({ learned: 0, given_up: 0, waiting: 0 }), refusals: refusals({ newly_stopped: 0, waiting_behind_stop: 0, robots_unread: 0 }) }));
    await new Promise((r) => setTimeout(r, 0));
    expect(container.querySelector(".fi-ss-measure")).toBeNull();
  });

  it("renders nothing when the read fails", async () => {
    const { container } = show(new Error("down"));
    await new Promise((r) => setTimeout(r, 0));
    expect(container.querySelector(".fi-ss-measure")).toBeNull();
  });
});
