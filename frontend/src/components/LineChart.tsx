import { useEffect, useMemo, useRef, useState } from "react";

export type ChartPoint = { x: string; y: number };

export type ChartSeries = {
  id: string;
  label: string;
  color: string;
  points: ChartPoint[];
};

type Props = {
  series: ChartSeries[];
  height?: number;
  emptyLabel?: string;
  /** Turns a period key ("2026-12-01", "2026-W49", "2026-12") into a label. */
  formatLabel?: (period: string) => string;
};

const PAD = { top: 16, right: 16, bottom: 30, left: 40 };

const CITY_COLORS = [
  "#2563eb",
  "#0f766e",
  "#c2410c",
  "#7c3aed",
  "#be123c",
  "#0369a1",
  "#a16207",
  "#475569",
];

/** Round the y-axis top up to a tidy number (1, 2, 5, 10, 20, 50...). */
function niceMax(value: number): number {
  if (value <= 4) return 4;
  const pow = 10 ** Math.floor(Math.log10(value));
  for (const step of [1, 2, 2.5, 5, 10]) {
    if (step * pow >= value) return step * pow;
  }
  return 10 * pow;
}

/**
 * Responsive line chart: drawn at the real width of its box, so it never
 * overflows the page and its text is never stretched.
 */
export function LineChart({ series, height = 280, emptyLabel = "No data yet", formatLabel }: Props) {
  const boxRef = useRef<HTMLDivElement | null>(null);
  const [width, setWidth] = useState(0);
  const [hover, setHover] = useState<number | null>(null);

  useEffect(() => {
    const node = boxRef.current;
    if (!node) return;
    const update = () => setWidth(Math.floor(node.getBoundingClientRect().width));
    update();
    const obs = new ResizeObserver(update);
    obs.observe(node);
    return () => obs.disconnect();
  }, []);

  const label = (p: string) => (formatLabel ? formatLabel(p) : p);

  const plot = useMemo(() => {
    if (width < 50) return null;
    const allPoints = series.flatMap((s) => s.points);
    if (!allPoints.length) return null;

    const innerW = width - PAD.left - PAD.right;
    const innerH = height - PAD.top - PAD.bottom;
    const labels = series[0]?.points.map((p) => p.x) ?? [];
    const maxY = niceMax(Math.max(0, ...allPoints.map((p) => p.y)));
    const step = labels.length <= 1 ? 0 : innerW / (labels.length - 1);
    const xAt = (idx: number) => PAD.left + (labels.length <= 1 ? innerW / 2 : idx * step);
    const yAt = (value: number) => PAD.top + innerH - (value / maxY) * innerH;

    const paths = series.map((s) => ({
      ...s,
      d: s.points
        .map((p, idx) => `${idx === 0 ? "M" : "L"} ${xAt(idx).toFixed(1)} ${yAt(p.y).toFixed(1)}`)
        .join(" "),
    }));
    const gridY = [0, 0.25, 0.5, 0.75, 1].map((f) => ({ value: Math.round(maxY * f), y: yAt(maxY * f) }));
    // About one x label per 90px so they never collide.
    const every = Math.max(1, Math.ceil(labels.length / Math.max(2, Math.floor(innerW / 90))));
    return { labels, paths, gridY, xAt, yAt, innerW, step, every };
  }, [series, height, width]);

  const totalPoints = series.reduce((n, s) => n + s.points.reduce((m, p) => m + p.y, 0), 0);

  return (
    <div className="line-chart-wrap" ref={boxRef}>
      {!plot || totalPoints === 0 ? (
        <div className="chart-empty" style={{ height }}>
          <span>{emptyLabel}</span>
        </div>
      ) : (
        <>
          <svg
            width={width}
            height={height}
            className="line-chart"
            role="img"
            aria-label="Job posting trend chart"
            onMouseLeave={() => setHover(null)}
            onMouseMove={(e) => {
              const rect = e.currentTarget.getBoundingClientRect();
              const x = e.clientX - rect.left - PAD.left;
              const n = plot.labels.length;
              if (n === 0) return;
              const idx = n === 1 ? 0 : Math.round(x / plot.step);
              setHover(Math.min(n - 1, Math.max(0, idx)));
            }}
          >
            {plot.gridY.map((g) => (
              <g key={g.y}>
                <line x1={PAD.left} x2={width - PAD.right} y1={g.y} y2={g.y} className="chart-grid" />
                <text x={PAD.left - 8} y={g.y + 4} className="chart-axis-y" textAnchor="end">
                  {g.value}
                </text>
              </g>
            ))}

            {plot.labels.map((l, idx) => {
              const last = idx === plot.labels.length - 1;
              const regular = idx % plot.every === 0 && plot.labels.length - 1 - idx >= plot.every / 2;
              if (!last && !regular) return null;
              return (
                <text
                  key={l}
                  x={plot.xAt(idx)}
                  y={height - 8}
                  className="chart-axis-x"
                  textAnchor={last && plot.labels.length > 1 ? "end" : idx === 0 ? "start" : "middle"}
                >
                  {label(l)}
                </text>
              );
            })}

            {hover != null && (
              <line
                x1={plot.xAt(hover)}
                x2={plot.xAt(hover)}
                y1={PAD.top}
                y2={height - PAD.bottom}
                className="chart-hover-line"
              />
            )}

            {plot.paths.map((s) => (
              <path
                key={s.id}
                d={s.d}
                fill="none"
                stroke={s.color}
                strokeWidth={2}
                strokeLinejoin="round"
                strokeLinecap="round"
              />
            ))}

            {hover != null &&
              plot.paths.map((s) =>
                s.points[hover] ? (
                  <circle
                    key={s.id}
                    cx={plot.xAt(hover)}
                    cy={plot.yAt(s.points[hover].y)}
                    r={4}
                    fill={s.color}
                    stroke="#fff"
                    strokeWidth={2}
                  />
                ) : null
              )}
          </svg>

          {hover != null && plot.labels[hover] && (
            <div
              className="chart-tooltip"
              style={{
                left: Math.min(Math.max(plot.xAt(hover), 90), width - 90),
              }}
            >
              <strong>{label(plot.labels[hover])}</strong>
              {series.map((s) => (
                <div key={s.id}>
                  <span className="chart-tooltip-dot" style={{ background: s.color }} />
                  {s.label}: <b>{s.points[hover]?.y ?? 0}</b>
                </div>
              ))}
            </div>
          )}

          {series.length > 1 && (
            <div className="chart-legend">
              {series.map((s) => (
                <span key={s.id}>
                  <i style={{ background: s.color }} />
                  {s.label}
                </span>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}

export { CITY_COLORS };
