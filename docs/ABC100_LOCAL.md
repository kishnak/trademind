# TradeMind A/B/C local research (100 sessions)

**Research only. No live-money orders.** Run on the Mac where Codex CLI is installed and signed in.

```bash
bash experiments/run_full_local.sh
```

The launcher needs Python 3.11/3.12, git, an existing ChatGPT/Codex login with the supported `gpt-6.2-sol` model, internet, and enough free disk/bandwidth for 1.28 GB of verified raw market data plus cached five-minute bars, GDELT samples and MLflow artifacts. Significant time/bandwidth may be needed; it is not a 100-day forward paper trading trial. Run in a clean research clone. Watch terminal for test names, archive progress, day scans, policy reviews and fills.

It creates a private virtualenv, installs pinned project dependencies, runs the automated suite including both SDK contract tests, attempts a true read-only Codex preflight, checks the read-only Analytics historical endpoint and the simulated Sandbox place-order acknowledgement using only their respective tokens, downloads checksum-pinned data, prepares 182 archive sessions, collects 960 chronological GDELT sample batches, scans all point-in-time NSE EQ candidates, separately tests six strategies and TradeMind, then runs A/B/C and MLflow. Model registry persists across attempts.

Tokens: `~/.config/trademind/.env` owned by current user, mode 0600, parent mode 0700. Only `UPSTOX_ANALYTICS_TOKEN` and `UPSTOX_SANDBOX_ACCESS_TOKEN` are read, not sourced. API check subprocesses receive only their respective credentials, and broker responses are never printed. Codex sees no Upstox/TM environment variables and runs from a temporary directory in read-only mode. This is not an OS-level secret boundary against same-user file access; don't keep real order-authorizing tokens on this research machine or in its environment. A/C abort on unexpected tool events, unauthorized strategy output or CLI failure; they are never silently replaced by proxies. The sandbox test acknowledges a simulated request only; no fill is asserted.

Historical source: 19 March–14 August 2026, 100 regular sessions, 82 warmup sessions; raw URLs and Git blob checksums pinned in the manifest and runner. Source sector mapping is a static snapshot and news is sampled with an estimated availability lag, not complete official exchange/news records. Use only trusted local candidate pickle generated during this run. Do not load arbitrary uploaded pickle/model artifacts. Historical simulation uses identical ₹3,000 accounts, common risk engine and modeled costs. A=Codex evidence-gated strategy shortlist + rules replay; B=existing TradeMind walk-forward HGB approval; C=intersection. A is NOT an unconstrained independent Codex/Upstox skill execution bot. Execution latency in a simulation is not live broker latency, and usage tokens are not a measured monetary subscription cost.

Open path printed in terminal: `local/full-abc-100/runs/<timestamp>/report.html`. New run directory for each attempt. The raw market, prepared data and news are reused on retry, not the candidate cache or an incomplete replay. Keep `local/` private. Report updates after completed stages; blocked/failure status is explicit. The registry is at `local/full-abc-100/mlflow/tracking.db`; see detailed `abc/comparison.json`, strategy-audit JSON, unit log, Codex token usage and model hashes. Report is not evidence of profitability if no trades, or if data/CLI/registry stages are blocked.

Optional plumbing-only smoke (synthetic data, proxy policy):
```bash
.venv-abc100/bin/python -m experiments.synthetic_smoke --out local/synthetic-mlflow-new
```
