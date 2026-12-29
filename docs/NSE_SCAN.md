# Intraday NSE scanner and 100-session replay

The scanner starts with every row in the previous regular session's NSE cash EQ series. It forms a new set of candidates on each closed five-minute bar. No stock list is required. An absent quote is never replaced with a future trade. Today's closing table becomes available to the next session.

**Research only.** All four `nse-*` commands are isolated from broker orders. The new reports cannot arm the separate watchlist pilot. The existing paper, live and hosted legacy jobs have not been switched to a new strategy.

## Result for ₹3,000

From **19 March through 14 August 2026**, the normal scanner approved **0 trades** in 100 regular sessions and finished at **₹3,000.00**. Remaining in cash produced no evidence of profitability. All six isolated setups lost money after modeled costs.

The prior EQ list contained 2,370 to 2,506 names per day. On average 941 names had a full current bar, an opening reference and volume. About 510 met the historical liquidity and complete-prefix rules per scan. Across 87 signal days the scanner identified 17,659 signals in 842 distinct symbols.

There were 600 sampled news batches and 2,139 relevant headlines after removing duplicate titles and URLs each day. 1,354 matched the market and 855 matched companies, with some overlap. Severe market language paused 327 of 6,100 scans on 24 days. All market data and news were historical. No orders were sent.

### Continuous simulations

Each row starts with its own ₹3,000 account. Only the first row represents the normal strategy. The other comparisons diagnose the entry filters and ranking while retaining the cash and risk limits.

| Route | Days with fills | Trades | Wins | Fees | Net | Max drawdown |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Both filters | 0 | 0 | 0 | ₹0.00 | ₹0.00 | 0.000% |
| Setup filter alone | 0 | 0 | 0 | ₹0.00 | ₹0.00 | 0.000% |
| Positive forecast alone | 0 | 0 | 0 | ₹0.00 | ₹0.00 | 0.000% |
| ML ranking with news | 12 | 41 | 9 | ₹121.90 | −₹171.24 | 5.999% |
| ML ranking without news | 12 | 39 | 9 | ₹116.94 | −₹170.98 | 5.991% |
| Rules with news | 14 | 42 | 10 | ₹116.09 | −₹179.98 | 5.999% |
| Original 3 on new scanner | 12 | 40 | 9 | ₹116.43 | −₹179.87 | 5.996% |
| momentum | 14 | 51 | 15 | ₹133.24 | −₹177.38 | 5.999% |
| opening-breakout | 11 | 39 | 9 | ₹99.83 | −₹175.53 | 5.996% |
| prior-high | 14 | 37 | 7 | ₹113.39 | −₹170.29 | 5.995% |
| range-reversal | 21 | 49 | 11 | ₹135.28 | −₹179.99 | 6.000% |
| trend-pullback | 10 | 31 | 4 | ₹90.48 | −₹179.66 | 5.989% |
| vwap-reclaim | 13 | 36 | 7 | ₹103.60 | −₹179.90 | 5.997% |

The continuous ML diagnostic lost ₹49.34 before fees and ₹171.24 after fees. It ended at ₹2,828.76. The loss budget left little room for further orders as the drawdown approached 6%. This run recorded 33 missing opening quotes, 10 partial held bars and 5 delayed first quotes on held symbols.

### Single-day simulations and model diagnostics

The 100 separate one-day ML ranking tests each started with ₹3,000. They produced 8 profitable days, 79 losing days and 13 days without trades. Of 322 trades, 68 won. The average net was −₹14.77 per day with news and −₹14.69 without news. These tests reset the portfolio daily. They cannot be interpreted as the return of the continuous account. The approved route stayed in cash on every day.

The model fitted on 100 mornings and changed the first-ranked symbol in 1,390 of 1,813 competitive scans relative to rule ranking. Its highest prediction was −6.85 basis points net. Among 17,446 independently fillable outcomes, 3,323 were positive. Mean absolute prediction error was 51.49 bp against 51.77 bp for the historical mean. The model did not identify a profitable subset. Changing the ranking, widening the universe and adding news do not by themselves justify trading.

The offline test suite passed all 120 tests including the SDK mock contracts and a simulated 320-minute, 2,401-symbol watcher. Only simulated inputs reached order code.

The complete comparison is in [nse_100.json](nse_100.json). This is a retrospective test. The dates overlap prior strategy work, so chronological separation does not make this an untouched final validation set.

## How stocks get selected

1. Rebuild the scan universe from the prior EQ table. Measure each stock and the Nifty 50 over 1, 5 and 21 completed regular sessions. Twenty-two closing observations are needed. Daily horizon means rolling sessions. The historical Nifty reference is the last minute close.
2. Track Nifty 50 and Nifty 500 moves since 09:15. Market breadth is the fraction of covered equities above their opening price. The demand proxy is their share of five-minute turnover, estimated from close times traded volume. These measures cannot identify the actual aggressor or outstanding order demand. Compare each candidate with other stocks in its industry. Exclude its own return from peer evidence. Use the wider market if fewer than three peers are available.
3. Check history, turnover, price, volatility and position feasibility. The historical screen needs a 20-day median turnover of at least ₹5 crore, ₹10 lakh current bar turnover, a ₹30 price floor, a complete minute prefix through the signal and a one-share price within the 40% allocation. Large return jumps and gaps are filtered. Final quantity also accounts for risk and fees. An expensive share can still inform market breadth.
4. Read the latest available news sample. Use counts and signed keyword balance for the market and for the stock. Severe headline matches such as an index crash or a trading suspension pause new ideas for the relevant scope for an hour. A missing hourly file pauses that interval. A valid batch with no relevant stories contributes zero. The model also sees sector and price context.
5. Generate trend signals only in a rising market with sufficient breadth and turnover participation. Range signals need a quiet index and mixed participation. Stand aside in weak, volatile or incomplete conditions. Each stock receives at most one setup per bar. Rank only within that bar.

| Regime | Setup | Confirmation |
| --- | --- | --- |
| Trend | Opening breakout | Cross the first 15-minute high on elevated volume |
| Trend | Momentum | Break the last four highs with volume |
| Range | VWAP reclaim | Move from below the prior cumulative volume-weighted average price to above the current one |
| Trend | Prior high, added | Break yesterday's high with positive daily and weekly returns |
| Trend | Trend pullback, added | Rebound near VWAP with a positive week and month |
| Range | Range reversal, added | Reclaim yesterday's low below VWAP in a positive monthly trend |

The first three use the new market context throughout. The three-setup subset is a comparison on this wider universe. It does not recreate the older five-stock experiment.

## What changed in ML

The previous [Ridge experiment](../validation/audit.py) measured error offline. The order pilot's selector used historical setup returns. In this scanner, [a gradient boosted regressor](../intraday/broad/model.py) ranks candidates by expected net basis points after simulated costs. A basis point is 0.01 percentage point.

- First collect 22 historical sessions and then 60 candidate sessions. Each test morning refit using only the preceding 60 candidate sessions. A fit requires at least 500 valid examples and 20 active days. Without sufficient evidence the scan reports unscored signals and no approvals.
- Construct each label by replaying that signal independently through the same simulated sizing and exit logic. Discard unavailable labels. Labels can overlap in time and are dependent. Portfolio results come from a separate constrained cash book. The next morning is the first time today's labels can enter training.
- The normal route requires a positive forecast and a setup whose historical daily mean net return minus two estimated standard errors is positive over at least 20 active sessions. This rule provides no statistical guarantee. Compare it with rules only, prediction only, and ranking diagnostics. A ranking can change without a single positive expected return.
- Replay uses the following bar's opening quote with a one-tick spread on either side, the existing price tolerance, 16 basis points of modeled fees per executed side, and stop priority if both levels occur in one bar. Stops, cash, quantity, sector cap, duplicate protection, four daily attempts and drawdown limits use the existing engine. Full depth is assumed for these small orders. The quotes and fee schedule are approximations.
- A missing opening minute skips a new entry. A delayed first quote on a held name prevents additional entries in the same bucket. Partial held bars use observed prices only and are counted. An entirely missing held bucket aborts a portfolio replay. Isolated labels without a reliable exit are omitted.

## Reproduce the test

Use Python 3.11 or 3.12 in a clean environment. Keep datasets and results under the ignored `local/` directory. Install optional SDK dependencies to run the full mock suite.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-broad.txt -r requirements-intraday.txt
python -m unittest discover -s tests -v
mkdir -p local
```

Use the following pinned inputs with permission for your use. No raw quotes, scraped headlines, broker tokens or trained models are stored in this repository.

| Input | Local location for these commands |
| --- | --- |
| [OLO minute data](https://github.com/olo-founder/olo-ai-training-data-nse-min-candle/tree/0570761182b96724da3c43fdef547c139a3e93e8/Minute) | Copy the `Minute/NSE` and `Minute/NSE_IDX` directories under `local/Minute` with their DDMMYYYY ZIP names |
| [OLO daily equity records](https://github.com/olo-founder/olo-ai-training-data-nse-day-delivery-candle/tree/9719732514ca5669296279856cf873cd10f277ae/Day_Delivery/NSE) | Use `local/Day_Delivery/NSE/delivery_DD-Mon-YYYY.csv`. Alternatively omit `--delivery-dir` for normalized `local/Minute/daily/YYYYMMDD.csv` files |
| [Earlier industry snapshot](https://github.com/prayan2702/Industry_Data/blob/23e0c961f5fe727d9eba91cf862230e289764f69/ind_niftytotalmarket_list.csv) | Save the CSV as `local/sectors.csv`. Its Symbol, Industry and Company Name fields supply optional peer groups and aliases. Membership never determines the scan universe |
| [GDELT GKG](https://data.gdeltproject.org/documentation/GDELT-Global_Knowledge_Graph_Codebook-V2.1.pdf) | The helper below streams the [title field](https://blog.gdeltproject.org/gkg-2-0-now-includes-page-titles/) from sampled public batches. Allow several GB of bandwidth. Rerun to resume missed files |

```bash
python -m intraday nse-prepare --root local/Minute --delivery-dir local/Day_Delivery/NSE \
  --start 2025-11-19 --end 2026-08-14 --cache local/cache --workers 3

python -m validation.gdelt_headlines --cache local/cache --out local/gdelt \
  --until 2026-08-14 --sessions 100 --workers 3

python -m intraday nse-backtest --cache local/cache --sectors local/sectors.csv \
  --news-dir local/gdelt --sessions 100 --until 2026-08-14 --workers 3 --capital 3000 \
  --out local/with-news.json

python -m intraday nse-backtest --cache local/cache --sectors local/sectors.csv \
  --price-only --sessions 100 --until 2026-08-14 --workers 3 --capital 3000 \
  --out local/without-news.json

python -m intraday nse-scan --cache local/cache --sectors local/sectors.csv \
  --news-dir local/gdelt --day 2026-08-14 --at 09:40 --capital 3000 --workers 3
```

The results file includes a calendar, training cutoffs, independent day tests, cash histories and simulated trades per comparison. Use new output paths for repeat runs. The prepared cache consumes about 1.8 GiB for this period. Validate the session calendar independently when using a different source. The loader checks for matching equity, daily and index files but cannot detect a date missing from every source.

## Data-only market watch

Refresh the local cache through the previous regular trading day. Provide at least 82 completed sessions and the sampled news history for training. Set the Upstox Analytics Token in the local environment under `UPSTOX_ANALYTICS_TOKEN`. Start before 09:15 IST and allow time for training. Pass the actual previous regular session date in `PREVIOUS_SESSION`.

```bash
python -m intraday nse-watch --cache local/cache --news-dir local/gdelt \
  --sectors local/sectors.csv --previous-session "$PREVIOUS_SESSION" --capital 3000 --workers 3
```

The watcher reads the [Upstox instrument, suspension and MIS files](https://upstox.com/developer/api-documentation/instruments/) and requests the [previous I1 candle](https://upstox.com/developer/api-documentation/get-market-quote-ohlc-v3/) in batches of at most 250 keys. It requires current benchmark timestamps and a normal market status. New observations are printed as JSON. There is no order submission route. The integration was exercised with mocks. A real broker session and production latency remain unverified.

## News timing and data limits

The hourly sample uses one fifteen-minute GKG file per hour, 03:30 to 08:30 UTC. It covers selected financial sites and Indian market keywords. Historical availability is modeled at the batch timestamp plus 30 minutes, from 09:30 through 14:30 IST. The timestamp is a collection proxy. Actual delivery times were unavailable. In watch mode the collector records its real receipt time. Articles cannot affect an earlier signal. The watch can pause at an hourly boundary while the new batch is pending.

The classifier removes duplicate URLs and normalized titles for the day, checks market phrases, and matches uppercase ticker tokens or available company names. It uses a small positive and negative vocabulary. Mixed sentiment is neutral. Missed stories, ambiguous symbols, repetition, language and context errors remain possible. A headline match does not establish a fact. This sample is unsuitable as a breaking-news guarantee.

For additional verified risk notices supply `--events file.csv` with `published_at,received_at,symbol,source`. Use ISO timestamps with a timezone. Receipt cannot precede publication. Use `*` for a market-wide pause or an exact symbol for a stock pause of 60 minutes. No extra notices were supplied in the reported runs.

The replay uses regular weekdays and excludes weekend special sessions. Historical EQ rows can include funds. Fund-name exclusions, symbol matching, unadjusted closes, incomplete sector coverage and [estimated tick sizes](https://nsearchives.nseindia.com/content/circulars/CMTR67133.pdf) from the prior month-end can introduce errors. All unmapped names share one conservative risk group. Date-specific broker MIS eligibility, order queues, corporate actions and historical halt states were not reconstructed. A fresh period, verified costs and real-time paper evidence are required before considering changes to execution.
