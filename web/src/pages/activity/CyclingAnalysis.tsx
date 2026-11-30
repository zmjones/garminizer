/** Sauce-style per-ride cycling analysis: physics summary, W'bal, peak Power/VAM, range inspector, durability. */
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
import {
  DASH,
  fmtDistance,
  fmtDuration,
  fmtElevation,
  fmtNumber,
  fmtPercent,
  fmtSpeed,
} from "@/lib/format";
import { useMode, useUnits } from "@/lib/preferences";
import { CATEGORICAL, CHROME, DIVERGING } from "@/lib/tokens";
import { durText } from "@/pages/records/util";
import type { Detail, Streams } from "./streams";

interface SelectionStats {
  durationS: number;
  distanceM: number | null;
  elevGainM: number | null;
  avgGradePct: number | null;
  vamMh: number | null;
  avgPowerW: number | null;
  npW: number | null;
  wkg: number | null;
  workKj: number | null;
  avgHr: number | null;
  maxHr: number | null;
  avgCadence: number | null;
  avgSpeedMps: number | null;
}

function computeSelection(
  s: Streams,
  startS: number,
  endS: number,
  weightKg: number | null,
): SelectionStats | null {
  const idx: number[] = [];
  for (let i = 0; i < s.t_s.length; i++) {
    const t = s.t_s[i]!;
    if (t >= startS && t <= endS) idx.push(i);
  }
  if (idx.length < 2) return null;
  const first = idx[0]!;
  const last = idx[idx.length - 1]!;
  const durationS = Math.max(1, s.t_s[last]! - s.t_s[first]!);

  const d0 = s.distance_m[first];
  const d1 = s.distance_m[last];
  const distanceM = d0 != null && d1 != null && d1 >= d0 ? d1 - d0 : null;

  let elevGainM = 0;
  let hasAlt = false;
  let prevAlt: number | null = null;
  for (const i of idx) {
    const a = s.altitude_m[i];
    if (a != null) {
      hasAlt = true;
      if (prevAlt != null && a > prevAlt) elevGainM += a - prevAlt;
      prevAlt = a;
    }
  }
  const a0 = s.altitude_m[first];
  const a1 = s.altitude_m[last];
  const netElev = a0 != null && a1 != null ? a1 - a0 : null;
  const avgGradePct =
    netElev != null && distanceM != null && distanceM > 20 ? (netElev / distanceM) * 100 : null;
  const vamMh =
    netElev != null && netElev > 5 && durationS >= 30 ? (netElev / durationS) * 3600 : null;

  const avg = (arr: (number | null)[]) => {
    let sum = 0;
    let n = 0;
    for (const i of idx) {
      const v = arr[i];
      if (v != null && Number.isFinite(v)) {
        sum += v;
        n += 1;
      }
    }
    return n > 0 ? sum / n : null;
  };
  let maxHr: number | null = null;
  for (const i of idx) {
    const v = s.hr[i];
    if (v != null && (maxHr === null || v > maxHr)) maxHr = v;
  }

  const avgPowerW = avg(s.power_w);
  const workKj = avgPowerW != null ? (avgPowerW * durationS) / 1000 : null;

  // Approximate NP over downsampled stream using 30s time window.
  let npW: number | null = null;
  if (avgPowerW != null && durationS >= 30) {
    const dt = durationS / Math.max(1, idx.length - 1);
    const win = Math.max(1, Math.round(30 / Math.max(dt, 0.5)));
    const pVals = idx.map((i) => s.power_w[i]).filter((v): v is number => v != null);
    if (pVals.length >= win) {
      let rollingSum = 0;
      let pow4Sum = 0;
      let count = 0;
      for (let i = 0; i < pVals.length; i++) {
        rollingSum += pVals[i]!;
        if (i >= win) rollingSum -= pVals[i - win]!;
        if (i >= win - 1) {
          pow4Sum += (rollingSum / win) ** 4;
          count += 1;
        }
      }
      if (count > 0) npW = (pow4Sum / count) ** 0.25;
    }
  }

  return {
    durationS,
    distanceM,
    elevGainM: hasAlt ? elevGainM : null,
    avgGradePct,
    vamMh,
    avgPowerW,
    npW,
    wkg: avgPowerW != null && weightKg ? avgPowerW / weightKg : null,
    workKj,
    avgHr: avg(s.hr),
    maxHr,
    avgCadence: avg(s.cadence),
    avgSpeedMps: distanceM != null ? distanceM / durationS : avg(s.speed_mps),
  };
}

export function CyclingAnalysis({ d, streams }: { d: Detail; streams: Streams | undefined }) {
  const mode = useMode();
  const units = useUnits();
  const [peakTab, setPeakTab] = useState<"power" | "vam">("power");
  const [selection, setSelection] = useState<[number, number] | null>(null);

  const q = api.useQuery("get", "/api/activities/{activity_id}/analysis", {
    params: { path: { activity_id: d.activity_id } },
  });

  const tMin = streams && streams.t_s.length > 0 ? Math.floor(streams.t_s[0]!) : 0;
  const tMax =
    streams && streams.t_s.length > 0 ? Math.ceil(streams.t_s[streams.t_s.length - 1]!) : 0;
  const [selStart, selEnd] = selection ?? [tMin, tMax];

  const selStats = useMemo(() => {
    if (!streams || streams.t_s.length < 2) return null;
    return computeSelection(streams, selStart, selEnd, q.data?.weight_kg ?? null);
  }, [streams, selStart, selEnd, q.data?.weight_kg]);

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

            {streams && streams.t_s.length > 1 && selStats && (
              <Card
                title="Interval / climb inspector"
                subtitle="Drag sliders or click any peak effort row below to inspect a slice of the ride"
                actions={
                  selection ? (
                    <button
                      type="button"
                      onClick={() => setSelection(null)}
                      className="rounded-control border border-line bg-surface-2 px-2.5 py-1 text-xs font-medium text-ink-2 hover:text-ink"
                    >
                      Reset full ride
                    </button>
                  ) : undefined
                }
              >
                <div className="mb-3 grid gap-2 sm:grid-cols-2">
                  <label className="flex items-center gap-2 text-xs text-ink-2">
                    <span className="w-12 shrink-0">Start</span>
                    <input
                      type="range"
                      min={tMin}
                      max={Math.max(tMin, selEnd - 10)}
                      value={selStart}
                      onChange={(e) => setSelection([Number(e.target.value), selEnd])}
                      className="w-full accent-[var(--accent)]"
                    />
                    <span className="w-14 text-right font-medium text-ink tabular">
                      {fmtDuration(selStart)}
                    </span>
                  </label>
                  <label className="flex items-center gap-2 text-xs text-ink-2">
                    <span className="w-12 shrink-0">End</span>
                    <input
                      type="range"
                      min={Math.min(tMax, selStart + 10)}
                      max={tMax}
                      value={selEnd}
                      onChange={(e) => setSelection([selStart, Number(e.target.value)])}
                      className="w-full accent-[var(--accent)]"
                    />
                    <span className="w-14 text-right font-medium text-ink tabular">
                      {fmtDuration(selEnd)}
                    </span>
                  </label>
                </div>
                <dl className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 lg:grid-cols-6">
                  <div className="rounded-control bg-surface-2 px-2.5 py-2">
                    <dt className="text-[11px] text-ink-3">Duration</dt>
                    <dd className="text-sm font-semibold text-ink tabular">
                      {fmtDuration(selStats.durationS)}
                    </dd>
                  </div>
                  <div className="rounded-control bg-surface-2 px-2.5 py-2">
                    <dt className="text-[11px] text-ink-3">Avg / NP</dt>
                    <dd className="text-sm font-semibold text-ink tabular">
                      {selStats.avgPowerW != null ? `${fmtNumber(selStats.avgPowerW)} W` : DASH}
                      {selStats.npW != null && (
                        <span className="ml-1 text-xs font-normal text-ink-3">
                          / {fmtNumber(selStats.npW)}
                        </span>
                      )}
                    </dd>
                  </div>
                  <div className="rounded-control bg-surface-2 px-2.5 py-2">
                    <dt className="text-[11px] text-ink-3">W/kg · Work</dt>
                    <dd className="text-sm font-semibold text-ink tabular">
                      {selStats.wkg != null ? `${fmtNumber(selStats.wkg, 2)}` : DASH}
                      {selStats.workKj != null && (
                        <span className="ml-1 text-xs font-normal text-ink-3">
                          · {fmtNumber(selStats.workKj)} kJ
                        </span>
                      )}
                    </dd>
                  </div>
                  <div className="rounded-control bg-surface-2 px-2.5 py-2">
                    <dt className="text-[11px] text-ink-3">VAM · Grade</dt>
                    <dd className="text-sm font-semibold text-ink tabular">
                      {selStats.vamMh != null ? `${fmtNumber(selStats.vamMh)} m/h` : DASH}
                      {selStats.avgGradePct != null && (
                        <span className="ml-1 text-xs font-normal text-ink-3">
                          · {fmtNumber(selStats.avgGradePct, 1)}%
                        </span>
                      )}
                    </dd>
                  </div>
                  <div className="rounded-control bg-surface-2 px-2.5 py-2">
                    <dt className="text-[11px] text-ink-3">Heart rate</dt>
                    <dd className="text-sm font-semibold text-ink tabular">
                      {selStats.avgHr != null ? `${fmtNumber(selStats.avgHr)} bpm` : DASH}
                      {selStats.maxHr != null && (
                        <span className="ml-1 text-xs font-normal text-ink-3">
                          max {fmtNumber(selStats.maxHr)}
                        </span>
                      )}
                    </dd>
                  </div>
                  <div className="rounded-control bg-surface-2 px-2.5 py-2">
                    <dt className="text-[11px] text-ink-3">Speed · Dist</dt>
                    <dd className="text-sm font-semibold text-ink tabular">
                      {selStats.avgSpeedMps != null ? fmtSpeed(selStats.avgSpeedMps, units) : DASH}
                      {selStats.distanceM != null && (
                        <span className="ml-1 text-xs font-normal text-ink-3">
                          · {fmtDistance(selStats.distanceM, units)}
                        </span>
                      )}
                    </dd>
                  </div>
                </dl>
              </Card>
            )}

            <Card
              title="Peak efforts (Sauce-style)"
              subtitle="Click any row to inspect that exact interval above"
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
                            onClick={() => setSelection([pk.start_s, pk.end_s])}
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
                            onClick={() => setSelection([pk.start_s, pk.end_s])}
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
