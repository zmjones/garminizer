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

const ROLLING_WINDOW_DAYS = 90;

export function DurabilityCard({ start, end }: { start: string; end: string }) {
  const mode = useMode();
  const [dur, setDur] = useState<DurMode>("300");

  const q = api.useQuery(
    "get",
    "/api/performance/durability",
    { params: { query: { start, end, window_days: ROLLING_WINDOW_DAYS, step: "month" } } },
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
          tooltipTitle(
            `${fmtDate(pt.day)} · ${is5 ? "5 min" : "20 min"} (${ROLLING_WINDOW_DAYS}d rolling)`,
          ) +
          (fresh !== null ? tooltipRow(c.muted, "Fresh (0 kJ)", `${fmtNumber(fresh)} W`) : "") +
          (f15 !== null
            ? tooltipRow(cat[1]!, "After 20 kJ/kg", `${fmtNumber(f15)} W${pct(f15)}`)
            : "") +
          (f20 !== null
            ? tooltipRow(cat[0]!, "After 30 kJ/kg", `${fmtNumber(f20)} W${pct(f20)}`)
            : "") +
          `<div style="color:${c.muted};font-size:11px;margin-top:4px">${pt.long_rides} long rides (≥ 20 kJ/kg) in window</div>`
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
            "After 20 kJ/kg",
            points.map((p) => [dayX(p.day), is5 ? p.after_1500kj_300s_w : p.after_1500kj_1200s_w]),
            cat[1]!,
          ),
          connectNulls: true,
        },
        {
          ...line(
            "After 30 kJ/kg",
            points.map((p) => [dayX(p.day), is5 ? p.after_2000kj_300s_w : p.after_2000kj_1200s_w]),
            cat[0]!,
          ),
          connectNulls: true,
        },
      ],
    };
  }, [points, dur, mode]);

  const is5 = dur === "300";
  const durLabel = is5 ? "5-min" : "20-min";
  const latest = [...points]
    .reverse()
    .find((p) =>
      is5
        ? p.after_1500kj_300s_w !== null || p.after_2000kj_300s_w !== null
        : p.after_1500kj_1200s_w !== null || p.after_2000kj_1200s_w !== null,
    );
  const freshVals = points
    .map((p) => (is5 ? p.fresh_300s_w : p.fresh_1200s_w))
    .filter((v): v is number => v !== null);
  const periodFreshBest = freshVals.length ? Math.max(...freshVals) : null;
  const freshLatest = latest ? (is5 ? latest.fresh_300s_w : latest.fresh_1200s_w) : null;
  const f15Latest = latest
    ? is5
      ? latest.after_1500kj_300s_w
      : latest.after_1500kj_1200s_w
    : null;
  const f20Latest = latest
    ? is5
      ? latest.after_2000kj_300s_w
      : latest.after_2000kj_1200s_w
    : null;
  const ret15 =
    f15Latest !== null && freshLatest && freshLatest > 0 ? (f15Latest / freshLatest) * 100 : null;
  const ret20 =
    f20Latest !== null && freshLatest && freshLatest > 0 ? (f20Latest / freshLatest) * 100 : null;
  const cat = CATEGORICAL[mode];
  const c = CHROME[mode];

  return (
    <Card
      className="lg:col-span-2"
      title="Fatigue resistance (durability) over time"
      subtitle={`90-day rolling best ${dur === "300" ? "5-min" : "20-min"} power fresh vs after 20 & 30 kJ/kg of prior work`}
      actions={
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
      }
    >
      <QueryState
        query={q}
        height={280}
        isEmpty={() => !hasFatigued}
        empty={
          <EmptyState title="No rides over 20 kJ/kg in this period">
            Durability tracks how well your 5-min and 20-min power hold up after 20 and 30 kJ/kg of
            prior work.
          </EmptyState>
        }
      >
        {() => (
          <>
            {latest && (
              <div className="mb-3 grid grid-cols-2 gap-2.5 sm:grid-cols-3">
                <div className="rounded-control bg-surface-2 px-3 py-2">
                  <p className="text-xs text-ink-3">Fresh {durLabel} (latest 90d)</p>
                  <p className="text-base font-semibold text-ink tabular">
                    {freshLatest != null ? `${fmtNumber(freshLatest)} W` : DASH}
                    {periodFreshBest != null &&
                      freshLatest != null &&
                      periodFreshBest > freshLatest + 0.5 && (
                        <span className="ml-1.5 text-xs font-normal text-ink-3">
                          range best {fmtNumber(periodFreshBest)} W
                        </span>
                      )}
                  </p>
                </div>
                <div className="rounded-control bg-surface-2 px-3 py-2">
                  <p className="text-xs text-ink-3">{durLabel} after 20 kJ/kg (latest 90d)</p>
                  <p className="text-base font-semibold text-ink tabular">
                    {f15Latest != null ? `${fmtNumber(f15Latest)} W` : DASH}
                    {ret15 != null && (
                      <span className="ml-1.5 text-xs font-normal text-ink-3">
                        ({fmtPercent(ret15)})
                      </span>
                    )}
                  </p>
                </div>
                <div className="rounded-control bg-surface-2 px-3 py-2">
                  <p className="text-xs text-ink-3">{durLabel} after 30 kJ/kg (latest 90d)</p>
                  <p className="text-base font-semibold text-ink tabular">
                    {f20Latest != null ? `${fmtNumber(f20Latest)} W` : DASH}
                    {ret20 != null && (
                      <span className="ml-1.5 text-xs font-normal text-ink-3">
                        ({fmtPercent(ret20)})
                      </span>
                    )}
                  </p>
                </div>
              </div>
            )}
            <div className="mb-1 flex flex-wrap gap-x-4 gap-y-1.5">
              <LegendItem shape="line" color={c.muted} label="Fresh (0 kJ/kg)" />
              <LegendItem shape="line" color={cat[1]!} label="After 20 kJ/kg" />
              <LegendItem shape="line" color={cat[0]!} label="After 30 kJ/kg" />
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
