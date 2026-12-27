import { useCallback, useEffect, useRef, useState } from "react";
import * as api from "../api/client";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import type { Stats } from "../api/types";
import { useReaderStore } from "../store/reader";
import {
  barGeometry,
  chartSummary,
  dayLabel,
  labelledDays,
  parseYmd,
  periodRange,
  type StatsPeriod,
} from "../lib/stats";
import { formatDuration } from "../lib/format";
import { CoverThumb } from "./CoverThumb";
import "../stats.css";
import { Button, Card, EmptyState, ErrorText, SectionTitle, SegmentedControl, TextButton } from "../ui";

const REFRESH_MS = 60_000;
const PERIODS: { value: StatsPeriod; label: string }[] = [
  { value: "week", label: "Last 7 days" },
  { value: "month", label: "Last 30 days" },
];

const PLOT_W = 600;
const PLOT_H = 140;
const AXIS_H = 22;

/** The "Stats" page: how much you listened, per day and per book, books
 * finished this year and the current streak (`GET /api/stats`). No badges. */
export function StatsTab({ onSelect }: { onSelect: (docId: string) => void }) {
  const documents = useReaderStore((s) => s.documents);
  const [period, setPeriod] = useState<StatsPeriod>("week");
  const [data, setData] = useState<Stats | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirmClear, setConfirmClear] = useState(false);
  const [clearing, setClearing] = useState(false);
  const mounted = useRef(true);
  // The newest request: an older one, for the other period, can answer later.
  const newest = useRef(0);

  const refresh = useCallback(async () => {
    const { from, to } = periodRange(period);
    const request = ++newest.current;
    const current = () => mounted.current && request === newest.current;
    try {
      const next = await api.getStats(from, to);
      if (!current()) return;
      setData(next);
      setError(null);
    } catch (err) {
      if (current()) setError(err instanceof Error ? err.message : String(err));
    }
  }, [period]);

  useEffect(() => {
    mounted.current = true;
    void refresh();
    const sub = subscribeToEvents(globalEventsUrl(), { "stats.changed": () => void refresh() });
    const interval = setInterval(() => void refresh(), REFRESH_MS);
    return () => {
      mounted.current = false;
      sub.close();
      clearInterval(interval);
    };
  }, [refresh]);

  async function clearHistory(): Promise<void> {
    setClearing(true);
    try {
      await api.clearListeningHistory();
      setConfirmClear(false);
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (mounted.current) setClearing(false);
    }
  }

  if (!data) {
    return (
      <div className="library-panel">
        <EmptyState role={error ? "alert" : "status"}>{error ?? "Loading…"}</EmptyState>
      </div>
    );
  }

  const bars = barGeometry(data.days, PLOT_W, PLOT_H);
  const labels = labelledDays(data.days);
  const slot = PLOT_W / Math.max(data.days.length, 1);
  const empty = data.total_listened_s <= 0;
  const faster = data.total_content_s > data.total_listened_s * 1.05;
  const streak = data.streak_days;

  return (
    <div className="library-panel stats">
      {error && (
        <ErrorText className="stats-error">
          {error}
        </ErrorText>
      )}
      <SegmentedControl
        className="stats-period"
        label="Period"
        value={period}
        options={PERIODS.map((p) => [p.value, p.label] as const)}
        onChange={setPeriod}
      />

      <dl className="stats-cards">
        <Card className="stats-card">
          <dt>Listened</dt>
          <dd>{formatDuration(data.total_listened_s)}</dd>
          {faster && <span className="stats-card-note">{formatDuration(data.total_content_s)} of book</span>}
        </Card>
        <Card className="stats-card">
          <dt>Current streak</dt>
          <dd>{streak === 1 ? "1 day" : `${streak} days`}</dd>
        </Card>
        <Card className="stats-card">
          <dt>Finished this year</dt>
          <dd>{data.finished_this_year === 1 ? "1 book" : `${data.finished_this_year} books`}</dd>
        </Card>
      </dl>

      {/* Nothing to draw: the message below says so on its own. */}
      {!empty && (
        <figure className="stats-chart">
          <svg
            viewBox={`0 0 ${PLOT_W} ${PLOT_H + AXIS_H}`}
            role="img"
            aria-label={chartSummary(data.days)}
            preserveAspectRatio="xMidYMid meet"
          >
            <line className="stats-axis" x1="0" x2={PLOT_W} y1={PLOT_H + 0.5} y2={PLOT_H + 0.5} />
            {bars.map((b, i) => {
              const d = data.days[i];
              return (
                <rect
                  key={d.date}
                  className={`stats-bar${d.listened_s > 0 ? "" : " stats-bar-empty"}`}
                  x={b.x}
                  y={b.y}
                  width={b.w}
                  height={b.h}
                  rx="2"
                >
                  <title>{`${dayLabel(d.date, "long")}: ${formatDuration(d.listened_s)}`}</title>
                </rect>
              );
            })}
            {data.days.map((d, i) =>
              labels.has(i) ? (
                <text
                  key={d.date}
                  className="stats-tick"
                  x={i * slot + slot / 2}
                  y={PLOT_H + 16}
                  textAnchor="middle"
                >
                  {data.days.length <= 7 ? dayLabel(d.date) : String(parseYmd(d.date).getDate())}
                </text>
              ) : null,
            )}
          </svg>
          <figcaption className="visually-hidden">
            <table>
              <caption>Listening per day</caption>
              <thead>
                <tr>
                  <th>Day</th>
                  <th>Listened</th>
                </tr>
              </thead>
              <tbody>
                {data.days.map((d) => (
                  <tr key={d.date}>
                    <td>{dayLabel(d.date, "long")}</td>
                    <td>{formatDuration(d.listened_s)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </figcaption>
        </figure>
      )}

      {empty ? (
        <EmptyState>
          Nothing listened to in this period yet. Press play on a book and it shows up here.
        </EmptyState>
      ) : (
        <>
          <SectionTitle as="h2">By book</SectionTitle>
          <Card as="ul" rows className="stats-books">
            {data.books.map((b) => {
              const hasCover = documents.find((d) => d.id === b.document_id)?.has_cover ?? false;
              return (
                <li key={b.document_id} className="stats-book">
                  <div className="stats-book-cover">
                    <CoverThumb docId={b.document_id} src={api.docCoverUrl(b.document_id)} hasCover={hasCover} />
                  </div>
                  <div className="stats-book-text">
                    <TextButton truncate className="stats-book-title" title={b.title} onClick={() => onSelect(b.document_id)}>
                      {b.title}
                    </TextButton>
                    <div className="stats-book-meta">
                      {formatDuration(b.listened_s)}
                      {b.content_s > b.listened_s * 1.05 && ` · ${formatDuration(b.content_s)} of book`}
                      {` · ${b.sessions} ${b.sessions === 1 ? "session" : "sessions"}`}
                    </div>
                  </div>
                </li>
              );
            })}
          </Card>
        </>
      )}

      <div className="stats-privacy">
        <p>Listening history stays on this computer. Phones you've paired send theirs here too.</p>
        {confirmClear ? (
          <div className="downloads-confirm">
            Clear all listening history?{" "}
            <Button variant="danger" size="sm" className="downloads-confirm-yes" disabled={clearing} onClick={() => void clearHistory()}>
              Yes
            </Button>
            <Button size="sm" className="downloads-confirm-no" onClick={() => setConfirmClear(false)}>
              No
            </Button>
          </div>
        ) : (
          <Button size="sm" className="downloads-delete" onClick={() => setConfirmClear(true)}>
            Clear listening history
          </Button>
        )}
      </div>
    </div>
  );
}
