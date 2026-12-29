# TradeMind V6

TradeMind scans NSE cash equities for long intraday setups. The **broad scanner** rebuilds its list from dated equity records, evaluates 1, 5 and 21 session moves, and measures both market participation and news. It ranks signals with a rolling supervised model. The separate V6 order pilot retains its reviewed list, cash and loss limits.

**Start with the [NSE scanner and 100-session evaluation](docs/NSE_SCAN.md).** The four `nse-*` commands cover preparation, historical replay, archived scans and a read-only market watch. None can send orders or issue a live approval. [Machine-readable comparison](docs/nse_100.json).

**Status · Research and paper testing.** The order adapter can move real money when explicitly armed. Tests use artificial prices and mocked broker responses. No verified broker session, live performance or profitable strategy is claimed. The default commands do not trade. Never send a key, token, PIN or OTP in chat or commit it to Git.

**Earlier watchlist replay** — The [63-session setup audit](docs/STRATEGY_AUDIT.md) found a ₹61.76 net loss in the ₹3,000 exploratory simulation. The normal selector approved zero trades. The separate ML experiment found no actionable advantage. Live entry remains unqualified.

Read the [risk test report](docs/RISK_TESTS.md) for the failure cases, reproducible stress checks and a simulated gap that exceeded the daily loss trigger.

## Run the offline example

Use Python 3.11 or 3.12 on macOS or Linux with time zone data. The demo and core tests use the standard library. They do not need a broker account.

```bash
python -m venv .venv
source .venv/bin/activate
python -m unittest discover -s tests -v
python -m intraday demo
```

The deliberately favourable fixture produces two exploratory trades and **zero forward trades**. The model has no prior sessions. This is a regression test. To inspect the CSV and repeat the calculation with the CLI, use fresh output paths.

```bash
mkdir -p local
python -m intraday demo --out local/demo.csv
python -m intraday backtest --universe examples/synthetic.csv \
  --candles local/demo.csv --capital 3000 --report local/demo-report.json
```

For SDK contract tests and the real-time feed, install the optional packages and repeat the tests. The legacy daily backtest test additionally needs pandas and NumPy. Tests skip optional dependencies when absent.

```bash
python -m pip install -r requirements-intraday.txt
python -m unittest discover -s tests -v
```

## How the reviewed watchlist pilot chooses a trade

| Decision | Inputs and behaviour |
| --- | --- |
| Where to look | A reviewed watchlist of 3 to 20 NSE equities, with a sector and tick size for each. No options, futures, short selling, averaging down or planned overnight exposure. |
| When to trade | Compare Nifty 50 with its opening price and measure the proportion of watchlist stocks that are up. A rising index and broad participation allow trend setups. A quiet index and mixed breadth allow a range setup. Weak, volatile or incomplete conditions produce no entry. |
| Which setup | Test an opening range breakout, a four-bar momentum breakout or a move back above volume-weighted average price (VWAP). Apply turnover, relative volume, price range, relative strength and sector checks as appropriate. |
| Which stock | Rank candidates by the setup's prior net results, then by strength. The watchlist is a sample of market breadth. A single-stock sector has no independent peer evidence. |
| How much | An independent risk module sets a limit price, stop, quantity and target. It can reject the entire list. The score is neither a win probability nor an instruction to buy. |
| When to exit | A broker-side stop-limit order protects confirmed units. Target, time limit, risk halt and cutoff exits run locally and require confirmed order and position state. |

The watchlist pilot uses statistical screening. The separate broad scanner uses the gradient boosting model described above. For each setup, the exploratory replay calculates the average net return on each day it traded. Each new day uses earlier days only. A setup needs at least 20 active days and a positive mean after subtracting two estimated standard errors. This is a screening rule. Serial correlation, repeated experiments and selection bias can make the score overconfident. The model stays fixed during paper and live sessions. No language model, sentiment service or external AI request is in the order loop.

## Default risk limits

These are conservative engineering choices for the pilot. They are configurable in code and have no guarantee of containing actual losses.

| Control | Default |
| --- | --- |
| Planned risk | 0.5% of session starting cash per trade, including modeled fees and the planned stop-limit price |
| Daily stop | 1.5% of starting cash, including open positions marked at the bid and estimated exit fees |
| Drawdown lock | 6% from the highest observed equity, across days and restarts. No automatic reset |
| Exposure | At most two open positions, one per sector, up to 40% of session cash per stock. No reliance on leverage or pledged collateral |
| Frequency | Up to four entry attempts a day, once per symbol, one decision per completed bar |
| Market quality | Reject quotes over 10 seconds old, future ticks, spread over 15 basis points, insufficient visible depth or price drift over 30 basis points |
| Hours in India | First decision at 09:35, no new entry from 14:40, exit after 45 minutes or from 15:00, supervision ends by 15:10. Only a normal NSE session is eligible |
| Fees and fills | 16 basis points per executed side, 5 basis points of price tolerance for entry and local exit limits, a further 20 basis points below the stop trigger for the stop limit, rounded to ticks |

With a ₹3,000 allocation the initial planned risk is ₹15 per trade, the daily halt is ₹45 and the initial drawdown threshold is ₹180. The per-stock cap is ₹1,200 including modeled entry charges. Some stocks cannot fit even one share. **A stop-limit can remain unfilled.** A gap, a locked circuit, broker outage or process failure can lead to larger losses or an unintended overnight position.

## Test the reviewed watchlist with Upstox data

Read the [operations guide](docs/OPERATIONS.md) before connecting anything. Use an Upstox Analytics Token in the local process environment for data. The sample [watchlist](examples/universe.csv) illustrates the format. Verify current trading eligibility, tick sizes in paise and sector labels before use. No stock recommendation is implied. Replace the dates with completed sessions.

```bash
mkdir -p local
python -m intraday download --universe examples/universe.csv \
  --start 2026-01-01 --end 2026-11-30 --out local/history.csv
python -m intraday backtest --universe examples/universe.csv \
  --candles local/history.csv --capital 3000 --report local/report.json
python -m intraday paper --universe examples/universe.csv --capital 3000
```

The last command runs an exploratory simulation on real-time quotes. To collect qualifying forward evidence, start a fresh trading day with the same allocation and add `--report local/report.json`. An insufficient report blocks that run. A paper order changes only the local paper ledger. The sandbox is a separate optional API smoke test.

| Command | What it can change |
| --- | --- |
| `nse-prepare`, `nse-backtest`, `nse-scan`, `nse-watch` | Local data, reports and scan output only. `nse-watch` reads Upstox market data and records timestamped news |
| `demo`, `backtest`, `download` | Local files and research output |
| `paper` | Separate simulated ledger in `.runtime/paper.sqlite` |
| `sandbox` | A single sample order at the SDK sandbox endpoint using its own token |
| `status --mode paper` or `status --mode live` | Reads a saved snapshot. Verify exposure independently at the broker |
| `init-live` | Creates the initial local ledger once. Cannot submit an order |
| `live` | Can submit real orders after evidence checks, account checks and an interactive approval for that day |
| `live --exit-only` | Blocks new entries and tries to resolve already tracked positions. Requires local approval |
| `halt` | Writes a persistent local stop request. A running supervisor must act on it |

**Emergency** — Run `python -m intraday halt` from the same checkout. Check open orders, filled quantities and positions in Upstox immediately. A file on disk cannot flatten a disconnected account. Follow [incident recovery](docs/OPERATIONS.md#incident-recovery).

## What changed from earlier versions

- `main.py` defaults to a read-only daily scan. The historical Kite live adapters in the root, V4 and V5 trees are disabled even when the environment says live. The old CSV executor now routes to paper mode only.
- `run_v5.py` remains a separate research comparison. Its logs and AI scores have no role in approving V6 entries. The legacy daily backtest now returns principal on both exits and tracks equity drawdown. Its gross bar-close results are unsuitable for the V6 evidence checks.
- Existing Procfile and Render settings still launch the legacy scanner. The current V6 process requires an interactive operator and persistent local storage. Nothing in this change deploys a live worker.

## Code and tests

| Area | Files |
| --- | --- |
| Market-wide scanning | [Signals](intraday/broad/signals.py), [news](intraday/broad/news.py), [ranking](intraday/broad/model.py), [simulation](intraday/broad/audit.py), [tests](tests/test_broad.py) |
| Input validation and signals | [market.py](intraday/market.py), [strategy.py](intraday/strategy.py) |
| Sizing and cash accounting | [limits.py](intraday/limits.py), [book.py](intraday/book.py) |
| Orders and recovery | [engine.py](intraday/engine.py), [upstox.py](intraday/upstox.py) |
| Historical evaluation and session supervision | [research.py](intraday/research.py), [runner.py](intraday/runner.py), [CLI](intraday/__main__.py) |
| Regression coverage | [Orders and risk](tests/test_engine.py), [research](tests/test_research.py), [full paper session](tests/test_session.py), [Upstox contracts](tests/test_upstox.py), [legacy behaviour](tests/test_legacy.py) |

See the [operations guide](docs/OPERATIONS.md) for validation thresholds, credentials, broker requirements, failure modes and the difference between Codex-assisted orders and the Python supervisor.
