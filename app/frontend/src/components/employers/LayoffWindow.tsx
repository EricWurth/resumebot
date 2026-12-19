// "Count a layoff as recent for N days" (docs/PRD.md 21.4, the owner, 2026-11-21): how far back an employer's dated layoffs
// are counted for the layoff count the rows and gates read. The profile's Settings, saved as its next version when the
// field is left. The least is one day; there is no most.

import { DaysSetting } from "../search/SettingFields";

export default function LayoffWindow() {
  return (
    <DaysSetting
      settingsKey="layoff_window_days"
      label="Count a layoff as recent for"
      note="A dated layoff newer than this counts as recent on an employer: it is what the recent-layoffs count the rows and gates read is made of."
    />
  );
}
