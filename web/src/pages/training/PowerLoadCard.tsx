/** Multi-channel cycling power load: weekly/monthly kJ work, 3-domain hours, power TSS, and HRV. */
import { useMemo, useState } from "react";
import { api } from "@/api/client";
import { Chart, type ChartOption } from "@/components/Chart";
import { Card, EmptyState, LegendItem, QueryState, Segmented } from "@/components/ui";
import { axisTooltip, GRID, tooltipRow, tooltipTitle, valueYAxis } from "@/lib/charts";
import { DASH, fmtDate, fmtNumber } from "@/lib/format";
import { useMode } from "@/lib/preferences";
import { barEnd, CATEGORICAL, CHROME, ZONE_RAMP } from "@/lib/tokens";

type View = "work" | "domains" | "tss";
type Period = "week" | "month";

export function PowerLoadCard({ start, end }: { start: string; end: string }) {
  const mode = useMode();
  const [view, setView] = useState<View>("work");
  const [period, setPeriod] = useState<Period>("week");

  const q = api.useQuery(
    "get",
    "/api/training/power-load",
    { params: { query: { start, end, period } } },
    { placeholderData: (prev) => prev },
  );

  const data = useMemo(() => q.data ?? [], [q.data]);
  const hasDomains = useMemo(
    () => data.some((d) => d.moderate_s + d.heavy_s + d.severe_s > 0),
    [data],
  );
  const activeView: View = view === "domains" && !hasDomains ? "work" : view;

  const option = useMemo<ChartOption>(() => {
    const cat = CATEGORICAL[mode];
    const zr = ZONE_RAMP[mode];
    const c = CHROME[mode];
    const labels = data.map((d) => d.period_start);
    const fmtPeriod = (iso: string) =>
      period === "month"
        ? fmtDate(iso, { month: "short", year: "numeric" })
        : `Week of ${fmtDate(iso, { day: "numeric", month: "short" })}`;

    if (activeView === "domains") {
      return {
        grid: { ...GRID, right: 16 },
        tooltip: axisTooltip((params) => {
          const arr = params as { dataIndex: number }[];
          const idx = arr[0]?.dataIndex;
          const row = idx !== undefined ? data[idx] : undefined;
          if (!row) return "";
          const total = row.moderate_s + row.heavy_s + row.severe_s;
          const pct = (s: number) => (total > 0 ? ` (${Math.round((s / total) * 100)}%)` : "");
          return (
            tooltipTitle(fmtPeriod(row.period_start)) +
            tooltipRow(
              zr[1]!,
              "Moderate (Z1–Z2)",
              `${fmtNumber(row.moderate_s / 3600, 1)} h${pct(row.moderate_s)}`,
            ) +
            tooltipRow(
              zr[3]!,
              "Heavy (Z3–Z4)",
              `${fmtNumber(row.heavy_s / 3600, 1)} h${pct(row.heavy_s)}`,
            ) +
            tooltipRow(
              zr[4]!,
              "Severe (Z5+)",
              `${fmtNumber(row.severe_s / 3600, 1)} h${pct(row.severe_s)}`,
            ) +
            `<div style="color:${c.muted};font-size:11px;margin-top:4px">${row.rides} rides · ${fmtNumber(row.work_kj)} kJ${row.hrv_avg_ms ? ` · HRV ${fmtNumber(row.hrv_avg_ms)} ms` : ""}</div>`
          );
        }),
        xAxis: {
          type: "category",
          data: labels,
          axisLabel: {
            formatter: (v: string) =>
              fmtDate(
                v,
                period === "month" ? { month: "short" } : { day: "numeric", month: "short" },
              ),
            hideOverlap: true,
          },
          splitLine: { show: false },
        },
        yAxis: valueYAxis("hours", (v) => fmtNumber(v, 1)),
        series: [
          {
            type: "bar",
            name: "Moderate (Z1–Z2)",
            stack: "dom",
            data: data.map((d) => Number((d.moderate_s / 3600).toFixed(2))),
            itemStyle: { color: zr[1] },
          },
          {
            type: "bar",
            name: "Heavy (Z3–Z4)",
            stack: "dom",
            data: data.map((d) => Number((d.heavy_s / 3600).toFixed(2))),
            itemStyle: { color: zr[3] },
          },
          {
            type: "bar",
            name: "Severe (Z5+)",
            stack: "dom",
            data: data.map((d) => Number((d.severe_s / 3600).toFixed(2))),
            itemStyle: { color: zr[4], borderRadius: barEnd("up") },
          },
        ],
      };
    }

    const isWork = activeView === "work";
    const color = isWork ? cat[1]! : cat[0]!;
    return {
      grid: { ...GRID, right: 16 },
      tooltip: axisTooltip((params) => {
        const arr = params as { dataIndex: number }[];
        const idx = arr[0]?.dataIndex;
        const row = idx !== undefined ? data[idx] : undefined;
        if (!row) return "";
        return (
          tooltipTitle(fmtPeriod(row.period_start)) +
          tooltipRow(color, "Mechanical work", `${fmtNumber(row.work_kj)} kJ`) +
          tooltipRow("transparent", "Power TSS", fmtNumber(row.tss)) +
          tooltipRow("transparent", "Rides", String(row.rides)) +
          (row.hrv_avg_ms != null
            ? tooltipRow("transparent", "Avg overnight HRV", `${fmtNumber(row.hrv_avg_ms)} ms`)
            : "")
        );
      }),
      xAxis: {
        type: "category",
        data: labels,
        axisLabel: {
          formatter: (v: string) =>
            fmtDate(
              v,
              period === "month" ? { month: "short" } : { day: "numeric", month: "short" },
            ),
          hideOverlap: true,
        },
        splitLine: { show: false },
      },
      yAxis: valueYAxis(isWork ? "kJ" : "TSS", (v) => fmtNumber(v)),
      series: [
        {
          type: "bar",
          name: isWork ? "Work (kJ)" : "Power TSS",
          data: data.map((d) => (isWork ? d.work_kj : d.tss)),
          itemStyle: { color, borderRadius: barEnd("up") },
        },
      ],
    };
  }, [data, activeView, period, mode]);

  const totalKj = data.reduce((s, d) => s + d.work_kj, 0);
  const avgKj = data.length > 0 ? totalKj / data.length : 0;
  const latestHrv = [...data].reverse().find((d) => d.hrv_avg_ms !== null)?.hrv_avg_ms ?? null;
  const zr = ZONE_RAMP[mode];

  return (
    <Card
      className="lg:col-span-2"
      title="Multi-channel cycling power load"
      subtitle={`Mechanical work (FTP-independent kJ), power TSS, and 3-domain intensity · avg ${fmtNumber(avgKj)} kJ/${period}${
        latestHrv != null ? ` · latest HRV ${fmtNumber(latestHrv)} ms` : ""
      }`}
      actions={
        <div className="flex flex-wrap items-center gap-2">
          <Segmented
            size="sm"
            label="Power load view"
            value={activeView}
            onChange={(v) => setView(v as View)}
            options={[
              { value: "work", label: "Work (kJ)" },
              { value: "tss", label: "Power TSS" },
              ...(hasDomains ? [{ value: "domains", label: "3-Domain" }] : []),
            ]}
          />
          <Segmented
            size="sm"
            label="Power load bucket"
            value={period}
            onChange={(v) => setPeriod(v as Period)}
            options={[
              { value: "week", label: "Week" },
              { value: "month", label: "Month" },
            ]}
          />
        </div>
      }
    >
      <QueryState
        query={q}
        height={260}
        isEmpty={(d) => d.length === 0}
        empty={<EmptyState title="No cycling power data in this period" />}
      >
        {() => (
          <>
            {activeView === "domains" ? (
              <div className="mb-1 flex flex-wrap gap-x-4 gap-y-1.5">
                <LegendItem color={zr[1]!} label="Moderate (Z1–Z2)" />
                <LegendItem color={zr[3]!} label="Heavy (Z3–Z4)" />
                <LegendItem color={zr[4]!} label="Severe (Z5+)" />
              </div>
            ) : (
              <p className="mb-1 text-xs text-ink-3 tabular">
                Total: <span className="font-medium text-ink-2">{fmtNumber(totalKj)} kJ</span>{" "}
                across {data.reduce((s, d) => s + d.rides, 0)} rides · avg TSS{" "}
                {data.length ? fmtNumber(data.reduce((s, d) => s + d.tss, 0) / data.length) : DASH}/
                {period}
              </p>
            )}
            <Chart
              option={option}
              height={250}
              ariaLabel="Multi-channel cycling power load over time"
            />
          </>
        )}
      </QueryState>
    </Card>
  );
}
