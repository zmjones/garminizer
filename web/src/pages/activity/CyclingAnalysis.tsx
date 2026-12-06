/** Sauce-style per-ride cycling analysis: physics summary, W'bal, peak Power/VAM, durability. */
import { useMemo, useState } from "react";
import { api } from "@/api/client";
import { Chart, type ChartOption } from "@/components/Chart";
import { Card, QueryState, Segmented } from "@/components/ui";
import {
  axisTooltip,
  GRID,
  haloLine,
  line,
  tooltipRow,
  tooltipTitle,
  valueYAxis,
} from "@/lib/charts";
import { DASH, fmtDuration, fmtElevation, fmtNumber, fmtPercent } from "@/lib/format";
import { useMode, useUnits } from "@/lib/preferences";
import { CATEGORICAL, CHROME, DIVERGING } from "@/lib/tokens";
import { durText } from "@/pages/records/util";
import type { Detail } from "./streams";

export function CyclingAnalysis({
  d,
  selection,
  onSelect,
}: {
  d: Detail;
  selection: [number, number] | null;
  onSelect: (range: [number, number] | null) => void;
}) {
  const mode = useMode();
  const units = useUnits();
  const [peakTab, setPeakTab] = useState<"power" | "vam">("power");

  const q = api.useQuery("get", "/api/activities/{activity_id}/analysis", {
    params: { path: { activity_id: d.activity_id } },
  });

  const wBalOption = useMemo<ChartOption>(() => {
    const a = q.data;
    if (!a || a.w_bal_t_s.length === 0) return {};
    const c = CHROME[mode];
    const cat = CATEGORICAL[mode];
    const markArea = selection
      ? {
          silent: true,
          itemStyle: { color: cat[1], opacity: 0.14 },
          data: [[{ xAxis: selection[0] }, { xAxis: selection[1] }]],
        }
      : undefined;
    return {
      grid: { ...GRID, right: 16 },
      tooltip: axisTooltip((params) => {
        const arr = params as { value: [number, number] }[];
        const pt = arr[0];
        if (!pt) return "";
        return (
          tooltipTitle(fmtDuration(pt.value[0])) +
          tooltipRow(cat[0]!, "W' balance", `${fmtNumber(pt.value[1], 1)} %`)
        );
      }),
      xAxis: {
        type: "value",
        min: a.w_bal_t_s[0],
        max: a.w_bal_t_s[a.w_bal_t_s.length - 1],
        axisLabel: { formatter: (v: number) => fmtDuration(v), hideOverlap: true },
        splitLine: { show: false },
      },
      yAxis: valueYAxis("%", (v) => `${fmtNumber(v)} %`, {
        min: (v: { min: number }) => Math.min(0, Math.floor(v.min / 10) * 10),
        max: 100,
      }),
      series: [
        {
          ...line(
            "W' balance",
            a.w_bal_t_s.map((t, i) => [t, a.w_bal_pct[i]!]),
            cat[0]!,
            { area: true },
          ),
          markLine: {
            ...haloLine(70, "Match (70%)", mode),
            lineStyle: { color: c.muted, type: "dashed", width: 1 },
          },
          markArea,
        },
      ],
    };
  }, [q.data, mode, selection]);

  if (d.sport_group !== "ride" && !d.avg_power_w) return null;

  return (
    <QueryState
      query={q}
      height={260}
      isEmpty={(a) => a.power_peaks.length === 0 && a.vam_peaks.length === 0}
      empty={null}
    >
      {(a) => {
        const hasPower = a.power_peaks.length > 0;
        const hasVam = a.vam_peaks.length > 0;
        const activeTab =
          peakTab === "power" && !hasPower
            ? "vam"
            : peakTab === "vam" && !hasVam
              ? "power"
              : peakTab;
        const fresh5 = a.durability.find((sp) => sp.after_kj === 0)?.best_300s_w ?? null;
        const fresh20 = a.durability.find((sp) => sp.after_kj === 0)?.best_1200s_w ?? null;

        return (
          <div className="flex flex-col gap-5">
            <Card
              title="Cycling physics & W' balance"
              subtitle={
                a.cp_w
                  ? `Anchored to ${fmtNumber(a.cp_w)} W CP · ${fmtNumber(a.w_prime_kj, 1)} kJ W'${
                      a.weight_kg ? ` · ${fmtNumber(a.weight_kg, 1)} kg` : ""
                    }`
                  : "Per-second power & climbing physics"
              }
            >
              <dl className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
                <div className="rounded-card border border-line bg-surface-2 p-2.5">
                  <dt className="text-xs text-ink-3">Work</dt>
                  <dd className="mt-0.5 text-base font-semibold text-ink tabular">
                    {a.work_kj != null ? `${fmtNumber(a.work_kj)} kJ` : DASH}
                  </dd>
                </div>
                <div className="rounded-card border border-line bg-surface-2 p-2.5">
                  <dt className="text-xs text-ink-3">Work &gt; CP</dt>
                  <dd className="mt-0.5 text-base font-semibold text-ink tabular">
                    {a.work_above_cp_kj != null ? `${fmtNumber(a.work_above_cp_kj, 1)} kJ` : DASH}
                  </dd>
                </div>
                <div className="rounded-card border border-line bg-surface-2 p-2.5">
                  <dt className="text-xs text-ink-3">xPower</dt>
                  <dd className="mt-0.5 text-base font-semibold text-ink tabular">
                    {a.xpower_w != null ? `${fmtNumber(a.xpower_w)} W` : DASH}
                  </dd>
                </div>
                <div className="rounded-card border border-line bg-surface-2 p-2.5">
                  <dt className="text-xs text-ink-3">Variability (VI)</dt>
                  <dd className="mt-0.5 text-base font-semibold text-ink tabular">
                    {a.vi != null ? fmtNumber(a.vi, 2) : DASH}
                  </dd>
                </div>
                <div className="rounded-card border border-line bg-surface-2 p-2.5">
                  <dt className="text-xs text-ink-3">Min W&apos;bal</dt>
                  <dd
                    className="mt-0.5 text-base font-semibold tabular"
                    style={{
                      color:
                        a.min_w_bal_pct != null && a.min_w_bal_pct < 30
                          ? DIVERGING[mode].positive
                          : undefined,
                    }}
                  >
                    {a.min_w_bal_pct != null ? `${fmtNumber(a.min_w_bal_pct, 0)} %` : DASH}
                  </dd>
                </div>
                <div className="rounded-card border border-line bg-surface-2 p-2.5">
                  <dt className="text-xs text-ink-3">Matches burned</dt>
                  <dd className="mt-0.5 text-base font-semibold text-ink tabular">
                    {a.cp_w != null ? a.matches_burned : DASH}
                  </dd>
                </div>
              </dl>

              {(a.surges_150_cp > 0 || a.fatigued_5s_w != null || a.fatigued_15s_w != null) && (
                <dl className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-4">
                  <div className="rounded-card border border-line bg-surface-2 p-2.5">
                    <dt className="text-xs text-ink-3">Surges &gt; 150% CP</dt>
                    <dd className="mt-0.5 text-base font-semibold text-ink tabular">
                      {a.surges_150_cp}
                    </dd>
                  </div>
                  <div className="rounded-card border border-line bg-surface-2 p-2.5">
                    <dt className="text-xs text-ink-3">Surges &gt; 200% CP</dt>
                    <dd className="mt-0.5 text-base font-semibold text-ink tabular">
                      {a.surges_200_cp}
                    </dd>
                  </div>
                  <div className="rounded-card border border-line bg-surface-2 p-2.5">
                    <dt className="text-xs text-ink-3">5s sprint (W&apos;bal &lt; 50%)</dt>
                    <dd className="mt-0.5 text-base font-semibold text-ink tabular">
                      {a.fatigued_5s_w != null ? `${fmtNumber(a.fatigued_5s_w)} W` : DASH}
                    </dd>
                  </div>
                  <div className="rounded-card border border-line bg-surface-2 p-2.5">
                    <dt className="text-xs text-ink-3">15s sprint (W&apos;bal &lt; 50%)</dt>
                    <dd className="mt-0.5 text-base font-semibold text-ink tabular">
                      {a.fatigued_15s_w != null ? `${fmtNumber(a.fatigued_15s_w)} W` : DASH}
                    </dd>
                  </div>
                </dl>
              )}

              {a.w_bal_t_s.length > 0 && (
                <div className="mt-4">
                  <Chart
                    option={wBalOption}
                    height={190}
                    ariaLabel="W prime anaerobic reserve balance over the ride"
                  />
                </div>
              )}
            </Card>

            {a.heats.length >= 2 && (
              <Card
                title={`Detected heats / race blocks (${a.heats.length})`}
                subtitle="Auto-split on infield rest gaps (>= 60 s) · click any heat to highlight on streams & map"
                actions={(() => {
                  const first = a.heats[0];
                  const last = a.heats[a.heats.length - 1];
                  const ref15 =
                    first?.p15s_w && last?.p15s_w
                      ? Math.round((last.p15s_w / first.p15s_w) * 100)
                      : null;
                  if (ref15 == null) return undefined;
                  return (
                    <span className="rounded-pill bg-surface-2 px-2.5 py-1 text-xs font-medium text-ink-2 tabular">
                      Heat 1 → Final 15s: {ref15}%
                    </span>
                  );
                })()}
              >
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead>
                      <tr className="border-b border-rule text-xs text-ink-3">
                        <th className="py-1.5 pr-3 text-left font-medium">Block</th>
                        <th className="px-2.5 py-1.5 text-right font-medium">Duration</th>
                        <th className="px-2.5 py-1.5 text-right font-medium">xPower</th>
                        <th className="px-2.5 py-1.5 text-right font-medium">5s</th>
                        <th className="px-2.5 py-1.5 text-right font-medium">15s</th>
                        <th className="px-2.5 py-1.5 text-right font-medium">30s</th>
                        <th className="px-2.5 py-1.5 text-right font-medium">60s</th>
                        <th className="px-2.5 py-1.5 text-right font-medium">Max rpm</th>
                        <th className="px-2.5 py-1.5 text-right font-medium">Min W&apos;bal</th>
                        <th className="py-1.5 pl-2.5 text-right font-medium">Window</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-line tabular">
                      {a.heats.map((h) => {
                        const active =
                          selection !== null &&
                          selection[0] === h.start_s &&
                          selection[1] === h.end_s;
                        const label =
                          h.index === a.heats.length
                            ? `Heat ${h.index} (Final)`
                            : `Heat ${h.index}`;
                        return (
                          <tr
                            key={h.index}
                            onClick={() => onSelect(active ? null : [h.start_s, h.end_s])}
                            className={`cursor-pointer transition hover:bg-surface-2 ${
                              active ? "bg-surface-2 font-medium" : ""
                            }`}
                          >
                            <td className="py-1.5 pr-3 font-medium text-ink">{label}</td>
                            <td className="px-2.5 py-1.5 text-right text-ink-2">
                              {fmtDuration(h.duration_s)}
                            </td>
                            <td className="px-2.5 py-1.5 text-right text-ink-2">
                              {h.np_w != null ? `${fmtNumber(h.np_w)} W` : DASH}
                            </td>
                            <td className="px-2.5 py-1.5 text-right font-semibold text-ink">
                              {h.p5s_w != null ? `${fmtNumber(h.p5s_w)} W` : DASH}
                            </td>
                            <td className="px-2.5 py-1.5 text-right font-semibold text-ink">
                              {h.p15s_w != null ? `${fmtNumber(h.p15s_w)} W` : DASH}
                            </td>
                            <td className="px-2.5 py-1.5 text-right text-ink-2">
                              {h.p30s_w != null ? `${fmtNumber(h.p30s_w)} W` : DASH}
                            </td>
                            <td className="px-2.5 py-1.5 text-right text-ink-2">
                              {h.p60s_w != null ? `${fmtNumber(h.p60s_w)} W` : DASH}
                            </td>
                            <td className="px-2.5 py-1.5 text-right text-ink-2">
                              {h.max_cadence != null ? fmtNumber(h.max_cadence) : DASH}
                            </td>
                            <td className="px-2.5 py-1.5 text-right text-ink-2">
                              {h.min_w_bal_pct != null ? `${fmtNumber(h.min_w_bal_pct, 0)}%` : DASH}
                            </td>
                            <td className="py-1.5 pl-2.5 text-right text-xs text-ink-3">
                              {fmtDuration(h.start_s)} – {fmtDuration(h.end_s)}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              </Card>
            )}

            <Card
              title="Peak efforts (Sauce-style)"
              subtitle="Click any row to highlight that interval on the streams & map"
              actions={
                hasPower && hasVam ? (
                  <Segmented
                    size="sm"
                    label="Peak effort metric"
                    value={activeTab}
                    onChange={(v) => setPeakTab(v as "power" | "vam")}
                    options={[
                      { value: "power", label: "Power" },
                      { value: "vam", label: "Climbs (VAM)" },
                    ]}
                  />
                ) : undefined
              }
            >
              {activeTab === "power" ? (
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead>
                      <tr className="border-b border-rule text-xs text-ink-3">
                        <th className="py-1.5 pr-3 text-left font-medium">Duration</th>
                        <th className="px-3 py-1.5 text-right font-medium">Power</th>
                        <th className="px-3 py-1.5 text-right font-medium">W/kg</th>
                        <th className="px-3 py-1.5 text-right font-medium">Avg HR</th>
                        <th className="py-1.5 pl-3 text-right font-medium">Window</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-line tabular">
                      {a.power_peaks.map((pk) => {
                        const active =
                          selection !== null &&
                          selection[0] === pk.start_s &&
                          selection[1] === pk.end_s;
                        return (
                          <tr
                            key={pk.duration_s}
                            onClick={() => onSelect(active ? null : [pk.start_s, pk.end_s])}
                            className={`cursor-pointer transition hover:bg-surface-2 ${
                              active ? "bg-surface-2 font-medium" : ""
                            }`}
                          >
                            <td className="py-1.5 pr-3 text-ink">{durText(pk.duration_s)}</td>
                            <td className="px-3 py-1.5 text-right font-semibold text-ink">
                              {fmtNumber(pk.value)} W
                            </td>
                            <td className="px-3 py-1.5 text-right text-ink-2">
                              {pk.wkg != null ? `${fmtNumber(pk.wkg, 2)} W/kg` : DASH}
                            </td>
                            <td className="px-3 py-1.5 text-right text-ink-2">
                              {pk.avg_hr != null ? `${fmtNumber(pk.avg_hr)} bpm` : DASH}
                            </td>
                            <td className="py-1.5 pl-3 text-right text-xs text-ink-3">
                              {fmtDuration(pk.start_s)} – {fmtDuration(pk.end_s)}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-sm">
                    <thead>
                      <tr className="border-b border-rule text-xs text-ink-3">
                        <th className="py-1.5 pr-3 text-left font-medium">Duration</th>
                        <th className="px-3 py-1.5 text-right font-medium">VAM</th>
                        <th className="px-3 py-1.5 text-right font-medium">Grade</th>
                        <th className="px-3 py-1.5 text-right font-medium">Gain</th>
                        <th className="px-3 py-1.5 text-right font-medium">Power</th>
                        <th className="py-1.5 pl-3 text-right font-medium">Window</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-line tabular">
                      {a.vam_peaks.map((pk) => {
                        const active =
                          selection !== null &&
                          selection[0] === pk.start_s &&
                          selection[1] === pk.end_s;
                        return (
                          <tr
                            key={pk.duration_s}
                            onClick={() => onSelect(active ? null : [pk.start_s, pk.end_s])}
                            className={`cursor-pointer transition hover:bg-surface-2 ${
                              active ? "bg-surface-2 font-medium" : ""
                            }`}
                          >
                            <td className="py-1.5 pr-3 text-ink">{durText(pk.duration_s)}</td>
                            <td className="px-3 py-1.5 text-right font-semibold text-ink">
                              {fmtNumber(pk.value)} m/h
                            </td>
                            <td className="px-3 py-1.5 text-right text-ink-2">
                              {pk.avg_grade_pct != null
                                ? `${fmtNumber(pk.avg_grade_pct, 1)} %`
                                : DASH}
                            </td>
                            <td className="px-3 py-1.5 text-right text-ink-2">
                              {fmtElevation(pk.elevation_gain_m, units)}
                            </td>
                            <td className="px-3 py-1.5 text-right text-ink-2">
                              {pk.avg_power_w != null
                                ? `${fmtNumber(pk.avg_power_w)} W${
                                    pk.wkg != null ? ` (${fmtNumber(pk.wkg, 2)})` : ""
                                  }`
                                : DASH}
                            </td>
                            <td className="py-1.5 pl-3 text-right text-xs text-ink-3">
                              {fmtDuration(pk.start_s)} – {fmtDuration(pk.end_s)}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}

              {a.durability.length > 1 && (
                <div className="mt-4 border-t border-rule pt-3">
                  <p className="mb-2 text-xs font-medium text-ink-2">
                    Fatigue resistance (durability after work done)
                  </p>
                  <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
                    {a.durability.map((sp) => (
                      <div key={sp.after_kj} className="rounded-control bg-surface-2 px-2.5 py-2">
                        <p className="text-[11px] text-ink-3">
                          {sp.after_kj === 0
                            ? "Fresh (0 kJ)"
                            : `After ${fmtNumber(sp.after_kj)} kJ`}
                        </p>
                        <p className="mt-0.5 text-xs text-ink tabular">
                          5m:{" "}
                          <span className="font-semibold">
                            {sp.best_300s_w != null ? `${fmtNumber(sp.best_300s_w)} W` : DASH}
                          </span>
                          {sp.after_kj > 0 && fresh5 && sp.best_300s_w != null && (
                            <span className="ml-1 text-ink-3">
                              ({fmtPercent((sp.best_300s_w / fresh5) * 100)})
                            </span>
                          )}
                        </p>
                        <p className="text-xs text-ink tabular">
                          20m:{" "}
                          <span className="font-semibold">
                            {sp.best_1200s_w != null ? `${fmtNumber(sp.best_1200s_w)} W` : DASH}
                          </span>
                          {sp.after_kj > 0 && fresh20 && sp.best_1200s_w != null && (
                            <span className="ml-1 text-ink-3">
                              ({fmtPercent((sp.best_1200s_w / fresh20) * 100)})
                            </span>
                          )}
                        </p>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </Card>
          </div>
        );
      }}
    </QueryState>
  );
}
