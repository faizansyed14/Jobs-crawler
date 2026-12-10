import { useCallback, useEffect, useState } from "react";
import type { ScheduleState } from "../api";
import { api } from "../api";

type Props = {
  running: boolean;
  onError: (message: string) => void;
};

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

function fmt(iso: string | null | undefined): string {
  if (!iso) return "-";
  const d = new Date(iso);
  return d.toLocaleString(undefined, {
    weekday: "short",
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function ScheduleCard({ running, onError }: Props) {
  const [state, setState] = useState<ScheduleState | null>(null);
  const [time, setTime] = useState("08:00");
  const [saving, setSaving] = useState(false);

  const load = useCallback(() => {
    void api
      .schedule()
      .then((s) => {
        setState(s);
        setTime(s.time);
      })
      .catch(() => {
        /* backend may be starting */
      });
  }, []);

  useEffect(() => {
    load();
    const id = window.setInterval(load, 30000);
    return () => window.clearInterval(id);
  }, [load]);

  useEffect(() => {
    load();
  }, [running, load]);

  async function save(body: { enabled?: boolean; time?: string; days?: number[] }) {
    setSaving(true);
    try {
      const next = await api.updateSchedule(body);
      setState(next);
      setTime(next.time);
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  }

  async function clearBlock(portal: string) {
    if (
      !window.confirm(
        `Allow ${portal} again now? It refused our requests recently. Retrying too soon can make the block longer and affects everyone on our IP.`
      )
    ) {
      return;
    }
    try {
      await api.clearPortalBlock(portal);
      load();
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    }
  }

  async function runNow() {
    if (
      !window.confirm(
        "Start a full crawl of all portals now? A first full crawl takes several hours; later runs only fetch what is new."
      )
    ) {
      return;
    }
    try {
      await api.runScheduleNow();
      load();
    } catch (err) {
      onError(err instanceof Error ? err.message : String(err));
    }
  }

  const enabled = state?.enabled ?? false;
  const days = state?.days ?? [0, 2, 4];

  function toggleDay(d: number) {
    const next = days.includes(d) ? days.filter((x) => x !== d) : [...days, d].sort();
    if (next.length === 0) {
      onError("Pick at least one day, or switch the schedule off.");
      return;
    }
    void save({ days: next });
  }
  const last = state?.last_run_summary;

  const dayText =
    days.length === 7 ? "every day" : days.map((d) => DAYS[d]).join(", ");
  const lastStatus =
    state?.last_run_status === "running"
      ? "Running now"
      : `${state?.last_run_status ?? "Unknown"}, finished ${fmt(state?.last_run_finished_at)}`;

  return (
    <section className="card">
      <div className="card-head row">
        <div>
          <h2>Scheduled crawl</h2>
          <p>
            Runs on {dayText}. Each run checks every portal and country, and stops
            once it reaches jobs already stored, so later runs only fetch what is
            new. The start time varies by up to {state?.jitter_minutes ?? 15} minutes.
          </p>
        </div>
        <label className="switch">
          <input
            type="checkbox"
            checked={enabled}
            disabled={saving || !state}
            onChange={(e) => void save({ enabled: e.target.checked, time })}
          />
          <span className="switch-track">
            <span className="switch-thumb" />
          </span>
          <span>{enabled ? "On" : "Off"}</span>
        </label>
      </div>

      <div className="schedule-controls">
        <div className="day-group" role="group" aria-label="Run on days">
          {DAYS.map((name, d) => (
            <button
              key={name}
              type="button"
              className={days.includes(d) ? "day-btn on" : "day-btn"}
              aria-pressed={days.includes(d)}
              disabled={saving || !state}
              onClick={() => toggleDay(d)}
            >
              {name}
            </button>
          ))}
        </div>
        <label className="field inline">
          <span>Start at</span>
          <input
            type="time"
            value={time}
            disabled={saving}
            onChange={(e) => setTime(e.target.value)}
            onBlur={() => {
              if (state && time && time !== state.time) void save({ time });
            }}
          />
        </label>
        <div className="schedule-meta">
          <span>
            Next run: <strong>{enabled ? fmt(state?.next_run_at) : "Off"}</strong>
          </span>
          <span>Time zone: {state?.timezone ?? "..."}</span>
        </div>
        <button
          type="button"
          className="btn push-right"
          disabled={running || state?.sweep_running}
          onClick={() => void runNow()}
        >
          Run now
        </button>
      </div>

      {state && !state.worker_online && (
        <p className="notice warn">
          The crawler worker is offline. Scheduled and queued crawls start when it is
          back (Docker: <code>docker compose ps worker</code>).
        </p>
      )}

      {state &&
        Object.entries(state.portal_blocks ?? {}).map(([portal, info]) => (
          <p key={portal} className="notice warn">
            <span>
              <strong>{portal}</strong> refused our requests and is paused until{" "}
              {fmt(info.until)}. Every crawl skips it until then ({info.reason}).
            </span>
            <button
              type="button"
              className="btn tiny"
              onClick={() => void clearBlock(portal)}
            >
              Allow again
            </button>
          </p>
        ))}

      {state?.last_run_started_at && (
        <p className="notice">
          <span>
            Last run ({last?.trigger ?? "schedule"}) started{" "}
            {fmt(state.last_run_started_at)}. {lastStatus}.
            {last?.jobs_new != null &&
              ` ${last.jobs_new.toLocaleString()} new of ${(last.jobs_found ?? 0).toLocaleString()} found, ${(last.pages_crawled ?? 0).toLocaleString()} requests.`}
            {last?.error ? ` Error: ${last.error}` : ""}
          </span>
        </p>
      )}
    </section>
  );
}
