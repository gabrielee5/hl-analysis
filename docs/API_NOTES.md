# Hyperliquid API notes

Checked on 2026-12-03 against the live mainnet API and the current docs.
Every payload below comes from a real response in `fixtures/`. Where the spec,
the docs and the live API disagree, the live API wins. Each such case is marked
**DIFF**.

Recording tool: `uv run python -m hlflow.tools.record_fixtures --seconds 180`.
It writes `fixtures/ws/public_*.jsonl` and `fixtures/info/*.json`, then checks the
rules below against real fills. Results: `fixtures/info/verification.json`.

The repo keeps only small fixtures. The full per-account dumps quoted below
(`userFills_hlp_*.json`, `userFills_*liquidated_user.json`, `*_takers.json`, about
15 MB) are not committed; the exact fills used by the tests are in
`tests/fixtures/classifier_cases.json`, and `fixtures/info/*_replay.json` holds the
fills and orders needed to replay the bundled recording.

---

## 1. Public WS `trades`

Endpoint `wss://api.hyperliquid.xyz/ws`, subscription `{"type":"trades","coin":"BTC"}`.
One message can hold many trades (up to 69 in our sample).

```json
{"coin":"BTC","side":"B","px":"52109.0","sz":"0.00237","time":1796304326082,
 "hash":"0x2645…362e","tid":701980027364481,
 "users":["0xd028fb85…ee32","0xf5d81a13…ad53"]}
```

- `users` = `[buyer, seller]`.
- `side` is the taker side. The taker is `users[0]` when `side == "B"` and
  `users[1]` when `side == "A"`. **Confirmed:** we looked up both users' own fills
  for the 11 largest trades. The taker fill had `crossed=true` and the maker
  fill had `crossed=false` in 11 of 11 cases (`fixtures/info/taker_checks.json`).
- `tid` is a 50-bit hash of (buyer_oid, seller_oid). Both sides share it. The docs
  suggest `(time, coin, tid)` for a globally unique key. We dedup on
  `(coin, tid, address)`, which is one row per side.
- No `dir`, `startPosition`, `closedPnl` or `liquidation`. You cannot tell an
  open from a close or a liquidation from this feed alone.
- An HLP liquidator account (see §3) in `users` is **not** proof of a
  liquidation: that account mostly unwinds absorbed positions with ordinary
  `Close Long/Short` fills (1992 of its last 2000). PublicSource uses it only to
  put the trade at the front of the enrichment queue.

## 2. Fills (`userFills`, `userFillsByTime`, WS `userFills`, provider fills, node files)

All sources use the same fill object. Provider and node feeds wrap it as
`[address, fill]`.

```json
{"coin":"BTC","px":"51735.0","sz":"6.7857","side":"A","time":1796303163728,
 "startPosition":"6.7857","dir":"Close Long","closedPnl":"-401.71344",
 "hash":"0x52a2…d643","oid":623290435022,"crossed":true,"fee":"333.505279",
 "builderFee":"175.529094","tid":144047991597694,"feeToken":"USDC","twapId":null}
```

- `startPosition` is signed (long > 0, short < 0), before this fill.
- `crossed: true` means this side was the taker. **Except backstop
  liquidations** (§3).
- `closedPnl` is realised PnL of this fill. It is 0 for opens.
- `builderFee` is optional and is included in `fee`. `twapId` is present (null
  if not a TWAP slice). **DIFF:** the docs place `twapId` only on the TWAP
  wrapper type, but live fills carry it on every fill.

### `dir` values seen live

| `dir` | Meaning | Seen where |
|---|---|---|
| `Open Long`, `Open Short` | position grows | everywhere |
| `Close Long`, `Close Short` | position shrinks (partial or full) | everywhere |
| `Long > Short`, `Short > Long` | flip: one fill closes and reopens | takers |
| `Liquidated Isolated Long/Short`, `Liquidated Cross Long/Short` | backstop liquidation, **both** sides | HLP liquidator + liquidated user |
| `Net Child Vaults` | vault-internal netting | HLP child account |
| `Buy`, `Sell` | spot fill | takers (spot) |
| ADL | not observed; see §4 | — |

**DIFF:** the spec lists only Open/Close/flip. The `Liquidated …` and
`Net Child Vaults` values are new. A market liquidation keeps a normal
`Close Long`/`Close Short` dir (§3).

### Pagination and limits

- `userFills`: at most 2000 most recent fills.
- `userFillsByTime`: the endpoint section says 2000 per response and only the
  10 000 most recent fills; the pagination section says 500. **Docs conflict.**
  Our client pages by the last timestamp, so either limit works.
- `aggregateByTime: true` merges partial fills of one crossing order. We do
  **not** use it: we need one row per `tid`.

## 3. Liquidations — what the fills actually show

Verified with HLP child accounts (HLP vault
`0xdfc24b07…f303` → `vaultDetails.relationship.data.childAddresses`):

| Child | Role (inferred from fills) |
|---|---|
| `0xb0a55f13d22f66e6d495ac98113841b2326e9540` | backstop liquidator (172 `backstop` liq fills in its last 2000) |
| `0x2ed5c448…`, `0x2e3d94f0…`, `0x5e177e5e…` | also show a few backstop fills |
| `0x010461c1…`, `0x31ca8395…` | market making; show `market` liq fills as counterparty |

**Backstop** (`fixtures/info/userFills_hlp_liquidator.json`, `…_liquidated_user.json`):

```json
// HLP side
{"side":"B","startPosition":"101.94475","dir":"Liquidated Isolated Long","crossed":true,
 "oid":623035201341,"tid":688073633792733,"closedPnl":"0.0",
 "liquidation":{"liquidatedUser":"0xf57693e0…d944","markPx":"53609.7","method":"backstop"}}
// liquidated user side
{"side":"A","startPosition":"0.00174","dir":"Liquidated Isolated Long","crossed":false,
 "oid":623035201341,"tid":688073633792733,"closedPnl":"-4.807272",
 "liquidation":{"liquidatedUser":"0xf57693e0…d944","markPx":"53609.7","method":"backstop"}}
```

- **Both** sides carry the `liquidation` object and the same `dir`.
- **Both** sides share the same `oid`. So `oid` alone is not a unique order key;
  join on `(address, oid)`.
- **DIFF:** the liquidated user has `crossed=false`; HLP has `crossed=true`. For
  flow analysis the liquidated user is the forced side, not HLP.
- HLP's `dir` says "Liquidated … Long" while HLP is **buying** into its own long.
  Use `startPosition` and `side`, not `dir`, to get HLP's position change.

**Market** (`fixtures/info/userFills_hlp_mm.json`, `…_market_liquidated_user.json`):

```json
// liquidated user
{"side":"A","startPosition":"1.4","dir":"Close Long","crossed":true,"closedPnl":"0.002478",
 "liquidation":{"liquidatedUser":"0x405be803…002b","markPx":"0.07175","method":"market"}}
// resting counterparty (HLP market maker)
{"side":"B","startPosition":"17191.0","dir":"Open Long","crossed":false,
 "liquidation":{"liquidatedUser":"0x405be803…002b","markPx":"0.07175","method":"market"}}
```

- The counterparty fill **also** carries `liquidation`. Rule: a row is a
  liquidation only when `address == liquidation.liquidatedUser`.
- A cross-margin liquidation closes several positions in one tx (one `hash`).
  We saw 16 `Close Long` + 1 `Close Short` fills in one liquidation.

Account-level liquidation events also exist: WS `userEvents` →
`{"liquidation": {lid, liquidator, liquidated_user, liquidated_ntl_pos,
liquidated_account_value}}`, and the node `misc_events` file. Both are per user.

## 4. ADL (auto-deleveraging)

Not observed in our samples. The official docs do not describe the ADL fill
shape. The NautilusTrader client defines an `AutoDeleveraging` fill direction
("auto-deleveraging counterparty fill"), but it does not show the raw string.
**Our rule:** any `dir` containing "deleverag" (case-insensitive) becomes
`event_type = ADL`. The classifier logs unknown `dir` values, so we will see the
real string when the next ADL event happens. Treat ADL coverage as unconfirmed.

## 5. Orders: `historicalOrders`, `orderStatus`, trigger orders

`historicalOrders` returns up to 2000 rows `{order, status, statusTimestamp}`.
**One oid can appear more than once** (for example an `open` row and a `filled`
row).

Trigger order while resting (`historicalOrders`, status `open`):
```json
{"coin":"BTC","side":"A","limitPx":"46614.0","sz":"0.0","oid":623290435022,
 "triggerCondition":"Price below 51794","isTrigger":true,"triggerPx":"51794.0",
 "isPositionTpsl":true,"reduceOnly":true,"orderType":"Stop Market","origSz":"0.0","tif":null}
```

Same order after it fired and filled (`orderStatus`, weight 2):
```json
{"status":"order","order":{"order":{"oid":623290435022,"triggerCondition":"Triggered",
 "isTrigger":false,"triggerPx":"0.0","isPositionTpsl":true,"reduceOnly":true,
 "orderType":"Stop Market","origSz":"10.42739","tif":"Gtc"},"status":"filled",
 "statusTimestamp":1796303163728}}
```

- **The fill's `oid` equals the trigger order's `oid`.** We joined 738 fills to
  trigger orders this way. Triggered fills were takers (`crossed=true`).
- **DIFF:** after triggering, `isTrigger` becomes `false`, `triggerPx` becomes
  `"0.0"` and `triggerCondition` becomes `"Triggered"`. Only `orderType` still
  says it was a stop. The join must key on `orderType`, not `isTrigger`. The
  original trigger price is only in the earlier `open` row of `historicalOrders`.
- `orderType` values seen: `Market`, `Limit`, `Stop Market`, `Take Profit Market`,
  `Trailing Stop Market`. The docs list no full enum; we also accept
  `Stop Limit` and `Take Profit Limit`.
- `triggerCondition` shapes: `N/A`, `Price below <px>`, `Price above <px>`,
  `Triggered`, `Activation immediate, retracement <px>, best <px>` (trailing).
- Status values seen: `open, filled, canceled, triggered, reduceOnlyCanceled,
  iocCancelRejected, badAloPxRejected, perpMarginRejected, marginCanceled,
  minTradeNtlRejected, siblingFilledCanceled`. The full documented list also has
  `rejected, vaultWithdrawalCanceled, openInterestCapCanceled, selfTradeCanceled,
  delistedCanceled, liquidatedCanceled, scheduledCancel` and more `…Rejected`
  values. `triggered` rows are rare and mostly old.
- `orderStatus` on an unknown oid returns `{"status":"unknownOid"}`.
- WS `orderUpdates` (per user) has no trigger fields.

## 6. Market context

`activeAssetCtx` (WS, about 1 message per second per coin):
```json
{"coin":"BTC","ctx":{"funding":"0.0000125","openInterest":"43113.09936","prevDayPx":"59897.0",
 "dayNtlVlm":"9835984276.92","premium":"-0.0002896877","oraclePx":"52125.1","markPx":"52110.0",
 "midPx":"52109.5","impactPxs":["52109.0","52110.0"],"dayBaseVlm":"176971.24846"}}
```
- `openInterest` is in **coin units**. OI in USD = `openInterest × markPx`.
- `premium` and `impactPxs` are present but missing from the docs' type.
- **No public OI history endpoint.** OI series start when we start recording.
  Funding history: `fundingHistory` (weight 20 + 1 per 20 items).

`candle` (WS) and `candleSnapshot` (info, newest 5000 candles only):
```json
{"t":1796304300000,"T":1796304359999,"s":"ETH","i":"1m","o":"1527.5","c":"1529.1",
 "h":"1530.2","l":"1527.5","v":"502.2181","n":129}
```

`l2Book` (WS, max 20 levels per side; `nSigFigs` 2–5 aggregates):
```json
{"coin":"BTC","time":1796304327263,"levels":[[{"px":"52103.0","sz":"0.01694","n":1}],
 [{"px":"52110.0","sz":"20.18667","n":44}]]}
```

`metaAndAssetCtxs` returns main-dex perps only (235 assets). HIP-3 dexes need
a `dex` parameter; their coins look like `xyz:XYZ100`. Spot coins look like
`@107`.

## 7. Rate limits (docs)

- REST: 1200 weight per minute per IP.
- Info weight 2: `l2Book`, `allMids`, `clearinghouseState`, `orderStatus`,
  `spotClearinghouseState`, `exchangeStatus`. `userRole` 60. Everything else 20.
- Extra +1 per 20 items returned: `userFills`, `userFillsByTime`,
  `historicalOrders`, `recentTrades`, `fundingHistory`, … and +1 per 60 items for
  `candleSnapshot`.
- WS: max 10 connections, 30 new connections/min, 1000 subscriptions,
  10 unique users across user subscriptions, 2000 messages sent per minute.
- `src/hlflow/ratelimit.py` implements one shared weight bucket (80% of
  1200/min by default).

**Consequence for PublicSource enrichment.** A full `userFills` +
`historicalOrders` pair costs about 240 weight, so about 4 takers per minute.
A cheap path costs about 22 weight per trade: `userFillsByTime` over a ±1 ms
window (20) + `orderStatus` for the fill oid (2). That allows about 40 enriched
trades per minute. This is why PublicSource only enriches trades above a
notional threshold, and why its coverage is partial.

## 8. Market-wide providers

None of these was tested with a key. Facts come from their docs (2026-12-03).

| Provider | Market-wide fills with `dir` + `liquidation` | Liquidation feed | Trigger (TP/SL) stream | Auth | Cost |
|---|---|---|---|---|---|
| **Alchemy** (HyperCore, beta) | WS `allFills` (coin-filtered on Free; firehose PAYG) | WS `liquidationFills`, all markets, all plans | None (REST "trigger order snapshot" page exists, unread) | key in WS URL | Free during launch; pricing "to be published". Free: 1 conn, 2 subs, 5 coins/sub. `fromBlock` replay ~60 s |
| **QuickNode** | WS `hl_subscribe` / gRPC `StreamData` TRADES, `[user, fill]` | via filter `liquidation:["*"]` | **gRPC `StreamTpslUpdates`**: snapshot of all open trigger orders + ADD/REMOVE per block, with `trigger_px`, `order_type`, `is_position_tpsl` | token in URL | Build $49/mo minimum (no HyperCore streams on trial). 10 credits/0.1 MB; TP/SL stream 10 credits/0.0165 MB |
| **GoldRush** | WS `allFills` | WS `liquidationFills` | `l4Book` per coin carries trigger fields (resting triggers unconfirmed) | key in WS query | Credits: 1/min per stream (~43k/month), `l4Book` 3/min/coin (60 for BTC). Vibe $10/mo, Pro $250/mo |
| **Hydromancer** | WS `allFills` (per-coin; firehose add-on) | WS `liquidationFills`; REST history from 2025-07-28 | none | `?token=` | $300 / $1200 / $2500 per month. Free daily Parquet archive on S3 (requester pays) |
| **Allium** | Kafka `fills`, historical tables | alpha REST (no user/method), historical tables | `orders` Kafka topic (schema unread) | `X-API-KEY` | Not published |
| **Dwellir** | could not read docs | — | — | — | — |

- Only **QuickNode** documents a market-wide resting-trigger-order stream. The
  resting-stop heatmap (milestone 5) needs it, or a self-hosted node.
- **DIFF/unknown:** QuickNode's TP/SL stream has only ADD and REMOVE. Whether a
  trigger firing shows as REMOVE with a reason is not documented.
- Market-wide streams are **live only** at every provider. Backfill of history
  is per user (`userFillsByTime`) or from archives (Hydromancer S3, Allium).

## 9. Self-hosted non-validator node

Flags (`hyperliquid-dex/node` README), files under `~/hl/data/`:

- `--write-fills` → `node_fills/hourly/{date}/{hour}`: lines of `[address, fill]`,
  the API fill format (incl. `liquidation`).
- `--write-order-statuses` → `node_order_statuses/hourly/{date}/{hour}`:
  `{time, user, status, order}` with the full order object (trigger fields).
- `--write-misc-events` → `misc_events/…`: ledger liquidations etc.
- `--write-raw-book-diffs` → `node_raw_book_diffs/…`.
- `--batch-by-block` → one block per line: `{local_time, block_time, block_number,
  events: [...]}`.

**DIFF:** the spec names `node_fills_by_block` and `node_order_statuses_by_block`.
The current node writes `node_fills` and `node_order_statuses`, with
`--batch-by-block` changing the line format, not the directory. Hardware: 16
cores, 128 GB RAM, 500 GB SSD, Ubuntu 24.04, about 100 GB of logs per day.
`compute-l4-snapshots` gives a full order book with trigger orders as a
starting checkpoint for the order-status stream.
