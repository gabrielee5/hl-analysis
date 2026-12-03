# HL Flow — why is price moving?

A local dashboard for Hyperliquid perps. For every move it shows whether the
volume came from **new positions opening**, **positions closing**, **forced
liquidations** or **triggered stop-losses**, and plots these events on the price
chart. The goal: tell a squeeze or cascade (mechanical) from a move with
foundations (new positioning).

Hyperliquid only. Status: milestones 1–4 of 5 done; see [Future work](#future-work).

## Quick start

Needs Python 3.12 with [uv](https://docs.astral.sh/uv/) and Node 20+.

```sh
uv sync
(cd web && npm install)
make build   # build the UI once
make api     # live backend + UI on http://127.0.0.1:8000
```

Other commands:

| Command | What it does |
|---|---|
| `make dev` | backend on :8000 + hot-reloading UI on http://localhost:5173 |
| `make replay` | offline replay of the bundled recording, UI on :5174 |
| `make record` | live + save raw payloads to `fixtures/rec_<utc>/` (~1 GB/day) |
| `make test` | Python tests + TypeScript type-check |

Settings live in `config.yaml`; secrets (a provider API key, later) in `.env`
(see `.env.example`).

## Data sources and coverage

| Source | Status | Coverage |
|---|---|---|
| **Public** (default, no key) | built | **partial**: public trades carry no open/close/liquidation info. Trades ≥ $25k are classified one by one via `userFillsByTime` + `orderStatus`, within the 1200 weight/min IP limit. Smaller trades show as "Unclassified". |
| Provider (Alchemy / QuickNode / …) | not built | full: market-wide fills with `dir` and `liquidation` |
| Self-hosted node | not built | full, plus resting trigger orders |

Other caveats: there is no public open-interest history, so OI starts when the
backend starts; public trade gaps (reconnects) cannot be backfilled.
`docs/API_NOTES.md` has the verified API details and the provider comparison.

## How to read the dashboard

- **Price pane.** Circles are liquidations (area ∝ notional; red = long
  liquidated, green = short liquidated, chevron = direction; dashed ring =
  backstop by HLP). Triangles are triggered stops (▼ on a long, ▲ on a short),
  diamonds take-profits, arrows large aggressive opens.
- **Flow pane.** Taker volume per bar, buys above zero and sells below, stacked
  opens → closes → take-profits → stops → liquidations → unclassified. Large
  stop and liquidation segments in the move's direction mean a mechanical move.
- **Regime shading.** Each bar is labelled `SHORT_SQUEEZE`, `LONG_CASCADE`,
  `STOP_RUN`, `NEW_LONGS`, `NEW_SHORTS`, `MIXED` or `QUIET`, stored with the
  numbers behind it. Labelled bars are shaded; fainter shading means low
  confidence (little volume classified). Thresholds are in `config.yaml`.
- **Lower panes** (toggle in the header): open interest, ΔOI per bar, funding
  (8h-equivalent) with the mark premium, and CVD. Organic CVD leaves out
  liquidations and stops; when it diverges from total CVD, forced flow is
  driving the move.
- **Why did price move?** Click a bar (shift-click a second one for a range)
  or use 15m/1h/4h. The box shows the label, the share of aggressive volume by
  type, ΔOI and the rule checks behind the label.
- **Event tape.** Classified events, filterable by type and size. Click a row
  to explain its bar; the address links to the Hyperliquid explorer.

## Layout

```
src/hlflow/      backend: classifier, sources, storage (DuckDB), aggregation, regime rules, API
web/             frontend: Vite + TypeScript + lightweight-charts
docs/API_NOTES.md  verified Hyperliquid API behaviour, with real payloads
fixtures/        recorded payloads for tests and offline replay
tests/           classifier, aggregator, regime, storage and replay tests
```

## Future work

- **Resting-stop heatmap** (milestone 5): where untriggered stop and
  take-profit orders sit. Needs a market-wide feed of resting trigger orders,
  which the public API does not provide. Options: QuickNode
  (`StreamTpslUpdates`, paid) or a self-hosted node (`node_order_statuses`).
- **Provider and node sources** for full coverage (every fill classified).
- Polish and a fuller README.
