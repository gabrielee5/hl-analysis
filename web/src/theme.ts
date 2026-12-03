// Colours by role. Flow categories validated with the dataviz palette script
// (adjacent stack order opens→closes→TP→stops→liqs passes CVD + normal-vision
// floors in both modes). Liquidation markers use red/green per the spec; that
// pair fails CVD in dark mode, so direction is also drawn as a chevron glyph.

export type ThemeName = "dark" | "light";

export interface Theme {
  surface: string;
  surface2: string;
  grid: string;
  text: string;
  text2: string;
  border: string;
  candleUp: string;
  candleDown: string;
  open: string; // new positions
  close: string; // voluntary closes
  tp: string; // take-profits
  stop: string; // triggered stops
  liq: string; // liquidations (flow pane)
  unclassified: string;
  liqLong: string; // long liquidated (forced sell)
  liqShort: string; // short liquidated (forced buy)
}

export const THEMES: Record<ThemeName, Theme> = {
  dark: {
    surface: "#191919", surface2: "#222222", grid: "#2a2a2a", text: "#efefef", text2: "#9c9c9c", border: "#333333",
    candleUp: "#9c9c9c", candleDown: "#5c5c5c",
    open: "#338ced", close: "#00a888", tp: "#d28e05", stop: "#9887ef", liq: "#eb6263", unclassified: "#4a4a4a",
    liqLong: "#eb6263", liqShort: "#0aac23",
  },
  light: {
    surface: "#ffffff", surface2: "#f6f6f6", grid: "#eeeeee", text: "#191919", text2: "#666666", border: "#dddddd",
    candleUp: "#8a8a8a", candleDown: "#3d3d3d",
    open: "#257de0", close: "#00b894", tp: "#f2a600", stop: "#6a4ce2", liq: "#ec4647", unclassified: "#cfcfcf",
    liqLong: "#ec4647", liqShort: "#008a17",
  },
};

export function applyCssVars(t: Theme): void {
  const s = document.documentElement.style;
  for (const [k, v] of Object.entries(t)) s.setProperty(`--${k}`, v);
}

const usdFmt = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });
export const fmtUsd = (x: number | null | undefined): string => (x == null ? "–" : `${x < 0 ? "−" : ""}$${usdFmt.format(Math.abs(x))}`);
export const fmtPct = (x: number | null | undefined, digits = 2): string =>
  x == null ? "–" : `${x >= 0 ? "+" : "−"}${Math.abs(x * 100).toFixed(digits)}%`;
export function fmtPx(x: number | null | undefined): string {
  if (x == null) return "–";
  const d = x >= 1000 ? 1 : x >= 10 ? 2 : x >= 1 ? 3 : 5;
  return x.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
}
export const shortAddr = (a: string | null | undefined): string => (a ? `${a.slice(0, 6)}…${a.slice(-4)}` : "–");
export const fmtTime = (ms: number): string => new Date(ms).toISOString().slice(11, 19) + " UTC";
