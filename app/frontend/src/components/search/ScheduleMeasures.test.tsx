import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { Mission, MissionPageBrowser } from "../../api/types/agents";
import { render } from "../../test-utils";
import ScheduleMeasures from "./ScheduleMeasures";

// The lines under a grid on the Schedule tab (docs/PRD.md 25.14): a mission's last run, the page browser's day, the hours it
// did not run. Made-up data.

const browser = (o: Partial<MissionPageBrowser> = {}): MissionPageBrowser =>
  ({ looks: 38, found: 12, would_not_load: 3, let_go: 4, seconds_per_look: 61, busy_seconds: 900, waiting_seconds: 4000, ...o });
const run = (o: Record<string, unknown> = {}, counts: Record<string, unknown> | null = {}) => ({
  id: "r1", started_by: "schedule", started_at: "2026-11-29T03:00:00+00:00", ended_at: null, outcome: "done", summary: "", search_run: null,
  instances: [], progress: null, stopped: null,
  counts: counts && { seconds: 840, items: 20, page_loads: 55, usd: 0.42, idle: false, ...counts }, ...o,
});
const mission = (o: Record<string, unknown> = {}) => ({ key: "read_boards", name: "Read the employers' boards", state: "on", last_run: null, today: null, ...o }) as unknown as Mission;
const show = (m: Mission | undefined, paused = false) => render(<ScheduleMeasures mission={m} paused={paused} />);

describe("ScheduleMeasures", () => {
  it("writes the last run's length, items and dollars, and never its page loads", () => {
    show(mission({ last_run: run() }));
    const line = screen.getByText(/^Last run .*: ran 14 min, 20 items, \$0\.42\.$/);
    expect(line).toHaveClass("fi-ss-measure");
    expect(line.textContent).not.toMatch(/55|page/i);
  });

  it("says an idle run had nothing to do, with no dollars", () => {
    show(mission({ last_run: run({}, { idle: true, usd: 0.1 }) }));
    expect(screen.getByText(/^Last run .*: nothing to do\.$/)).toBeInTheDocument();
    expect(screen.queryByText(/\$/)).toBeNull();
  });

  it("leaves out a part that is null or zero", () => {
    show(mission({ last_run: run({}, { seconds: null, items: 0, usd: null }) }));
    expect(screen.getByText(/^Last run .* [ap]m\.$/)).toBeInTheDocument();
    expect(screen.queryByText(/ran |items|\$/)).toBeNull();
  });

  it("shows a failed run's own summary", () => {
    show(mission({ last_run: run({ outcome: "failed", summary: "the database was busy" }) }));
    expect(screen.getByText(/failed: the database was busy$/)).toBeInTheDocument();
  });

  it("writes the page browser's day in one line, with no seconds a look, busy or waiting time", () => {
    show(mission({ today: { page_browser: browser(), skips: [] } }));
    expect(screen.getByText("Page browser today: 38 looks (12 found, 3 would not load, 4 let go).")).toBeInTheDocument();
    expect(screen.queryByText(/61|busy|waiting|900|4,000/)).toBeNull();
  });

  it("leaves out the looks clause when there were none but pages were found", () => {
    show(mission({ today: { page_browser: browser({ looks: 0, found: 3, would_not_load: 0, let_go: 1 }), skips: [] } }));
    expect(screen.getByText("Page browser today: 3 found, 1 let go.")).toBeInTheDocument();
    expect(screen.queryByText(/0 looks/)).toBeNull();
  });

  it("leaves the page browser line out when it did nothing", () => {
    show(mission({ today: { page_browser: browser({ looks: 0, found: 0, would_not_load: 0, let_go: 0, seconds_per_look: null }), skips: [] } }));
    expect(screen.queryByText(/Page browser/)).toBeNull();
  });

  it("shows up to three missed hours as the server wrote them, each marked", () => {
    const skips = [1, 2, 3, 4].map((n) => ({ at: `2026-11-29T0${n}:00:00+00:00`, why: `reason ${n}` }));
    show(mission({ today: { skips } }));
    const lines = screen.getAllByText(/^Did not run at /);
    expect(lines).toHaveLength(3);
    expect(lines.map((l) => l.textContent?.split(": ")[1])).toEqual(["reason 1", "reason 2", "reason 3"]);
    for (const l of lines) expect(l).toHaveClass("is-skip");
  });

  it("shows no missed hour for a paused mission", () => {
    show(mission({ state: "paused", today: { skips: [{ at: "2026-11-29T03:00:00+00:00", why: "held" }] } }));
    expect(screen.queryByText(/Did not run/)).toBeNull();
  });

  it("shows no missed hour while search activity is paused", () => {
    show(mission({ today: { skips: [{ at: "2026-11-29T03:00:00+00:00", why: "held" }] } }), true);
    expect(screen.queryByText(/Did not run/)).toBeNull();
  });

  it("renders nothing for a mission with no run, no day and no missed hour", () => {
    expect(show(mission()).container).toBeEmptyDOMElement();
    expect(show(undefined).container).toBeEmptyDOMElement();
  });

  const backlog = (kinds: object[]) => ({ today: { backlog: { kinds }, skips: [] } });
  const read = { kind: "read", label: "reads", waiting: 120, oldest_hours: 14, per_hour: 10, nights_to_clear: 3 };

  it("writes what waits in the browser queue, its oldest age, the rate and the nights to clear", () => {
    show(mission(backlog([read])));
    expect(screen.getByText("Waiting: 120 reads (oldest 14 h), about 10 an hour, about 3 nights to clear")).toBeInTheDocument();
  });

  it("joins one clause for each kind with a semicolon", () => {
    show(mission(backlog([read, { kind: "source", label: "source", waiting: 1, oldest_hours: 2, per_hour: 0.5, nights_to_clear: 1 }])));
    expect(screen.getByText(/; 1 source \(oldest 2 h\), about 0\.5 an hour, about 1 night to clear$/)).toBeInTheDocument();
  });

  it("drops the parts it does not know", () => {
    show(mission(backlog([{ ...read, oldest_hours: null, per_hour: null, nights_to_clear: null }])));
    expect(screen.getByText("Waiting: 120 reads")).toBeInTheDocument();
  });

  it("leaves the backlog line out when it is absent or nothing waits", () => {
    const { unmount } = show(mission({ today: { skips: [] } }));
    expect(screen.queryByText(/Waiting/)).toBeNull();
    unmount();
    show(mission(backlog([{ ...read, waiting: 0 }])));
    expect(screen.queryByText(/Waiting/)).toBeNull();
  });
});
