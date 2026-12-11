import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import type { Ask, Group, Profile, ProfileSaved, Scoring } from "../../api/types/profile";
import { profileOf } from "../../state/searchFixtures";
import { createSearchStore, SearchStoreProvider, type SearchApi } from "../../state/searchStore";
import { render } from "../../test-utils";
import { ToastProvider } from "../toast/ToastProvider";
import SearchScreen from "./SearchScreen";

// Prioritization as one checklist of rows (docs/PRD.md 30.6, the owner, 2026-11-17/18): a tick and a weight on each row, Add a
// row with a form whose Save waits until the row is complete, Edit and Remove, and one save for each change. Nobody's real data.

const ask = (id: string, says: string, points: number, more: Partial<Ask> = {}): Ask => ({ id, section: "description", says, points, checked_by: "reader", roles: [], ...more });

function setup(scoring: Partial<Scoring> = {}) {
  const base = profileOf();
  let server: Profile = { ...base, scoring: { ...base.scoring, ...scoring } };
  const api = {
    profile: vi.fn(async () => structuredClone(server)),
    saveProfile: vi.fn(async (part: keyof Profile["versions"], data: unknown): Promise<ProfileSaved> => {
      const version = server.versions[part] + 1;
      server = { ...server, [part]: structuredClone(data), versions: { ...server.versions, [part]: version } };
      return { saved: true, version, profile: structuredClone(server) };
    }),
    profileWhy: vi.fn(),
    profileHistory: vi.fn(async () => ({ kind: "scoring", versions: [] })),
    gatesStopped: vi.fn(async () => ({ stopped: {} })),
    roleTrend: vi.fn(async () => ({ total: 0 })),
    agentReady: vi.fn(async () => ({ ready: true, why: null })),
    sites: vi.fn(async () => ({ sites: [], job_systems: [], watch_in_play: false })),
    fitsNone: vi.fn(async () => ({ pursued: { count: 0, items: [] }, this_week: { count: 0, items: [] } })),
  } as unknown as SearchApi;
  const store = createSearchStore({ api, openLive: (_e, onState) => (onState("open"), { close: () => {} }), resiteMs: 0 });
  function Screen() {
    const [s] = useState(store);
    return (
      <ToastProvider>
        <SearchStoreProvider store={s}>
          <SearchScreen />
        </SearchStoreProvider>
      </ToastProvider>
    );
  }
  const saved = (n = 1) => vi.mocked(api.saveProfile).mock.calls[n - 1][1] as Scoring;
  return { api, Screen, saved };
}

const open = async (ui: ReturnType<typeof setup>) => {
  render(<ui.Screen />, { hash: "#/profile/scoring" });
  await screen.findByRole("button", { name: "The role leads a team" });
};

const addRow = async (kind: RegExp) => {
  fireEvent.click(screen.getByRole("button", { name: "Add a row" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: kind }));
};

const EMPLOYEES: Ask = ask("big", "x", 3, { section: "company", checked_by: "app", fact: "employees", op: ">=", value: "1000" });

describe("Prioritization as a checklist", () => {
  it("lists one row for each thing it weighs, each with its tick and weight, the two requirement rows first, and no section switch", async () => {
    const ui = setup({ asks: [ask("team", "The role leads a team", 2), EMPLOYEES] });
    await open(ui);
    const titles = within(screen.getByRole("region", { name: "Prioritization" }))
      .getAllByRole("listitem")
      .map((li) => li.querySelector("button")?.textContent);
    // Edited under PRD 30.12 (the owner, 2026-11-18): the two queue rows come first, so the list starts with them, then the match line
    // (old: the match line was the first item; new: it is the third, after the two age rows).
    // Edited under PRD 30.13: the history is now the last list item, with no button, so it reads undefined here; the test below pins it.
    // Edited under the owner's 2026-11-21 ask (fresh days and percent are settings): a third queue row, the fresh bonus, comes
    // after the two age rows, so the rest starts at index 4 (old: 3).
    expect(titles.slice(0, 3)).toEqual(["A posting found in the last 72 hours", "A posting older than 30 days", "A posting no older than 14 days"]);
    expect(titles.slice(4)).toEqual(["Required items are graded", "Preferred items are graded", "The employer's employees at least 1000.", "The role leads a team", undefined]);
    expect(screen.getByRole("checkbox", { name: "On: The role leads a team" })).toBeChecked();
    // Edited under PRD 30.6 (the owner, 2026-11-18: the weight is IN the setting): old, the row held a weight box; new, the row
    // holds none (the weight shows once in the lead badge) and the pane has it, pinned by the tests below.
    expect(screen.queryByLabelText("Weight for The role leads a team")).not.toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Prioritization" })).queryAllByRole("spinbutton")).toHaveLength(0);
    expect(screen.queryByRole("switch", { name: /Company on|Qualifications on|Preferred on/ })).not.toBeInTheDocument();
    expect(screen.getByText("Roles not yet read are ordered by the first quick rank.")).toBeInTheDocument();
    expect(screen.queryByText("Add your first row.")).not.toBeInTheDocument();
  });

  it("says Add your first row while there is no row of its own", async () => {
    const ui = setup({ asks: [] });
    render(<ui.Screen />, { hash: "#/profile/scoring" });
    expect(await screen.findByText("Add your first row.")).toBeInTheDocument();
  });

  it("ticks an ask in place with one save, and a row stored unticked shows unticked", async () => {
    const ui = setup({ asks: [ask("team", "The role leads a team", 2), ask("remote", "The role is remote", 1, { on: false })] });
    await open(ui);
    expect(screen.getByRole("checkbox", { name: "On: The role is remote" })).not.toBeChecked();
    fireEvent.click(screen.getByRole("checkbox", { name: "On: The role leads a team" }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().asks.map((a) => [a.id, a.on, a.points])).toEqual([["team", false, 2], ["remote", false, 1]]);
  });

  it("ticks the Required row through required_on, turning the setting on and leaving Preferred unticked", async () => {
    const ui = setup();
    await open(ui);
    expect(screen.getByRole("checkbox", { name: "On: Required items are graded" })).not.toBeChecked();
    fireEvent.click(screen.getByRole("checkbox", { name: "On: Required items are graded" }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().grade_requirements).toMatchObject({ on: true, required_on: true, preferred_on: false, required_proven: 2, required_unproven: -2 });
    await waitFor(() => expect(screen.getByRole("checkbox", { name: "On: Required items are graded" })).toBeChecked());
    expect(screen.getByRole("checkbox", { name: "On: Preferred items are graded" })).not.toBeChecked();
  });

  it("edits a weight in the opened row's pane when the box is left, from 0 up: one save, and a minus is not taken (moved from the row, PRD 30.6)", async () => {
    const ui = setup({ asks: [ask("team", "The role leads a team", 2)] });
    await open(ui);
    fireEvent.click(screen.getByRole("button", { name: "Edit The role leads a team" }));
    const box = screen.getByLabelText("Weight for The role leads a team");
    expect(box).toHaveAttribute("min", "0");
    fireEvent.change(box, { target: { value: "5" } });
    expect(ui.api.saveProfile).not.toHaveBeenCalled();
    fireEvent.blur(box);
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().asks[0]).toMatchObject({ id: "team", points: 5 });
    fireEvent.change(box, { target: { value: "-3" } });
    fireEvent.blur(box);
    expect(ui.api.saveProfile).toHaveBeenCalledTimes(1);
  });

  it("shows a weight stored below 0 as stored and says it earns nothing", async () => {
    const ui = setup({ asks: [ask("team", "The role leads a team", -2)] });
    await open(ui);
    fireEvent.click(screen.getByRole("button", { name: "Edit The role leads a team" }));
    expect(screen.getByLabelText("Weight for The role leads a team")).toHaveValue(-2);
    expect(screen.getByText("Earns nothing")).toBeInTheDocument();
  });

  it("removes a row from its opened pane with one save, and no row carries Remove (PRD 30.6, the owner, 2026-11-18; moved from the row)", async () => {
    const ui = setup({ asks: [ask("team", "The role leads a team", 2), EMPLOYEES] });
    await open(ui);
    expect(screen.queryByRole("button", { name: /^Remove / })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Edit The role leads a team" }));
    fireEvent.click(await screen.findByRole("button", { name: "Remove The role leads a team" }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().asks.map((a) => a.id)).toEqual(["big"]);
  });

  it("adds an employer fact: Save waits for a fact, a value and a weight, then saves once, ticked, decided by the app", async () => {
    const ui = setup();
    await open(ui);
    await addRow(/^Fact/);
    const form = await screen.findByRole("form", { name: "Add a row: Fact" });
    const save = within(form).getByRole("button", { name: "Save row" });
    expect(save).toBeDisabled();
    fireEvent.change(within(form).getByLabelText("Fact"), { target: { value: "emp:employees" } });
    fireEvent.change(within(form).getByLabelText("This value"), { target: { value: "500" } });
    expect(save).toBeDisabled();
    fireEvent.change(within(form).getByLabelText(/^Weight/), { target: { value: "0" } });
    expect(save).toBeDisabled();
    fireEvent.change(within(form).getByLabelText(/^Weight/), { target: { value: "4" } });
    expect(save).toBeEnabled();
    expect(ui.api.saveProfile).not.toHaveBeenCalled();
    fireEvent.click(save);
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().asks.at(-1)).toMatchObject({ section: "company", checked_by: "app", fact: "employees", op: "=", value: "500", points: 4, on: true, roles: [] });
    expect(await screen.findByRole("button", { name: "The employer's employees is 500." })).toBeInTheDocument();
  });

  it("adds a measured fact from its own value box, and a posting's age and the likely ask as asks the app decides", async () => {
    const ui = setup();
    await open(ui);
    await addRow(/^Fact/);
    let form = await screen.findByRole("form", { name: "Add a row: Fact" });
    fireEvent.change(within(form).getByLabelText("Fact"), { target: { value: "dial:distance" } });
    fireEvent.change(within(form).getByLabelText("Distance from home: the number of miles"), { target: { value: "30" } });
    fireEvent.change(within(form).getByLabelText(/^Weight/), { target: { value: "2" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save row" }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().asks.at(-1)).toMatchObject({ id: "dial-distance", fact: "distance_miles", op: "<=", value: 30, points: 2, section: "posting", checked_by: "app" });

    await addRow(/^Fact/);
    form = await screen.findByRole("form", { name: "Add a row: Fact" });
    fireEvent.change(within(form).getByLabelText("Fact"), { target: { value: "age" } });
    fireEvent.change(within(form).getByLabelText("Which way"), { target: { value: "within" } });
    fireEvent.change(within(form).getByLabelText("Days"), { target: { value: "0" } });
    fireEvent.change(within(form).getByLabelText(/^Weight/), { target: { value: "1" } });
    expect(within(form).getByRole("button", { name: "Save row" })).toBeDisabled(); // within the last 0 days is no time at all
    fireEvent.change(within(form).getByLabelText("Days"), { target: { value: "3" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save row" }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(2));
    expect(ui.saved(2).asks.at(-1)).toMatchObject({ days: 3, above: false, points: 1, checked_by: "app", says: "The posting was posted within the last 3 days." });

    await addRow(/^Fact/);
    form = await screen.findByRole("form", { name: "Add a row: Fact" });
    fireEvent.change(within(form).getByLabelText("Fact"), { target: { value: "pay" } });
    fireEvent.change(within(form).getByLabelText("Pay a year"), { target: { value: "120000" } });
    fireEvent.change(within(form).getByLabelText(/^Weight/), { target: { value: "2" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save row" }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(3));
    expect(ui.saved(3).asks.at(-1)).toMatchObject({ amount: 120000, above: true, points: 2, section: "compensation", checked_by: "app" });
  });

  it("adds Tiers: Save waits for a fact and two levels with a weight each, then saves one row, best level first", async () => {
    const ui = setup();
    await open(ui);
    await addRow(/^Tiers/);
    const form = await screen.findByRole("form", { name: "Add a row: Tiers" });
    const save = within(form).getByRole("button", { name: "Save row" });
    expect(save).toBeDisabled();
    fireEvent.change(within(form).getByLabelText("Fact"), { target: { value: "emp:employees" } });
    fireEvent.change(within(form).getByLabelText("Level 1 number"), { target: { value: "100" } });
    fireEvent.change(within(form).getByLabelText("Level 1 weight"), { target: { value: "1" } });
    fireEvent.change(within(form).getByLabelText("Level 2 number"), { target: { value: "1000" } });
    expect(save).toBeDisabled();
    fireEvent.change(within(form).getByLabelText("Level 2 weight"), { target: { value: "3" } });
    expect(save).toBeEnabled();
    fireEvent.click(save);
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    const group = ui.saved().groups?.[0] as Group;
    expect(group).toMatchObject({ kind: "best", on: true, section: "company" });
    expect(group.members.map((m) => [m.value, m.points, m.fact, m.op, m.checked_by])).toEqual([[1000, 3, "employees", ">=", "app"], [100, 1, "employees", ">=", "app"]]);
  });

  it("opens a Tiers row in the pane with its levels, each weight from 0, and ticks and removes it as a row", async () => {
    const tiers: Group = {
      id: "t", kind: "best", section: "company", roles: [], points: 0,
      members: [
        ask("t-1", "The employer has 1000 or more employees", 3, { section: "company", checked_by: "app", fact: "employees", op: ">=", value: "1000" }),
        ask("t-2", "The employer has 100 or more employees", 1, { section: "company", checked_by: "app", fact: "employees", op: ">=", value: "100" }),
      ],
    };
    const ui = setup({ asks: [], groups: [tiers] });
    render(<ui.Screen />, { hash: "#/profile/scoring" });
    const row = await screen.findByRole("button", { name: "Tiers: employees, the best level met counts once" });
    fireEvent.click(row);
    const pane = await screen.findByRole("group", { name: "Tiers" });
    expect(within(pane).getByLabelText("Weight for The employer has 1000 or more employees")).toHaveAttribute("min", "0");
    // One Remove for the row, in the pane head; the editor has no second one at its foot.
    expect(screen.getAllByRole("button", { name: /^Remove Tiers/ })).toHaveLength(1);
    fireEvent.click(screen.getByRole("checkbox", { name: /^On: Tiers: employees/ }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect((ui.saved().groups?.[0] as Group).on).toBe(false);
  });

  it("offers Fact and Tiers on add, and not an Any of or a Required items share", async () => {
    const ui = setup();
    await open(ui);
    fireEvent.click(screen.getByRole("button", { name: "Add a row" }));
    const items = (await screen.findAllByRole("menuitem")).map((i) => i.textContent);
    expect(items).toHaveLength(2);
    expect(items[0]).toMatch(/^Fact/);
    expect(items[1]).toMatch(/^Tiers/);
  });

  it("shows a row for a posting age, a pay and an any-of already stored, each ticked and weighed", async () => {
    const ui = setup({
      asks: [
        ask("fresh", "x", 2, { section: "posting", checked_by: "app", days: 7, above: false }),
        ask("rich", "x", 1, { section: "compensation", checked_by: "app", amount: 150000, above: true }),
        ask("resp", "Matches the role's responsibilities", 3, { derived: "responsibilities" }),
      ],
      groups: [{ id: "any1", kind: "any", section: "company", roles: [], points: 2, members: [ask("m1", "Owned by a nonprofit", 0, { section: "company" }), ask("m2", "Owned by a college", 0, { section: "company" })] }],
    });
    render(<ui.Screen />, { hash: "#/profile/scoring" });
    expect(await screen.findByRole("button", { name: "The posting was posted within the last 7 days." })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "The likely ask is over 150,000 a year." })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Follows Responsibilities" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Any of these: Owned by a nonprofit" })).toBeInTheDocument();
    // Moved to the pane (PRD 30.6): the any-of row's weight is the box at its head in the opened row.
    fireEvent.click(screen.getByRole("button", { name: "Any of these: Owned by a nonprofit" }));
    expect(await screen.findByLabelText(/^Weight for the row: /)).toHaveValue(2);
    expect(screen.queryByLabelText("Weight for Any of these: Owned by a nonprofit")).not.toBeInTheDocument();
  });
});

describe("the queue's age numbers are two rows at the top of Prioritization", () => {
  // docs/PRD.md 30.12 (the owner, 2026-11-18): these tests moved here from the four boxes at the foot of the list (old
  // behaviour: four boxes saved when left; new: two rows with a tick, a weight and an Edit sentence, one save per edit).
  const saved = (ui: ReturnType<typeof setup>, n = 1) => vi.mocked(ui.api.saveProfile).mock.calls[n - 1];

  it("shows the two rows first with the stored numbers as +N and -N, and no Remove", async () => {
    const ui = setup({ asks: [ask("team", "The role leads a team", 2)] });
    await open(ui);
    const rows = screen.getAllByRole("listitem");
    expect(within(rows[0]).getByRole("button", { name: "A posting found in the last 72 hours" })).toBeInTheDocument();
    expect(within(rows[1]).getByRole("button", { name: "A posting older than 30 days" })).toBeInTheDocument();
    expect(within(rows[0]).getByText("+20")).toBeInTheDocument();
    expect(within(rows[1]).getByText("-21")).toBeInTheDocument();
    expect(screen.queryByLabelText("Weight for A posting found in the last 72 hours")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Weight for A posting older than 30 days")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove A posting older than 30 days" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove A posting found in the last 72 hours" })).not.toBeInTheDocument();
  });

  it("saves a queue number edited through Edit as the next Settings version, keeping the rest", async () => {
    const ui = setup();
    await open(ui);
    fireEvent.click(screen.getByRole("button", { name: "Edit A posting older than 30 days" }));
    const box = await screen.findByLabelText("Points a stale posting loses");
    fireEvent.change(box, { target: { value: "25" } });
    fireEvent.blur(box);
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    const [part, data] = saved(ui);
    expect(part).toBe("settings");
    expect(data).toMatchObject({ stale_days: 30, stale_penalty: 25, golden_hours: 72, golden_bonus: 20 });
  });

  it("Edit opens the sentence with hours and points, and a change is one save", async () => {
    const ui = setup();
    await open(ui);
    fireEvent.click(screen.getByRole("button", { name: "Edit A posting found in the last 72 hours" }));
    const hours = await screen.findByLabelText("Hours a posting is new");
    expect(hours).toHaveValue(72);
    expect(screen.getByLabelText("Points a new posting gains")).toHaveValue(20);
    fireEvent.change(hours, { target: { value: "48" } });
    fireEvent.blur(hours);
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(saved(ui)[1]).toMatchObject({ golden_hours: 48, golden_bonus: 20, stale_days: 30, stale_penalty: 21 });
    fireEvent.click(screen.getByRole("button", { name: "Edit A posting older than 30 days" }));
    expect(await screen.findByLabelText("Days before a posting is stale")).toHaveValue(30);
    expect(screen.getByLabelText("Points a stale posting loses")).toHaveValue(21);
  });

  it("shows the fresh bonus as a row with no tick, and Edit saves its days and percent as the next Settings version", async () => {
    const ui = setup();
    await open(ui);
    expect(screen.getByText("+6")).toBeInTheDocument();
    expect(screen.queryByRole("checkbox", { name: /On: A posting no older than/ })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Edit A posting no older than 14 days" }));
    const days = await screen.findByLabelText("Days a posting is fresh");
    expect(days).toHaveValue(14);
    expect(screen.getByLabelText("Percent a fresh posting gains")).toHaveValue(6);
    fireEvent.change(days, { target: { value: "30" } });
    fireEvent.blur(days);
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(saved(ui)[0]).toBe("settings");
    expect(saved(ui)[1]).toMatchObject({ fresh_days: 30, fresh_bonus: 6, stale_days: 30 });
  });

  it("takes a fresh bonus of 0 and no fresh window under one day", async () => {
    const ui = setup();
    await open(ui);
    fireEvent.click(screen.getByRole("button", { name: "Edit A posting no older than 14 days" }));
    const bonus = await screen.findByLabelText("Percent a fresh posting gains");
    fireEvent.change(bonus, { target: { value: "0" } });
    fireEvent.blur(bonus);
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(saved(ui)[1]).toMatchObject({ fresh_bonus: 0, fresh_days: 14 });
    const days = screen.getByLabelText("Days a posting is fresh");
    fireEvent.change(days, { target: { value: "0" } });
    fireEvent.blur(days);
    expect(ui.api.saveProfile).toHaveBeenCalledTimes(1);
  });

  it("does not save a number outside its limits", async () => {
    const ui = setup();
    await open(ui);
    fireEvent.click(screen.getByRole("button", { name: "Edit A posting older than 30 days" }));
    const box = await screen.findByLabelText("Days before a posting is stale");
    fireEvent.change(box, { target: { value: "0" } });
    fireEvent.blur(box);
    expect(ui.api.saveProfile).not.toHaveBeenCalled();
  });

  it("does not save queue points above 100 typed in the Edit sentence", async () => {
    const ui = setup();
    await open(ui);
    fireEvent.click(screen.getByRole("button", { name: "Edit A posting found in the last 72 hours" }));
    const box = await screen.findByLabelText("Points a new posting gains");
    fireEvent.change(box, { target: { value: "250" } });
    fireEvent.blur(box);
    expect(ui.api.saveProfile).not.toHaveBeenCalled();
  });

  it("is on today and a tick saves it off with the numbers kept", async () => {
    const ui = setup();
    await open(ui);
    const tick = screen.getByRole("checkbox", { name: "On: A posting older than 30 days" });
    expect(tick).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "On: A posting found in the last 72 hours" })).toBeChecked();
    fireEvent.click(tick);
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(saved(ui)[1]).toMatchObject({ stale_on: false, stale_days: 30, stale_penalty: 21, golden_hours: 72, golden_bonus: 20 });
  });
});

describe("Prioritization's history", () => {
  it("is the foot of the middle column, after the rows, and not in the pane (PRD 30.13, the owner, 2026-11-18)", async () => {
    const ui = setup();
    await open(ui);
    const list = screen.getByRole("region", { name: "Prioritization" });
    const heading = await within(list).findByRole("heading", { name: /History/ });
    expect(screen.getAllByRole("heading", { name: /History/ })).toHaveLength(1);
    expect(screen.getByRole("button", { name: "The role leads a team" }).compareDocumentPosition(heading) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "The role leads a team" }));
    expect(screen.getAllByRole("heading", { name: /History/ })).toHaveLength(1);
  });
});

describe("the rough worth shown on each row", () => {
  it("says each row's weight and worth in its meta line, with the note under the intro", async () => {
    const ui = setup({ asks: [ask("team", "The role leads a team", 3), ask("rest", "The role is remote", 7)], match_weight: 0.5 });
    await open(ui);
    const region = screen.getByRole("region", { name: "Prioritization" });
    expect(within(region).getByText("+3 \u00b7 about 15 of 100")).toBeInTheDocument();
    expect(within(region).getAllByText(/counts in the fit, not the queue order/)).toHaveLength(2);
    expect(within(region).getByText(/Worth assumes every answer is known/)).toBeInTheDocument();
  });
  it("shows a graded row's whole worth meta where it can wrap, not cut off", async () => {
    const ui = setup({ asks: [ask("team", "The role leads a team", 3)], match_weight: 0.5 });
    await open(ui);
    const region = screen.getByRole("region", { name: "Prioritization" });
    const metas = within(region).getAllByText(/counts in the fit, not the queue order$/);
    expect(metas.length).toBeGreaterThan(0);
    for (const m of metas) expect(m).toHaveClass("fi-ss-meta-whole");
  });
  it("joins an automatic row's meta and its worth with a middle dot", async () => {
    const ui = setup({ asks: [ask("team", "The role leads a team", 2), ask("auto", "The role is remote", 3, { checked_by: "app" })], match_weight: 0.5 });
    await open(ui);
    const region = screen.getByRole("region", { name: "Prioritization" });
    expect(within(region).getByText(/^Automatic · \+3 · about \d+ of 100$/)).toBeInTheDocument();
  });
});
