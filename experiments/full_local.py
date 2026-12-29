"""Private, resumable 100-session historical investigation. NEVER enable live trading."""
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor
from datetime import date, datetime, timezone
from functools import partial
from hashlib import sha1
from html import escape
import json
import os
from pathlib import Path
import pickle
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "local" / "full-abc-100"
SECRET = Path.home() / ".config" / "trademind" / ".env"
MINUTE = "https://raw.githubusercontent.com/olo-founder/olo-ai-training-data-nse-min-candle/0570761182b96724da3c43fdef547c139a3e93e8/"
DAILY = "https://raw.githubusercontent.com/olo-founder/olo-ai-training-data-nse-day-delivery-candle/9719732514ca5669296279856cf873cd10f277ae/"
SECTOR = "https://raw.githubusercontent.com/prayan2702/Industry_Data/23e0c961f5fe727d9eba91cf862230e289764f69/ind_niftytotalmarket_list.csv"
SECTOR_SHA = "73dcb87306225c031dce3e67163c2d8b38a00baa"
TOKENS = {"UPSTOX_ANALYTICS_TOKEN", "UPSTOX_SANDBOX_ACCESS_TOKEN"}
LAST = date(2026, 8, 14)
PY = sys.executable


def clean_env():
    return {k: v for k, v in os.environ.items()
            if not k.startswith(("UPSTOX_", "TM_", "MLFLOW_", "DATABRICKS_"))
            } | {"MLFLOW_DISABLE_TELEMETRY": "true", "DO_NOT_TRACK": "1",
                 "MLFLOW_DISABLE_AGENT_HINT": "1", "OMP_NUM_THREADS": "1",
                 "OPENBLAS_NUM_THREADS": "1", "VECLIB_MAXIMUM_THREADS": "1"}


def read_tokens(path=SECRET):
    """Do not source a shell script or expose *any* other secret to subprocesses."""
    if not path.exists():
        return {}
    policy = path.lstat()
    if not stat.S_ISREG(policy.st_mode) or policy.st_uid != os.getuid() or policy.st_mode & 0o077:
        raise PermissionError("Credential file must be a private regular owned file (0600).")
    if path.parent.stat().st_mode & 0o077:
        raise PermissionError("Credential directory must be private (0700).")
    values = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line.startswith("export "):
            line = line[7:].strip()
        k, sep, v = line.partition("=")
        k = k.strip()
        if sep and k in TOKENS:
            v = v.strip()
            if v[:1] in ("'", '"') and v[-1:] == v[:1]:
                v = v[1:-1]
            if v and not any(c.isspace() for c in v) and not any(c in v for c in "$`"):
                if k in values:
                    raise ValueError("Duplicate allowed credential name")
                values[k] = v
    return values


def verify(path, expected, size=None):
    if not path.is_file() or (size is not None and path.stat().st_size != size):
        return False
    digest = sha1(("blob %s\0" % path.stat().st_size).encode())
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest() == expected


def download(url, dest, expected, size=None):
    if verify(dest, expected, size):
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = dest.with_suffix(dest.suffix + ".part")
    for retry in range(3):
        try:
            with urlopen(Request(url, headers={"User-Agent": "TradeMind-research/1"}), timeout=45) as src, temp.open("wb") as out:
                shutil.copyfileobj(src, out, length=1024 * 1024)
            if not verify(temp, expected, size):
                raise ValueError("Git blob checksum mismatch")
            temp.replace(dest)
            return
        except Exception:
            temp.unlink(missing_ok=True)
            if retry == 2:
                raise RuntimeError(f"Could not verify archive {dest.name}") from None
            time.sleep(2 ** retry)


def fetch_one(base, entry):
    rel = entry["path"]
    if not rel.startswith(("Minute/NSE/", "Minute/NSE_IDX/", "Day_Delivery/NSE/")) or ".." in Path(rel).parts:
        raise ValueError("Unexpected archive path")
    dest = base / "raw" / rel
    download((MINUTE if rel.startswith("Minute/") else DAILY) + rel, dest, entry["sha"], entry["size"])
    return rel


def prepare(base, manifest):
    entries, days = manifest["entries"], manifest["days"]
    if len(entries) != 546 or len(days) != 182 or len(set(days)) != 182 or days[82] != "2026-03-19" or days[-1] != str(LAST):
        raise ValueError("Unexpected research manifest")
    with ThreadPoolExecutor(3) as pool:
        for i, rel in enumerate(pool.map(partial(fetch_one, base), entries), 1):
            print(f"[archive {i}/546] {rel}", flush=True)
    download(SECTOR, base / "sectors.csv", SECTOR_SHA)
    from intraday.broad.data import build_one, read_day
    cache = base / "cache"
    cache.mkdir(exist_ok=True)
    existing = sorted(p.stem for p in cache.glob("????-??-??.npz"))
    if not set(existing).issubset(days):
        raise ValueError("Unexpected cached date")
    for d in existing:
        read_day(cache / (d + ".npz"))
    todo = [date.fromisoformat(d) for d in days if d not in existing]
    build = partial(build_one, base / "raw" / "Minute", cache,
                    delivery_dir=base / "raw" / "Day_Delivery" / "NSE")
    with ProcessPoolExecutor(max_workers=3) as pool:
        for d, n, eq in pool.map(build, todo):
            print(f"[prepare] {d}: {n} symbols / {eq} EQ", flush=True)
    if len(list(cache.glob("????-??-??.npz"))) != 182:
        raise ValueError("Incomplete prepared data")


def make_candidates(base, out):
    from intraday.broad.samples import batches, dates
    from intraday.broad.signals import industries
    from experiments.compare100 import CAPITAL
    files = dates(base / "cache", LAST)
    assert len(files) == 182
    path = out / "candidates.pkl"
    with path.open("xb") as f:
        for i, record in enumerate(batches(files, industries(base / "sectors.csv"), [], CAPITAL, 3, base / "gdelt"), 1):
            pickle.dump(record, f, protocol=pickle.HIGHEST_PROTOCOL)
            print(f"[scan {i}/160] {record[1]['date']}: {len(record[2])} signals", flush=True)
    if i != 160:
        raise ValueError("Incomplete candidate set")
    return path


def display_table(headers, rows):
    def cell(x):
        return escape("N/A" if x is None else str(x))
    return "<table><thead><tr>" + "".join("<th>"+cell(v)+"</th>" for v in headers) + "</tr></thead><tbody>" + "".join("<tr>"+"".join("<td>"+cell(v)+"</td>" for v in row)+"</tr>" for row in rows) + "</tbody></table>"


def render(out, stages, extra=None):
    html = ['<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>TradeMind | 100-session research</title><style>body{font:15px/1.6 system-ui,sans-serif;background:#f4f6f8;color:#142b3d;margin:0}main{max-width:1200px;margin:auto;padding:30px}h1,h2{line-height:1.15}section{background:white;border:1px solid #d8e0e8;border-radius:12px;padding:20px;margin:20px 0;overflow:auto}table{border-collapse:collapse;width:100%;font-size:13px}td,th{padding:8px;border-bottom:1px solid #d8e0e8;text-align:left}th{background:#eaf1f5}code{overflow-wrap:anywhere} .warn{color:#9b3317}</style><main><h1>TradeMind · 100-session A/B/C research</h1><p>Reference TRADEMIND-ABC-100-LOCAL-005 · 19 March–14 August 2026 · ₹3,000 hypothetical starting balance per arm · no live orders.</p><section><h2>Run status</h2>',
            display_table(["Step","Status","Details"],stages), "</section>"]
    if extra:
        html += ['<p class="warn">'+escape(extra)+'</p>']
    def read(p):
        return json.loads(p.read_text()) if p.exists() else None
    result = read(out/"abc"/"comparison.json")
    partial_result = False
    if result is None:
        result = read(out/"abc"/"comparison_pre_tracking.json")
        partial_result = result is not None
    baseline = read(out/"strategy-audit.json")
    if result:
        html += ["<section><h2>A/B/C replay"+(" — MLflow pending" if partial_result else "")+"</h2><p>A and C: "+escape(result["agent"])+" policy; B: existing TradeMind. Shared deterministic simulator/risk engine; this is not independent broker execution. No-trade metrics can be undefined.</p>"]
        keys = ["trades","net","final","fees","return_pct","max_drawdown_pct","win_rate_pct","profit_factor","sharpe_annualized","risk_ledger_checks"]
        html += [display_table(["Metric","A","B","C"],[[k,*[result["arms"][x].get(k) for x in "ABC"]] for k in keys]),
                 "<h3>Selection and simulated execution diagnostics</h3>",
                 display_table(["Arm","Candidates","Selected","Counterfactual positive standalone labels not selected","Replay seconds"],[[a,result["arms"][a]["diagnostics"].get("candidates"),result["arms"][a]["diagnostics"].get("selected"),result["arms"][a]["diagnostics"].get("positive_not_selected"),result["timings_seconds"].get(a+"_replay")] for a in "ABC"]),
                 "<h3>Weekly Codex decisions (prior evidence only)</h3>",
                 display_table(["Date","Training cutoff","Chosen setups","Agent seconds","Token usage"],[[p["effective_date"],p["trained_through"],", ".join(p["chosen"]) or "None",(p.get("agent_usage") or {}).get("seconds"),json.dumps((p.get("agent_usage") or {}).get("usage"))] for p in result["policy_decisions"]]),
                 "<h3>Every session</h3>",
                 display_table(["Date","Regime","Universe","Signals","A fills","A cash","B fills","B cash","C fills","C cash","Strategy shortlist"],[[d["date"],d["regime"],d["universe"],d["signals"],*[v for a in "ABC" for v in (result["arms"][a]["days_ledger"][i]["trades"],result["arms"][a]["days_ledger"][i]["cash"])],", ".join(d["chosen"]) or "None"] for i,d in enumerate(result["calendar"])]),
                 "<h3>Market regime performance</h3>",display_table(["Arm","Regime","Sessions","Trades","Net INR"],[[a,k,v["days"],v["trades"],v["net"]] for a in "ABC" for k,v in sorted(result["arms"][a]["regimes"].items())]),
                 "<h3>MLflow versions</h3>",display_table(["Version","Run ID","Status"],[[v["version"],v["run_id"],v["status"]] for v in result.get("registered_versions",[])]),
                 "<p>Registry: "+escape(str(result.get("registered_model_uri","Not completed")))+". Daily models: "+str(len(result.get("fit_versions",[])))+". See comparison.json and the local MLflow tracking database for complete artifacts. Token counts are recorded; monetary LLM cost is not measured under ChatGPT subscription. Replay run time is not real broker latency.</p></section>"]
    else:
        html += ['<section><h2>A/B/C replay</h2><p class="warn">No completed actual Codex A/B/C result in this run. Missing values are not zero; no proxy substitution.</p></section>']
    if baseline:
        html += ["<section><h2>Strategy diagnostics and existing system</h2><p>Independent continuous risk-limited accounts; forced rule routes are research diagnostics, not approved strategies.</p>",
                 display_table(["Route","Trades","Net","Fees","Max drawdown","Profit factor"],[[name,x.get("trades"),x.get("net"),x.get("fees"),x.get("max_drawdown_pct"),x.get("profit_factor")] for name,x in baseline["arms"].items()]),
                 "<h3>Walk-forward model</h3>",display_table(["Metric","Value"],[[k,v] for k,v in baseline["model"].items() if k!="features"]),"</section>"]
    html += ["<section><h2>Interpretation</h2><p>No guarantee of profit. Historical bars, news sample/availability assumptions, sector coverage, cost and fill models limit inference. A/C are constrained Codex policy variants, not a separate fully autonomous Upstox agent. Sandbox acknowledgement is not a confirmed market fill; local SDK tests do not measure live execution latency. No production authorization.</p><p>Logs and artifacts are local and private. No token values are written into this report.</p></section></main></html>"]
    (out/"report.html").write_text("".join(html), encoding="utf-8")
    (out/"status.json").write_text(json.dumps(stages,indent=2))


def cmd(args, log, *, env=None, sensitive=False, timeout=None):
    print("Running "+log.stem, flush=True)
    with log.open("w") as f:
        if sensitive:
            try:
                p = subprocess.run(args,cwd=ROOT,env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=timeout)
                f.write(f"Credentialed API check exit code: {p.returncode}\n")
                return p.returncode == 0
            except subprocess.TimeoutExpired:
                f.write("Credentialed API check timed out\n")
                return False
        with subprocess.Popen(args,cwd=ROOT,env=env or clean_env(),stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,bufsize=1) as p:
            for line in p.stdout:
                print(line,end="",flush=True)
                f.write(line);f.flush()
            return p.wait()==0


def main():
    os.umask(0o077)
    for k in list(os.environ):
        if k.startswith(("UPSTOX_","TM_")):
            os.environ.pop(k,None)
    os.chdir(ROOT)
    BASE.mkdir(parents=True,exist_ok=True)
    out=BASE/"runs"/datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    out.mkdir(parents=True)
    stages=[]
    def stage(name, state, detail):
        stages.append((name,state,detail))
        print(f"{name}: {state} — {detail}",flush=True)
        render(out,stages)
    print("Report: "+str(out/"report.html"),flush=True)
    try:
        passed=cmd([PY,"-m","unittest","discover","-s","tests","-v"],out/"unit-tests.log")
        tail=(out/"unit-tests.log").read_text().splitlines()[-5:]
        stage("Automated tests","PASS" if passed else "FAIL","; ".join(x for x in tail if x.strip()))
        if not passed:
            raise RuntimeError("Automated tests failed; historical research stopped.")
        # SDK tests must not be skipped due to unavailable optional dependencies.
        import upstox_client, websocket, mlflow
        plumbing=cmd([PY,"-m","experiments.synthetic_smoke","--out",str(out/"synthetic")],out/"synthetic.log")
        stage("Synthetic 100-session MLflow plumbing","PASS" if plumbing else "FAIL","Synthetic proxy run only, isolated registry; not a market result.")
        if not plumbing:
            raise RuntimeError("Synthetic integration check failed")
        with tempfile.TemporaryDirectory() as temp:
            from experiments.compare100 import codex_select
            try:
                selection, usage=codex_select({},date(2026,3,19),temp)
                agent_ok=(selection==[])
            except Exception as exc:
                agent_ok=False
                print("Actual Codex preflight: "+type(exc).__name__,flush=True)
        stage("Codex actual CLI preflight","PASS" if agent_ok else "BLOCKED","Empty whitelist smoke, no tools/approved setup.")
        try:
            tokens=read_tokens()
        except Exception as exc:
            tokens={}
            stage("Private credential config","BLOCKED",type(exc).__name__)
        # Only these two narrow processes receive secrets. Do not print API bodies, SDK errors or token values.
        for title,k,args in [
            ("Upstox Analytics historical data","UPSTOX_ANALYTICS_TOKEN",[PY,"-c","from intraday.upstox import APIClient,BENCH; import os; from datetime import date; assert APIClient(os.environ['UPSTOX_ANALYTICS_TOKEN']).candles(BENCH,(date(2026,8,14),date(2026,8,14)))"]),
            ("Upstox sandbox acknowledgement","UPSTOX_SANDBOX_ACCESS_TOKEN",[PY,"-m","intraday","sandbox"])]:
            if not tokens.get(k):
                stage(title,"BLOCKED","Token missing or credential file policy failed.")
                continue
            ok=cmd(args,out/(k+".log"),env=clean_env()|{k:tokens[k]},sensitive=True,timeout=45)
            stage(title,"PASS" if ok else "FAIL","Read-only data or simulated sandbox acknowledgement only; no live order.")
        del tokens
        manifest=json.loads((ROOT/"experiments/market_manifest.json").read_text())
        prepare(BASE,manifest)
        stage("Historical market archives","PASS","546 verified Git blobs; 182 prepared sessions including 82 warm-up.")
        if not cmd([PY,"-m","validation.gdelt_headlines","--cache",str(BASE/"cache"),"--out",str(BASE/"gdelt"),"--until",str(LAST),"--sessions","100","--workers","3"],out/"gdelt.log"):
            raise RuntimeError("News archive incomplete, no silent price-only substitute.")
        stage("Historical news","PASS","960 chronological sample batches including model warm-up.")
        path=make_candidates(BASE,out)
        stage("Dynamic NSE scan","PASS","160 candidate sessions; 60 model warm-up plus 100 held-out replay sessions.")
        from experiments.compare100 import read_pickle, CAPITAL
        from intraday.broad.audit import test_window
        result=test_window(read_pickle(path),CAPITAL,100)
        (out/"strategy-audit.json").write_text(json.dumps(result,indent=2,allow_nan=False))
        stage("Existing TradeMind + six strategies + model audit","PASS","100-day replay with independent diagnostics, before any Codex policy.")
        if agent_ok:
            ok=cmd([PY,"-m","experiments.compare100","--trusted-candidate-cache",str(path),"--data-mode","news","--agent","codex","--sessions","100","--tracking-dir",str(BASE/"mlflow"),"--out",str(out/"abc")],out/"abc.log")
            stage("Actual A/B/C + MLflow","PASS" if ok else "FAIL","Actual CLI only; no proxy fallback. Replay JSON may exist before registry failure.")
        else:
            stage("Actual A/B/C + MLflow","BLOCKED","Existing B and strategy audit retained; actual CLI preflight failed.")
        render(out,stages)
        return 0 if all(s[1]=="PASS" for s in stages) else 1
    except (Exception,KeyboardInterrupt) as exc:
        stage("Run interrupted","INCOMPLETE",type(exc).__name__+": "+str(exc)[:300])
        return 1
    finally:
        print("Open readable report: "+str(out/"report.html"),flush=True)


if __name__=="__main__":
    sys.exit(main())
