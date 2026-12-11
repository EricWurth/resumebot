import type { ApplyGo } from "../../api/types/pipeline";
import { LaunchIcon } from "./icons";

/** Where Launch in Browser is, in words, while it runs or once it ended. */
export function launchWords(went: ApplyGo | null): string | null {
  if (!went || went.phase === "idle") return null;
  if (went.phase === "asked") return "Checking today's roles";
  const now = went.current;
  const role = now ? (now.company ? `${now.title} at ${now.company}` : now.title) : null;
  const withRole = (count: string) => (role ? `${count} · ${now?.step ? `${role}: ${now.step}` : role}` : count);
  if (went.phase === "checking") return withRole(`Checking ${went.checked ?? 0}`);
  if (went.phase === "building") return withRole(`Packets ${went.built} of ${went.total}`);
  if (went.phase === "opening") return `Opening ${went.total} ${went.total === 1 ? "tab" : "tabs"}`;
  if (went.phase === "stopped") return went.notes[went.notes.length - 1] ?? "Launch stopped";
  const n = went.opened.length;
  return n ? `Opened ${n} ${n === 1 ? "role" : "roles"} in your browser` : (went.notes[0] ?? "Nothing to open");
}

/** Launch in Browser: builds each Ready to Launch role's packet and opens its tab as the packet is done. */
export default function LaunchButton({ went, onLaunch }: { went: ApplyGo | null; onLaunch: () => void }) {
  const running = !!went && !went.done && went.phase !== "idle";
  return (
    <button type="button" className="fi-btn fi-btn-go" disabled={running} onClick={onLaunch}>
      <LaunchIcon className="fi-btn-icon" />
      {running ? "Launching" : "Launch in Browser"}
    </button>
  );
}
