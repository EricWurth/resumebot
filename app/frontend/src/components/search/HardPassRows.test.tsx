import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import type { Gate, GateSet, Profile, ProfileSaved } from "../../api/types/profile";
import { profileOf } from "../../state/searchFixtures";
import { createSearchStore, SearchStoreProvider, type SearchApi } from "../../state/searchStore";
import { render } from "../../test-utils";
import { ToastProvider } from "../toast/ToastProvider";
import SearchScreen from "./SearchScreen";

// Edited under PRD 30.12 (the owner, 2026-11-18): Hard pass's button, menu heading and forms say Add a gate, not Add a row.
// Hard pass as one checklist of rows (docs/PRD.md 30.4, the owner, 2026-11-17/18): a tick per row, Add a gate with a form
// whose Save waits until the row is complete, Edit and Remove, and one save for each change. Nobody's real data.

function setup(gates: Partial<GateSet> = {}, stopped: Record<string, number> = { travel: 4 }) {
  const base = profileOf();
  let server: Profile = { ...base, gates: { ...base.gates, ...gates } };
  const api = {
    profile: vi.fn(async () => structuredClone(server)),
    saveProfile: vi.fn(async (part: keyof Profile["versions"], data: unknown): Promise<ProfileSaved> => {
      const version = server.versions[part] + 1;
      server = { ...server, [part]: structuredClone(data), versions: { ...server.versions, [part]: version } };
      return { saved: true, version, profile: structuredClone(server) };
    }),
    profileWhy: vi.fn(),
    profileHistory: vi.fn(async () => ({ kind: "gates", versions: [] })),
    gatesStopped: vi.fn(async () => ({ stopped })),
    roleTrend: vi.fn(async () => ({ total: 0 })),
    agentReady: vi.fn(async () => ({ ready: true, why: null })),
    sites: vi.fn(async () => ({ sites: [], job_systems: [], watch_in_play: false })),
    compExample: vi.fn(async () => {
      throw new Error("no example in this test");
    }),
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
  const saved = (n = 1) => vi.mocked(api.saveProfile).mock.calls[n - 1][1] as GateSet;
  return { api, Screen, saved };
}

const dial = (id: string, fact: string, op: string, value: string | number, kind: Gate["kind"] = "job_fact", extra: Partial<Gate> = {}): Gate => ({
  id, kind, section: kind === "job_fact" ? "posting" : "company", text: "", fact, op, value, roles: [], ...extra,
});

const open = async (ui: ReturnType<typeof setup>) => {
  render(<ui.Screen />, { hash: "#/profile/gates" });
  await screen.findByRole("button", { name: "Employers you pass are stopped" });
};

const addRow = async (kind: RegExp) => {
  fireEvent.click(screen.getByRole("button", { name: "Add a gate" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: kind }));
};

describe("Hard pass as a checklist", () => {
  it("lists one row for each thing it checks, each with its tick, and no section switch", async () => {
    const ui = setup();
    await open(ui);
    expect(screen.getByRole("button", { name: "Employers you pass are stopped" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "At most 2 open applications at one employer" })).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "On: Travel is under a quarter of the time." })).toBeChecked();
    expect(screen.queryByRole("switch", { name: /Company on|Job posting on/ })).not.toBeInTheDocument();
    expect(screen.getByText(/A role is stopped when it fails any row that is ticked/)).toBeInTheDocument();
    expect(screen.getByText("Stopped 4")).toBeInTheDocument();
  });

  it("ticks a sentence row in place with one save, and a row that was stored unticked shows unticked", async () => {
    const ui = setup({ other: [{ id: "a", kind: "rule", section: "responsibilities", text: "Travel is under a quarter of the time.", roles: [] }, { id: "b", kind: "rule", section: "description", text: "Another made-up requirement.", roles: [], on: false }] });
    await open(ui);
    expect(screen.getByRole("checkbox", { name: "On: Another made-up requirement." })).not.toBeChecked();
    fireEvent.click(screen.getByRole("checkbox", { name: "On: Travel is under a quarter of the time." }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().other.map((g) => [g.id, g.on])).toEqual([["a", false], ["b", false]]);
  });

  it("ticks the Employers row through employers_on, and the limit asks before it is turned off", async () => {
    const ui = setup();
    await open(ui);
    fireEvent.click(screen.getByRole("checkbox", { name: "On: Employers you pass are stopped" }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved()).toMatchObject({ employers_on: false });
    fireEvent.click(screen.getByRole("checkbox", { name: "On: At most 2 open applications at one employer" }));
    expect(await screen.findByRole("group", { name: "Before you turn this off" })).toBeInTheDocument();
    expect(ui.api.saveProfile).toHaveBeenCalledTimes(1);
  });

  it("adds a work location: Save waits for a way of working, then saves once, ticked", async () => {
    const ui = setup();
    await open(ui);
    await addRow(/Place/);
    const form = await screen.findByRole("form", { name: /Add a gate: Place/ });
    const save = within(form).getByRole("button", { name: "Save row" });
    expect(save).toBeDisabled();
    fireEvent.click(within(form).getByRole("checkbox", { name: "Remote" }));
    expect(save).toBeEnabled();
    expect(ui.api.saveProfile).not.toHaveBeenCalled();
    fireEvent.click(save);
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().location).toMatchObject({ on: true, remote: { on: true } });
    expect(await screen.findByRole("button", { name: "Work must be remote." })).toBeInTheDocument();
  });

  it("ticks and removes the work location row, keeping what was set", async () => {
    const ui = setup({ location: { on: true, remote: { on: true, locations: ["Madeland"] }, hybrid: { on: false, locations: [] }, in_person: { on: false, locations: [] } } });
    await open(ui);
    fireEvent.click(screen.getByRole("checkbox", { name: /^On: Work must be remote/ }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().location).toMatchObject({ on: false, remote: { on: true, locations: ["Madeland"] } });
    // Moved to the pane (PRD 30.4, the owner, 2026-11-18: Remove is in the opened setting, not on the row): old, Remove on the row; new, Edit the row, then Remove at the pane's head.
    fireEvent.click(screen.getByRole("button", { name: /^Edit Work must be remote/ }));
    fireEvent.click(await screen.findByRole("button", { name: /^Remove Work must be remote/ }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(2));
    expect(ui.saved(2).location).toMatchObject({ remote: { on: false, locations: ["Madeland"] } });
    expect(screen.queryByRole("button", { name: /^Work must be/ })).not.toBeInTheDocument();
  });

  it("edits the work location in its pane: a box saves at once", async () => {
    const ui = setup({ location: { on: true, remote: { on: true, locations: [] }, hybrid: { on: false, locations: [] }, in_person: { on: false, locations: [] } } });
    await open(ui);
    fireEvent.click(screen.getByRole("button", { name: "Edit Work must be remote." }));
    fireEvent.click(within(await screen.findByRole("region", { name: "Work location" })).getByRole("checkbox", { name: "Hybrid" }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().location).toMatchObject({ remote: { on: true }, hybrid: { on: true } });
  });

  it("adds the lowest pay: Save waits for an amount, then saves it ticked", async () => {
    const ui = setup();
    await open(ui);
    await addRow(/Pay/);
    const form = await screen.findByRole("form", { name: /Add a gate: Pay/ });
    const save = within(form).getByRole("button", { name: "Save row" });
    expect(save).toBeDisabled();
    fireEvent.change(within(form).getByLabelText("At least (a year)"), { target: { value: "90000" } });
    expect(save).toBeEnabled();
    fireEvent.click(save);
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().compensation).toMatchObject({ on: true, amount: 90000 });
    expect(await screen.findByRole("button", { name: /^Pay at least 90,000 a year/ })).toBeInTheDocument();
  });

  it("removes the pay row by clearing its amount, and unticks it with one save", async () => {
    const ui = setup({ compensation: { on: true, amount: 80000, against: "maximum", wide_band_ratio: 1.5 } });
    await open(ui);
    fireEvent.click(screen.getByRole("checkbox", { name: /^On: Pay at least 80,000/ }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().compensation).toMatchObject({ on: false, amount: 80000 });
    fireEvent.click(screen.getByRole("button", { name: /^Edit Pay at least 80,000/ }));
    fireEvent.click(await screen.findByRole("button", { name: /^Remove Pay at least 80,000/ }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(2));
    expect(ui.saved(2).compensation.amount).toBeNull();
  });

  it("adds a Required items share only when both boxes say enough, and says it as a sentence", async () => {
    const ui = setup();
    await open(ui);
    await addRow(/Required items share/);
    const form = await screen.findByRole("form", { name: /Add a gate: Required items share/ });
    const save = within(form).getByRole("button", { name: "Save row" });
    expect(save).toBeDisabled();
    fireEvent.change(within(form).getByLabelText("Class of required items"), { target: { value: "U" } });
    expect(save).toBeDisabled();
    fireEvent.change(within(form).getByLabelText("Percent of the required items"), { target: { value: "30" } });
    expect(save).toBeEnabled();
    fireEvent.click(save);
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().other.at(-1)).toMatchObject({ kind: "rule", from_classes: "U", share: 30, on: true });
    expect(await screen.findByRole("button", { name: "Fails when 30% or more of the required items in the posting are Unproven." })).toBeInTheDocument();
  });

  it("edits a Required items share with its two boxes, and keeps the owner's own words if the sentence was theirs", async () => {
    const built = "Fails when 30% or more of the required items in the posting are Unproven.";
    const ui = setup({ other: [{ id: "s", kind: "rule", section: "qualifications", text: built, from_classes: "U", share: 30, roles: [] }, { id: "o", kind: "rule", section: "qualifications", text: "My own words.", from_classes: "T", share: 50, roles: [] }] });
    await open(ui);
    fireEvent.click(screen.getByRole("button", { name: `Edit ${built}` }));
    const pane = await screen.findByRole("region", { name: built });
    fireEvent.change(within(pane).getByLabelText("Class of required items"), { target: { value: "PT" } });
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().other[0]).toMatchObject({ from_classes: "PT", share: 30, text: "Fails when fewer than 30% of the required items in the posting are Proven or Transferable." });
    // The second row keeps the owner's words when its percent changes.
    fireEvent.click(screen.getByRole("button", { name: "Edit Fails when 50% or more of the required items in the posting are Transferable." }));
    const second = await screen.findByRole("region", { name: /50% or more/ });
    fireEvent.change(within(second).getByLabelText("Percent of the required items"), { target: { value: "60" } });
    fireEvent.blur(within(second).getByLabelText("Percent of the required items"));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(2));
    expect(ui.saved(2).other[1]).toMatchObject({ share: 60, text: "My own words." });
  });

  it("adds an employer fact from a fact, a comparison and a value, once complete", async () => {
    const ui = setup();
    await open(ui);
    await addRow(/Employer fact/);
    const form = await screen.findByRole("form", { name: /Add a gate: Employer fact/ });
    const save = within(form).getByRole("button", { name: "Save row" });
    expect(save).toBeDisabled();
    fireEvent.change(within(form).getByLabelText(/The employer/), { target: { value: "fact:employees" } });
    expect(save).toBeDisabled();
    fireEvent.change(within(form).getByLabelText("Must be"), { target: { value: ">=" } });
    fireEvent.change(within(form).getByLabelText("This value"), { target: { value: "50" } });
    fireEvent.click(save);
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().other.at(-1)).toMatchObject({ kind: "employer_fact", fact: "employees", op: ">=", value: "50", on: true });
    expect(await screen.findByRole("button", { name: "The employer's employees at least 50." })).toBeInTheDocument();
  });

  it("adds an employer pick list (size) as the dial's line, and edits it with its boxes", async () => {
    const ui = setup();
    await open(ui);
    await addRow(/Employer fact/);
    const form = await screen.findByRole("form", { name: /Add a gate: Employer fact/ });
    fireEvent.change(within(form).getByLabelText(/The employer/), { target: { value: "dial:size" } });
    expect(within(form).getByRole("button", { name: "Save row" })).toBeDisabled();
    fireEvent.click(within(form).getByRole("checkbox", { name: "Under 10 employees" }));
    fireEvent.click(within(form).getByRole("button", { name: "Save row" }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().other.at(-1)).toMatchObject({ id: "dial-size-must", kind: "employer_fact", fact: "size_band", op: "in", value: "micro" });
    const pane = await screen.findByRole("region", { name: "The employer's size is under 10 employees." });
    fireEvent.click(within(pane).getByRole("checkbox", { name: "10 to 99" }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(2));
    expect(ui.saved(2).other.at(-1)).toMatchObject({ id: "dial-size-must", value: "micro,small" });
  });

  it.each([
    ["Travel", "Travel: the number of percent", "25", { id: "dial-travel-must", fact: "travel_percent", op: "<=", value: 25 }],
    ["Freshness", "Freshness: the number of days", "28", { id: "dial-freshness-must", fact: "posted_days", op: "<=", value: 28 }],
  ])("adds %s as a job fact once its number says enough, and saves it once", async (name, box, typed, expected) => {
    const ui = setup();
    await open(ui);
    await addRow(/Job fact/);
    const form = await screen.findByRole("form", { name: /Add a gate: Job fact/ });
    fireEvent.change(within(form).getByLabelText("Job fact"), { target: { value: expected.id.replace("dial-", "").replace("-must", "") } });
    expect(within(form).getByRole("button", { name: "Save row" })).toBeDisabled();
    fireEvent.change(within(form).getByLabelText(box), { target: { value: typed } });
    fireEvent.click(within(form).getByRole("button", { name: "Save row" }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().other.at(-1)).toMatchObject({ kind: "job_fact", section: "posting", roles: [], on: true, ...expected });
    expect(name).toBeTruthy();
  });

  it("adds Title words with its exceptions, Employer named with nothing to set, and Leads business development once picked", async () => {
    const ui = setup();
    await open(ui);
    await addRow(/Job fact/);
    let form = await screen.findByRole("form", { name: /Add a gate: Job fact/ });
    fireEvent.change(within(form).getByLabelText("Job fact"), { target: { value: "title" } });
    fireEvent.change(within(form).getByLabelText("Title words: the words and phrases"), { target: { value: "intern, trainee" } });
    fireEvent.change(within(form).getByLabelText("Title words: except in these phrases"), { target: { value: "senior intern" } });
    fireEvent.click(within(form).getByRole("button", { name: "Save row" }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().other.at(-1)).toMatchObject({ id: "dial-title-must", fact: "title", op: "excludes", value: "intern, trainee", except_words: "senior intern" });

    await addRow(/Job fact/);
    form = await screen.findByRole("form", { name: /Add a gate: Job fact/ });
    fireEvent.change(within(form).getByLabelText("Job fact"), { target: { value: "employer-named" } });
    expect(within(form).getByRole("button", { name: "Save row" })).toBeEnabled();
    fireEvent.click(within(form).getByRole("button", { name: "Save row" }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(2));
    expect(ui.saved(2).other.at(-1)).toMatchObject({ id: "dial-employer-named-must", fact: "employer_named", op: "=", value: "yes" });

    await addRow(/Job fact/);
    form = await screen.findByRole("form", { name: /Add a gate: Job fact/ });
    fireEvent.change(within(form).getByLabelText("Job fact"), { target: { value: "business-development" } });
    expect(within(form).getByRole("button", { name: "Save row" })).toBeDisabled();
    fireEvent.click(within(form).getByRole("checkbox", { name: "No" }));
    fireEvent.click(within(form).getByRole("button", { name: "Save row" }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(3));
    expect(ui.saved(3).other.at(-1)).toMatchObject({ id: "dial-business-development-must", fact: "leads_bd", op: "in", value: "no" });
  });

  it("offers a job fact only once on a tab, and none of the Prefer-only dials", async () => {
    const ui = setup({ other: [dial("dial-travel-must", "travel_percent", "<=", 25)] });
    await open(ui);
    await addRow(/Job fact/);
    const form = await screen.findByRole("form", { name: /Add a gate: Job fact/ });
    const options = within(form).getAllByRole("option").map((o) => o.textContent);
    expect(options).not.toContain("Travel");
    expect(options).toEqual(expect.arrayContaining(["Title words", "Employer named", "Main work", "Distance from home"]));
    for (const name of ["Pay", "Work mode", "Clearance"]) expect(options).not.toContain(name);
  });

  it("edits a dial row's number when its box is left, with one save that keeps its id and tick", async () => {
    const ui = setup({ other: [dial("dial-travel-must", "travel_percent", "<=", 25, "job_fact", { on: false })] });
    await open(ui);
    fireEvent.click(screen.getByRole("button", { name: "Edit The travel asked is at most 25%." }));
    const pane = await screen.findByRole("region", { name: "The travel asked is at most 25%." });
    const box = within(pane).getByLabelText("Travel: the number of percent");
    fireEvent.change(box, { target: { value: "30" } });
    expect(ui.api.saveProfile).not.toHaveBeenCalled();
    fireEvent.blur(box);
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().other[0]).toMatchObject({ id: "dial-travel-must", value: 30, on: false, kind: "job_fact" });
  });

  it("removes a row from its opened pane (PRD 30.4, moved from the row), no row carries Remove, and the list says Add your first row for a role tab with none", async () => {
    const ui = setup();
    await open(ui);
    expect(screen.queryByRole("button", { name: /^Remove / })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Edit Travel is under a quarter of the time." }));
    fireEvent.click(await screen.findByRole("button", { name: "Remove Travel is under a quarter of the time." }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().other).toEqual([]);
    fireEvent.click(screen.getByRole("button", { name: "Builders" }));
    expect(await screen.findByText("Add your first row.")).toBeInTheDocument();
  });

  it("adds a row on a role's tab for that role alone, and a role's pay is its own", async () => {
    const ui = setup();
    await open(ui);
    fireEvent.click(screen.getByRole("button", { name: "Builders" }));
    await addRow(/Pay/);
    fireEvent.change(await screen.findByLabelText("At least (a year)"), { target: { value: "70000" } });
    fireEvent.click(screen.getByRole("button", { name: "Save row" }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().by_role?.builders.compensation).toMatchObject({ amount: 70000, on: true });
    expect(ui.saved().compensation.amount).toBeNull();
    await addRow(/Job fact/);
    fireEvent.change(await screen.findByLabelText("Job fact"), { target: { value: "employer-named" } });
    fireEvent.click(screen.getByRole("button", { name: "Save row" }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(2));
    expect(ui.saved(2).other.at(-1)).toMatchObject({ id: "dial-employer-named-must-builders", roles: ["builders"] });
  });
});

describe("Hard pass's history", () => {
  it("is the foot of the middle column, after the rows, and not in the pane (PRD 30.13, the owner, 2026-11-18)", async () => {
    const ui = setup();
    await open(ui);
    const list = screen.getByRole("region", { name: "Hard pass" });
    const heading = await within(list).findByRole("heading", { name: /History/ });
    expect(screen.getAllByRole("heading", { name: /History/ })).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Employers you pass are stopped" }).compareDocumentPosition(heading) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Employers you pass are stopped" }));
    expect(screen.getAllByRole("heading", { name: /History/ })).toHaveLength(1);
  });
});

describe("Employers you pass pane", () => {
  it("says where the list is set above the On the list heading (PRD 30.4, the owner, 2026-11-18)", async () => {
    const ui = setup();
    await open(ui);
    fireEvent.click(screen.getByRole("button", { name: "Employers you pass are stopped" }));
    const note = await screen.findByText(/The list is set on the Employers page/);
    const heading = await screen.findByRole("heading", { name: /On the list/ });
    expect(note.compareDocumentPosition(heading) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });
});
