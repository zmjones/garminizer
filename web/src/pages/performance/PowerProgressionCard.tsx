/** Longitudinal cycling power progression: rolling CP, W', and key MMP durations over time. */
import { useMemo, useState } from "react";
import { api, type Schemas } from "@/api/client";
import { Chart, type ChartOption } from "@/components/Chart";
import { Card, Delta, EmptyState, LegendItem, QueryState, Segmented } from "@/components/ui";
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
import { DASH, fmtDate, fmtDelta, fmtNumber } from "@/lib/format";
import { useMode } from "@/lib/preferences";
import { CATEGORICAL, CHROME } from "@/lib/tokens";
import { firstLast } from "./util";

type Point = Schemas["PowerProgressionPoint"];
type WindowDays = 42 | 90 | 180;
type PowerUnit = "watts" | "wkg";
type SeriesKey = "cp" | "p1200" | "p300" | "p60" | "p5";

const SERIES_META: {
  key: SeriesKey;
  label: string;
  slot: number;
  wField: keyof Point;
  wkgField: keyof Point;
}[] = [
  { key: "cp", label: "Critical Power", slot: 0, wField: "cp_w", wkgField: "cp_wkg" },
  { key: "p1200", label: "20 min", slot: 1, wField: "p1200_w", wkgField: "p1200_wkg" },
  { key: "p300", label: "5 min", slot: 2, wField: "p300_w", wkgField: "p300_wkg" },
  { key: "p60", label: "1 min", slot: 3, wField: "p60_w", wkgField: "p60_wkg" },
  { key: "p5", label: "5 s", slot: 4, wField: "p5_w", wkgField: "p5_wkg" },
];

function metricVal(p: Point, m: (typeof SERIES_META)[number], unit: PowerUnit): number | null {
  const raw = p[unit === "watts" ? m.wField : m.wkgField];
  return typeof raw === "number" ? raw : null;
}

export function PowerProgressionCard({ start, end }: { start: string; end: string }) {
  const mode = useMode();
  const [windowDays, setWindowDays] = useState<WindowDays>(90);
  const [unit, setUnit] = useState<PowerUnit>("watts");
  const [enabled, setEnabled] = useState<Record<SeriesKey, boolean>>({
    cp: true,
    p1200: true,
    p300: true,
    p60: false,
    p5: false,
  });

  const q = api.useQuery(
    "get",
    "/api/performance/progression",
    {
      params: {
        query: {
          start,
          end,
          sport: "ride",
          window_days: windowDays,
          step: "month",
        },
      },
    },
    { placeholderData: (prev) => prev },
  );

  const points = useMemo(() => q.data?.points ?? [], [q.data]);
  const hasWeight = useMemo(() => points.some((p) => p.weight_kg !== null), [points]);
  const activeUnit: PowerUnit = unit === "wkg" && !hasWeight ? "watts" : unit;
  const digits = activeUnit === "wkg" ? 2 : 0;
  const unitSuffix = activeUnit === "wkg" ? "W/kg" : "W";

  const activeSeries = useMemo(() => SERIES_META.filter((m) => enabled[m.key]), [enabled]);

  const option = useMemo<ChartOption>(() => {
    const cat = CATEGORICAL[mode];
    const c = CHROME[mode];
    const byDay = new Map(points.map((p) => [dayX(p.day), p]));
    return {
      grid: { ...GRID, right: 16 },
      tooltip: axisTooltip((params) => {
        const arr = params as { seriesIndex: number; value: [number, number | null] }[];
        const first = arr[0];
        if (!first) return "";
        const pt = byDay.get(first.value[0]);
        if (!pt) return "";
        const rows = arr
          .map((a) => {
            const meta = activeSeries[a.seriesIndex];
            const val = a.value[1];
            if (!meta || val === null) return "";
            return tooltipRow(
              cat[meta.slot]!,
              meta.label,
              `${fmtNumber(val, digits)} ${unitSuffix}`,
            );
          })
          .join("");
        const extra = [
          pt.w_prime_kj !== null ? `W' ${fmtNumber(pt.w_prime_kj, 1)} kJ` : null,
          pt.weight_kg !== null ? `${fmtNumber(pt.weight_kg, 1)} kg` : null,
          `${pt.rides} rides · ${fmtNumber(pt.work_kj)} kJ`,
        ]
          .filter(Boolean)
          .join(" · ");
        return (
          tooltipTitle(`${fmtDate(pt.day)} (${windowDays}d window)`) +
          rows +
          `<div style="color:${c.muted};font-size:11px;margin-top:4px">${extra}</div>`
        );
      }),
      xAxis: timeXAxis(),
      yAxis: valueYAxis(unitSuffix, (v) => fmtNumber(v, digits), { scale: true }),
      series: activeSeries.map((meta) => ({
        ...line(
          meta.label,
          points.map((p) => [dayX(p.day), metricVal(p, meta, activeUnit)]),
          cat[meta.slot]!,
        ),
        connectNulls: true,
        smooth: 0.15,
      })),
    };
  }, [points, activeSeries, activeUnit, digits, unitSuffix, mode, windowDays]);

  const toggle = (key: SeriesKey) => {
    setEnabled((prev) => {
      const next = { ...prev, [key]: !prev[key] };
      // Always keep at least one series visible.
      return Object.values(next).some(Boolean) ? next : prev;
    });
  };

  const cat = CATEGORICAL[mode];
  const latest = points[points.length - 1];

  return (
    <Card
      className="lg:col-span-2"
      title="Power progression over time"
      subtitle={`Rolling ${windowDays}-day best power & Critical Power across the selected range${
        activeUnit === "wkg" ? " · using historical body weight" : ""
      }`}
      actions={
        <div className="flex flex-wrap items-center gap-2">
          <Segmented
            size="sm"
            label="Rolling window"
            value={String(windowDays)}
            onChange={(v) => setWindowDays(Number(v) as WindowDays)}
            options={[
              { value: "42", label: "42 d" },
              { value: "90", label: "90 d" },
              { value: "180", label: "180 d" },
            ]}
          />
          {hasWeight && (
            <Segmented
              size="sm"
              label="Power units"
              value={activeUnit}
              onChange={(v) => setUnit(v as PowerUnit)}
              options={[
                { value: "watts", label: "W" },
                { value: "wkg", label: "W/kg" },
              ]}
            />
          )}
        </div>
      }
    >
      <QueryState
        query={q}
        height={320}
        isEmpty={(d) => d.points.length === 0}
        empty={
          <EmptyState title="No cycling power data in this period">
            Record rides with a power meter to track Critical Power and duration bests over time.
          </EmptyState>
        }
      >
        {() => (
          <>
            <div className="mb-3 grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-6">
              {SERIES_META.map((meta) => {
                const fl = firstLast(points, (p) => metricVal(p, meta, activeUnit));
                const on = enabled[meta.key];
                const d = fl
                  ? Math.round((fl.last - fl.first) * 10 ** digits) / 10 ** digits
                  : null;
                return (
                  <button
                    key={meta.key}
                    type="button"
                    aria-pressed={on}
                    onClick={() => toggle(meta.key)}
                    className={`rounded-card border p-2.5 text-left transition ${
                      on
                        ? "border-accent bg-surface"
                        : "border-line bg-surface-2 opacity-65 hover:opacity-100"
                    }`}
                  >
                    <div className="flex items-center gap-1.5">
                      <span
                        className="size-2 shrink-0 rounded-full"
                        style={{ background: cat[meta.slot] }}
                        aria-hidden
                      />
                      <span className="text-xs font-medium text-ink-2">{meta.label}</span>
                    </div>
                    <p className="mt-1 text-base font-semibold text-ink tabular">
                      {fl ? `${fmtNumber(fl.last, digits)} ${unitSuffix}` : DASH}
                    </p>
                    {d !== null && (
                      <div className="mt-0.5">
                        <Delta value={d} text={fmtDelta(d, digits)} direction="up-good" />
                      </div>
                    )}
                  </button>
                );
              })}
              <div className="rounded-card border border-line bg-surface-2 p-2.5 text-left">
                <span className="text-xs font-medium text-ink-2">W&apos; (anaerobic)</span>
                <p className="mt-1 text-base font-semibold text-ink tabular">
                  {latest?.w_prime_kj != null ? `${fmtNumber(latest.w_prime_kj, 1)} kJ` : DASH}
                </p>
                <p className="mt-0.5 text-xs text-ink-3 tabular">
                  {latest?.weight_kg != null ? `${fmtNumber(latest.weight_kg, 1)} kg` : "latest"}
                </p>
              </div>
            </div>
            <div className="mb-1 flex flex-wrap gap-x-4 gap-y-1.5">
              {activeSeries.map((meta) => (
                <LegendItem
                  key={meta.key}
                  shape="line"
                  color={cat[meta.slot]!}
                  label={meta.label}
                />
              ))}
            </div>
            <Chart
              option={option}
              zoom
              height={300}
              ariaLabel="Rolling cycling power and Critical Power progression over time"
            />
          </>
        )}
      </QueryState>
    </Card>
  );
}
