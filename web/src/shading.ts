// Background shading per bucket by regime label, plus the selected range used
// by the "Why did price move?" panel. Drawn behind the candles (zOrder bottom).

import type {
  IChartApi, ISeriesPrimitive, IPrimitivePaneRenderer, IPrimitivePaneView, SeriesAttachedParameter, Time, UTCTimestamp,
} from "lightweight-charts";
import type { CanvasRenderingTarget2D } from "fancy-canvas";
import { regimeColor, type Theme } from "./theme";

export interface Band { t: number; regime: string; lowConfidence: boolean }

export class RegimeShading implements ISeriesPrimitive<Time> {
  private chart: IChartApi | null = null;
  private requestUpdate: (() => void) | null = null;
  bands: Band[] = [];
  enabled = true;
  intervalMs = 60_000;
  selection: { from: number; to: number } | null = null; // bucket ms, inclusive
  theme: Theme;
  private views: IPrimitivePaneView[];

  constructor(theme: Theme) {
    this.theme = theme;
    const bg: IPrimitivePaneRenderer = { draw: () => {}, drawBackground: (t) => this.drawBands(t) };
    const fg: IPrimitivePaneRenderer = { draw: (t) => this.drawSelection(t) };
    this.views = [{ renderer: () => bg, zOrder: () => "bottom" }, { renderer: () => fg, zOrder: () => "top" }];
  }

  attached(p: SeriesAttachedParameter<Time>): void { this.chart = p.chart as IChartApi; this.requestUpdate = p.requestUpdate; }
  detached(): void { this.chart = null; this.requestUpdate = null; }
  paneViews(): readonly IPrimitivePaneView[] { return this.views; }
  updateAllViews(): void {}
  update(): void { this.requestUpdate?.(); }

  /** [left, right] x of a bucket, or null if off screen. */
  private span(tMs: number): [number, number] | null {
    const ts = this.chart!.timeScale();
    const x = ts.timeToCoordinate((tMs / 1000) as UTCTimestamp);
    if (x === null) return null;
    const l = ts.coordinateToLogical(x);
    const next = l === null ? null : ts.logicalToCoordinate((l + 1) as never);
    const w = next === null ? 6 : next - x;
    return [x - w / 2, x + w / 2];
  }

  private drawBands(target: CanvasRenderingTarget2D): void {
    if (!this.chart || !this.enabled) return;
    target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
      for (const b of this.bands) {
        const c = regimeColor(this.theme, b.regime);
        if (!c) continue;
        const sp = this.span(b.t);
        if (!sp || sp[1] < 0 || sp[0] > mediaSize.width) continue;
        ctx.globalAlpha = this.theme.shadeAlpha * (b.lowConfidence ? 0.4 : 1);
        ctx.fillStyle = c;
        ctx.fillRect(sp[0], 0, sp[1] - sp[0] + 0.5, mediaSize.height);
      }
      ctx.globalAlpha = 1;
    });
  }

  private drawSelection(target: CanvasRenderingTarget2D): void {
    if (!this.chart || !this.selection) return;
    const a = this.span(this.selection.from), b = this.span(this.selection.to);
    if (!a && !b) return;
    target.useMediaCoordinateSpace(({ context: ctx, mediaSize }) => {
      const l = a ? a[0] : 0, r = b ? b[1] : mediaSize.width;
      ctx.strokeStyle = this.theme.text2;
      ctx.setLineDash([4, 3]);
      ctx.lineWidth = 1;
      ctx.strokeRect(l + 0.5, 0.5, r - l - 1, mediaSize.height - 1);
      ctx.setLineDash([]);
    });
  }
}
