// Flow pane: one stacked bar per bucket. Aggressive (taker) buys stack above
// zero, aggressive sells below. Segments from the zero line outward:
//   opens → closes → take-profits → stops → liquidations → unclassified.
// Unclassified = public trades not enriched (partial-coverage mode).

import type {
  CustomData, CustomSeriesOptions, ICustomSeriesPaneRenderer, ICustomSeriesPaneView,
  PaneRendererCustomData, PriceToCoordinateConverter, Time, CustomSeriesWhitespaceData,
} from "lightweight-charts";
import { customSeriesDefaultOptions } from "lightweight-charts";
import type { CanvasRenderingTarget2D } from "fancy-canvas";
import type { Metrics } from "./api";
import type { Theme } from "./theme";

export const SEGMENTS = ["open", "close", "tp", "stop", "liq", "unclassified"] as const;
export type Segment = (typeof SEGMENTS)[number];
export const SEGMENT_LABEL: Record<Segment, string> = {
  open: "Opens", close: "Closes", tp: "Take-profits", stop: "Stops", liq: "Liquidations", unclassified: "Unclassified",
};

export interface FlowData extends CustomData<Time> {
  pos: number[]; // per SEGMENTS, USD, >= 0
  neg: number[]; // per SEGMENTS, USD, >= 0 (drawn below zero)
  metrics: Metrics;
}

const n = (m: Metrics, k: string) => Number(m[k] ?? 0);

export function flowFromMetrics(t: number, m: Metrics): FlowData {
  return {
    time: (t / 1000) as Time,
    // buys: open long, close short, TP on short, stop on short, short liquidated
    pos: [n(m, "open_long"), n(m, "close_short"), n(m, "tp_short"), n(m, "stop_short"), n(m, "liq_short"),
          n(m, "unclassified_buy") + n(m, "other_buy")],
    // sells: open short, close long, TP on long, stop on long, long liquidated
    neg: [n(m, "open_short"), n(m, "close_long"), n(m, "tp_long"), n(m, "stop_long"), n(m, "liq_long"),
          n(m, "unclassified_sell") + n(m, "other_sell")],
    metrics: m,
  };
}

export interface FlowOptions extends CustomSeriesOptions {
  segColors: string[];
  surface: string;
}

class FlowRenderer implements ICustomSeriesPaneRenderer {
  data: PaneRendererCustomData<Time, FlowData> | null = null;
  opts: FlowOptions | null = null;

  draw(target: CanvasRenderingTarget2D, toY: PriceToCoordinateConverter): void {
    const d = this.data, o = this.opts;
    if (!d || !o || !d.visibleRange) return;
    target.useMediaCoordinateSpace(({ context: ctx }) => {
      const w = Math.max(1, Math.min(d.barSpacing * 0.72, 24));
      const gap = d.barSpacing > 6 ? 2 : 0; // 2px surface gap between segments when bars are wide enough
      const y0 = toY(0);
      if (y0 === null) return;
      for (let i = d.visibleRange!.from; i < d.visibleRange!.to; i++) {
        const bar = d.bars[i];
        const fd = bar.originalData;
        if (!fd.pos) continue;
        const x = bar.x - w / 2;
        for (const [vals, sign] of [[fd.pos, 1], [fd.neg, -1]] as const) {
          let acc = 0;
          let prevY = y0;
          vals.forEach((v, k) => {
            if (v <= 0) return;
            acc += v;
            const y = toY(sign * acc);
            if (y === null) return;
            const top = Math.min(prevY, y), h = Math.abs(y - prevY);
            ctx.fillStyle = o.segColors[k];
            if (h > gap + 0.5) ctx.fillRect(x, top + (sign > 0 ? gap : 0), w, h - gap);
            else ctx.fillRect(x, top, w, Math.max(h, 0.5));
            prevY = y;
          });
        }
      }
      ctx.fillStyle = o.surface; // zero line gap keeps buys and sells apart
      ctx.fillRect(0, y0 - 0.5, ctx.canvas.width, 1);
    });
  }
}

export class FlowSeries implements ICustomSeriesPaneView<Time, FlowData, FlowOptions> {
  private r = new FlowRenderer();
  renderer(): ICustomSeriesPaneRenderer { return this.r; }
  update(data: PaneRendererCustomData<Time, FlowData>, opts: FlowOptions): void { this.r.data = data; this.r.opts = opts; }
  priceValueBuilder(d: FlowData): number[] {
    const up = d.pos.reduce((a, b) => a + b, 0), dn = d.neg.reduce((a, b) => a + b, 0);
    return [-dn, up, up - dn];
  }
  isWhitespace(d: FlowData | CustomSeriesWhitespaceData<Time>): d is CustomSeriesWhitespaceData<Time> {
    return (d as FlowData).pos === undefined;
  }
  defaultOptions(): FlowOptions {
    return { ...customSeriesDefaultOptions, segColors: [], surface: "#000" } as FlowOptions;
  }
}

export function segColors(t: Theme): string[] {
  return [t.open, t.close, t.tp, t.stop, t.liq, t.unclassified];
}
