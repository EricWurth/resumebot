import { screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { renderSearchScreen, site } from "../../state/searchFixtures";

// What a site's row says about its host on Where to look: bot checks (docs/PRD.md 28.5b), a line only when there was at least
// one in the last 14 days, and Cloudflare, a plain label on a site whose host was seen behind it. Every host is made up.

function renderSites(sites: ReturnType<typeof site>[]) {
  return renderSearchScreen({
    profile: vi.fn(async () => ({})),
    sites: vi.fn(async () => ({ sites, job_systems: [], watch_in_play: false, terms: [] })),
    siteRoles: vi.fn(async () => ({ total: 0, items: [] })),
  });
}

async function whereToLook() {
  const region = await screen.findByRole("region", { name: "Where to look" });
  await waitFor(() => expect(within(region).getByText("Sites to search")).toBeInTheDocument());
  return region;
}

const rowOf = (region: HTMLElement, name: string) => within(region).getByRole("button", { name }).closest("li")!;

describe("what a site's row says about its host", () => {
  it("says the bot checks and Behind Cloudflare on the site that had them, and nothing on the one that had neither", async () => {
    renderSites([
      site("a", { label: "Noisy", bot_checks: 3, cloudflare_seen_at: "2026-11-24T12:00:00Z" }),
      site("b", { label: "Quiet", bot_checks: 0, cloudflare_seen_at: null }),
    ]);
    const region = await whereToLook();
    expect(within(region).getAllByText("Bot checks: 3 in the last 14 days")).toHaveLength(1);
    expect(within(region).queryByText(/Bot checks: 0/)).toBeNull();
    expect(within(region).getAllByText("Behind Cloudflare")).toHaveLength(1);
    const noisy = rowOf(region, "Noisy");
    expect(noisy).toHaveTextContent("Bot checks: 3 in the last 14 days");
    expect(noisy).toHaveTextContent("Behind Cloudflare");
    const quiet = rowOf(region, "Quiet");
    expect(quiet).not.toHaveTextContent("Bot checks");
    expect(quiet).not.toHaveTextContent("Cloudflare");
  });

  it("says each on its own site when the two are on different ones", async () => {
    renderSites([
      site("a", { label: "Noisy", bot_checks: 3 }),
      site("b", { label: "Shielded", cloudflare_seen_at: "2026-11-24T12:00:00Z" }),
    ]);
    const region = await whereToLook();
    expect(rowOf(region, "Noisy")).not.toHaveTextContent("Cloudflare");
    expect(rowOf(region, "Shielded")).not.toHaveTextContent("Bot checks");
    expect(rowOf(region, "Shielded")).toHaveTextContent("Behind Cloudflare");
  });
});
