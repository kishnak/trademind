# Intraday risk test report

**28 December 2026 · Offline test result** — 78 tests passed with all optional test dependencies present. The test process made zero outbound connection attempts under a Python socket audit hook. Every order used a simulator or a test double. No broker or sandbox account was accessed.

**Decision** — Continue paper testing. The checks establish behaviour on the tested inputs. They cannot establish profitability, a guaranteed loss ceiling or real exchange execution.

## What failed before the fixes

The [starting revision](https://github.com/kishnak/trademind/commit/535ad253e9849c30d0fc7a0a146cdadfafb3ded9) passed its 52 existing tests. Of the first 14 additional test methods, 11 exposed failures, including invalid input subcases. The final suite adds 26 methods overall.

| Condition | Observed failure or risk | Behaviour after the change |
| --- | --- | --- |
| An open stock moved sharply, disappeared from the feed or reached its exit while another stock was being evaluated | A second buy could occur before the portfolio check | Mark holdings before adding exposure. Refresh broker state and quotes after waiting for live funds. Reject late decisions. |
| First stock had no fresh bid or an unconfirmed stop cancellation | An emergency exit for a second stock could stall | Retain the first stop or wait for its status. Continue managing other positions only with a consistent account snapshot. |
| One order row conflicted with another or with the broker position | A partial update could say the account was flat | Validate the whole snapshot before booking any changes. Retain last confirmed quantities and require reconciliation. |
| Local API quota was exhausted | A local refusal could look like an order with unknown delivery | Distinguish pre-send refusal from timeouts. Budget calls for protection and residual exits before entry or cancellation. |
| Corrupt numeric state, incomplete market depth or ticks after market close | Risk or evidence checks could be misleading | Reject invalid inputs, keep a closed feed blocked until it reopens, and skip incomplete scans. |
| A small bid was visible when a sell arrived | A simulated exit could assume a full fill | Limit simulated sells to visible size, count liquidity only once per tick in the running simulator, and retain the remaining position. |

Additional tests cover unfilled attempts, stop and exit races, loss thresholds exactly at the boundary, an interrupted final mark, expired decisions, closed market frames and restarts. The new report version is `nse-5m-v2`. Regenerate research results and collect paper evidence under the new rules. Keep the existing journals and risk locks.

## Reproduce offline

Use the Python environment from the [setup guide](../README.md#run-the-offline-example). Install `requirements-intraday.txt` for SDK tests and pandas plus NumPy for the legacy accounting test. The standard-library run skips those three optional tests.

```bash
python -m unittest discover -s tests -v
python -m tests.test_risk_properties
```

The second command is also available as `make stress`. It repeats the seeded checks included in the suite.

| Exercise | Result |
| --- | --- |
| 10,000 sizing inputs, seed 423 | 1,163 accepted and 8,837 skipped. Each accepted plan met the tested cash, weight, tick, quote age, depth, target, fee and planned risk constraints. |
| 1,000 synthetic sessions, seed 109 | 178 target, 154 cutoff, 177 stale feed, 163 gap, 173 emergency and 155 stop scenarios. Checked duplicate entries, maximum positions, aggregate planned exposure, conservation of shares and cash, and halt behaviour. |
| One five-minute session with a simulated clock | 61 decision points, two exploratory positions and zero remaining shares after closing. A separate fragmentary feed produced zero qualifying scans. |

The simulations are purpose-built failure cases with artificial liquidity. Their frequencies say nothing about the likelihood of a real event.

## How a ₹45 daily halt still allowed a ₹66.69 loss

On ₹3,000 starting cash, the simulator filled 9 shares at ₹100.05. It placed the stop trigger at ₹99.05 and the sell limit at ₹98.85. The next available bid in the test was ₹93.00. The stop-limit could not fill at that price. After confirming cancellation, the simulated exit filled at ₹92.95. The ₹63.90 price loss plus ₹2.79 in modeled costs produced a **₹66.69 loss**. The daily halt prevented the next entry.

The example assumes enough depth at the lower price and a working broker connection. A locked market, thin liquidity or an outage could leave the position open for longer. See [Upstox on stop-limit execution](https://upstox.com/learning-center/share-market/what-is-stop-loss-in-trading-meaning-types-and-how-to-use-it/article-1856/).

## Remaining verification

- Validate actual historical coverage, spreads, fee assumptions, walk-forward results and forward paper sessions using authorized market data.
- Test allowed order requests in the broker sandbox. Confirm account-specific fields, timing, stop rejections, position updates and static IP configuration separately.
- Verify the running host, durable storage, operator alerts and manual intervention procedure. A committed local intent does not guarantee delivery. A buy can fill before protection is accepted.
- An inconsistent account snapshot blocks further automated orders, including exits. Use [incident recovery](OPERATIONS.md#incident-recovery) and confirm positions and pending orders directly with the broker.
