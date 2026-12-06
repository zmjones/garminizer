/** Track & racing: sprint/anaerobic progression, force-velocity cadence profile, race log. */
import { useMemo, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { api } from "@/api/client";
import { Chart, type ChartOption } from "@/components/Chart";
import { Card, EmptyState, PageHeader, QueryState, Segmented } from "@/components/ui";
import {
  axisTooltip,
  GRID,
  line,
  timeXAxis,
  tooltipRow,
  tooltipTitle,
  valueYAxis,
} from "@/lib/charts";
import { DASH, fmtDate, fmtDuration, fmtNumber } from "@/lib/format";
import { useMode } from "@/lib/preferences";
import { usePageFilters } from "@/app/pageFilters";
import { CATEGORICAL } from "@/lib/tokens";

type Scope = "races" | "track" | "all";
type MetricKey = "p1s_w" | "p5s_w" | "p15s_w" | "p30s_w" | "p60s_w" | "p300s_w" | "cp_w";

const SERIES_META: { key: MetricKey; label: string; colorIdx: number; defaultOn: boolean }[] = [
  { key: "p1s_w", label: "1s", colorIdx: 0, defaultOn: false },
  { key: "p5s_w", label: "5s", colorIdx: 1, defaultOn: true },
  { key: "p15s_w", label: "15s", colorIdx: 2, defaultOn: true },
  { key: "p30s_w", label: "30s", colorIdx: 3, defaultOn: true },
  { key: "p60s_w", label: "60s", colorIdx: 4, defaultOn: true },
  { key: "p300s_w", label: "5m", colorIdx: 5, defaultOn: false },
  { key: "cp_w", label: "CP", colorIdx: 6, defaultOn: false },
];

export default function TrackPage() {
  const { start, end } = usePageFilters();
  const mode = useMode();
  const [scope, setScope] = useState<Scope>("races");
  const [activeKeys, setActiveKeys] = useState<Set<MetricKey>>(
    () => new Set(SERIES_META.filter((m) => m.defaultOn).map((m) => m.key)),
  );

  const q = api.useQuery("get", "/api/track/summary", {
    params: { query: { start, end, scope } },
  });

  const toggleMetric = (k: MetricKey) => {
    setActiveKeys((prev) => {
      const next = new Set(prev);
      if (next.has(k) && next.size > 1) next.delete(k);
      else next.add(k);
      return next;
    });
  };

  const progOption = useMemo<ChartOption>(() => {
    const pts = q.data?.progression ?? [];
    if (pts.length === 0) return {};
    const cat = CATEGORICAL[mode];
    const chosen = SERIES_META.filter((m) => activeKeys.has(m.key));
    return {
      grid: { ...GRID, right: 20 },
      tooltip: axisTooltip((params) => {
        const first = params[0];
        if (!first || first.axisValue == null) return "";
        const raw = first.axisValue;
        const iso =
          typeof raw === "number" ? new Date(raw).toISOString().slice(0, 10) : String(raw);
        return (
          tooltipTitle(fmtDate(iso)) +
          params
            .map((p) => {
              const v = Array.isArray(p.value) ? p.value[1] : p.value;
              return v != null
                ? tooltipRow(p.color ?? cat[0]!, p.seriesName ?? "", `${fmtNumber(Number(v))} W`)
                : "";
            })
            .join("")
        );
      }),
      xAxis: timeXAxis(),
      yAxis: valueYAxis("W", (v) => `${fmtNumber(v)} W`),
      series: chosen.map((m) =>
        line(
          m.label,
          pts.map((pt) => [pt.day, pt[m.key] ?? null]),
          cat[m.colorIdx % cat.length]!,
          { smooth: false },
        ),
      ),
    };
  }, [q.data, mode, activeKeys]);

  const fvOption = useMemo<ChartOption>(() => {
    const bins = q.data?.cadence_profile ?? [];
    if (bins.length === 0) return {};
    const cat = CATEGORICAL[mode];
    return {
      grid: { ...GRID, right: 56 },
      tooltip: axisTooltip((params) => {
        const first = params[0];
        if (!first || first.axisValue == null) return "";
        const rpm = Number(first.axisValue);
        return (
          tooltipTitle(`${rpm}–${rpm + 5} rpm`) +
          params
            .map((p) => {
              const v = Array.isArray(p.value) ? p.value[1] : p.value;
              const name = p.seriesName ?? "";
              return v != null
                ? tooltipRow(
                    p.color ?? cat[0]!,
                    name,
                    name.includes("torque")
                      ? `${fmtNumber(Number(v), 1)} N·m`
                      : `${fmtNumber(Number(v))} W`,
                  )
                : "";
            })
            .join("")
        );
      }),
      xAxis: {
        type: "category",
        data: bins.map((b) => String(b.cadence_rpm)),
        axisLabel: { formatter: (v: string) => `${v}` },
        name: "rpm",
        nameGap: 6,
      },
      yAxis: [
        valueYAxis("W", (v) => `${fmtNumber(v)} W`),
        {
          ...valueYAxis("N·m", (v) => `${fmtNumber(v)} N·m`),
          position: "right",
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: "Peak power",
          type: "line",
          smooth: true,
          symbolSize: 6,
          data: bins.map((b) => b.peak_power_w),
          itemStyle: { color: cat[0]! },
          lineStyle: { color: cat[0]!, width: 2.5 },
        },
        {
          name: "95th pct power",
          type: "line",
          smooth: true,
          symbol: "none",
          data: bins.map((b) => b.p95_power_w),
          itemStyle: { color: cat[1]! },
          lineStyle: { color: cat[1]!, width: 1.5, type: "dashed" },
        },
        {
          name: "Peak torque",
          type: "line",
          yAxisIndex: 1,
          smooth: true,
          symbolSize: 5,
          data: bins.map((b) => b.peak_torque_nm),
          itemStyle: { color: cat[3]! },
          lineStyle: { color: cat[3]!, width: 2 },
        },
      ],
    };
  }, [q.data, mode]);

  const bestInWindow = useMemo(() => {
    const races = q.data?.races ?? [];
    const maxOf = (fn: (r: (typeof races)[number]) => number | null | undefined) => {
      const vals = races.map(fn).filter((v): v is number => v != null);
      return vals.length ? Math.max(...vals) : null;
    };
    return {
      p5: maxOf((r) => r.p5s_w),
      p15: maxOf((r) => r.p15s_w),
      p30: maxOf((r) => r.p30s_w),
      p60: maxOf((r) => r.p60s_w),
    };
  }, [q.data]);

  return (
    <div className="flex flex-col gap-5">
      <PageHeader
        title="Track & racing"
        description="Sprint & anaerobic progression, force–velocity cadence profile, and race nights (Strava race tag + TNR/track)"
      >
        <Segmented
          size="sm"
          label="Session scope"
          value={scope}
          onChange={(v) => setScope(v as Scope)}
          options={[
            { value: "races", label: "Races & track" },
            { value: "track", label: "Track / TNR" },
            { value: "all", label: "All cycling" },
          ]}
        />
      </PageHeader>

      <QueryState
        query={q}
        height={300}
        isEmpty={(d) => d.race_count === 0 && d.cadence_profile.length === 0}
        empty={
          <EmptyState title="No matching track or race sessions in this range">
            Try switching the date range to 1 year / All, or switch scope to All cycling.
          </EmptyState>
        }
      >
        {(data) => (
          <>
            <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
              <div className="rounded-card border border-line bg-surface p-3">
                <dt className="text-xs text-ink-3">Sessions</dt>
                <dd className="mt-1 text-xl font-semibold text-ink tabular">{data.race_count}</dd>
              </div>
              <div className="rounded-card border border-line bg-surface p-3">
                <dt className="text-xs text-ink-3">Optimal sprint cadence</dt>
                <dd className="mt-1 text-xl font-semibold text-ink tabular">
                  {data.optimal_cadence_rpm != null ? `${data.optimal_cadence_rpm} rpm` : DASH}
                </dd>
              </div>
              <div className="rounded-card border border-line bg-surface p-3">
                <dt className="text-xs text-ink-3">Peak crank torque</dt>
                <dd className="mt-1 text-xl font-semibold text-ink tabular">
                  {data.peak_torque_nm != null ? `${fmtNumber(data.peak_torque_nm, 1)} N·m` : DASH}
                </dd>
              </div>
              <div className="rounded-card border border-line bg-surface p-3">
                <dt className="text-xs text-ink-3">Max cadence</dt>
                <dd className="mt-1 text-xl font-semibold text-ink tabular">
                  {data.max_cadence_rpm != null ? `${data.max_cadence_rpm} rpm` : DASH}
                </dd>
              </div>
              <div className="rounded-card border border-line bg-surface p-3">
                <dt className="text-xs text-ink-3">Best 15s (Keirin)</dt>
                <dd className="mt-1 text-xl font-semibold text-ink tabular">
                  {bestInWindow.p15 != null ? `${fmtNumber(bestInWindow.p15)} W` : DASH}
                </dd>
              </div>
              <div className="rounded-card border border-line bg-surface p-3">
                <dt className="text-xs text-ink-3">Best 30s / 60s</dt>
                <dd className="mt-1 text-xl font-semibold text-ink tabular">
                  {bestInWindow.p30 != null ? `${fmtNumber(bestInWindow.p30)}` : DASH}
                  <span className="mx-1 text-ink-3">/</span>
                  {bestInWindow.p60 != null ? `${fmtNumber(bestInWindow.p60)} W` : DASH}
                </dd>
              </div>
            </dl>

            <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
              <Card
                title="Track sprint & anaerobic progression"
                subtitle="90-day rolling best power in absolute watts (flat velodrome relevance)"
                actions={
                  <div className="flex flex-wrap gap-1">
                    {SERIES_META.map((m) => {
                      const on = activeKeys.has(m.key);
                      return (
                        <button
                          key={m.key}
                          type="button"
                          onClick={() => toggleMetric(m.key)}
                          className={`rounded-pill px-2 py-0.5 text-xs font-medium transition ${
                            on ? "bg-ink text-surface" : "bg-surface-2 text-ink-3 hover:text-ink"
                          }`}
                        >
                          {m.label}
                        </button>
                      );
                    })}
                  </div>
                }
              >
                {data.progression.length > 0 ? (
                  <Chart
                    option={progOption}
                    height={260}
                    ariaLabel="Rolling sprint and anaerobic power progression"
                  />
                ) : (
                  <p className="py-12 text-center text-sm text-ink-3">
                    Not enough power data in this window.
                  </p>
                )}
              </Card>

              <Card
                title="Force–velocity (torque & power vs. cadence)"
                subtitle="Peak power & crank torque across 5-rpm bands — use to dial fixed-gear ratios"
              >
                {data.cadence_profile.length > 0 ? (
                  <Chart
                    option={fvOption}
                    height={260}
                    ariaLabel="Peak power and crank torque by cadence band"
                  />
                ) : (
                  <p className="py-12 text-center text-sm text-ink-3">
                    No power + cadence samples found in this scope.
                  </p>
                )}
              </Card>
            </div>

            <Card
              title="Race nights & track sessions"
              subtitle="Click any session to inspect auto-detected heats, surges, and W' balance"
            >
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="border-b border-rule text-xs text-ink-3">
                      <th className="py-2 pr-3 text-left font-medium">Date</th>
                      <th className="px-2.5 py-2 text-left font-medium">Session</th>
                      <th className="px-2.5 py-2 text-left font-medium">Bike</th>
                      <th className="px-2.5 py-2 text-right font-medium">Duration</th>
                      <th className="px-2.5 py-2 text-right font-medium">1s</th>
                      <th className="px-2.5 py-2 text-right font-medium">5s</th>
                      <th className="px-2.5 py-2 text-right font-medium">15s</th>
                      <th className="px-2.5 py-2 text-right font-medium">30s</th>
                      <th className="px-2.5 py-2 text-right font-medium">60s</th>
                      <th className="px-2.5 py-2 text-right font-medium">5m</th>
                      <th className="px-2.5 py-2 text-right font-medium">Max rpm</th>
                      <th className="py-2 pl-2.5 text-right font-medium">NP</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line tabular">
                    {data.races.map((r) => (
                      <tr key={r.activity_id} className="transition hover:bg-surface-2">
                        <td className="whitespace-nowrap py-2 pr-3 text-ink-2">{fmtDate(r.day)}</td>
                        <td className="px-2.5 py-2">
                          <Link
                            to="/activities/$activityId"
                            params={{ activityId: String(r.activity_id) }}
                            className="font-medium text-ink hover:underline"
                          >
                            {r.name}
                          </Link>
                          {r.is_strava_race && (
                            <span className="ml-2 inline-block rounded-pill bg-surface-2 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-ink-2">
                              Race
                            </span>
                          )}
                        </td>
                        <td className="px-2.5 py-2 text-xs text-ink-3">{r.gear_name ?? DASH}</td>
                        <td className="px-2.5 py-2 text-right text-ink-2">
                          {fmtDuration(r.duration_s)}
                        </td>
                        <td className="px-2.5 py-2 text-right text-ink-2">
                          {r.p1s_w != null ? fmtNumber(r.p1s_w) : DASH}
                        </td>
                        <td className="px-2.5 py-2 text-right font-semibold text-ink">
                          {r.p5s_w != null ? fmtNumber(r.p5s_w) : DASH}
                        </td>
                        <td className="px-2.5 py-2 text-right font-semibold text-ink">
                          {r.p15s_w != null ? fmtNumber(r.p15s_w) : DASH}
                        </td>
                        <td className="px-2.5 py-2 text-right text-ink-2">
                          {r.p30s_w != null ? fmtNumber(r.p30s_w) : DASH}
                        </td>
                        <td className="px-2.5 py-2 text-right text-ink-2">
                          {r.p60s_w != null ? fmtNumber(r.p60s_w) : DASH}
                        </td>
                        <td className="px-2.5 py-2 text-right text-ink-2">
                          {r.p300s_w != null ? fmtNumber(r.p300s_w) : DASH}
                        </td>
                        <td className="px-2.5 py-2 text-right text-ink-2">
                          {r.max_cadence != null ? fmtNumber(r.max_cadence) : DASH}
                        </td>
                        <td className="py-2 pl-2.5 text-right text-ink-2">
                          {r.np_w != null ? `${fmtNumber(r.np_w)} W` : DASH}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Card>

            <TrackNotesCard />
          </>
        )}
      </QueryState>
    </div>
  );
}

function TrackNotesCard() {
  const qc = useQueryClient();
  const [cat, setCat] = useState<"all" | "cycling" | "lifting">("all");
  const [search, setSearch] = useState("");
  const [adding, setAdding] = useState(false);
  const [newDay, setNewDay] = useState(() => new Date().toISOString().slice(0, 10));
  const [newCat, setNewCat] = useState<"cycling" | "lifting" | "general">("cycling");
  const [newTitle, setNewTitle] = useState("");
  const [newBody, setNewBody] = useState("");

  const q = api.useQuery("get", "/api/notes", {
    params: {
      query: {
        category: cat === "all" ? undefined : cat,
        q: search.trim() || undefined,
        limit: 50,
      },
    },
  });

  const createMut = api.useMutation("post", "/api/notes", {
    onSuccess: () => {
      setAdding(false);
      setNewTitle("");
      setNewBody("");
      void qc.invalidateQueries({ queryKey: ["get", "/api/notes"] });
    },
  });

  const notes = q.data ?? [];

  return (
    <Card
      title={`Training & race notes (${notes.length})`}
      subtitle="Search your race journals, interval notes, and lifting log (also available to AI agents via MCP)"
      actions={
        <div className="flex flex-wrap items-center gap-2">
          <Segmented
            size="sm"
            label="Note category"
            value={cat}
            onChange={(v) => setCat(v as "all" | "cycling" | "lifting")}
            options={[
              { value: "all", label: "All" },
              { value: "cycling", label: "Cycling" },
              { value: "lifting", label: "Lifting" },
            ]}
          />
          <button
            type="button"
            onClick={() => setAdding((v) => !v)}
            className="rounded-control border border-line bg-surface-2 px-2.5 py-1 text-xs font-medium text-ink hover:bg-surface"
          >
            {adding ? "Close" : "+ Add note"}
          </button>
        </div>
      }
    >
      <div className="mb-3 flex gap-2">
        <input
          type="search"
          placeholder="Filter notes (e.g. keirin, 64 x 17, squat, hamstring)..."
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          className="w-full rounded-control border border-line bg-surface-2 px-3 py-1.5 text-xs text-ink placeholder:text-ink-3"
        />
      </div>

      {adding && (
        <div className="mb-4 flex flex-col gap-2 rounded-card border border-line bg-surface-2 p-3">
          <div className="flex flex-wrap gap-2">
            <input
              type="date"
              value={newDay}
              onChange={(e) => setNewDay(e.target.value)}
              className="rounded-control border border-line bg-surface px-2 py-1 text-xs text-ink"
            />
            <select
              value={newCat}
              onChange={(e) => setNewCat(e.target.value as "cycling" | "lifting" | "general")}
              className="rounded-control border border-line bg-surface px-2 py-1 text-xs text-ink"
            >
              <option value="cycling">Cycling</option>
              <option value="lifting">Lifting</option>
              <option value="general">General</option>
            </select>
            <input
              type="text"
              placeholder="Title (e.g. tnr, 4 x 5 @ 320, squats)"
              value={newTitle}
              onChange={(e) => setNewTitle(e.target.value)}
              className="flex-1 rounded-control border border-line bg-surface px-2.5 py-1 text-xs text-ink"
            />
          </div>
          <textarea
            rows={4}
            placeholder="Write your race, workout, or lifting notes..."
            value={newBody}
            onChange={(e) => setNewBody(e.target.value)}
            className="w-full rounded-control border border-line bg-surface p-2 text-xs text-ink"
          />
          <div className="flex justify-end">
            <button
              type="button"
              disabled={createMut.isPending || !newBody.trim()}
              onClick={() =>
                createMut.mutate({
                  body: {
                    day: newDay,
                    category: newCat,
                    title: newTitle.trim() || null,
                    body: newBody.trim(),
                  },
                })
              }
              className="rounded-control bg-ink px-3 py-1 text-xs font-medium text-surface disabled:opacity-50"
            >
              {createMut.isPending ? "Saving..." : "Save note"}
            </button>
          </div>
        </div>
      )}

      {notes.length === 0 ? (
        <p className="py-6 text-center text-xs text-ink-3">No notes match this filter.</p>
      ) : (
        <div className="flex max-h-[460px] flex-col gap-2.5 overflow-y-auto pr-1">
          {notes.map((n) => (
            <div
              key={n.note_id}
              className="rounded-card border border-line bg-surface-2 p-3 text-xs"
            >
              <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium text-ink-2 tabular">{fmtDate(n.day)}</span>
                  <span className="rounded-pill bg-surface px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-ink-2">
                    {n.category}
                  </span>
                  {n.title && <span className="font-semibold text-ink">{n.title}</span>}
                </div>
                {n.activity_id != null && (
                  <Link
                    to="/activities/$activityId"
                    params={{ activityId: String(n.activity_id) }}
                    className="text-[11px] font-medium text-ink-2 hover:underline"
                  >
                    {n.activity_name ?? `Activity #${n.activity_id}`} →
                  </Link>
                )}
              </div>
              <p className="whitespace-pre-wrap leading-relaxed text-ink-2">{n.body}</p>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}
