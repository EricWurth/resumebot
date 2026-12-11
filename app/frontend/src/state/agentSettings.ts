// Agent Settings (the models, session limits and time zone): the profile's Settings, read and saved as its next version.
// A component calls these, not the API (docs/PRD.md 16.6).

import { api, errorMessage, type AgentModels } from "../api/client";
import type { Profile, ProfileSettings } from "../api/types/profile";
import { setOwnerZone } from "../lib/dates";

export { errorMessage };

export interface Loaded {
  profile: Profile;
  models: AgentModels;
  zone: string;
}

/** The profile as it stands now, with the models that can be chosen and the zone the page runs on. */
export async function load(): Promise<Loaded> {
  const [profile, models, me] = await Promise.all([api.profile(), api.agentModels(), api.me()]);
  return { profile, models, zone: me.timezone ?? "UTC" };
}

/** Save these changes to Settings as its next version, built on the profile read again now (409 and 422 come back in words), then read everything again: the
 * models in force, and the zone the page writes every time on from now on. */
export async function save(change: Partial<ProfileSettings>): Promise<Loaded> {
  const profile = await api.profile();
  const next = { ...profile.settings, ...change };
  await api.saveProfile("settings", next, "", profile.versions.settings);
  const now = await load();
  setOwnerZone(now.zone);
  return now;
}

/** The IANA zones this browser knows, with the one in force always among them. */
export function zones(current: string): string[] {
  let all: string[] = [];
  try {
    all = (Intl as unknown as { supportedValuesOf?: (k: string) => string[] }).supportedValuesOf?.("timeZone") ?? [];
  } catch {
    all = [];
  }
  return all.includes(current) ? all : [current, ...all];
}
