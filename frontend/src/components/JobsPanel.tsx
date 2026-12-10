import { useEffect, useRef } from "react";
import {
  SECTOR_LABELS,
  type ExportJob,
  type GulfCountry,
  type JobItem,
  type LocationMeta,
  type PortalMeta,
} from "../api";

type Props = {
  jobs: JobItem[];
  total: number;
  loaded: number;
  hasMore: boolean;
  loadingMore: boolean;
  portals: PortalMeta[];
  filterPortal: string;
  locations: LocationMeta[];
  filterLocation: string;
  countries: GulfCountry[];
  filterCountry: string;
  filterSector: string;
  onFilterPortal: (value: string) => void;
  onFilterLocation: (value: string) => void;
  onFilterCountry: (value: string) => void;
  onFilterSector: (value: string) => void;
  onExport: (format: "xlsx" | "csv") => void;
  exportJob?: ExportJob | null;
  onClear: () => void;
  clearing?: boolean;
  onLoadMore: () => void;
};

function portalLabel(
  portals: PortalMeta[],
  key: string | null | undefined
): string {
  if (!key) return "-";
  return portals.find((p) => p.key === key)?.label ?? key;
}

// The Country column already names the country, so the location cell keeps
// only the city part ("Dubai - United Arab Emirates (UAE)" becomes "Dubai").
const COUNTRY_WORDS =
  /^(united arab emirates|uae|saudi arabia|ksa|qatar|kuwait|bahrain|oman)(\s*\(.*\))?$/i;

function shortLocation(raw: string | null | undefined): string {
  if (!raw) return "-";
  const parts = raw
    .split(/\s+-\s+|,/)
    .map((p) => p.trim())
    .filter((p) => p && !COUNTRY_WORDS.test(p));
  const unique = [...new Set(parts)];
  return unique.length ? unique.join(", ") : raw.trim();
}

export function JobsPanel({
  jobs,
  total,
  loaded,
  hasMore,
  loadingMore,
  portals,
  filterPortal,
  locations,
  filterLocation,
  countries,
  filterCountry,
  filterSector,
  onFilterPortal,
  onFilterLocation,
  onFilterCountry,
  onFilterSector,
  onExport,
  exportJob = null,
  onClear,
  clearing = false,
  onLoadMore,
}: Props) {
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const sentinelRef = useRef<HTMLDivElement | null>(null);
  const sentinelVisibleRef = useRef(false);
  const prevCountRef = useRef(0);
  const countryLabel = (key: string | null | undefined) =>
    (key && countries.find((c) => c.key === key)?.label) || "-";
  const exporting =
    exportJob?.status === "queued" || exportJob?.status === "running";
  const onLoadMoreRef = useRef(onLoadMore);
  const hasMoreRef = useRef(hasMore);
  const loadingMoreRef = useRef(loadingMore);

  useEffect(() => {
    onLoadMoreRef.current = onLoadMore;
    hasMoreRef.current = hasMore;
    loadingMoreRef.current = loadingMore;
  });

  // Infinite scroll: the page itself scrolls (no inner table box), so watch
  // the end of the table against the window. Loads 400px before the last row.
  useEffect(() => {
    const node = sentinelRef.current;
    if (!node) return;
    const obs = new IntersectionObserver(
      (entries) => {
        sentinelVisibleRef.current = entries.some((e) => e.isIntersecting);
        if (!sentinelVisibleRef.current) return;
        if (!hasMoreRef.current || loadingMoreRef.current) return;
        onLoadMoreRef.current();
      },
      { rootMargin: "0px 0px 400px 0px" }
    );
    obs.observe(node);
    return () => obs.disconnect();
  }, []);

  // After a batch arrives the end may still be in view (tall screen, short
  // rows): keep loading until the page can scroll. A failed load adds no rows,
  // so it does not retry in a loop; scrolling again tries again.
  useEffect(() => {
    const count = jobs.length;
    if (count < prevCountRef.current && wrapRef.current) {
      // Filters changed: bring the top of the table back into view.
      const top = wrapRef.current.getBoundingClientRect().top;
      if (top < 0) window.scrollBy({ top: top - 16 });
    }
    prevCountRef.current = count;
    if (sentinelVisibleRef.current && hasMore && !loadingMore) onLoadMore();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jobs.length, hasMore]);

  return (
    <section className="card">
      <div className="card-head row">
        <div>
          <h2>Job inventory</h2>
          <p>
            {total.toLocaleString()} jobs match. Showing {loaded.toLocaleString()}
            {hasMore ? "; more load as you scroll." : "."}
          </p>
        </div>
        <div className="toolbar">
          <div className="toolbar-group">
          <select
            value={filterPortal}
            onChange={(e) => onFilterPortal(e.target.value)}
            aria-label="Filter by portal"
          >
            <option value="all">All portals</option>
            {portals.map((p) => (
              <option key={p.key} value={p.key}>
                {p.label}
              </option>
            ))}
          </select>
          <select
            value={filterCountry}
            onChange={(e) => onFilterCountry(e.target.value)}
            aria-label="Filter by country"
          >
            <option value="gulf">All Gulf countries</option>
            {countries.map((c) => (
              <option key={c.key} value={c.key}>
                {c.label}
              </option>
            ))}
            <option value="">Any country (incl. unknown)</option>
          </select>
          <select
            value={filterSector}
            onChange={(e) => onFilterSector(e.target.value)}
            aria-label="Filter by category"
            title="ICT: software, cyber security, cloud, data and AI, networks, IT support. Non-ICT: everything else, such as hospitality, cleaning, sales and construction."
          >
            <option value="">ICT + Non-ICT</option>
            <option value="ict">ICT only</option>
            <option value="non_ict">Non-ICT only</option>
          </select>
          <select
            value={filterLocation}
            onChange={(e) => onFilterLocation(e.target.value)}
            aria-label="Filter by city"
          >
            <option value="">All cities</option>
            {locations.map((loc) => (
              <option key={loc.key} value={loc.key}>
                {loc.label}
              </option>
            ))}
          </select>
          </div>
          <span className="toolbar-divider" aria-hidden="true" />
          <div className="toolbar-group">
          <button
            type="button"
            className="btn"
            disabled={!total || exporting}
            onClick={() => onExport("xlsx")}
            title="All matching jobs, one sheet per city"
          >
            Export Excel
          </button>
          <button
            type="button"
            className="btn"
            disabled={!total || exporting}
            onClick={() => onExport("csv")}
            title="Fastest for very large exports"
          >
            Export CSV
          </button>
          <button
            type="button"
            className="btn ghost danger"
            disabled={!total || clearing}
            onClick={onClear}
          >
            {clearing ? "Clearing..." : "Clear jobs"}
          </button>
          </div>
        </div>
      </div>

      {exportJob && (
        <div
          className={`export-status ${exportJob.status}`}
          role="status"
          aria-live="polite"
        >
          <div className="export-status-text">
            {exportJob.status === "failed"
              ? `Export failed: ${exportJob.error ?? "unknown error"}`
              : exportJob.status === "done"
              ? `Export ready: ${exportJob.rows_written.toLocaleString()} rows${
                  exportJob.file_size
                    ? `, ${(exportJob.file_size / 1e6).toFixed(1)} MB`
                    : ""
                }. Download started.`
              : `Preparing ${exportJob.format.toUpperCase()}: ${exportJob.rows_written.toLocaleString()} of ${exportJob.total_rows.toLocaleString()} rows`}
          </div>
          {exportJob.status !== "failed" && (
            <div className="export-bar">
              <span style={{ width: `${exportJob.percent ?? 0}%` }} />
            </div>
          )}
        </div>
      )}

      <div className="table-wrap" ref={wrapRef}>
        <table>
          <thead>
            <tr>
              <th>Portal</th>
              <th>Title</th>
              <th>Category</th>
              <th>Company</th>
              <th>Country</th>
              <th>Location</th>
              <th>Salary</th>
              <th>Posted</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            {jobs.map((job) => (
              <tr key={`${job.source_portal ?? "x"}:${job.job_id}`}>
                <td>
                  <span className="portal-tag">
                    {portalLabel(portals, job.source_portal)}
                  </span>
                </td>
                <td className="title-cell">{job.title}</td>
                <td>
                  {job.sector ? (
                    <span className={`sector-tag ${job.sector}`}>
                      {SECTOR_LABELS[job.sector]}
                    </span>
                  ) : (
                    "-"
                  )}
                </td>
                <td>{job.company_name}</td>
                <td>{countryLabel(job.country)}</td>
                <td className="loc-cell">{shortLocation(job.location || job.search_location)}</td>
                <td className="mono muted">{job.salary || "-"}</td>
                <td className="mono muted nowrap">
                  {new Date(job.posted_at).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" })}
                </td>
                <td>
                  <div className="row-actions">
                    <a href={job.url} target="_blank" rel="noreferrer">
                      Open
                    </a>
                    <button
                      type="button"
                      className="btn tiny"
                      onClick={() => void navigator.clipboard.writeText(job.url)}
                    >
                      Copy
                    </button>
                  </div>
                </td>
              </tr>
            ))}
            {!jobs.length && (
              <tr>
                <td colSpan={9} className="empty">
                  No jobs match these filters yet.
                </td>
              </tr>
            )}
          </tbody>
        </table>
        <div ref={sentinelRef} className="scroll-sentinel" aria-live="polite">
          {loadingMore && jobs.length > 0 && (
            <span className="loading-row">
              <span className="spinner" aria-hidden="true" />
              Loading more jobs...
            </span>
          )}
          {!hasMore && jobs.length > 0 && (
            <span className="muted">All {total.toLocaleString()} jobs loaded</span>
          )}
        </div>
      </div>
    </section>
  );
}
