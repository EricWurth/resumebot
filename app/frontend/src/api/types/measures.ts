// --- the measure lines of the owner's screens (GET /api/v1/measures/{screen}, docs/PRD.md path 50.5) -------------------
// Numbers only: the screen words them. A part is an object, or null when the day recorded nothing (the line is left out,
// never a zero). A part that is null today comes from the last finished night.

export interface MeasureJob { key: string; label: string; minutes: number | null; usd: number | null; units: number | null; unit: string | null }
export interface MeasureKindMinutes { kind: string; label: string; minutes: number }
export interface MeasureYield { kind: string; label: string; usd: number; units: number; unit: string; usd_per_unit: number }

export interface CostMeasures {
  screen: "cost";
  day: string;
  jobs: MeasureJob[] | null;
  sessions: {
    minutes: number;
    by_kind: MeasureKindMinutes[];
    all_busy_wait_minutes: number | null;
  } | null;
  yield: MeasureYield[] | null;
}

export interface LimitsMeasures {
  screen: "limits";
  day: string;
  backup: { last_at: string | null; covered: boolean | null; failed_last: boolean; size_mb: number | null; free_gb: number | null } | null;
  silent: { total: number; by_kind: { kind: string; label: string; n: number }[] } | null;
}

export interface WhereMeasures {
  screen: "where";
  day: string;
  site_learning: { started: number; learned: number; given_up: number; waiting: number; usd_per_learned: number | null; days_to_readable: number | null } | null;
  refusals: { newly_stopped: number; lifted: number; waiting_behind_stop: number; robots_unread: number } | null;
}

export interface PipelineMeasures {
  screen: "pipeline";
  day: string;
  /** By stage key. */
  notes: Record<string, { aged_out: number | null; waited_over_days: number | null; days: number }> | null;
}

export interface LaunchMeasures {
  screen: "launch";
  day: string;
  last: { at: string; tabs: number; roles: number; cents_per_tab: number | null; closed_at_check: { reason: string; n: number }[] } | null;
  waits: {
    added_job_minutes_to_text: number | null;
    added_job_minutes_to_score: number | null;
    n: number;
    check_click_seconds: number | null;
  } | null;
}

export interface ProfileMeasures {
  screen: "profile";
  day: string;
  rescore: { at: string; trigger: "profile edit" | "release" | "owner"; roles: number; moved: number; minutes: number | null; finished: boolean } | null;
}

export interface MeasureScreens {
  cost: CostMeasures;
  limits: LimitsMeasures;
  where: WhereMeasures;
  pipeline: PipelineMeasures;
  launch: LaunchMeasures;
  profile: ProfileMeasures;
}
