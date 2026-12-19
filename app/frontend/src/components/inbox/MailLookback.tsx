// "Read mail from the last N days" (docs/PRD.md 14, the owner, 2026-11-19): the one number saying how far back the inbox
// is read, for Go's confirmation check and for the Read the mail mission. It is the profile's Settings, saved as its next
// version when the field is left. The least is one day; there is no most.

import { DaysSetting } from "../search/SettingFields";

export default function MailLookback() {
  return (
    <DaysSetting
      settingsKey="email_lookback_days"
      label="Read mail from the last"
      note="How far back your mailbox is read, to see an application's confirmation and what employers wrote since. Mail older than this is never looked at."
    />
  );
}
