# Offline Codex / TradeMind A-B-C comparison

This is research only. It imports the existing broad NSE scanner and simulated
portfolio; it cannot send broker orders. The original trading code is unchanged.
Use identical 5-minute data, news availability, historical universe, starting
cash (INR 3,000), next-open fills, modeled fees and shared risk controls.

* A: weekly strategy selector (Codex CLI if enabled, otherwise explicitly
  named deterministic policy proxy). Uses completed historical outcomes only,
  with a 20-session lookback and a minimum 10 active days per setup. Require
  positive conservative mean net bp (mean minus one standard error); select
  up to two. Rules rank by historical lower bound then signal strength.
* B: unchanged TradeMind broad model: rolling 60-session HGB fit, rank on
  predicted net bp, require positive prediction and pre-existing setup approval.
* C: intersection of A's weekly allowed setups with B's ML/evidence approval.
  This is a cautious hybrid, not a general test of every possible Codex design.

There are six existing scanner setups: opening breakout, momentum, VWAP reclaim,
prior-high breakout, trend pullback, range reversal. Market regime, liquidity
and price/news filters run before selection. NO TRADE is valid.
The optional Codex adapter sends bounded aggregate evidence to the authorized
CLI only. It cannot pass executable orders or change the deterministic risk
gate. Invalid CLI output or runtime failure aborts; no silent proxy substitution.
No API key is needed in historical replay, and no Upstox Skill/latency is tested.

## Reproduce

Install Python 3.11/3.12 and `pip install -r requirements-experiments.txt`.
Prepare the 182 sessions and news files as in [NSE_SCAN](../docs/NSE_SCAN.md).

```bash
python -m experiments.compare100 --cache local/prepared --news-dir local/gdelt \
  --sectors local/ind_niftytotalmarket_list.csv --sessions 100 --until 2026-08-14 \
  --data-mode news --agent proxy --tracking-dir local/mlflow \
  --out local/abc-first
```

For real Codex selection use `--agent codex` and a working authenticated CLI,
in a private offline research workspace with no broker credentials. Review the
provider's data authorization before sending any input. It receives only aggregate
prior-session setup statistics, no raw news or account data. The CLI is not used
for order execution. For a later backtest use new output directory while retaining
the same `--tracking-dir local/mlflow`, so the registry versions advance.

MLflow SQLite and file artifacts are local; optional telemetry is disabled.
Every fitted model is saved as a dated joblib snapshot, hashed and associated
with training end date; the last score-date model is registered as
TradeMind-NSE-HGB. The other two research arms log separate runs and ledgers.
Do not deploy these models to live execution without independent validation.

```bash
MLFLOW_DISABLE_TELEMETRY=true mlflow ui --backend-store-uri sqlite:///local/mlflow/tracking.db --host 127.0.0.1
python -m unittest discover -s tests -v
```

Model snapshots are not a guarantee of profitability. The available window was
already used in prior TradeMind research; it is chronological walk-forward,
not an untouched test. Five-minute OHLC modeled execution cannot establish
live fill quality, market-depth or exact broker charges. Standalone positive
candidate labels omitted by a selector are diagnostics, not achievable missed
profits (overlapping signals and capital constraints). Cash accounts have an
undefined Sharpe and profit factor; never replace them with fabricated values.
