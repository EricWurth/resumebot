// Hard pass in four stages, in the order the app checks, and its terms gate (docs/PRD.md 30.4 and 30.12, the owner, 2026-11-18). Made-up data only.
import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import type { Gate, GateSet, Profile, ProfileSaved } from "../../api/types/profile";
import { profileOf } from "../../state/searchFixtures";
import { createSearchStore, SearchStoreProvider, type SearchApi } from "../../state/searchStore";
import { render } from "../../test-utils";
import { ToastProvider } from "../toast/ToastProvider";
import { DIALS, dialGate } from "./dials";
import SearchScreen from "./SearchScreen";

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

const rule = (id: string, text: string, section: Gate["section"]): Gate => ({ id, kind: "rule", section, text, roles: [] });
const terms = (id: string, part: NonNullable<Gate["part"]>, list: string[], extra: Partial<Gate> = {}): Gate => ({
  id, kind: "posting_terms", section: part, text: "", part, terms: list, claude_check: false, roles: [], ...extra,
});

const open = async (ui: ReturnType<typeof setup>) => {
  render(<ui.Screen />, { hash: "#/profile/gates" });
  await screen.findByRole("button", { name: "Employers you pass are stopped" });
};

const addRow = async (kind: RegExp) => {
  fireEvent.click(screen.getByRole("button", { name: "Add a gate" }));
  fireEvent.click(await screen.findByRole("menuitem", { name: kind }));
};

const list = () => screen.getByRole("region", { name: "Hard pass" });
const STAGE_NAMES = ["When the job is found", "When the posting is read", "After the employer is researched or the role analysed", "All the time"];
const headingsOf = () => within(list()).getAllByRole("heading", { level: 3 }).map((h) => h.textContent ?? "").filter((t) => STAGE_NAMES.includes(t));
const jobFact = (id: string, dial: string, value: string | number): Gate => dialGate(DIALS.find((d) => d.id === dial)!, value, "", [], id);

describe("Hard pass in four stages", () => {
  it("lists rows under the four stages in the order the app checks, each row in the stage it is decided in, and the limit alone in All the time", async () => {
    const ui = setup({
      other: [
        rule("q", "A made-up qualification rule.", "qualifications"),
        terms("r", "responsibilities", ["alpha"]),
        { ...rule("share", "", "description"), from_classes: "U", share: 40 },
        jobFact("yrs", "experience", 5),
        jobFact("ttl", "title", "vice president"),
      ],
      location: { on: true, remote: { on: true, locations: [] }, hybrid: { on: false, locations: [] }, in_person: { on: false, locations: [] } },
    });
    await open(ui);
    expect(headingsOf()).toEqual(STAGE_NAMES);
    const texts = within(list()).getAllByRole("listitem").map((li) => li.textContent ?? "");
    const at = (needle: string) => texts.findIndex((t) => t.includes(needle));
    const heading = (name: string) => texts.findIndex((t) => t === name);
    // Found: Employers you pass, the place, then the job fact Title words; read: the sentence, the terms gate, the years; researched: the share.
    expect(heading(STAGE_NAMES[0])).toBeLessThan(at("Employers you pass"));
    expect(at("Employers you pass")).toBeLessThan(at("Work must be remote"));
    expect(at("Work must be remote")).toBeLessThan(heading(STAGE_NAMES[1]));
    expect(heading(STAGE_NAMES[1])).toBeLessThan(at("made-up qualification rule"));
    expect(at("made-up qualification rule")).toBeLessThan(at("Stop when the responsibilities"));
    expect(at("Stop when the responsibilities")).toBeLessThan(heading(STAGE_NAMES[2]));
    expect(heading(STAGE_NAMES[2])).toBeLessThan(heading(STAGE_NAMES[3]));
    expect(heading(STAGE_NAMES[3])).toBeLessThan(at("open application"));
  });

  it("puts a job fact the job carries in the first stage and one read from the posting in the second", async () => {
    const ui = setup({ other: [jobFact("yrs", "experience", 5), jobFact("ttl", "title", "vice president")] });
    await open(ui);
    expect(headingsOf()).toEqual([STAGE_NAMES[0], STAGE_NAMES[1], STAGE_NAMES[3]]);
    const texts = within(list()).getAllByRole("listitem").map((li) => li.textContent ?? "");
    const slice = (from: string, to: string) => texts.slice(texts.indexOf(from), texts.indexOf(to));
    expect(slice(STAGE_NAMES[0], STAGE_NAMES[1]).some((t) => /title/i.test(t))).toBe(true);
    expect(slice(STAGE_NAMES[1], STAGE_NAMES[3]).some((t) => /years of experience/i.test(t))).toBe(true);
  });

  it("puts the lowest pay in the first stage, before what the posting says", async () => {
    const ui = setup({ compensation: { amount: 90000, against: "minimum", on: true, wide_band_ratio: 1.5 }, other: [terms("p", "preferred", ["alpha"])] });
    await open(ui);
    expect(headingsOf()).toEqual([STAGE_NAMES[0], STAGE_NAMES[1], STAGE_NAMES[3]]);
    const texts = within(list()).getAllByRole("listitem").map((li) => li.textContent ?? "");
    expect(texts.findIndex((t) => t.includes("Pay at least"))).toBeLessThan(texts.indexOf(STAGE_NAMES[1]));
  });
});

describe("Hard pass terms gate", () => {
  it("adds a terms gate: the form asks for the part and the terms, Claude check is off, and Save waits for both", async () => {
    const ui = setup();
    await open(ui);
    await addRow(/Terms in a part of the posting/);
    const form = await screen.findByRole("form", { name: /Add a gate: Terms in a part/ });
    const save = within(form).getByRole("button", { name: "Save row" });
    const part = within(form).getByLabelText("Part of the posting it searches");
    expect(Array.from((part as HTMLSelectElement).options).map((o) => o.textContent)).toEqual([
      "(choose)", "Description (the whole posting)", "Responsibilities", "Qualifications", "Preferred", "Benefits / Compensation",
    ]);
    expect(within(form).getByRole("checkbox", { name: "Claude check" })).not.toBeChecked();
    expect(save).toBeDisabled();
    fireEvent.change(part, { target: { value: "responsibilities" } });
    expect(save).toBeDisabled();
    fireEvent.change(within(form).getByLabelText("Terms"), { target: { value: "alpha, Beta ,, alpha" } });
    expect(save).toBeEnabled();
    fireEvent.click(save);
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().other.at(-1)).toMatchObject({
      kind: "posting_terms", part: "responsibilities", section: "responsibilities", terms: ["alpha", "Beta"], claude_check: false, on: true,
    });
    expect(await screen.findByRole("button", { name: /^Stop when the responsibilities has any of: alpha, Beta/ })).toBeInTheDocument();
    expect(headingsOf()).toContain(STAGE_NAMES[1]);
  });

  it("adds a gate with the Claude check ticked", async () => {
    const ui = setup();
    await open(ui);
    await addRow(/Terms in a part of the posting/);
    const form = await screen.findByRole("form", { name: /Add a gate: Terms in a part/ });
    fireEvent.change(within(form).getByLabelText("Part of the posting it searches"), { target: { value: "description" } });
    fireEvent.change(within(form).getByLabelText("Terms"), { target: { value: "alpha" } });
    fireEvent.click(within(form).getByRole("checkbox", { name: "Claude check" }));
    fireEvent.click(within(form).getByRole("button", { name: "Save row" }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().other.at(-1)).toMatchObject({ part: "description", claude_check: true });
  });

  it("opens to a pane that says the part, lists the terms and the Claude check, and edits each with one save", async () => {
    const ui = setup({ other: [terms("t", "qualifications", ["alpha", "beta"])] });
    await open(ui);
    fireEvent.click(screen.getByRole("button", { name: /^Edit Stop when the qualifications/ }));
    const pane = await screen.findByRole("region", { name: /^Stop when the qualifications/ });
    expect(within(pane).getByLabelText("Part of the posting it searches")).toHaveValue("qualifications");
    expect(within(pane).getByText(/Searches only the qualifications of the posting/)).toBeInTheDocument();
    expect(within(pane).getByLabelText("Terms")).toHaveValue("alpha, beta");
    expect(within(pane).getByRole("checkbox", { name: "Claude check" })).not.toBeChecked();

    fireEvent.click(within(pane).getByRole("checkbox", { name: "Claude check" }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved(1).other[0]).toMatchObject({ claude_check: true, terms: ["alpha", "beta"] });

    const box = within(await screen.findByRole("region", { name: /^Stop when the qualifications/ })).getByLabelText("Terms");
    fireEvent.change(box, { target: { value: "alpha, gamma" } });
    fireEvent.blur(box);
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(2));
    expect(ui.saved(2).other[0]).toMatchObject({ terms: ["alpha", "gamma"] });
  });

  it("moves a gate to another part when its part changes: its section follows", async () => {
    const ui = setup({ other: [terms("t", "description", ["alpha"])] });
    await open(ui);
    fireEvent.click(screen.getByRole("button", { name: /^Edit Stop when the posting/ }));
    const pane = await screen.findByRole("region", { name: /^Stop when the posting/ });
    fireEvent.change(within(pane).getByLabelText("Part of the posting it searches"), { target: { value: "preferred" } });
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().other[0]).toMatchObject({ part: "preferred", section: "preferred" });
    await waitFor(() => expect(headingsOf()).toEqual([STAGE_NAMES[0], STAGE_NAMES[1], STAGE_NAMES[3]]));
  });

  it("removes the gate from its opened pane, and no row carries Remove", async () => {
    const ui = setup({ other: [terms("t", "preferred", ["alpha"])] });
    await open(ui);
    expect(screen.queryByRole("button", { name: /^Remove / })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /^Edit Stop when the preferred/ }));
    fireEvent.click(await screen.findByRole("button", { name: /^Remove Stop when the preferred/ }));
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().other).toEqual([]);
  });

  it("shows Leads business development and Main work with their part, their terms and the Claude check set", async () => {
    const ui = setup({
      other: [
        terms("bd", "responsibilities", ["alpha", "beta"], { fact: "leads_bd", claude_check: true }),
        terms("mw", "description", ["gamma"], { fact: "main_work", claude_check: true }),
      ],
    });
    await open(ui);
    fireEvent.click(screen.getByRole("button", { name: /^Edit Stop when the responsibilities/ }));
    const bd = await screen.findByRole("region", { name: /^Stop when the responsibilities/ });
    expect(within(bd).getByLabelText("Part of the posting it searches")).toHaveValue("responsibilities");
    expect(within(bd).getByLabelText("Terms")).toHaveValue("alpha, beta");
    expect(within(bd).getByRole("checkbox", { name: "Claude check" })).toBeChecked();
    expect(within(bd).getByRole("checkbox", { name: "Claude check" })).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: /^Edit Stop when the posting/ }));
    const mw = await screen.findByRole("region", { name: /^Stop when the posting/ });
    expect(within(mw).getByText("Searches the whole posting.")).toBeInTheDocument();
    expect(within(mw).getByLabelText("Terms")).toHaveValue("gamma");
    const box = within(mw).getByLabelText("Terms");
    fireEvent.change(box, { target: { value: "gamma, delta" } });
    fireEvent.blur(box);
    await waitFor(() => expect(ui.api.saveProfile).toHaveBeenCalledTimes(1));
    expect(ui.saved().other[1]).toMatchObject({ fact: "main_work", terms: ["gamma", "delta"], claude_check: true });
  });

  it("does not offer Leads business development or Main work as a Job fact once their terms gate is there", async () => {
    const ui = setup({
      other: [
        terms("bd", "description", ["alpha"], { fact: "leads_bd", claude_check: true }),
        terms("mw", "description", ["gamma"], { fact: "main_work", claude_check: true }),
      ],
    });
    await open(ui);
    await addRow(/Job fact/);
    const form = await screen.findByRole("form", { name: /Add a gate: Job fact/ });
    const names = within(form).getAllByRole("option").map((o) => o.textContent);
    expect(names).not.toContain("Leads business development");
    expect(names).not.toContain("Main work");
    expect(names).toContain("Title words");
  });

  it("keeps History at the bottom, under the last part", async () => {
    const ui = setup({ other: [terms("t", "preferred", ["alpha"])] });
    await open(ui);
    const items = within(list()).getAllByRole("listitem");
    expect(items[items.length - 1].textContent).toMatch(/History/);
  });
});
