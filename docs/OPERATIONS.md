# Operating TradeMind V6

## Current readiness

Use the offline replay and paper modes first. Broker tests substitute local fixtures for network replies. Before risking funds, independently verify real market data, session hours, account eligibility, order fields, fees and failure behaviour. A successful test run, an API acknowledgement and a favourable historical return each answer a different question. None establishes a future trading edge.

## Choose the execution workflow

**Interactive Codex orders.** Upstox documents a local integration for Codex. A supported local installation needs Node.js with npx, Python, the Upstox SDK, an eligible brokerage account, trading credentials and a registered static egress IP for order requests. The documented integration previews orders and asks for confirmation on placement, modification and cancellation. Its daily token variable is `UPSTOX_ACCESS_TOKEN`. Keep it separate from the bot. Installing it is optional and does not connect a cloud chat automatically.

```bash
python -m pip install -r requirements-intraday.txt
npx skills add upstox/upstox-skills --skill upstox
```

Review third-party code before installing it. See [Upstox's official Codex instructions](https://upstox.com/developer/api-documentation/agent-skills/).

**TradeMind supervisor.** For automated entries and exits within a session, a separate Python process runs the strategy and risk checks. You approve the account for the session in a terminal. The process can then submit orders without further prompts. It does not use Codex to decide each trade. Do not run a second bot, manual trading workflow or another account session against the same positions.

## Upgrading after the risk tests

The [risk test report](RISK_TESTS.md) describes the revised controls. The [strategy audit](STRATEGY_AUDIT.md) explains the VWAP and market boundary fixes. Version `nse-5m-v3` requires a new backtest report and new forward evidence. Do not erase old ledgers. Finish or reconcile open positions before upgrading a running system. A reported `reconciliation_required` means quantities may be out of date or a request is unresolved. Compare the last confirmed snapshot with Upstox before intervening.

## Broker and machine checklist

1. Use an active Upstox account with NSE and intraday product `I` enabled. Confirm current retail algorithmic trading eligibility, account permissions, applicable tagging and rate limits with Upstox. Verify the broker allows the planned LIMIT IOC and SL DAY orders for the chosen equities.
2. Create the appropriate Upstox developer app. Use the broker's login and authorization process. Keep app secrets, tokens and authentication factors outside the repository, shell history, command arguments, screenshots and chat.
3. For real API orders, register the host's public static egress IP in Upstox My Apps. Recheck the egress IP and token after routing changes. TradeMind relies on the broker to enforce the registered IP.
4. Use a dedicated account and a single trusted checkout on a supervised, awake macOS or Linux host. Use reliable connectivity, synchronized time, a healthy encrypted local disk, protected backups and immediate access to the broker app. File locks protect one local journal only. Another checkout or machine has a separate lock.
5. Review [NSE rules](https://www.nseindia.com/static/trade/platform-services-non-neat-decision-support-tools-algorithm-trading), [Upstox static IP and registration guidance](https://upstox.com/developer/api-documentation/announcements/algo-trading-circular/) and [current API rate limits](https://upstox.com/developer/api-documentation/rate-limiting/). The bot has its own conservative request limits. It cannot detect traffic from other clients.

## Credentials

V6 reads environment variables from the process that starts it. `.env.example` documents names only. Inject the minimum credentials for that command from a local secret manager. Never give the research process a live token. Revoke a credential immediately if exposed.

| Name | Purpose |
| --- | --- |
| `UPSTOX_ANALYTICS_TOKEN` | Historical data and real-time paper mode. Use a [read-only Analytics Token](https://upstox.com/developer/api-documentation/analytics-token/) |
| `UPSTOX_SANDBOX_ACCESS_TOKEN` | Optional isolated [sandbox](https://upstox.com/developer/api-documentation/sandbox/) smoke test |
| `TM_ACCOUNT` | Expected Upstox user ID, checked against the live profile and saved ledger |
| `TM_LIVE_TOKEN` | Fresh trading access token for the approved session. [Upstox documents expiry at 03:30 IST](https://upstox.com/developer/api-documentation/get-token/). The bot never automates login or OTP entry |
| `TM_ALGO_NAME` | The configured `X-Algo-Name` value if required by the broker for your app |

## Data and strategy evaluation

- Use a watchlist chosen before testing. The CSV columns are `key,sector,tick_paise`. Use the current [Upstox MIS instrument list](https://upstox.com/developer/api-documentation/instruments/). V6 checks segment, EQ instrument type, unit lot and tick before enabling live entries. Sector labels are operator supplied. A tick change requires a new evaluation.
- Candle input uses `start,key,open,high,low,close,volume`. The timestamp is the bar start with a timezone offset, for example `2026-11-02T09:15:00+05:30`. Prices are rupees, volume is units. A replay needs the benchmark `NSE_INDEX|Nifty 50` and all watchlist instruments for every five-minute start from 09:15 through 15:00 IST. Duplicate rows or incomplete sessions abort the replay. Check entirely absent dates against the exchange calendar. Special sessions, weekends and corporate actions need separate review.
- Decisions use a common prefix of completed candles. Simulated entries use the next bar open with a one-tick spread allowance on each side and a price tolerance. Replay handles a stop before a target if both fall inside the same bar. An opening gap can pass the stop limit. Actual queue priority, intrabar tick order, partial fills, market impact, limit circuits and real costs remain uncertain.
- Review the `daily`, `exploratory`, `forward`, `forward_by_setup` and `model` fields in the report. Compare trade count, expectancy, maximum drawdown, profit factor, setup concentration and sensitivity to larger fees and worse prices. Reconcile the 16 basis point per-side estimate against broker contract notes. Account balances and tax statements remain authoritative.
- Freeze a report after reviewing it. The engine screens for a matching strategy version, watchlist and starting capital, a last session 1 to 90 days old, at least 60 sessions and 30 forward trades, positive forward net, drawdown below 6% and no replay drawdown lock. Each selected setup needs 20 active observation days, a positive screening score, at least 10 forward trades and positive forward net.
- The last 20 recorded paper sessions must use the same report and allocation, each with at least 55 timely scans with fresh quotes across the watchlist. They must finish flat without a halt, cover at least 20 filled trades together and show positive net overall and for every selected setup. Incomplete recorded sessions interrupt the sample. Days on which no process ever ran are invisible. Run throughout the normal session and reconcile the dates yourself.
- The evidence thresholds are engineering safeguards. The model learns from prior sessions and remains subject to selection bias. Reserve additional unseen dates before changing any rule. Local files are trusted operator inputs. The report digest detects changes across runs, but does not authenticate historical data or prevent deliberate tampering. Never use synthetic, edited or selectively sampled history to approve a real deployment.

## Supervision and recovery

The commands below assume a verified watchlist and a separately reviewed report in the ignored `local/` directory. The ₹3,000 amount is an example. Use a single consistent initial allocation. The commands that contain `live` require extra care.

```bash
# Qualifying forward paper session
python -m intraday paper --universe local/universe.csv --capital 3000 --report local/report.json
python -m intraday status --mode paper

# Optional simulated order with the separate sandbox credential
python -m intraday sandbox
```

The sandbox command uses the official SDK sandbox host and one fixed illustrative IOC limit request. It checks acknowledgement only. Test rejection handling, partial fills and cancellation races independently. The sandbox does not establish live liquidity or broker readiness.

**Real-money path.** After account and broker verification and successful evidence checks, initialize a live ledger once. Never use initialization to bypass a risk lock. The live command prompts for the exact account and date on each startup. Starting it can result in financial loss.

```bash
python -m intraday init-live --capital 3000
python -m intraday live --universe local/universe.csv --capital 3000 --report local/report.json
```

A single order loop polls the normal NSE session, reconciles orders and positions, handles exits and only then considers new entries. It sleeps five seconds between iterations. Bar downloads run in a background worker. Network latency adds to that interval. The real-time feed uses the [V3 authorization URL](https://upstox.com/developer/api-documentation/get-market-data-feed-authorize-v3/), verifies TLS and decodes the SDK protobuf schema. Stale prices can halt the session. Monitor stdout and stderr directly. No external alarm delivery or process watchdog is provided.

### Order lifecycle

- Store a unique intent in SQLite before submitting a [V3 order](https://upstox.com/developer/api-documentation/v3/place-order/). Treat the returned ID as an acknowledgement. Match [broker order rows](https://upstox.com/developer/api-documentation/get-order-book/) and independently check [net positions](https://upstox.com/developer/api-documentation/get-positions/). Only cumulative fills change cash or exposure.
- Protect confirmed long units with a DAY stop-limit sell. The entry and protective order are separate requests. An outage between them can leave a position unprotected. Local targets are twice the planned price risk before costs. The 45-minute and cutoff exits also require a running process.
- Before another type of exit, request cancellation of the active stop, wait for terminal confirmation and recompute remaining units. A fill during cancellation reduces or eliminates the new sell. IOC exits may leave units behind. A confirmed incomplete exit triggers a halt, an attempt to re-protect the residual and at most one more exit attempt. Ambiguous submissions are never blindly resent.
- A missing order, foreign activity, ledger mismatch, unavailable broker or unconfirmed cancellation can block automated exits. A day change with unresolved exposure blocks normal startup. Keep the app open and intervene promptly.

### Incident recovery

1. Run `python -m intraday halt` in the same checkout. Ctrl+C and SIGTERM request the same persistent halt while supervising a session. This asks the bot to block entries and attempt exits. It is neither an exchange kill switch nor evidence of a fill.
2. Inspect Upstox directly. Compare broker order IDs, filled and open quantities, stop status and positions with `python -m intraday status --mode live`. That command is a saved snapshot. Never submit a second sell while a previous sell may still fill.
3. If the process is down and the same-day ledger is intact, the following recovery command skips new-entry evidence checks and keeps entries locked. It still requires the correct account, current session, original universe, valid token, a fresh quote and confirmation. If anything differs or the session expires, resolve exposure through Upstox or broker support. Do not wait for the bot.

```bash
python -m intraday live --exit-only --universe local/universe.csv --capital 3000
```

4. Confirm both flat positions and zero working orders at the broker. Preserve the local database and event history for review. After correcting the cause, remove only the `.runtime/HALT` file manually when it is safe to resume on a later day. Removing it cannot clear an existing journal halt. A drawdown lock requires independent review. There is no automatic override.
5. If the database is corrupt, missing or disagrees with the broker, stop the process, preserve all files and reconcile manually. Never delete a journal to make startup succeed. The paper and live databases contain account and trade information. Keep them private.
