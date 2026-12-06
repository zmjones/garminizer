/** Cycling power predictions over time from the 90-day CP/W' model (cycling analogue of Race predictions). */
import { clsx } from "clsx";
import { useMemo, useState } from "react";
import { api, type Schemas } from "@/api/client";
import { Chart, type ChartOption } from "@/components/Chart";
import { Card, Delta, EmptyState, LegendItem, QueryState, Segmented } from "@/components/ui";
import {
  axisTooltip,
  dayX,
  GRID,
  haloLine,
  line,
  niceScale,
  timeXAxis,
  tooltipRow,
  tooltipTitle,
  valueYAxis,
} from "@/lib/charts";
import { DASH, fmtDate, fmtDelta, fmtNumber } from "@/lib/format";
import { useMode } from "@/lib/preferences";
import { sportColor } from "@/lib/sports";
import { CHROME } from "@/lib/tokens";
import { firstLast } from "./util";

type Point = Schemas["PowerProgressionPoint"];
type TargetKey = "1m" | "5m" | "20m" | "cp";
type PowerUnit = "watts" | "wkg";

const TARGETS: { key: TargetKey; label: string; durationS: number | null }[] = [
  { key: "1m", label: "1 min", durationS: 60 },
  { key: "5m", label: "5 min", durationS: 300 },
  { key: "20m", label: "20 min", durationS: 1200 },
  { key: "cp", label: "Critical Power", durationS: null },
];

function predictW(p: Point, durationS: number | null): number | null {
  if (durationS === null) return p.cp_w;
  if (durationS === 60 && p.pred_60s_w != null) return p.pred_60s_w;
  if (durationS === 300 && p.pred_300s_w != null) return p.pred_300s_w;
  if (durationS === 1200 && p.pred_1200s_w != null) return p.pred_1200s_w;
  if (p.cp_w === null || p.w_prime_kj === null) return null;
  return Math.round((p.cp_w + (p.w_prime_kj * 1000) / durationS) * 10) / 10;
}

function observedW(p: Point, durationS: number | null): number | null {
  if (durationS === 60) return p.p60_w;
  if (durationS === 300) return p.p300_w;
  if (durationS === 1200) return p.p1200_w;
  return p.p3600_w;
}

function observedValue(p: Point, durationS: number | null, unit: PowerUnit): number | null {
  const w = observedW(p, durationS);
  if (w === null) return null;
  if (unit === "watts") return w;
  if (p.weight_kg === null || p.weight_kg <= 0) return null;
  return Math.round((w / p.weight_kg) * 100) / 100;
}

function predictValue(p: Point, durationS: number | null, unit: PowerUnit): number | null {
  const w = predictW(p, durationS);
  if (w === null) return null;
  if (unit === "watts") return w;
  if (p.weight_kg === null || p.weight_kg <= 0) return null;
  return Math.round((w / p.weight_kg) * 100) / 100;
}

function PredictionTile({
  label,
  durationS,
  points,
  unit,
  selected,
  onClick,
}: {
  label: string;
  durationS: number | null;
  points: Point[];
  unit: PowerUnit;
  selected: boolean;
  onClick: () => void;
}) {
  const fl = firstLast(points, (p) => predictValue(p, durationS, unit));
  const lastPt = [...points].reverse().find((p) => predictW(p, durationS) !== null);
  const lastW = lastPt ? predictW(lastPt, durationS) : null;
  const lastWkg =
    lastW !== null && lastPt?.weight_kg && lastPt.weight_kg > 0 ? lastW / lastPt.weight_kg : null;
  const delta = fl
    ? Math.round((fl.last - fl.first) * (unit === "wkg" ? 100 : 10)) / (unit === "wkg" ? 100 : 10)
    : null;
  const digits = unit === "wkg" ? 2 : 0;

  return (
    <button
      type="button"
      onClick={onClick}
      className={clsx(
        "flex flex-col gap-1 rounded-control border p-3 text-left transition",
        selected ? "border-accent bg-surface-2" : "border-line bg-surface hover:bg-surface-2",
      )}
    >
      <span className="text-xs font-medium text-ink-3">{label}</span>
      <span className="text-xl font-semibold tracking-tight text-ink tabular">
        {unit === "wkg"
          ? lastWkg !== null
            ? `${fmtNumber(lastWkg, 2)} W/kg`
            : DASH
          : lastW !== null
            ? `${fmtNumber(lastW)} W`
            : DASH}
      </span>
      <div className="flex items-center justify-between gap-2 text-xs text-ink-3 tabular">
        <span>
          {unit === "wkg"
            ? lastW !== null
              ? `${fmtNumber(lastW)} W`
              : DASH
            : lastWkg !== null
              ? `${fmtNumber(lastWkg, 2)} W/kg`
              : DASH}
        </span>
        {delta !== null && (
          <Delta
            value={delta}
            text={`${fmtDelta(delta, digits)} ${unit === "wkg" ? "" : "W"}`.trim()}
            direction="up-good"
          />
        )}
      </div>
    </button>
  );
}

export function CyclingPredictionsCard({
  start,
  end,
  onSportSwitch,
}: {
  start: string;
  end: string;
  onSportSwitch?: (sport: "ride" | "run") => void;
}) {
  const mode = useMode();
  const [targetKey, setTargetKey] = useState<TargetKey>("20m");
  const [unit, setUnit] = useState<PowerUnit>("watts");
  const target = TARGETS.find((t) => t.key === targetKey) ?? TARGETS[2]!;
  const color = sportColor("ride", mode);

  const q = api.useQuery(
    "get",
    "/api/performance/progression",
    {
      params: {
        query: { start, end, sport: "ride", window_days: 90, step: "month" },
      },
    },
    { placeholderData: (prev) => prev },
  );

  const points = useMemo(() => q.data?.points ?? [], [q.data]);
  const hasWeight = useMemo(() => points.some((p) => p.weight_kg !== null), [points]);
  const activeUnit: PowerUnit = unit === "wkg" && !hasWeight ? "watts" : unit;
  const digits = activeUnit === "wkg" ? 2 : 0;
  const unitSuffix = activeUnit === "wkg" ? "W/kg" : "W";

  const seriesPoints = useMemo(
    () =>
      points
        .map((p) => ({
          p,
          val: predictValue(p, target.durationS, activeUnit),
          obs: observedValue(p, target.durationS, activeUnit),
        }))
        .filter((x): x is { p: Point; val: number; obs: number | null } => x.val !== null),
    [points, target.durationS, activeUnit],
  );

  const periodBest = useMemo(
    () => (seriesPoints.length ? Math.max(...seriesPoints.map((x) => x.val)) : null),
    [seriesPoints],
  );

  const obsLabel =
    target.durationS === null ? "Observed 60m best" : `Observed ${target.label} best`;

  const option = useMemo<ChartOption>(() => {
    if (seriesPoints.length === 0) return {};
    const c = CHROME[mode];
    const vals = seriesPoints.flatMap((x) => (x.obs !== null ? [x.val, x.obs] : [x.val]));
    const lo = Math.min(...vals);
    const hi = Math.max(...vals);
    const pad = Math.max((hi - lo) * 0.1, activeUnit === "wkg" ? 0.15 : 10);
    const axis = niceScale(lo - pad, hi + pad, {
      steps: activeUnit === "wkg" ? [0.1, 0.2, 0.25, 0.5, 1] : [5, 10, 20, 25, 50, 100],
    });
    return {
      grid: { ...GRID, top: 16, right: 16 },
      tooltip: axisTooltip((params) => {
        const i = (params as { dataIndex: number }[])[0]?.dataIndex ?? -1;
        const item = seriesPoints[i];
        if (!item) return "";
        const w = predictW(item.p, target.durationS);
        const obsW = observedW(item.p, target.durationS);
        const wkg =
          w !== null && item.p.weight_kg && item.p.weight_kg > 0 ? w / item.p.weight_kg : null;
        return (
          tooltipTitle(fmtDate(item.p.day)) +
          tooltipRow(
            color,
            `${target.label} est.`,
            w !== null
              ? `${fmtNumber(w, 0)} W${wkg !== null ? ` (${fmtNumber(wkg, 2)} W/kg)` : ""}`
              : DASH,
          ) +
          (obsW !== null ? tooltipRow(c.muted, obsLabel, `${fmtNumber(obsW, 0)} W`) : "")
        );
      }),
      xAxis: timeXAxis(),
      yAxis: valueYAxis(unitSuffix, (v) => fmtNumber(v, digits), axis),
      series: [
        {
          ...line(
            `${target.label} est.`,
            seriesPoints.map((x) => [dayX(x.p.day), x.val]),
            color,
          ),
          smooth: 0.15,
          ...(periodBest !== null
            ? {
                markLine: haloLine(
                  periodBest,
                  `Best ${fmtNumber(periodBest, digits)} ${unitSuffix}`,
                  mode,
                ),
              }
            : {}),
        },
        {
          ...line(
            obsLabel,
            seriesPoints.map((x) => [dayX(x.p.day), x.obs]),
            c.muted,
            { dashed: true, z: 1 },
          ),
          connectNulls: true,
        },
      ],
    };
  }, [seriesPoints, target, obsLabel, color, activeUnit, digits, unitSuffix, periodBest, mode]);

  return (
    <Card
      className="lg:col-span-2"
      title="Power predictions"
      subtitle="Modeled maximal cycling power from your 90-day Morton 3-parameter CP / W' / Pmax curve"
      actions={
        <div className="flex flex-wrap items-center gap-2">
          {onSportSwitch && (
            <Segmented
              size="sm"
              label="Prediction sport"
              value="ride"
              onChange={(v) => onSportSwitch(v as "ride" | "run")}
              options={[
                { value: "ride", label: "Cycling" },
                { value: "run", label: "Running" },
              ]}
            />
          )}
          {hasWeight && (
            <Segmented
              size="sm"
              label="Prediction units"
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
        height={260}
        isEmpty={() => seriesPoints.length === 0}
        empty={<EmptyState title="No cycling power predictions in this period" />}
      >
        {() => (
          <div className="grid gap-5 lg:grid-cols-5">
            <div className="grid grid-cols-2 gap-3 self-start lg:col-span-2">
              {TARGETS.map((t) => (
                <PredictionTile
                  key={t.key}
                  label={t.label}
                  durationS={t.durationS}
                  points={points}
                  unit={activeUnit}
                  selected={t.key === targetKey}
                  onClick={() => setTargetKey(t.key)}
                />
              ))}
            </div>
            <div className="min-w-0 lg:col-span-3">
              <div className="mb-1 flex flex-wrap gap-x-4 gap-y-1">
                <LegendItem shape="line" color={color} label={`${target.label} modeled`} />
                <LegendItem shape="line" color={CHROME[mode].muted} label={`${obsLabel} (90d)`} />
              </div>
              <Chart
                option={option}
                zoom
                height={232}
                ariaLabel={`Predicted vs observed ${target.label} cycling power over time`}
              />
            </div>
          </div>
        )}
      </QueryState>
    </Card>
  );
}
