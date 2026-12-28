# TradeMind setup and model audit

**29 December 2026 · Decision — keep live entries disabled.** The default walk-forward selector admitted zero trades. All three strategies lost money when tested separately on this sample. An experimental ML predictor also selected zero positive opportunities in the evaluation month.

[Aggregate results](strategy_audit_q3_2025.json) · [Reproduction code](../validation/audit.py) · [Risk tests](RISK_TESTS.md)

## Sample and limitations

OLO Labs, [NSE India 1-Minute OHLCV Historical Market Data, revision 0570761182b96724da3c43fdef547c139a3e93e8](https://github.com/olo-founder/olo-ai-training-data-nse-min-candle/tree/0570761182b96724da3c43fdef547c139a3e93e8). This is a third-party archive. No exchange or Upstox feed was used to independently certify these prices. The repository contains only aggregate audit findings and code.

- The source listed 64 dates from 1 July through 30 September 2025. The 26 September equity archive failed to transfer twice. The replay excludes the entire date. The other 63 sessions passed alignment checks, with 23 in July, 19 in August and 21 in September.
- We used the existing [five-stock sample](../examples/universe.csv) and Nifty 50. We assumed IST and interpreted each source timestamp ending in second 59 as the end of that minute. Every included session had exactly 350 distinct one-minute observations per instrument from 09:15 through 15:04. The input contained 132,300 observations, aggregated into 26,460 five-minute bars. No missing minutes were filled in.
- The watchlist and tick sizes come from the project examples. Historical eligibility, tick changes, corporate actions and the original fee schedule were not independently verified. The strategy uses same-session price changes, but price discontinuities can still affect affordability. This fixed watchlist cannot establish whole-market performance.
- Entry uses the next bar open with spread and price allowances. In ambiguous candles the stop takes priority. The engine estimates 16 basis points per filled side, rounded up to paise. Prices already include modeled execution allowances in the before-fees column. The replay assumes ample depth and cannot reproduce queues, real spreads, broker outages, intrabar sequence or rejected orders.

## Which trades were taken?

The standard walk-forward run only used past days to qualify setups. Its parallel exploratory portfolio allowed all signals to compete for capital while retaining the execution and risk controls. The separate setup runs below each start with their own ₹3,000. They use a diagnostic allowlist and have independent position limits. Their trades overlap. Do not add them together.

| Setup | Candidate signals | Isolated trades | Net winners | Isolated net | Trades in combined portfolio | Contribution to combined net |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Opening breakout | 12 | 2 | 0 | −₹7.81 | 2 | −₹7.81 |
| Momentum | 80 | 9 | 1 | −₹21.89 | 8 | −₹18.21 |
| VWAP reclaim | 73 | 11 | 0 | −₹42.70 | 9 | −₹35.74 |

The 3,843 five-minute decisions included 374 uptrend, 961 range and 2,508 weak or unclear readings. These labels describe the rule's output. They carry no independently measured prediction accuracy. The volatility pause was exercised with controlled inputs.

Of 165 candidate signals, 120 failed the joint cash, depth or risk check. Another 22 failed the symbol or daily attempt limit and four failed the sector or position cap. The remaining 19 entries were 14 in SBI and five in HDFC Bank. With a starting per-stock allocation of ₹1,200, even one share of TCS, Infosys or Reliance was too expensive at the observed candidate entries. Both selected stocks share a sector, so the portfolio could hold only one of them at a time.

## What the safeguards changed

| Test | ₹3,000 allocation | ₹30,000 sensitivity run |
| --- | ---: | ---: |
| Exploratory trades | 19 | 44 |
| Net winning trades | 1 | 1 |
| Before estimated fees | −₹9.45 | −₹490.40 |
| Estimated fees | ₹52.31 | ₹1,302.44 |
| Net result | **−₹61.76** | **−₹1,792.84** |
| Net return | −2.06% | −5.98% |
| Maximum observed drawdown | 2.059% | 5.978% |
| Average net per trade | −₹3.25 | −₹40.75 |
| Time limit / session cutoff / stop / target | 16 / 2 / 1 / 0 | 39 / 2 / 3 / 0 |
| Selector-approved trades | 0 | 0 |
| Live evidence check | Blocked | Blocked |

The larger amount is a diagnostic sensitivity check. It was never funded. Both portfolios lost money even before deducting the modeled fees. Increasing capital gave more stocks room to trade and produced a larger percentage loss. A ₹0 result on the filtered path reflects inactivity.

The selector needs 20 distinct active days per setup, then a positive mean daily net return after a two-standard-error penalty. The combined ₹3,000 run provided 2, 7 and 9 such days for breakout, momentum and reclaim respectively. At ₹30,000 these counts were 1, 11 and 14. Neither run reached even the observation minimum for any setup. Both standard reports failed the research check with the review date set to 1 October 2025, immediately after the period. The results are now also too old to qualify. No paper or live evidence was created.

## ML experiment

The production selector is a historical, per-setup statistical filter. It does not contain a trained directional predictor. The audit separately fitted a standardized Ridge regression with fixed alpha 10. Features were signal strength, relative stop distance, Nifty move, time of day and three setup indicators. The label was net return in basis points on a candidate starting with an independent cash balance. Candidate outcomes can overlap, so these counts differ from portfolio trades.

The scaler and regression only learned from July and August. September evaluated prediction error against predicting the training mean. The corrected rules were checked on the same quarter after inspecting its data. A new period is needed for an independent strategy evaluation.

| Metric | ₹3,000 | ₹30,000 |
| --- | ---: | ---: |
| Feasible training candidates / days | 21 / 9 | 107 / 24 |
| September candidates / days | 23 / 8 | 58 / 16 |
| Mean absolute error, Ridge | 16.802 bp | 17.458 bp |
| Mean absolute error, training mean | 17.565 bp | 16.608 bp |
| Predicted positive / actually positive | 0 / 1 | 0 / 1 |

A small improvement in prediction error at ₹3,000 did not translate into a profitable selection. The model missed the sole positive September example in each run. The experiment neither stores a trained model nor changes live decisions.

## Defects and verification

The [original revision](https://github.com/kishnak/trademind/commit/b5344beb726cab3da4b4fd271e5650bff32f6677) generated 167 signals. Its ₹3,000 exploratory run made 20 trades for a net loss of ₹69.98. Two new tests initially failed.

1. VWAP reclaim compared the previous close with the latest VWAP. Two signals appeared even though the previous price was already above its own VWAP. Each close now uses its contemporaneous VWAP.
2. Floating-point subtraction moved a benchmark return exactly at +0.15% outside the inclusive range in a controlled example. Regime boundaries now use integer basis-point comparisons.

The revised strategy version is `nse-5m-v3`. Prior reports cannot unlock the new version. Preserve all existing account journals and halts. The updated suite passed 97 tests, including 19 added methods, with zero outbound network attempts during testing. Synthetic cases covered all three setups, limited volume, weak breadth, competing rankings, future-price independence, target, stop and timed exits. A separate local timing pass measured about 0.013 ms median and 0.073 ms p95 for ranking five stocks over 3,843 decisions. It excluded bar downloads, waiting for candle close, storage, broker latency and fills.

## Reproduce

Use Python 3.11 or 3.12 and the two local archive folders from the pinned source. For this exact sample, use a separate copy containing only the 63 complete dates. Leave out 26 September 2025 in that copy. Keep licensed or personal data in ignored local storage.

```bash
mkdir -p local
python -m pip install -r requirements-intraday.txt -r requirements-audit.txt
python -m unittest discover -s tests -v
python -m validation.prepare_olo local/Minute --start 2025-07-01 --end 2025-09-30 --out local/q3.csv
python -m validation.audit --candles local/q3.csv --capital 3000 30000 --ml-split 2025-09-01 > local/diagnostics.json
python -m intraday backtest --universe examples/universe.csv --candles local/q3.csv --capital 3000 --report local/standard.json
```

The diagnostic JSON cannot serve as a live approval report. The next validation needs newer unseen sessions, broker-specific costs and quote quality, a positive forward result, qualifying real-time paper sessions and separate sandbox checks. Neither a sandbox request nor a real order was made during this audit.
