const API_BASE = import.meta.env.VITE_API_BASE ?? "/api";

const DEFAULT_PACING = {
  min_delay_seconds: 4,
  max_delay_seconds: 30,
  location_gap_seconds: 5,
  max_pages_per_run: 20,
  note: "Sequential polite delays reduce CAPTCHA / rate-limit risk.",
};

/** Fired when the API says the session is missing or expired. */
export const AUTH_REQUIRED_EVENT = "gj:auth-required";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
    credentials: "same-origin",
    ...init,
  });
  if (res.status === 401 && !path.startsWith("/auth/")) {
    window.dispatchEvent(new Event(AUTH_REQUIRED_EVENT));
    throw new Error("Your session has ended. Please sign in again.");
  }
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || res.statusText);
  }
  return res.json() as Promise<T>;
}

export type PortalMeta = {
  key: string;
  label: string;
  /** "api_feed": reads whole country feeds (every category); "pages": city × category pages. */
  mode?: "api_feed" | "pages";
};

export type GulfCity = { key: string; label: string; lat: number; lng: number };
export type GulfCountry = GulfCity & { cities: GulfCity[] };

/** ICT = software, cyber, cloud, data, network…; non_ict = everything else. */
export type Sector = "ict" | "non_ict";
export const SECTOR_LABELS: Record<Sector, string> = { ict: "ICT", non_ict: "Non-ICT" };

/** Shared filters for the job list, exports and analytics. country: "gulf" or a country key. */
export type JobFilterParams = {
  portal?: string;
  location?: string;
  industry?: string;
  country?: string;
  sector?: string;
};

function filterQuery(params: JobFilterParams): URLSearchParams {
  const q = new URLSearchParams();
  for (const key of ["portal", "location", "industry", "country", "sector"] as const) {
    const v = params[key];
    if (v) q.set(key, v);
  }
  return q;
}

export type LocationMeta = {
  key: string;
  label: string;
  country: string;
  api_value: string;
  lat: number;
  lng: number;
};

export type IndustryMeta = {
  key: string;
  label: string;
  cluster_ind: string;
};

export type JobItem = {
  job_id: string;
  title: string;
  company_name: string;
  location?: string | null;
  url: string;
  salary?: string | null;
  posted_at: string;
  search_location?: string | null;
  industry?: string | null;
  source_portal?: string | null;
  country?: string | null;
  sector?: Sector | null;
};

export type CrawlResult = {
  portal: string;
  locations: string[];
  industry?: string | null;
  jobs_found: number;
  jobs_new: number;
  pages_crawled: number;
  stop_reason: string;
  extraction_method: string;
  success: boolean;
  error?: string | null;
};

export type CrawlEvent = {
  at: string;
  phase: string;
  message: string;
};

export type CrawlProgress = {
  phase: string;
  message: string;
  why?: string | null;
  location: string | null;
  location_index: number;
  locations_total: number;
  locations?: string[];
  industry?: string | null;
  page: number;
  max_pages: number | null;
  pages_crawled: number;
  jobs_found: number;
  jobs_new: number;
  delay_seconds: number | null;
  delay_remaining?: number | null;
  delay_reason?: string | null;
  updated_at: string;
  events?: CrawlEvent[];
};

export type CrawlStatus = {
  running: boolean;
  progress: CrawlProgress | null;
  last_result: CrawlResult | null;
  error: string | null;
};

export type PacingMeta = {
  min_delay_seconds: number;
  max_delay_seconds: number;
  location_gap_seconds: number;
  max_pages_per_run: number;
  note: string;
};

export type JobsPage = {
  total: number;
  items: JobItem[];
  limit: number;
  offset: number;
  has_more: boolean;
};

export type AnalyticsTimelinePoint = {
  period: string;
  count: number;
};

export type JobAnalytics = {
  granularity: "day" | "week" | "month";
  lookback: number;
  since: string;
  until: string;
  total_in_range: number;
  total_all_time: number;
  average_per_period: number;
  peak_period_count: number;
  /** Period with the most postings, e.g. "2026-12-01"; null when empty. */
  peak_period?: string | null;
  timeline: AnalyticsTimelinePoint[];
  /** One timeline per category ("ict", "non_ict"), same periods as `timeline`. */
  by_sector_timeline?: { key: string; timeline: AnalyticsTimelinePoint[] }[];
  top_companies?: { key: string; count: number }[];
  city_totals: { city: string; count: number }[];
  by_city: {
    city: string;
    total: number;
    timeline: AnalyticsTimelinePoint[];
  }[];
  by_portal: { portal: string; count: number }[];
  by_sector?: { key: string; count: number }[];
  by_country?: { key: string; count: number }[];
};

export type ScheduleState = {
  enabled: boolean;
  time: string;
  jitter_minutes: number;
  /** Weekdays the sweep runs on: 0=Mon … 6=Sun. */
  days: number[];
  /** Portals that refused us recently; skipped by every crawl until `until`. */
  portal_blocks: Record<string, { until: string; since: string; reason: string }>;
  timezone: string;
  server_time: string;
  catchup_hours: number;
  next_run_at: string | null;
  sweep_running: boolean;
  worker_online: boolean;
  last_run_date: string | null;
  last_run_started_at: string | null;
  last_run_finished_at: string | null;
  last_run_status: string | null;
  last_run_summary: {
    trigger?: string;
    jobs_found?: number;
    jobs_new?: number;
    pages_crawled?: number;
    error?: string | null;
  } | null;
};

export type ExportJob = {
  id: string;
  format: "xlsx" | "csv";
  status: "queued" | "running" | "done" | "failed";
  total_rows: number;
  rows_written: number;
  percent: number | null;
  file_name: string | null;
  file_size: number | null;
  error: string | null;
  download_url: string | null;
};

export type LoginResult =
  | { ok: true; username: string }
  | { ok: false; message: string; attemptsLeft?: number; retryAfter?: number };

export const auth = {
  /** The signed-in username, or null when there is no valid session. */
  async me(): Promise<string | null> {
    const res = await fetch(`${API_BASE}/auth/me`, { credentials: "same-origin" });
    if (!res.ok) return null;
    const data = (await res.json()) as { username: string };
    return data.username;
  },
  async login(username: string, password: string): Promise<LoginResult> {
    let res: Response;
    try {
      res = await fetch(`${API_BASE}/auth/login`, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password }),
      });
    } catch {
      return { ok: false, message: "Cannot reach the server. Check your connection and try again." };
    }
    const data = (await res.json().catch(() => ({}))) as {
      username?: string;
      detail?: string;
      attempts_left?: number;
      retry_after?: number;
    };
    if (res.ok && data.username) return { ok: true, username: data.username };
    if (res.status === 429) {
      const wait = Number(res.headers.get("Retry-After")) || data.retry_after || 60;
      return {
        ok: false,
        message: data.detail || "Too many sign-in attempts. Please wait and try again.",
        retryAfter: wait,
      };
    }
    return {
      ok: false,
      message: data.detail || "Sign-in failed. Please try again.",
      attemptsLeft: data.attempts_left,
    };
  },
  async logout(): Promise<void> {
    await fetch(`${API_BASE}/auth/logout`, { method: "POST", credentials: "same-origin" }).catch(() => {});
  },
};

export const api = {
  schedule: () => request<ScheduleState>("/schedule"),
  updateSchedule: (body: {
    enabled?: boolean;
    time?: string;
    jitter_minutes?: number;
    days?: number[];
  }) =>
    request<ScheduleState>("/schedule", { method: "PUT", body: JSON.stringify(body) }),
  clearPortalBlock: (portal: string) =>
    request<Record<string, unknown>>(`/portal-blocks/${encodeURIComponent(portal)}`, {
      method: "DELETE",
    }),
  runScheduleNow: () =>
    request<{ accepted: boolean }>("/schedule/run-now", { method: "POST" }),
  portals: () => request<PortalMeta[]>("/meta/portals"),
  gulf: () => request<GulfCountry[]>("/meta/gulf"),
  locations: (portal = "naukrigulf") =>
    request<LocationMeta[]>(`/meta/locations?portal=${encodeURIComponent(portal)}`),
  industries: (portal = "naukrigulf") =>
    request<IndustryMeta[]>(`/meta/industries?portal=${encodeURIComponent(portal)}`),
  pacing: async (): Promise<PacingMeta> => {
    try {
      return await request<PacingMeta>("/meta/pacing");
    } catch {
      return DEFAULT_PACING;
    }
  },
  crawlStatus: () => request<CrawlStatus>("/crawl/status"),
  startCrawl: (body: {
    portal: string;
    portals?: string[];
    locations: string[];
    industry: string | null;
    industries?: string[];
    all_industries?: boolean;
    max_pages?: number | null;
  }) =>
    request<{
      accepted: boolean;
      mode?: "auto" | "fixed";
      estimated_minutes?: number | null;
      max_pages?: number | null;
      note?: string;
      industries?: string[];
      portals?: string[];
    }>("/crawl", {
      method: "POST",
      body: JSON.stringify(body),
    }),
  jobs: (params: JobFilterParams & { limit?: number; offset?: number }) => {
    const q = filterQuery(params);
    q.set("limit", String(params.limit ?? 50));
    q.set("offset", String(params.offset ?? 0));
    return request<JobsPage>(`/jobs?${q}`);
  },
  /** Background export of ALL matching jobs (no row cap); poll, then download. */
  createExport: (body: JobFilterParams & { format: "xlsx" | "csv" }) =>
    request<ExportJob>("/exports", { method: "POST", body: JSON.stringify(body) }),
  getExport: (id: string) => request<ExportJob>(`/exports/${encodeURIComponent(id)}`),
  exportDownloadUrl: (job: ExportJob) => `${API_BASE}/exports/${encodeURIComponent(job.id)}/download`,
  cancelCrawl: () =>
    request<{ accepted: boolean; message: string }>("/crawl/cancel", {
      method: "POST",
    }),
  analytics: (
    params: JobFilterParams & { granularity?: "day" | "week" | "month"; lookback?: number },
  ) => {
    const q = filterQuery(params);
    if (params.granularity) q.set("granularity", params.granularity);
    if (params.lookback != null) q.set("lookback", String(params.lookback));
    return request<JobAnalytics>(`/analytics/jobs?${q}`);
  },
  clearJobs: (params?: { portal?: string }) => {
    const q = new URLSearchParams();
    if (params?.portal) q.set("portal", params.portal);
    const suffix = q.toString() ? `?${q}` : "";
    return request<{ deleted: number; portal: string }>(`/jobs${suffix}`, {
      method: "DELETE",
    });
  },
};
