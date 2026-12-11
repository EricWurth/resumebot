// Made-up search settings for the store's and the screen's tests: one target role, one hard pass sentence, one ask and
// one site. Nobody's real data.

import type { RenderResult } from "@testing-library/react";
import { createElement, useState } from "react";
import type { Profile } from "../api/types/profile";
import type { Site } from "../api/types/where";
import SearchScreen from "../components/search/SearchScreen";
import { ToastProvider } from "../components/toast/ToastProvider";
import { render } from "../test-utils";
import { createSearchStore, SearchStoreProvider, type SearchApi } from "./searchStore";

const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
const everyDay = (hours: number[]) => Object.fromEntries(DAYS.map((d) => [d, hours]));
const ALL_DAYS_1_TO_7 = everyDay([1, 2, 3, 4, 5, 6]);
const ALL_DAYS_5_AND_17 = everyDay([5, 17]);
const EVERY_HOUR = everyDay(Array.from({ length: 24 }, (_, h) => h));
const NO_DAYS = everyDay([]);

export function profileOf(extra: Partial<Profile> = {}): Profile {
  return {
    criteria: { company: "A made-up kind of employer.", results_per_search: 20, default_focus: "all of the profile's target functions", target_roles: [{ id: "builders", name: "Builders", titles: ["Builder"], description: "", responsibilities: "", qualifications: "", preferred: "", compensation: "" }] },
    gates: {
      sections_off: [],
      location: { remote: { on: false, locations: [] }, hybrid: { on: false, locations: [] }, in_person: { on: false, locations: [] } },
      compensation: { amount: null, against: "maximum", wide_band_ratio: 1.5 },
      other: [{ id: "travel", kind: "rule", section: "responsibilities", text: "Travel is under a quarter of the time.", roles: [] }],
      by_role: {},
      employer_limit: true,
      employer_limit_count: 2,
      employer_names: [],
      assumed_way: "onsite",
      pay_currency: "USD",
      close_when_posting_gone: true,
    },
    scoring: { sections_off: [], asks: [{ id: "team", section: "description", says: "The role leads a team", points: 2, checked_by: "reader" }], groups: [], suggestions: [], by_role: {}, match_weight: 0.5 },
    settings: {
      stale_days: 30, stale_penalty: 21, golden_hours: 72, golden_bonus: 20, email_lookback_days: 60, fresh_days: 14, fresh_bonus: 6, layoff_window_days: 730, mail_leave_out_tabs: ["promotions", "social", "forums"],
      second_impression_size: 15, ready_to_launch_size: 15,
      comp_basis: "base", comp_assumptions: "", comp_tiers: "", comp_transferable_weight: 0.5, comp_stance_clamp: 0.1, comp_stance_min_siblings: 2,
      comp_likely_low: 0.9, comp_likely_high: 1.1, comp_round_to: null, comp_range_width: null,
      agent_models: {}, longest_session_minutes: 45, most_steps: 80, browser_session_minutes: null, source_item_minutes: 5,
      read_item_minutes: 5, scan_item_minutes: 15, browser_items_per_session: 8, timezone: "",
      small_model_reads_facts: true, silent_run_minutes: 120, agent_offline_hours: 26, agent_stuck_minutes: 30, usage_limit_retry_minutes: 30, backup_nightly: true, backup_days_kept: 7, 
      prices: {
        "claude-opus-5-5": { input: 2, cache_read: 0.2, write_5m: 2.5, write_1h: 4, output: 10 },
        "claude-sonnet-5-5": { input: 2, cache_read: 0.2, write_5m: 2.5, write_1h: 4, output: 10 },
        "claude-haiku-5-5": { input: 0.1, cache_read: 0.01, write_5m: 0.125, write_1h: 0.2, output: 0.5 },
      },
      web_search_usd: 0.01, fallback_input_usd: 3, fallback_output_usd: 15,
      work_order: ["launch", "parse", "check_roles", "gaps", "your_packets", "mail", "map", "browser", "site_learning", "night_packets", "coach", "facts", "employer_research", "analysis", "search", "tagging"],
      research_stages: ["second_impression", "ready_to_launch", "applied", "active_discussion"],
      ranking_bands: [
        { least: 90, meaning: "squarely one of the target roles at a level the candidate wants" },
        { least: 70, meaning: "strong" },
        { least: 50, meaning: "plausible with a stretch" },
        { least: 30, meaning: "weak" },
        { least: 0, meaning: "not a fit" },
      ],
      scan_again_hours: 8, full_read_every_days: 6.5, details_a_night: 400, site_read_pages: 400, learn_tries: 2,
      learn_rounds: 15, recheck_after_days: 30, rechecks_a_night: 10, browser_domains: [],
      run_hours: { read_boards: ALL_DAYS_1_TO_7, scout_boards: ALL_DAYS_1_TO_7, read_browser: ALL_DAYS_1_TO_7, followup: ALL_DAYS_1_TO_7, research_employers: EVERY_HOUR, analyse_finds: EVERY_HOUR, read_mail: ALL_DAYS_5_AND_17, open_apply_tabs: NO_DAYS },
    },
    versions: { criteria: 3, gates: 2, scoring: 5, settings: 1 },
    says: { gates: { location: "", compensation: "", other: {} }, asks: {} },
    ...extra,
  };
}

export function site(id: string, extra: Partial<Site> = {}): Site {
  return {
    id, url: `https://${id}.test`, label: `Board ${id}`, on: true, employer_id: null, state: "working", status: "Read nightly",
    skill: null, needs: null, roles: 3, bot_checks: 0, cloudflare_seen_at: null, list: "search", read_by: "app", read_found: null, read_note: null, created_at: "2026-10-01T00:00:00Z", ...extra,
  };
}


/** Render the whole Search Settings screen on a store made from `api` (a made-up API; only what the test reads needs to be on it),
 * opened at `hash` (default: Where to look). The store and toast wrapper every Where to look test needs. */
export function renderSearchScreen(api: Partial<Record<keyof SearchApi, unknown>>, hash = "#/profile/where"): RenderResult {
  const store = createSearchStore({ api: api as unknown as SearchApi, openLive: (_e, onState) => (onState("open"), { close: () => {} }), resiteMs: 0 });
  function Screen() {
    const [s] = useState(store);
    return createElement(ToastProvider, null, createElement(SearchStoreProvider, { store: s, children: createElement(SearchScreen) }));
  }
  return render(createElement(Screen), { hash });
}
