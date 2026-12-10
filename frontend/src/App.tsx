import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  api,
  type CrawlProgress,
  type CrawlResult,
  type ExportJob,
  type GulfCountry,
  type IndustryMeta,
  type JobFilterParams,
  type JobItem,
  type LocationMeta,
  type PacingMeta,
  type PortalMeta,
} from "./api";
import { AnalyticsPanel } from "./components/AnalyticsPanel";
import { AutoCrawlModal } from "./components/AutoCrawlModal";
import { ScheduleCard } from "./components/ScheduleCard";
import { CrawlControls } from "./components/CrawlControls";
import { JobsPanel } from "./components/JobsPanel";
import { LiveActivity } from "./components/LiveActivity";

const PAGE_SIZE = 50;

type NavKey = "crawl" | "jobs" | "analytics";

const icon = (d: string) => (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"
    strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d={d} />
  </svg>
);

const NAV_ITEMS: { key: NavKey; label: string; icon: ReactNode }[] = [
  { key: "crawl", label: "Operations", icon: icon("M3 12h4l3-8 4 16 3-8h4") },
  { key: "jobs", label: "Job inventory", icon: icon("M4 6h16M4 12h16M4 18h10") },
  { key: "analytics", label: "Analytics", icon: icon("M4 20V10m6 10V4m6 16v-7m6 7H2") },
];

const PAGE_TITLES: Record<NavKey, { title: string; subtitle: string }> = {
  crawl: {
    title: "Operations",
    subtitle: "Run crawls, watch progress live and manage the schedule.",
  },
  jobs: {
    title: "Job inventory",
    subtitle: "Every stored job, filterable by country, category and city.",
  },
  analytics: {
    title: "Analytics",
    subtitle: "Posting trends by day, week and month.",
  },
};

type AppProps = { username: string; onSignOut: () => void };

export default function App({ username, onSignOut }: AppProps) {
  const [portals, setPortals] = useState<PortalMeta[]>([]);
  const [portal, setPortal] = useState("naukrigulf");
  const [locations, setLocations] = useState<LocationMeta[]>([]);
  const [industries, setIndustries] = useState<IndustryMeta[]>([]);
  const [pacing, setPacing] = useState<PacingMeta | null>(null);
  const [selectedLocations, setSelectedLocations] = useState<string[]>(["dubai"]);
  const [industry, setIndustry] = useState("it");
  const [maxPages, setMaxPages] = useState(2);
  const [running, setRunning] = useState(false);
  const [progress, setProgress] = useState<CrawlProgress | null>(null);
  const [result, setResult] = useState<CrawlResult | null>(null);
  const [jobs, setJobs] = useState<JobItem[]>([]);
  const [total, setTotal] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [exportJob, setExportJob] = useState<ExportJob | null>(null);
  const exportPollRef = useRef<number | null>(null);

  useEffect(
    () => () => {
      if (exportPollRef.current) window.clearTimeout(exportPollRef.current);
    },
    []
  );

  /** Server builds the file in the background (any size), we poll, then download. */
  async function startExport(format: "xlsx" | "csv") {
    if (exportPollRef.current) window.clearTimeout(exportPollRef.current);
    try {
      let job = await api.createExport({ format, ...jobFilters });
      setExportJob(job);
      const poll = async () => {
        try {
          job = await api.getExport(job.id);
          setExportJob(job);
          if (job.status === "done") {
            const a = document.createElement("a");
            a.href = api.exportDownloadUrl(job);
            a.download = job.file_name ?? "";
            document.body.appendChild(a);
            a.click();
            a.remove();
            exportPollRef.current = window.setTimeout(() => setExportJob(null), 8000);
            return;
          }
          if (job.status === "failed") return;
        } catch {
          /* transient network error, keep polling */
        }
        exportPollRef.current = window.setTimeout(() => void poll(), 1000);
      };
      exportPollRef.current = window.setTimeout(() => void poll(), 600);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }
  const [error, setError] = useState<string | null>(null);
  const [filterLocation, setFilterLocation] = useState("");
  const [filterPortal, setFilterPortal] = useState("all");
  // "gulf" = the six GCC countries; "" = any (incl. rows with no known country).
  const [filterCountry, setFilterCountry] = useState("gulf");
  const [filterSector, setFilterSector] = useState("");
  const [gulf, setGulf] = useState<GulfCountry[]>([]);
  const [eta, setEta] = useState<number | null>(null);
  const [nav, setNav] = useState<NavKey>("crawl");
  const [autoModalOpen, setAutoModalOpen] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [analyticsRefreshKey, setAnalyticsRefreshKey] = useState(0);
  const loadingRef = useRef(false);
  const offsetRef = useRef(0);
  const hasMoreRef = useRef(false);
  const wasRunningRef = useRef(false);

  useEffect(() => {
    void api
      .pacing()
      .then(setPacing)
      .catch((err: Error) => setError(err.message));
    void api
      .portals()
      .then(setPortals)
      .catch((err: Error) => setError(err.message));
    void api
      .gulf()
      .then(setGulf)
      .catch((err: Error) => setError(err.message));
  }, []);

  /** Every Gulf city, plus one "city not given" entry per country (jobs whose
   *  listing names only the country are stored under the country key). */
  const gulfCities = useMemo<LocationMeta[]>(
    () =>
      gulf.flatMap((c) => [
        ...c.cities.map((city) => ({
          key: city.key,
          label: `${city.label} (${c.label})`,
          country: c.key,
          api_value: city.key,
          lat: city.lat,
          lng: city.lng,
        })),
        {
          key: c.key,
          label: `${c.label} (city not given)`,
          country: c.key,
          api_value: c.key,
          lat: c.lat,
          lng: c.lng,
        },
      ]),
    [gulf]
  );

  /** City filter options: the selected country's cities (all Gulf cities otherwise). */
  const inventoryLocations = useMemo(
    () =>
      filterCountry && filterCountry !== "gulf"
        ? gulfCities.filter((l) => l.country === filterCountry)
        : gulfCities,
    [gulfCities, filterCountry]
  );

  const jobFilters = useMemo<JobFilterParams>(
    () => ({
      portal: filterPortal === "all" ? undefined : filterPortal,
      location: filterLocation || undefined,
      country: filterCountry || undefined,
      sector: filterSector || undefined,
    }),
    [filterPortal, filterLocation, filterCountry, filterSector]
  );

  useEffect(() => {
    let cancelled = false;
    void Promise.all([api.locations(portal), api.industries(portal)])
      .then(([locs, inds]) => {
        if (cancelled) return;
        setLocations(locs);
        setIndustries(inds);
        const preferredLoc =
          locs.find((l) => l.key === "dubai")?.key ?? locs[0]?.key ?? "";
        setSelectedLocations(preferredLoc ? [preferredLoc] : []);
        const preferredInd =
          inds.find((i) => i.key === "it")?.key ?? inds[0]?.key ?? "";
        setIndustry(preferredInd);
      })
      .catch((err: Error) => {
        if (!cancelled) setError(err.message);
      });
    return () => {
      cancelled = true;
    };
  }, [portal]);

  useEffect(() => {
    setFilterLocation(""); // a city from another country would match nothing
  }, [filterCountry]);

  const resetAndLoadJobs = useCallback(async () => {
    loadingRef.current = true;
    setLoadingMore(true);
    offsetRef.current = 0;
    try {
      const data = await api.jobs({ ...jobFilters, limit: PAGE_SIZE, offset: 0 });
      setJobs(data.items);
      setTotal(data.total);
      setHasMore(data.has_more);
      offsetRef.current = data.items.length;
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      loadingRef.current = false;
      setLoadingMore(false);
    }
  }, [jobFilters]);

  useEffect(() => {
    hasMoreRef.current = hasMore;
  }, [hasMore]);

  const loadMoreJobs = useCallback(async () => {
    if (loadingRef.current || !hasMoreRef.current) return;
    loadingRef.current = true;
    setLoadingMore(true);
    try {
      const data = await api.jobs({
        ...jobFilters,
        limit: PAGE_SIZE,
        offset: offsetRef.current,
      });
      setJobs((prev) => {
        const seen = new Set(
          prev.map((j) => `${j.source_portal ?? ""}:${j.job_id}`)
        );
        const merged = [...prev];
        for (const item of data.items) {
          const key = `${item.source_portal ?? ""}:${item.job_id}`;
          if (!seen.has(key)) merged.push(item);
        }
        return merged;
      });
      setTotal(data.total);
      setHasMore(data.has_more);
      offsetRef.current += data.items.length;
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      loadingRef.current = false;
      setLoadingMore(false);
    }
  }, [jobFilters]);

  useEffect(() => {
    void resetAndLoadJobs();
  }, [resetAndLoadJobs]);

  useEffect(() => {
    const tick = () => {
      void api.crawlStatus().then((status) => {
        setRunning(status.running);
        setProgress(status.progress);
        if (status.last_result) setResult(status.last_result);
        if (wasRunningRef.current && !status.running && status.last_result) {
          void resetAndLoadJobs();
          setAnalyticsRefreshKey((k) => k + 1);
        }
        wasRunningRef.current = status.running;
        if (status.error) setError(status.error);
      });
    };
    tick();
    const id = window.setInterval(tick, running ? 500 : 4000);
    return () => window.clearInterval(id);
  }, [running, resetAndLoadJobs]);

  useEffect(() => {
    if (!running) setCancelling(false);
  }, [running]);

  function toggleLocation(key: string) {
    setSelectedLocations((prev) =>
      prev.includes(key) ? prev.filter((x) => x !== key) : [...prev, key]
    );
  }

  function selectCountry(country: string) {
    const keys = locations.filter((l) => l.country === country).map((l) => l.key);
    setSelectedLocations((prev) => {
      const allSelected = keys.every((k) => prev.includes(k));
      if (allSelected) return prev.filter((k) => !keys.includes(k));
      return [...new Set([...prev, ...keys])];
    });
  }

  async function launchCrawl(payload: {
    portal: string;
    portals?: string[];
    locations: string[];
    industry: string | null;
    industries?: string[];
    all_industries?: boolean;
    max_pages: number | null;
  }) {
    if (!payload.locations.length) {
      setError("Select at least one location");
      return;
    }
    if (
      !payload.all_industries &&
      payload.industries &&
      payload.industries.length === 0
    ) {
      setError("Select at least one industry");
      return;
    }
    if (payload.portals && payload.portals.length === 0) {
      setError("Select at least one portal");
      return;
    }
    setError(null);
    setResult(null);
    setRunning(true);
    setNav("crawl");
    try {
      const res = await api.startCrawl(payload);
      setEta(res.estimated_minutes ?? null);
    } catch (err) {
      setRunning(false);
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function startCrawl() {
    await launchCrawl({
      portal,
      locations: selectedLocations,
      industry: industry || null,
      max_pages: maxPages,
    });
  }

  async function startAutoCrawl(payload: {
    portal: string;
    portals: string[];
    locations: string[];
    industry: string | null;
    industries: string[];
    all_industries: boolean;
    max_pages: number | null;
  }) {
    setAutoModalOpen(false);
    await launchCrawl(payload);
  }

  async function cancelCrawl() {
    setCancelling(true);
    try {
      await api.cancelCrawl();
    } catch (err) {
      setCancelling(false);
      setError(err instanceof Error ? err.message : String(err));
    }
  }


  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand">
          <span className="brand-mark">GJ</span>
          <div>
            <strong>Gulf Jobs</strong>
            <span>Job market intelligence</span>
          </div>
        </div>
        <nav className="nav" aria-label="Main">
          <span className="nav-label">Workspace</span>
          {NAV_ITEMS.map((item) => (
            <button
              key={item.key}
              type="button"
              className={nav === item.key ? "nav-item active" : "nav-item"}
              aria-current={nav === item.key ? "page" : undefined}
              onClick={() => setNav(item.key)}
            >
              {item.icon}
              {item.label}
            </button>
          ))}
        </nav>
        <div className="sidebar-foot">
          <strong>Naukrigulf, GulfTalent, Bayt</strong>
          Six GCC countries, one request at a time
        </div>
        <div className="sidebar-user">
            <span className="user-avatar" aria-hidden="true">
              {username.slice(0, 1).toUpperCase()}
            </span>
            <span className="user-name" title={username}>{username}</span>
            <button type="button" className="signout-btn" onClick={onSignOut}>
              Sign out
            </button>
        </div>
      </aside>

      <main className="main">
        <header className="topbar">
          <div>
            <h1>{PAGE_TITLES[nav].title}</h1>
            <p className="muted">{PAGE_TITLES[nav].subtitle}</p>
          </div>
          <div className="topbar-actions">
            {nav === "crawl" && !running && (
              <button
                type="button"
                className="btn primary"
                onClick={() => setAutoModalOpen(true)}
              >
                New full crawl
              </button>
            )}
            {nav === "crawl" && running && (
              <button
                type="button"
                className="btn ghost danger"
                disabled={cancelling}
                onClick={() => void cancelCrawl()}
              >
                {cancelling ? "Cancelling..." : "Cancel crawl"}
              </button>
            )}
            <div className={`pulse ${running ? "on" : ""}`}>
              <span className="dot" />
              {running ? "Crawling" : "Idle"}
            </div>
          </div>
        </header>

        {error && (
          <div className="banner error" role="alert">
            {error}
            <button type="button" className="btn tiny" onClick={() => setError(null)}>
              Dismiss
            </button>
          </div>
        )}

        {nav === "crawl" ? (
          <div className="stack">
            <LiveActivity
              running={running}
              progress={progress}
              result={result}
            />
            <ScheduleCard running={running} onError={setError} />
            <CrawlControls
              portals={portals}
              portal={portal}
              locations={locations}
              industries={industries}
              pacing={pacing}
              selectedLocations={selectedLocations}
              industry={industry}
              maxPages={maxPages}
              running={running}
              estimatedMinutes={eta}
              onPortal={setPortal}
              onToggleLocation={toggleLocation}
              onSelectCountry={selectCountry}
              onIndustry={setIndustry}
              onMaxPages={setMaxPages}
              onStart={() => void startCrawl()}
            />
          </div>
        ) : nav === "jobs" ? (
          <JobsPanel
            jobs={jobs}
            total={total}
            loaded={jobs.length}
            hasMore={hasMore}
            loadingMore={loadingMore}
            clearing={clearing}
            portals={portals}
            filterPortal={filterPortal}
            locations={inventoryLocations}
            filterLocation={filterLocation}
            countries={gulf}
            filterCountry={filterCountry}
            filterSector={filterSector}
            onFilterPortal={setFilterPortal}
            onFilterLocation={setFilterLocation}
            onFilterCountry={setFilterCountry}
            onFilterSector={setFilterSector}
            onLoadMore={loadMoreJobs}
            exportJob={exportJob}
            onExport={(format) => void startExport(format)}
            onClear={() => {
              const scope =
                filterPortal === "all"
                  ? "all portals"
                  : portals.find((p) => p.key === filterPortal)?.label ??
                    filterPortal;
              if (
                !window.confirm(
                  `Delete all stored jobs for ${scope}? This cannot be undone.`
                )
              ) {
                return;
              }
              setClearing(true);
              void api
                .clearJobs({
                  portal: filterPortal === "all" ? undefined : filterPortal,
                })
                .then(() => resetAndLoadJobs())
                .catch((err: unknown) =>
                  setError(err instanceof Error ? err.message : String(err))
                )
                .finally(() => setClearing(false));
            }}
          />
        ) : (
          <AnalyticsPanel
            portals={portals}
            countries={gulf}
            locations={gulfCities}
            refreshKey={analyticsRefreshKey}
          />
        )}
      </main>

      <AutoCrawlModal
        open={autoModalOpen}
        portals={portals}
        portal={portal}
        locations={locations}
        industries={industries}
        industry={industry}
        running={running}
        onPortal={setPortal}
        onIndustry={setIndustry}
        onClose={() => setAutoModalOpen(false)}
        onStart={(payload) => void startAutoCrawl(payload)}
      />
    </div>
  );
}
