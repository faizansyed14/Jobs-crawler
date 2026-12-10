import { useCallback, useEffect, useMemo, useState } from "react";
import {
  api,
  SECTOR_LABELS,
  type GulfCountry,
  type JobAnalytics,
  type LocationMeta,
  type PortalMeta,
  type Sector,
} from "../api";
import { CITY_COLORS, LineChart, type ChartSeries } from "./LineChart";

type Granularity = "day" | "week" | "month";
type ViewMode = "total" | "sector" | "city";

type Props = {
  portals: PortalMeta[];
  countries: GulfCountry[];
  /** Gulf cities, for labels. */
  locations: LocationMeta[];
  refreshKey: number;
};

type BarRow = { key: string; label: string; count: number; color?: string };

const SECTOR_COLORS: Record<string, string> = { ict: "#2563eb", non_ict: "#0d9488" };

const GRANULARITY: Record<Granularity, { tab: string; range: string; unit: string }> = {
  day: { tab: "Daily", range: "Last 30 days", unit: "day" },
  week: { tab: "Weekly", range: "Last 12 weeks", unit: "week" },
  month: { tab: "Monthly", range: "Last 12 months", unit: "month" },
};

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** "2026-12-01" → "1 Dec", "2026-W49" → "Week 49", "2026-12" → "Dec 2026". */
function periodLabel(period: string): string {
  const week = /^(\d{4})-W(\d{2})$/.exec(period);
  if (week) return `Week ${Number(week[2])}`;
  const month = /^(\d{4})-(\d{2})$/.exec(period);
  if (month) return `${MONTHS[Number(month[2]) - 1]} ${month[1]}`;
  const day = /^(\d{4})-(\d{2})-(\d{2})$/.exec(period);
  if (day) return `${Number(day[3])} ${MONTHS[Number(day[2]) - 1]}`;
  return period;
}

function cityLabel(key: string, locations: LocationMeta[]): string {
  return locations.find((l) => l.key === key)?.label ?? key.replace(/_/g, " ");
}

function BarList({
  rows,
  loading,
  empty,
  color = "",
  total,
}: {
  rows: BarRow[];
  loading: boolean;
  empty: string;
  color?: string;
  /** When given, each row also shows its share of this total. */
  total?: number;
}) {
  const max = Math.max(1, ...rows.map((r) => r.count));
  return (
    <ul className="analytics-list">
      {rows.map((row) => (
        <li key={row.key}>
          <div className="analytics-list-row">
            <span className="analytics-list-label" title={row.label}>
              {row.label}
            </span>
            <span className="analytics-list-value">
              <strong className="mono">{row.count.toLocaleString()}</strong>
              {total ? <span className="muted mono">{Math.round((row.count / total) * 100)}%</span> : null}
            </span>
          </div>
          <div className="analytics-bar-track">
            <div
              className="analytics-bar-fill"
              style={{
                width: `${Math.max(2, Math.round((row.count / max) * 100))}%`,
                background: row.color || color || undefined,
              }}
            />
          </div>
        </li>
      ))}
      {!loading && !rows.length && <li className="muted">{empty}</li>}
    </ul>
  );
}

function toSeries(data: JobAnalytics, mode: ViewMode, locations: LocationMeta[]): ChartSeries[] {
  if (mode === "sector") {
    return (data.by_sector_timeline ?? []).map((s) => ({
      id: s.key,
      label: SECTOR_LABELS[s.key as Sector] ?? s.key,
      color: SECTOR_COLORS[s.key] ?? "#475569",
      points: s.timeline.map((p) => ({ x: p.period, y: p.count })),
    }));
  }
  if (mode === "city") {
    return data.by_city.map((row, i) => ({
      id: row.city,
      label: cityLabel(row.city, locations),
      color: CITY_COLORS[i % CITY_COLORS.length],
      points: row.timeline.map((p) => ({ x: p.period, y: p.count })),
    }));
  }
  return [
    {
      id: "total",
      label: "All jobs",
      color: "#2563eb",
      points: data.timeline.map((p) => ({ x: p.period, y: p.count })),
    },
  ];
}

export function AnalyticsPanel({ portals, countries, locations, refreshKey }: Props) {
  const [granularity, setGranularity] = useState<Granularity>("day");
  const [viewMode, setViewMode] = useState<ViewMode>("total");
  const [portal, setPortal] = useState("all");
  const [location, setLocation] = useState("");
  const [country, setCountry] = useState("gulf");
  const [sector, setSector] = useState("");
  const [data, setData] = useState<JobAnalytics | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.analytics({
        granularity,
        portal: portal === "all" ? undefined : portal,
        location: location || undefined,
        country: country || undefined,
        sector: sector || undefined,
      });
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [granularity, portal, location, country, sector]);

  const cityOptions = useMemo(
    () => (country && country !== "gulf" ? locations.filter((l) => l.country === country) : locations),
    [locations, country]
  );

  useEffect(() => setLocation(""), [country]);
  useEffect(() => {
    if (location && viewMode === "city") setViewMode("total");
  }, [location, viewMode]);

  useEffect(() => {
    void load();
  }, [load, refreshKey]);

  useEffect(() => {
    const id = window.setInterval(() => void load(), 30000);
    return () => window.clearInterval(id);
  }, [load]);

  const chartSeries = useMemo(
    () => (data ? toSeries(data, viewMode, locations) : []),
    [data, viewMode, locations]
  );

  const g = GRANULARITY[granularity];
  const inRange = data?.total_in_range ?? 0;
  const ictCount = data?.by_sector?.find((s) => s.key === "ict")?.count ?? 0;
  const ictShare = inRange ? Math.round((ictCount / inRange) * 100) : null;

  return (
    <section className="analytics-stack">
      <div className="card">
        <div className="card-head">
          <div>
            <h2>Posting trends</h2>
            <p>
              Jobs counted on the date the portal says they were posted (Gulf time), not the
              date they were crawled.
            </p>
          </div>
          <button type="button" className="btn ghost tiny" disabled={loading} onClick={() => void load()}>
            {loading ? "Refreshing..." : "Refresh"}
          </button>
        </div>

        <div className="analytics-controls">
          <div className="seg-control" role="tablist" aria-label="Time period">
            {(["day", "week", "month"] as Granularity[]).map((k) => (
              <button
                key={k}
                type="button"
                role="tab"
                aria-selected={granularity === k}
                className={granularity === k ? "seg active" : "seg"}
                onClick={() => setGranularity(k)}
              >
                {GRANULARITY[k].tab}
              </button>
            ))}
          </div>
          <div className="seg-control" role="tablist" aria-label="Chart view">
            {(
              [
                ["total", "All jobs"],
                ["sector", "ICT vs Non-ICT"],
                ["city", "By city"],
              ] as [ViewMode, string][]
            ).map(([k, text]) => (
              <button
                key={k}
                type="button"
                role="tab"
                aria-selected={viewMode === k}
                className={viewMode === k ? "seg active" : "seg"}
                onClick={() => setViewMode(k)}
                disabled={k === "city" && Boolean(location)}
                title={k === "city" && location ? "Clear the city filter to compare cities" : undefined}
              >
                {text}
              </button>
            ))}
          </div>
        </div>

        <div className="analytics-filters">
          <label>
            Portal
            <select value={portal} onChange={(e) => setPortal(e.target.value)}>
              <option value="all">All portals</option>
              {portals.map((p) => (
                <option key={p.key} value={p.key}>
                  {p.label}
                </option>
              ))}
            </select>
          </label>
          <label>
            Country
            <select value={country} onChange={(e) => setCountry(e.target.value)}>
              <option value="gulf">All Gulf countries</option>
              {countries.map((c) => (
                <option key={c.key} value={c.key}>
                  {c.label}
                </option>
              ))}
              <option value="">Any country</option>
            </select>
          </label>
          <label>
            Category
            <select value={sector} onChange={(e) => setSector(e.target.value)}>
              <option value="">ICT + Non-ICT</option>
              <option value="ict">ICT</option>
              <option value="non_ict">Non-ICT</option>
            </select>
          </label>
          <label>
            City
            <select value={location} onChange={(e) => setLocation(e.target.value)}>
              <option value="">All cities</option>
              {cityOptions.map((l) => (
                <option key={l.key} value={l.key}>
                  {l.label}
                </option>
              ))}
            </select>
          </label>
        </div>

        {error && <div className="banner error">{error}</div>}

        <div className="metric-grid analytics-metrics">
          <div className="metric">
            <span className="metric-label">Jobs posted</span>
            <span className="metric-value mono">{data ? inRange.toLocaleString() : "-"}</span>
            <span className="metric-sub">{g.range}</span>
          </div>
          <div className="metric">
            <span className="metric-label">ICT share</span>
            <span className="metric-value mono">{ictShare == null ? "-" : `${ictShare}%`}</span>
            <span className="metric-sub">
              {data ? `${ictCount.toLocaleString()} ICT of ${inRange.toLocaleString()}` : ""}
            </span>
          </div>
          <div className="metric">
            <span className="metric-label">Average per {g.unit}</span>
            <span className="metric-value mono">{data ? data.average_per_period.toLocaleString() : "-"}</span>
            <span className="metric-sub">{g.range}</span>
          </div>
          <div className="metric">
            <span className="metric-label">Busiest {g.unit}</span>
            <span className="metric-value mono">{data ? data.peak_period_count.toLocaleString() : "-"}</span>
            <span className="metric-sub">{data?.peak_period ? periodLabel(data.peak_period) : "No postings"}</span>
          </div>
        </div>

        <LineChart
          series={chartSeries}
          formatLabel={periodLabel}
          emptyLabel={loading ? "Loading chart..." : `No jobs posted in the ${g.range.toLowerCase()}.`}
        />
        <p className="analytics-note">
          {data ? `${data.total_all_time.toLocaleString()} jobs stored in total for these filters.` : ""}
        </p>
      </div>

      <div className="analytics-grid three">
        <div className="card">
          <div className="card-head compact">
            <h3>By category</h3>
          </div>
          <BarList
            loading={loading}
            total={inRange}
            empty="No jobs in this period."
            rows={(data?.by_sector ?? []).map((r) => ({
              key: r.key,
              label: SECTOR_LABELS[r.key as Sector] ?? r.key,
              count: r.count,
              color: SECTOR_COLORS[r.key],
            }))}
          />
        </div>

        <div className="card">
          <div className="card-head compact">
            <h3>By country</h3>
          </div>
          <BarList
            loading={loading}
            total={inRange}
            color="#0d9488"
            empty="No jobs in this period."
            rows={(data?.by_country ?? []).map((r) => ({
              key: r.key,
              label: countries.find((c) => c.key === r.key)?.label ?? r.key,
              count: r.count,
            }))}
          />
        </div>

        <div className="card">
          <div className="card-head compact">
            <h3>By portal</h3>
          </div>
          <BarList
            loading={loading}
            total={inRange}
            color="#7c3aed"
            empty="No jobs in this period."
            rows={(data?.by_portal ?? []).map((r) => ({
              key: r.portal,
              label: portals.find((p) => p.key === r.portal)?.label ?? r.portal,
              count: r.count,
            }))}
          />
        </div>
      </div>

      <div className="analytics-grid">
        <div className="card">
          <div className="card-head compact">
            <h3>Top cities</h3>
          </div>
          <BarList
            loading={loading}
            empty="No jobs in this period."
            rows={(data?.city_totals ?? []).slice(0, 10).map((r) => ({
              key: r.city,
              label: cityLabel(r.city, locations),
              count: r.count,
            }))}
          />
        </div>

        <div className="card">
          <div className="card-head compact">
            <h3>Top hiring companies</h3>
            <span className="muted small">Confidential employers not shown</span>
          </div>
          <BarList
            loading={loading}
            color="#c2410c"
            empty="No named employers in this period."
            rows={(data?.top_companies ?? []).map((r) => ({ key: r.key, label: r.key, count: r.count }))}
          />
        </div>
      </div>
    </section>
  );
}
