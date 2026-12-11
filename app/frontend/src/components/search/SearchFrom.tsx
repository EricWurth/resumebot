// Where the app's reads leave from (docs/PRD.md 28.14): two plain fields of the settings document, in the place pane of Hard
// pass. A WireGuard config file the owner already has (its path; the app never copies or shows it) and the country the reads
// must come out of. Both blank: off, and every read leaves from this computer as before. Saved with the settings part.

import type { ProfileSettings } from "../../api/types/profile";
import { Draft } from "./common";

type Change = Partial<Pick<ProfileSettings, "wireguard_config" | "search_from" | "search_engine_url">>;

export default function SearchFrom({ settings, save }: { settings: ProfileSettings; save: (change: Change) => void }) {
  return (
    <>
      <Draft value={settings.wireguard_config ?? ""} onSave={(wireguard_config) => save({ wireguard_config })}>
        {(path, change) => (
          <div className="fi-field">
            <label htmlFor="fi-ss-wireguard">WireGuard config file</label>
            <input id="fi-ss-wireguard" className="fi-input" autoComplete="off" spellCheck={false} value={path} onChange={(e) => change(e.target.value)} />
            <p className="fi-ss-quiet">The path of a WireGuard file you already have. The app reads its sites through it, with no change to your computer&apos;s network; it takes effect when the app next starts.</p>
          </div>
        )}
      </Draft>
      <Draft value={settings.search_from ?? ""} onSave={(search_from) => save({ search_from })}>
        {(code, change) => (
          <div className="fi-field">
            <label htmlFor="fi-ss-search-from">Search from</label>
            <input id="fi-ss-search-from" className="fi-input" autoComplete="off" spellCheck={false} value={code} onChange={(e) => change(e.target.value)} />
            <p className="fi-ss-quiet">A two-letter country code. Before each run that reads sites the app checks where its reads come out; when it is not here, or the tunnel is down, that run reads nothing and tells you once a day. Blank, with no file: off.</p>
          </div>
        )}
      </Draft>
      <Draft value={settings.search_engine_url ?? ""} onSave={(search_engine_url) => save({ search_engine_url })}>
        {(address, change) => (
          <div className="fi-field">
            <label htmlFor="fi-ss-search-engine">Search engine address</label>
            <input id="fi-ss-search-engine" className="fi-input" autoComplete="off" spellCheck={false} value={address} onChange={(e) => change(e.target.value)} />
            <p className="fi-ss-quiet">The address of a search engine you run (SearXNG style: it answers JSON for ?q=...&amp;format=json). When a role has a title and a company but no link, the app searches it for the company&apos;s careers site. Blank: the app does not search.</p>
          </div>
        )}
      </Draft>
    </>
  );
}
