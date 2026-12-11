// Models, session limits and the time zone, on Agent Settings (docs/PRD.md 16.6). Made-up data only.
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, type AgentModels } from "../../api/client";
import type { Profile } from "../../api/types/profile";
import { getOwnerZone } from "../../lib/dates";
import { profileOf } from "../../state/searchFixtures";
import { render } from "../../test-utils";
import AgentLimits from "./AgentLimits";

const DEFAULTS = {
  longest_session_minutes: 45,
  most_steps: 80,
  browser_session_minutes: null,
  source_item_minutes: 5,
  read_item_minutes: 5,
  scan_item_minutes: 15,
  browser_items_per_session: 8,
  agent_models: {},
  timezone: "",
  work_order: ["launch", "parse", "search", "tagging"],
};

function stub(over: Record<string, unknown> = {}) {
  let server = profileOf() as Profile;
  server = { ...server, settings: { ...server.settings, ...DEFAULTS, ...over } as Profile["settings"] };
  const listing = (): AgentModels => ({
    models: ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"],
    efforts: ["none", "low", "medium", "high"],
    work: [
      { key: "launch", label: "Launch in Browser's packets", hint: "Launched roles." },
      { key: "parse", label: "A posting to split", hint: "What you asked the parser for." },
      { key: "search", label: "Searching", hint: "Searching the boards." },
      { key: "tagging", label: "Tagging", hint: "One-off tagging." },
    ],
    kinds: [
      { key: "main", label: "Main agents", hint: "Searching.", group: "agents", default: { model: "claude-sonnet-5-5", effort: "medium" }, model: "claude-sonnet-5-5", effort: "medium", ...server.settings.agent_models.main },
      { key: "p:Compose", label: "Packet: compose", hint: "", group: "writing", default: { model: "claude-opus-5-5", effort: "none" }, model: "claude-opus-5-5", effort: "none" },
    ] as AgentModels["kinds"],
  });
  vi.spyOn(api, "profile").mockImplementation(async () => structuredClone(server));
  vi.spyOn(api, "agentModels").mockImplementation(async () => listing());
  vi.spyOn(api, "me").mockImplementation(async () => ({ version: "x", timezone: server.settings.timezone || "UTC" }));
  return vi.spyOn(api, "saveProfile").mockImplementation(async (_part, data, _why, base) => {
    server = { ...server, settings: structuredClone(data) as Profile["settings"], versions: { ...server.versions, settings: base + 1 } };
    return { saved: true, version: base + 1, profile: structuredClone(server) };
  });
}

// A server that refuses a stale base version, as the real one does, and whose Settings version can move behind the screen.
function strictServer() {
  let server = profileOf() as Profile;
  vi.spyOn(api, "profile").mockImplementation(async () => structuredClone(server));
  const save = vi.spyOn(api, "saveProfile").mockImplementation(async (_part, data, _why, base) => {
    if (base !== server.versions.settings) throw new Error("409 stale");
    server = { ...server, settings: structuredClone(data) as Profile["settings"], versions: { ...server.versions, settings: base + 1 } };
    return { saved: true, version: base + 1, profile: structuredClone(server) };
  });
  const moveVersion = () => {
    server = { ...server, versions: { ...server.versions, settings: server.versions.settings + 1 } };
  };
  return { save, moveVersion, version: () => server.versions.settings };
}

afterEach(() => vi.restoreAllMocks());

describe("Agent Settings: models and limits", () => {
  it("shows today's defaults, each with a plain line", async () => {
    stub();
    render(<AgentLimits />);
    expect(await screen.findByLabelText("Longest session")).toHaveValue(45);
    expect(screen.getByLabelText("Most steps in a session")).toHaveValue(80);
    expect(screen.getByLabelText("Browser session time limit")).toHaveValue(null);
    expect(screen.getByLabelText("Browser session time limit")).toHaveAttribute("placeholder", "No limit");
    expect(screen.getByLabelText("Time to find a posting")).toHaveValue(5);
    expect(screen.getByLabelText("Time to read a posting")).toHaveValue(5);
    expect(screen.getByLabelText("Time to scan a board")).toHaveValue(15);
    expect(screen.getByLabelText("Items per browser session")).toHaveValue(8);
    expect(screen.getByLabelText("Main agents model")).toHaveValue("claude-sonnet-5-5");
    expect(screen.getByLabelText("Main agents effort")).toHaveValue("medium");
    expect(screen.getByLabelText("Packet: compose model")).toHaveValue("claude-opus-5-5");
    expect(screen.getByText(/stopped/)).toBeInTheDocument();
  });

  it("saves a changed number as the next Settings version when the field is left, with no most", async () => {
    const save = stub();
    render(<AgentLimits />);
    const box = await screen.findByLabelText("Longest session");
    fireEvent.change(box, { target: { value: "600" } });
    fireEvent.blur(box);
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save.mock.calls[0][1]).toMatchObject({ longest_session_minutes: 600 });
  });

  it("refuses less than one in words and saves nothing", async () => {
    const save = stub();
    render(<AgentLimits />);
    const box = await screen.findByLabelText("Most steps in a session");
    fireEvent.change(box, { target: { value: "0" } });
    fireEvent.blur(box);
    expect(await screen.findByRole("alert")).toHaveTextContent("at least 1");
    expect(save).not.toHaveBeenCalled();
  });

  it("sets a browser session time limit and clears it again to no limit", async () => {
    const save = stub();
    render(<AgentLimits />);
    const box = await screen.findByLabelText("Browser session time limit");
    fireEvent.change(box, { target: { value: "90" } });
    fireEvent.blur(box);
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save.mock.calls[0][1]).toMatchObject({ browser_session_minutes: 90 });
    await waitFor(() => expect(screen.getByLabelText("Browser session time limit")).toHaveValue(90));
    fireEvent.change(screen.getByLabelText("Browser session time limit"), { target: { value: "" } });
    fireEvent.blur(screen.getByLabelText("Browser session time limit"));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
    expect(save.mock.calls[1][1]).toMatchObject({ browser_session_minutes: null });
  });

  it("saves a chosen model for one kind and leaves the others to their defaults", async () => {
    const save = stub();
    render(<AgentLimits />);
    fireEvent.change(await screen.findByLabelText("Main agents model"), { target: { value: "claude-opus-5-5" } });
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save.mock.calls[0][1]).toMatchObject({ agent_models: { main: { model: "claude-opus-5-5", effort: "medium" } } });
  });

  it("drops a choice that is back to the default", async () => {
    const save = stub({ agent_models: { main: { model: "claude-opus-5-5", effort: "medium" } } });
    render(<AgentLimits />);
    fireEvent.change(await screen.findByLabelText("Main agents model"), { target: { value: "claude-sonnet-5-5" } });
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect((save.mock.calls[0][1] as { agent_models: object }).agent_models).toEqual({});
  });

  it("shows the Backups group at its defaults: on, and seven days, with the unit and a plain line", async () => {
    stub();
    render(<AgentLimits />);
    expect(await screen.findByRole("heading", { name: "Backups" })).toBeInTheDocument();
    expect(screen.getByLabelText("Back up every day")).toBeChecked();
    expect(screen.getByLabelText("Days of backups kept")).toHaveValue(7);
    expect(screen.getByText(/older than this are deleted/)).toBeInTheDocument();
  });

  it("saves the switch as the next Settings version, and the days with no most and at least one", async () => {
    const save = stub();
    render(<AgentLimits />);
    fireEvent.click(await screen.findByLabelText("Back up every day"));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save.mock.calls[0][1]).toMatchObject({ backup_nightly: false });
    await waitFor(() => expect(screen.getByLabelText("Back up every day")).not.toBeChecked());
    const days = screen.getByLabelText("Days of backups kept");
    fireEvent.change(days, { target: { value: "0" } });
    fireEvent.blur(days);
    expect(await screen.findByRole("alert")).toHaveTextContent("at least 1");
    expect(save).toHaveBeenCalledTimes(1);
    fireEvent.change(days, { target: { value: "365" } });
    fireEvent.blur(days);
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
    expect(save.mock.calls[1][1]).toMatchObject({ backup_nightly: false, backup_days_kept: 365 });
  });

  it("saves a chosen time zone and the page writes its times on it from then on", async () => {
    const save = stub();
    render(<AgentLimits />);
    fireEvent.change(await screen.findByLabelText("Time zone"), { target: { value: "Europe/Paris" } });
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save.mock.calls[0][1]).toMatchObject({ timezone: "Europe/Paris" });
    await waitFor(() => expect(getOwnerZone()).toBe("Europe/Paris"));
  });

  it("shows the rest of Agent Settings at today's values, each with a plain line", async () => {
    stub();
    render(<AgentLimits />);
    expect(await screen.findByLabelText("A silent run is closed as failed after")).toHaveValue(120);
    expect(screen.getByLabelText("An agent shows as offline after")).toHaveValue(26);
    expect(screen.getByLabelText("An agent shows as stuck after")).toHaveValue(30);
    expect(screen.queryByLabelText("Chrome the browser agents drive")).toBeNull();
    expect(screen.getByLabelText(/A small model reads a posting's place/)).toBeChecked();
    expect(screen.getByLabelText("haiku output")).toHaveValue(0.5);
    expect(screen.getByLabelText("sonnet fresh input")).toHaveValue(2);
    expect(screen.getByLabelText("One web search costs")).toHaveValue(0.01);
    expect(screen.getByLabelText("A session that reported no cost: input")).toHaveValue(3);
    expect(screen.getByLabelText("A session that reported no cost: output")).toHaveValue(15);
    expect(screen.getByLabelText("Second Impression")).toBeChecked();
    expect(screen.getByLabelText("Band 1 from")).toHaveValue(90);
    expect(screen.getByLabelText("Band 5 means")).toHaveValue("not a fit");
    expect(screen.getByText(/Dollars for a million tokens of each model/)).toBeInTheDocument();
  });

  it("saves the clocks and the small-read switch as the next Settings version", async () => {
    const save = stub();
    render(<AgentLimits />);
    const stuck = await screen.findByLabelText("An agent shows as stuck after");
    fireEvent.change(stuck, { target: { value: "45" } });
    fireEvent.blur(stuck);
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save.mock.calls[0][1]).toMatchObject({ agent_stuck_minutes: 45 });
    const retry = screen.getByLabelText("Work asks Claude again after");
    expect(retry).toHaveValue(30);
    fireEvent.change(retry, { target: { value: "20" } });
    fireEvent.blur(retry);
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
    expect(save.mock.calls[1][1]).toMatchObject({ usage_limit_retry_minutes: 20, agent_stuck_minutes: 45 });
    fireEvent.click(screen.getByLabelText(/A small model reads a posting's place/));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(3));
    expect(save.mock.calls[2][1]).toMatchObject({ small_model_reads_facts: false, agent_stuck_minutes: 45 });
    expect(save.mock.calls.every((c) => !("browser_chrome" in (c[1] as object))), "no Chrome is saved").toBe(true);
  });

  it("saves a changed price, which may be 0 and has no most, and refuses a negative one in words", async () => {
    const save = stub();
    render(<AgentLimits />);
    const out = await screen.findByLabelText("haiku output");
    fireEvent.change(out, { target: { value: "1250000" } });
    fireEvent.blur(out);
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    const prices = (save.mock.calls[0][1] as { prices: Record<string, { output: number; input: number }> }).prices;
    expect(prices["claude-haiku-5-5"]).toMatchObject({ output: 1250000, input: 0.1 });
    expect(prices["claude-sonnet-5-5"].output).toBe(10);
    const search = screen.getByLabelText("One web search costs");
    fireEvent.change(search, { target: { value: "0" } });
    fireEvent.blur(search);
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
    expect(save.mock.calls[1][1]).toMatchObject({ web_search_usd: 0 });
    fireEvent.change(screen.getByLabelText("A session that reported no cost: input"), { target: { value: "-1" } });
    fireEvent.blur(screen.getByLabelText("A session that reported no cost: input"));
    expect(await screen.findByRole("alert")).toHaveTextContent("at least 0");
    expect(save).toHaveBeenCalledTimes(2);
  });

  it("moves, removes and adds back a kind of work in the order", async () => {
    const save = stub();
    render(<AgentLimits />);
    fireEvent.click(await screen.findByRole("button", { name: "Move Searching up" }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save.mock.calls[0][1]).toMatchObject({ work_order: ["launch", "search", "parse", "tagging"] });
    fireEvent.click(screen.getByRole("button", { name: "Remove Tagging" }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
    expect(save.mock.calls[1][1]).toMatchObject({ work_order: ["launch", "search", "parse"] });
    fireEvent.change(await screen.findByLabelText("Add a kind of work"), { target: { value: "tagging" } });
    fireEvent.click(screen.getByRole("button", { name: "Add the kind of work" }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(3));
    expect(save.mock.calls[2][1]).toMatchObject({ work_order: ["launch", "search", "parse", "tagging"] });
  });

  it("saves the stages whose employers are researched, in the process's order", async () => {
    const save = stub();
    render(<AgentLimits />);
    fireEvent.click(await screen.findByLabelText("Second Impression"));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect(save.mock.calls[0][1]).toMatchObject({ research_stages: ["ready_to_launch", "applied", "active_discussion"] });
  });

  it("edits, adds and removes a band of the ranking scale", async () => {
    const save = stub();
    render(<AgentLimits />);
    const means = await screen.findByLabelText("Band 2 means");
    fireEvent.change(means, { target: { value: "good" } });
    fireEvent.blur(means);
    await waitFor(() => expect(save).toHaveBeenCalledTimes(1));
    expect((save.mock.calls[0][1] as { ranking_bands: { least: number; meaning: string }[] }).ranking_bands[1]).toEqual({ least: 70, meaning: "good" });
    fireEvent.change(screen.getByLabelText("New band from"), { target: { value: "95" } });
    fireEvent.change(screen.getByLabelText("New band means"), { target: { value: "a sure thing" } });
    fireEvent.click(screen.getByRole("button", { name: "Add the band" }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(2));
    expect((save.mock.calls[1][1] as { ranking_bands: unknown[] }).ranking_bands).toContainEqual({ least: 95, meaning: "a sure thing" });
    fireEvent.click(screen.getByRole("button", { name: "Remove band 5" }));
    await waitFor(() => expect(save).toHaveBeenCalledTimes(3));
    expect((save.mock.calls[2][1] as { ranking_bands: { least: number }[] }).ranking_bands.map((b) => b.least)).not.toContain(0);
  });
});

describe("Settings moved after the screen opened", () => {
  it("saves from the newest version, not the one read at mount", async () => {
    const s = strictServer();
    vi.spyOn(api, "agentModels").mockImplementation(async () => ({ models: [], efforts: [], work: [], kinds: [] }) as AgentModels);
    vi.spyOn(api, "me").mockImplementation(async () => ({ version: "x", timezone: "UTC" }));
    render(<AgentLimits />);
    const box = await screen.findByLabelText("Longest session");
    const base = s.version();
    s.moveVersion();
    fireEvent.change(box, { target: { value: "600" } });
    fireEvent.blur(box);
    await waitFor(() => expect(s.version()).toBe(base + 2));
    expect(s.save.mock.calls[0][3]).toBe(base + 1);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});
