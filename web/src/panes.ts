// Optional lower panes. Each measure gets its own pane and its own axis
// (never two scales in one pane):
//   flow     stacked taker flow per bar (flow.ts)
//   oi       open interest, coin units
//   doi      ΔOI per bar, blue = OI up, red = OI down
//   funding  funding (8h-equivalent) and mark−oracle premium, both in %
//   cvd      cumulative taker delta: total vs organic (without liqs and stops)

import {
  HistogramSeries, LineSeries, LineType,
  type HistogramData, type IChartApi, type ISeriesApi, type LineData, type SeriesType, type Time,
} from "lightweight-charts";
import { FlowSeries, segColors, type FlowData } from "./flow";
import { fmtUsd, type Theme } from "./theme";

export const PANE_IDS = ["flow", "oi", "doi", "funding", "cvd"] as const;
export type PaneId = (typeof PANE_IDS)[number];
export const PANE_LABEL: Record<PaneId, string> = {
  flow: "Taker flow per bar · buys above, sells below",
  oi: "Open interest",
  doi: "ΔOI per bar",
  funding: "Funding (8h-equivalent) · mark premium, %",
  cvd: "CVD: total vs organic (without liqs + stops)",
};
const STRETCH: Record<PaneId, number> = { flow: 0.34, oi: 0.18, doi: 0.13, funding: 0.16, cvd: 0.22 };

export interface PaneData {
  flow: FlowData[];
  oi: LineData<Time>[];
  doi: HistogramData<Time>[];
  funding: LineData<Time>[];
  premium: LineData<Time>[];
  cvd: LineData<Time>[];
  organic: LineData<Time>[];
}
export const emptyPaneData = (): PaneData => ({ flow: [], oi: [], doi: [], funding: [], premium: [], cvd: [], organic: [] });

const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 2 });
const pct = (v: number) => `${v >= 0 ? "" : "−"}${Math.abs(v).toFixed(4)}%`;

export class Panes {
  enabled: Record<PaneId, boolean>;
  data: PaneData = emptyPaneData();
  private series: Partial<Record<PaneId, ISeriesApi<SeriesType>[]>> = {};
  private chart: IChartApi;
  theme: Theme;
  oiUnit = "";

  constructor(chart: IChartApi, theme: Theme, enabled: Partial<Record<PaneId, boolean>>) {
    this.chart = chart;
    this.theme = theme;
    this.enabled = { flow: true, oi: true, doi: true, funding: true, cvd: true, ...enabled };
  }

  order(): PaneId[] {
    return PANE_IDS.filter((p) => this.enabled[p]);
  }

  /** Pane id at a chart pane index (0 = price). */
  at(index: number | undefined): PaneId | "price" {
    if (!index) return "price";
    return this.order()[index - 1] ?? "price";
  }

  flowSeries(): ISeriesApi<SeriesType> | undefined {
    return this.series.flow?.[0];
  }

  /** Remove every optional series and add the enabled ones again, in order. */
  rebuild(): void {
    for (const list of Object.values(this.series)) for (const s of list ?? []) this.chart.removeSeries(s);
    this.series = {};
    while (this.chart.panes().length > 1) this.chart.removePane(this.chart.panes().length - 1);
    const t = this.theme;
    this.order().forEach((id, i) => {
      const pane = i + 1;
      const common = { lastValueVisible: true, priceLineVisible: false };
      switch (id) {
        case "flow":
          this.series.flow = [this.chart.addCustomSeries(new FlowSeries(), {
            segColors: segColors(t), surface: t.surface, lastValueVisible: false, priceLineVisible: false,
            priceFormat: { type: "custom", formatter: (v: number) => fmtUsd(v), minMove: 1 },
          }, pane)];
          break;
        case "oi":
          this.series.oi = [this.chart.addSeries(LineSeries, {
            ...common, color: t.neutralLine, lineWidth: 2, title: this.oiUnit ? `OI ${this.oiUnit}` : "OI",
            priceFormat: { type: "custom", formatter: (v: number) => compact.format(v), minMove: 0.0001 },
          }, pane)];
          break;
        case "doi":
          this.series.doi = [this.chart.addSeries(HistogramSeries, {
            ...common, lastValueVisible: false, title: "ΔOI",
            priceFormat: { type: "custom", formatter: (v: number) => `${v >= 0 ? "+" : "−"}${compact.format(Math.abs(v))}`, minMove: 0.0001 },
          }, pane)];
          break;
        case "funding":
          this.series.funding = [
            this.chart.addSeries(LineSeries, {
              ...common, color: t.neutralLine, lineWidth: 2, lineType: LineType.WithSteps, title: "Funding 8h",
              priceFormat: { type: "custom", formatter: pct, minMove: 0.00001 },
            }, pane),
            this.chart.addSeries(LineSeries, {
              ...common, color: t.derived, lineWidth: 2, title: "Premium",
              priceFormat: { type: "custom", formatter: pct, minMove: 0.00001 },
            }, pane),
          ];
          break;
        case "cvd":
          this.series.cvd = [
            this.chart.addSeries(LineSeries, {
              ...common, color: t.neutralLine, lineWidth: 2, title: "Total",
              priceFormat: { type: "custom", formatter: (v: number) => fmtUsd(v), minMove: 1 },
            }, pane),
            this.chart.addSeries(LineSeries, {
              ...common, color: t.derived, lineWidth: 2, title: "Organic",
              priceFormat: { type: "custom", formatter: (v: number) => fmtUsd(v), minMove: 1 },
            }, pane),
          ];
          break;
      }
    });
    const panes = this.chart.panes();
    panes[0].setStretchFactor(1);
    this.order().forEach((id, i) => panes[i + 1]?.setStretchFactor(STRETCH[id]));
    this.apply();
  }

  /** Push `this.data` into the series. */
  apply(): void {
    const d = this.data, s = this.series;
    s.flow?.[0].setData(d.flow as never);
    s.oi?.[0].setData(d.oi);
    s.doi?.[0].setData(this.colorDoi(d.doi));
    s.funding?.[0].setData(d.funding);
    s.funding?.[1].setData(d.premium);
    s.cvd?.[0].setData(d.cvd);
    s.cvd?.[1].setData(d.organic);
  }

  private colorDoi(rows: HistogramData<Time>[]): HistogramData<Time>[] {
    return rows.map((r) => ({ ...r, color: r.value >= 0 ? this.theme.doiUp : this.theme.doiDown }));
  }

  /** Live OI tick for the current bar. */
  updateOi(p: LineData<Time>): void {
    const s = this.series.oi?.[0];
    if (!s) return;
    const last = this.data.oi[this.data.oi.length - 1];
    if (last && (last.time as number) > (p.time as number)) return;
    if (last && last.time === p.time) last.value = p.value; else this.data.oi.push(p);
    s.update(p);
  }

  applyTheme(t: Theme): void {
    this.theme = t;
    this.series.flow?.[0].applyOptions({ segColors: segColors(t), surface: t.surface } as never);
    this.series.oi?.[0].applyOptions({ color: t.neutralLine });
    this.series.funding?.[0].applyOptions({ color: t.neutralLine });
    this.series.funding?.[1].applyOptions({ color: t.derived });
    this.series.cvd?.[0].applyOptions({ color: t.neutralLine });
    this.series.cvd?.[1].applyOptions({ color: t.derived });
    this.series.doi?.[0].setData(this.colorDoi(this.data.doi));
  }
}
