// How sites are read (Where to look; docs/PRD.md 30.3a, the owner, 2026-11-21: "make variables user interactable fields").
// The numbers that were fixed in code: how often a site is scanned and a filtered board read in full, what one site's day
// may cost, what switches a site off, and which websites the browser may work on. Each is a field of the settings document,
// saved as its next version when it is left; a number is at least 1 and has no most.

import type { ProfileSettings } from "../../api/types/profile";
import { useSearch, useSearchStore } from "../../state/searchStore";
import { PaneHead, Sheet } from "../focus/parts";
import { SaveHead } from "./common";
import { ListSetting, NumberSetting } from "./SettingFields";

export default function ReadingLimits() {
  const store = useSearchStore();
  const settings = useSearch((s) => s.profile?.settings) as ProfileSettings | undefined;
  if (!settings) return null;
  const save = (change: Partial<ProfileSettings>) => void store.edit("settings", { ...settings, ...change });
  return (
    <>
      <PaneHead title="How sites are read" aside={<SaveHead parts={["settings"]} />} />
      <Sheet title="How often">
        <NumberSetting label="Scan a site again after, in hours" hint="Hours. A site read in your browser is scanned again this long after its last scan." value={settings.scan_again_hours} onSave={(n) => save({ scan_again_hours: n })} />
        <NumberSetting
          label="Read a filtered board in full every, in days"
          hint="Days, a fraction allowed. A job board that can be asked for less than all of it is read in full this often, and the first day after your places change; between them only what is new."
          value={settings.full_read_every_days}
          whole={false}
          onSave={(n) => save({ full_read_every_days: n })}
        />
      </Sheet>
      <Sheet title="What one site may cost in a day">
        <NumberSetting label="Detail pages a site is asked for in a day" hint="Pages. Each posting's description is read from its own page, at the site's pace, up to this many." value={settings.details_a_night} onSave={(n) => save({ details_a_night: n })} />
        <NumberSetting label="Most pages one site read takes" hint="Pages. A read that reaches it stops, and the day's summary says it was cut short." value={settings.site_read_pages} onSave={(n) => save({ site_read_pages: n })} />
      </Sheet>
      <Sheet title="When a site is switched off">
        <NumberSetting label="Failed learns allowed" hint="Tries. A site whose reading could not be learned this many times is switched off." value={settings.learn_tries} onSave={(n) => save({ learn_tries: n })} />
        <NumberSetting label="Rounds of learning per site" hint="Rounds. A site that has used this many rounds of learning is given up and switched off." value={settings.learn_rounds} onSave={(n) => save({ learn_rounds: n })} />
        <NumberSetting label="Look again at a switched-off site after, in days" hint="Days. A site the app switched off because it could not be read is looked at again this long after." value={settings.recheck_after_days} onSave={(n) => save({ recheck_after_days: n })} />
        <NumberSetting label="Switched-off sites looked at again in a day" hint="Sites. The most looked at in one day, the longest unchecked first." value={settings.rechecks_a_night} onSave={(n) => save({ rechecks_a_night: n })} />
      </Sheet>
      <Sheet title="Websites the browser may work on">
        <ListSetting
          label="Websites"
          hint="By domain, subdomains included. Empty: every website. Work for any other website waits, held, until you widen the list; the app's own page reads are not limited by it."
          empty="No limit: the browser may work on every website."
          items={settings.browser_domains}
          onSave={(browser_domains) => save({ browser_domains })}
        />
      </Sheet>
    </>
  );
}
