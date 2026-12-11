// Saving one or two Settings fields from the screen that shows them (Notifications' mail tabs, Employers' layoff window):
// read the profile again, save the next version of Settings with every other field kept. A component calls these, not the API
// (docs/PRD.md 14.3).

import { api, errorMessage } from "../api/client";
import type { Profile, ProfileSettings } from "../api/types/profile";

export { errorMessage };

/** The profile as it stands now. */
export const loadProfile = (): Promise<Profile> => api.profile();

/** Save the change as the next version of Settings, built on the profile as it stands now (read again here, so a version
 * that moved since the screen opened, or that another box on it saved, is never sent as a stale base). 409 and 422 come back
 * in words. Answers the profile as it now stands. */
export async function saveSettings(change: Partial<ProfileSettings>): Promise<Profile> {
  const profile = await api.profile();
  const next = { ...profile.settings, ...change };
  const saved = await api.saveProfile("settings", next, "", profile.versions.settings);
  return saved.profile ?? { ...profile, settings: next };
}
