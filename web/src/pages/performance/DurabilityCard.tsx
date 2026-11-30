/** Longitudinal cycling durability: 5-min & 20-min power fresh vs after 1,500 / 2,000 kJ. */
import { useMemo, useState } from "react";
import { api } from "@/api/client";
import { Chart, type ChartOption } from "@/components/Chart";
import { Card, EmptyState, LegendItem, QueryState, Segmented } from "@/components/ui";
import {
  axisTooltip,
  dayX,
  GRID,
  line,
  timeXAxis,
  tooltipRow,
  tooltipTitle,
  valueYAxis,
} from "@/lib/charts";
import { DASH, fmtDate, fmtNumber, fmtPercent } from "@/lib/format";
import { useMode } from "@/lib/preferences";
import { CATEGORICAL, CHROME } from "@/lib/tokens";

type DurMode = "300" | "1200";
type WindowDays = 42 | 90 | 180;

export function DurabilityCard({ start, end }: { start: string; end: string }) {
  const mode = useMode();
  const [dur, setDur] = useState<DurMode>("300");
  const [windowDays, setWindowDays] = useState<WindowDays>(90);

  const q = api.useQuery(
    "get",
    "/api/performance/durability",
    { params: { query: { start, end, window_days: windowDays, step: "month" } } },
    { placeholderData: (prev) => prev },
  );

  const points = useMemo(() => q.data?.points ?? [], [q.data]);
  const hasFatigued = useMemo(
    () =>
      points.some(
        (p) =>
          p.after_1500kj_300s_w !== null ||
          p.after_2000kj_300s_w !== null ||
          p.after_1500kj_1200s_w !== null ||
          p.after_2000kj_1200s_w !== null,
      ),
    [points],
  );

  const option = useMemo<ChartOption>(() => {
    const cat = CATEGORICAL[mode];
    const c = CHROME[mode];
    const is5 = dur === "300";
    const byDay = new Map(points.map((p) => [dayX(p.day), p]));
    return {
      grid: { ...GRID, right: 16 },
      tooltip: axisTooltip((params) => {
        const arr = params as { value: [number, number | null] }[];
        const x = arr[0]?.value[0];
        const pt = x !== undefined ? byDay.get(x) : undefined;
        if (!pt) return "";
        const fresh = is5 ? pt.fresh_300s_w : pt.fresh_1200s_w;
        const f15 = is5 ? pt.after_1500kj_300s_w : pt.after_1500kj_1200s_w;
        const f20 = is5 ? pt.after_2000kj_300s_w : pt.after_2000kj_1200s_w;
        const pct = (v: number | null) =>
          v !== null && fresh && fresh > 0 ? ` (${fmtPercent((v / fresh) * 100)})` : "";
        return (
          tooltipTitle(`${fmtDate(pt.day)} · ${is5 ? "5 min" : "20 min"} (${windowDays}d)`) +
          (fresh !== null ? tooltipRow(c.muted, "Fresh (0 kJ)", `${fmtNumber(fresh)} W`) : "") +
          (f15 !== null
            ? tooltipRow(cat[1]!, "After 1,500 kJ", `${fmtNumber(f15)} W${pct(f15)}`)
            : "") +
          (f20 !== null
            ? tooltipRow(cat[0]!, "After 2,000 kJ", `${fmtNumber(f20)} W${pct(f20)}`)
            : "") +
          `<div style="color:${c.muted};font-size:11px;margin-top:4px">${pt.long_rides} long rides (≥ 1,500 kJ) in window</div>`
        );
      }),
      xAxis: timeXAxis(),
      yAxis: valueYAxis("W", (v) => fmtNumber(v), { scale: true }),
      series: [
        {
          ...line(
            "Fresh (0 kJ)",
            points.map((p) => [dayX(p.day), is5 ? p.fresh_300s_w : p.fresh_1200s_w]),
            c.muted,
            { dashed: true, z: 1 },
          ),
          connectNulls: true,
        },
        {
          ...line(
            "After 1,500 kJ",
            points.map((p) => [dayX(p.day), is5 ? p.after_1500kj_300s_w : p.after_1500kj_1200s_w]),
            cat[1]!,
          ),
          connectNulls: true,
        },
        {
          ...line(
            "After 2,000 kJ",
            points.map((p) => [dayX(p.day), is5 ? p.after_2000kj_300s_w : p.after_2000kj_1200s_w]),
            cat[0]!,
          ),
          connectNulls: true,
        },
      ],
    };
  }, [points, dur, windowDays, mode]);

  const latest = [...points]
    .reverse()
    .find((p) => p.after_1500kj_300s_w !== null || p.after_2000kj_300s_w !== null);
  const cat = CATEGORICAL[mode];
  const c = CHROME[mode];

  return (
    <Card
      className="lg:col-span-2"
      title="Fatigue resistance (durability) over time"
      subtitle={`Best ${dur === "300" ? "5-min" : "20-min"} power fresh vs late in long rides (${windowDays}-day rolling window)`}
      actions={
        <div className="flex flex-wrap items-center gap-2">
          <Segmented
            size="sm"
            label="Durability effort duration"
            value={dur}
            onChange={(v) => setDur(v as DurMode)}
            options={[
              { value: "300", label: "5 min" },
              { value: "1200", label: "20 min" },
            ]}
          />
          <Segmented
            size="sm"
            label="Durability rolling window"
            value={String(windowDays)}
            onChange={(v) => setWindowDays(Number(v) as WindowDays)}
            options={[
              { value: "42", label: "42 d" },
              { value: "90", label: "90 d" },
              { value: "180", label: "180 d" },
            ]}
          />
        </div>
      }
    >
      <QueryState
        query={q}
        height={280}
        isEmpty={() => !hasFatigued}
        empty={
          <EmptyState title="No rides over 1,500 kJ in this period">
            Durability tracks how well your 5-min and 20-min power hold up late in long rides.
          </EmptyState>
        }
      >
        {() => (
          <>
            {latest && (
              <div className="mb-3 grid grid-cols-2 gap-2.5 sm:grid-cols-3">
                <div className="rounded-control bg-surface-2 px-3 py-2">
                  <p className="text-xs text-ink-3">Fresh 5-min best</p>
                  <p className="text-base font-semibold text-ink tabular">
                    {latest.fresh_300s_w != null ? `${fmtNumber(latest.fresh_300s_w)} W` : DASH}
                  </p>
                </div>
                <div className="rounded-control bg-surface-2 px-3 py-2">
                  <p className="text-xs text-ink-3">5-min after 1,500 kJ</p>
                  <p className="text-base font-semibold text-ink tabular">
                    {latest.after_1500kj_300s_w != null
                      ? `${fmtNumber(latest.after_1500kj_300s_w)} W`
                      : DASH}
                    {latest.retention_1500kj_pct != null && (
                      <span className="ml-1.5 text-xs font-normal text-ink-3">
                        ({fmtPercent(latest.retention_1500kj_pct)})
                      </span>
                    )}
                  </p>
                </div>
                <div className="rounded-control bg-surface-2 px-3 py-2">
                  <p className="text-xs text-ink-3">5-min after 2,000 kJ</p>
                  <p className="text-base font-semibold text-ink tabular">
                    {latest.after_2000kj_300s_w != null
                      ? `${fmtNumber(latest.after_2000kj_300s_w)} W`
                      : DASH}
                    {latest.retention_2000kj_pct != null && (
                      <span className="ml-1.5 text-xs font-normal text-ink-3">
                        ({fmtPercent(latest.retention_2000kj_pct)})
                      </span>
                    )}
                  </p>
                </div>
              </div>
            )}
            <div className="mb-1 flex flex-wrap gap-x-4 gap-y-1.5">
              <LegendItem shape="line" color={c.muted} label="Fresh (0 kJ)" />
              <LegendItem shape="line" color={cat[1]!} label="After 1,500 kJ" />
              <LegendItem shape="line" color={cat[0]!} label="After 2,000 kJ" />
            </div>
            <Chart
              option={option}
              zoom
              height={260}
              ariaLabel="Durability: fresh vs fatigued power over time"
            />
          </>
        )}
      </QueryState>
    </Card>
  );
}
