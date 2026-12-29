"""Offline A/B/C benchmark. No broker API, secrets, or live orders.

A and C default to explicit policy proxies. --agent codex invokes real CLI weekly
on bounded aggregate prior-session evidence; failure aborts, never silently falls back.
B preserves the current broad ML and historical evidence gates.
"""
import argparse
from collections import Counter, defaultdict
from datetime import date
from hashlib import sha256
import json, math, os, pickle, statistics, subprocess, tempfile, time
from pathlib import Path
import numpy as np
import joblib
from intraday.broad.data import read_day
from intraday.broad.model import RollingModel, ranked, WINDOW
from intraday.broad.replay import Portfolio, Tape, trade_rows
from intraday.broad.signals import SETUPS, FEATURES, industries, load_events
from intraday.broad.samples import dates, batches

CAPITAL = 300000
VERSION = "abc-100-v1"
ARMS = ("A", "B", "C")
POLICY_WINDOW = 20
MIN_ACTIVE = 10
REVIEW_EVERY = 5

def evidence(model):
    daily = defaultdict(list)
    for _, rows in list(model.days)[-POLICY_WINDOW:]:
        grouped = defaultdict(list)
        for _, setup, net in rows:
            if math.isfinite(net):
                grouped[setup].append(net)
        for setup, vals in grouped.items():
            daily[setup].append(statistics.mean(vals))
    result = {}
    for setup in SETUPS:
        vals = daily[setup]
        avg = statistics.mean(vals) if vals else None
        lcb = avg - statistics.stdev(vals)/math.sqrt(len(vals)) if len(vals) >= MIN_ACTIVE else None
        result[setup] = dict(active_days=len(vals), mean_net_bp=avg, lower_bp=lcb)
    return result

def eligible(e):
    return {s for s,r in e.items() if r["lower_bp"] is not None and r["lower_bp"] > 0}

def proxy(e):
    allowed = eligible(e)
    # Predetermined weekly decision; no trade if empirical evidence is insufficient.
    return sorted(allowed, key=lambda s:(-e[s]["lower_bp"],s))[:2]

def codex_select(e, asof, cwd):
    """Selection only. The agent cannot set quantity, order details or risk limits."""
    allowed = sorted(eligible(e))
    prompt = ("Historical research only. Choose up to 2 approved setup names using ONLY "
              "this aggregate evidence from completed sessions. Prefer conservative net "
              "expectancy. Empty list is valid. Never call tools or place orders. "
              "Return only JSON matching {\"setups\":[\"name\"]}. "
              + json.dumps(dict(asof=str(asof),allowed=allowed,prior=e),allow_nan=False))
    t = time.perf_counter()
    # CLI receives aggregates, no prices beyond the decision cutoff, no broker credentials.
    # Do not inherit broker credentials; local file access still depends on OS permissions.
    child_env = {k:v for k,v in os.environ.items() if not k.startswith("UPSTOX_")
                 and not k.startswith("TM_")}
    print(f"[{asof}] Codex review starting | model=gpt-6.2-sol | eligible={allowed}",flush=True)
    p = subprocess.run(["codex","exec","--ephemeral","--skip-git-repo-check",
                        "-m","gpt-6.2-sol","--effort","medium",
                        "--sandbox","read-only","-C",str(cwd),"--json","-"],
                       input=prompt,text=True,capture_output=True,timeout=180,env=child_env)
    if p.returncode:
        raise RuntimeError("Codex CLI unavailable; no proxy fallback (exit %s)" % p.returncode)
    events=[json.loads(line) for line in p.stdout.splitlines() if line.startswith("{")]
    # The CLI must perform pure policy selection, not file/command/MCP/web actions.
    if any(v.get("type","").startswith("item.") and
           v.get("item",{}).get("type") not in {"reasoning","agent_message"} for v in events):
        raise ValueError("Agent attempted an unexpected tool or action")
    if not any(v.get("type")=="turn.completed" for v in events):
        raise ValueError("No completed agent turn")
    messages=[v["item"]["text"] for v in events if v.get("type")=="item.completed"
              and v.get("item",{}).get("type")=="agent_message"]
    if not messages:
        raise ValueError("No agent response")
    ans=json.loads(messages[-1])
    if type(ans) is not dict or set(ans)!={"setups"}:
        raise ValueError("Invalid agent policy object")
    setups=ans["setups"]
    if (type(setups) is not list or len(setups)>2 or any(type(s) is not str for s in setups) or len(set(setups))!=len(setups)
        or any(s not in allowed for s in setups)):
        raise ValueError("Invalid agent policy output")
    usage=[v.get("usage") for v in events if v.get("type")=="turn.completed"]
    seconds=time.perf_counter()-t
    print(f"[{asof}] Codex review finished | selected={setups} | elapsed={seconds:.2f}s",flush=True)
    return setups, dict(seconds=seconds,usage=usage,model="gpt-6.2-sol",effort="medium")

def select_arms(picks, pred, model, chosen, e):
    allowed=set(chosen)
    a=[p for p in picks if p.idea.setup in allowed]
    a.sort(key=lambda p:(p.bar,-e[p.idea.setup]["lower_bp"],-p.idea.strength,p.idea.key))
    b=ranked(picks,pred,model.eligible,"approved")
    c=[p for p in b if p.idea.setup in allowed]
    return dict(A=a,B=b,C=c)

def digest(path):
    h=sha256()
    with path.open("rb") as f:
        for block in iter(lambda:f.read(1024*1024),b""): h.update(block)
    return h.hexdigest()

def read_pickle(path):
    # Only trusted locally generated candidate cache (not arbitrary uploads).
    with path.open("rb") as f:
        while True:
            try: yield pickle.load(f)
            except EOFError: return

def metrics(book, capital):
    out=book.summary()
    equities=[capital/100]+[r["cash"] for r in book.daily]
    ret=[b/a-1 for a,b in zip(equities,equities[1:])]
    s=statistics.stdev(ret) if len(ret)>1 else 0
    out.update(win_rate_pct=100*out["winning_trades"]/out["trades"] if out["trades"] else None,
               return_pct=100*(float(out["final"])/(capital/100)-1),
               sharpe_annualized=math.sqrt(252)*statistics.mean(ret)/s if s else None,
               sessions=len(book.daily), risk_ledger_checks=len(book.daily),
               open_exposure_at_session_end=0)
    return out

def run(records,out,agent,capital=CAPITAL,sessions=100,data_mode="news",tracking_dir=None):
    # Local tracking only. Opt out of optional MLflow telemetry before importing it.
    os.environ["MLFLOW_DISABLE_TELEMETRY"]="true"
    os.environ["DO_NOT_TRACK"]="1"
    os.environ["MLFLOW_DISABLE_AGENT_HINT"]="1"
    import mlflow, mlflow.sklearn, sklearn
    from mlflow.tracking import MlflowClient
    out=Path(out).resolve();out.mkdir(parents=True,exist_ok=False)
    (out/"models").mkdir()
    tracking=Path(tracking_dir).resolve() if tracking_dir else out
    tracking.mkdir(parents=True,exist_ok=True)
    artifacts=tracking/"artifacts"; artifacts.mkdir(exist_ok=True)
    mlflow.set_tracking_uri("sqlite:///"+str(tracking/"tracking.db"))
    mlflow.set_registry_uri(mlflow.get_tracking_uri())
    client=MlflowClient()
    existing=client.get_experiment_by_name("TradeMind-ABC-100")
    exp=existing.experiment_id if existing else client.create_experiment("TradeMind-ABC-100",artifact_location=artifacts.as_uri())
    mlflow.set_experiment(experiment_id=exp)
    books={a:Portfolio(capital) for a in ARMS}
    model=RollingModel(); calendar=[]; decisions=[]; fit_files=[]; diagnostics={a:Counter() for a in ARMS}
    regimes={a:defaultdict(lambda:dict(days=0,trades=0,net=0.)) for a in ARMS}
    times=Counter(); chosen=[]; chosen_e={}; final_model=None; prior=None
    with tempfile.TemporaryDirectory() as tmp:
        for i,(path,info,picks,stocks,labels) in enumerate(records):
            day=date.fromisoformat(info["date"])
            if date.fromisoformat(info["through"])>=day or (prior and day<=prior): raise ValueError("Noncausal records")
            prior=day
            if i<WINDOW:
                model.observe(day,picks,labels); continue
            if len(calendar)>=sessions: raise ValueError("Unexpected extra test days")
            start=time.perf_counter()
            fit=model.fit_before(day)
            pred=model.predict(day,picks)
            times["B_ml_fit_predict"]+=time.perf_counter()-start
            if model.model is not None:
                path_model=out/"models"/f"{day}.joblib"
                joblib.dump(model.model,path_model,compress=3)
                fit_files.append(dict(score_date=str(day),train_through=fit["trained_through"],training_examples=fit["training_examples"],
                    file=path_model.name,sha256=digest(path_model)))
                final_model=model.model
            if len(calendar)%REVIEW_EVERY==0:
                chosen_e=evidence(model)
                start=time.perf_counter()
                if agent=="codex":
                    chosen, usage=codex_select(chosen_e,day,tmp)
                else:
                    chosen=proxy(chosen_e); usage=None
                times["A_policy"]+=time.perf_counter()-start
                decisions.append(dict(effective_date=str(day),trained_through=fit["trained_through"],
                                      chosen=chosen,evidence=chosen_e,agent_usage=usage))
            arms=select_arms(picks,pred,model,chosen,chosen_e)
            _,names,bars,_,_,_=read_day(path)
            tape=Tape(day,names,bars,stocks)
            regime=max(info["regimes"],key=info["regimes"].get) if info["regimes"] else "unknown"
            positive={id(p) for p,y in zip(picks,labels,strict=True) if y is not None and y>0}
            for arm,ideas in arms.items():
                ids={id(x) for x in ideas}
                diagnostics[arm].update(candidates=len(picks), selected=len(ideas),
                    standalone_positive=len(positive),positive_not_selected=len(positive-ids))
                start=time.perf_counter()
                fills=books[arm].day(tape,ideas)
                times[arm+"_replay"]+=time.perf_counter()-start
                r=regimes[arm][regime];r["days"]+=1;r["trades"]+=len(fills);r["net"]+=books[arm].daily[-1]["net"]
            calendar.append(dict(date=str(day),universe=info["universe"],avg_covered=info["avg_covered"],
                          avg_liquid=info["avg_liquid"],signals=len(picks),regime=regime,fit=fit,
                          chosen=chosen,news=info.get("news",{})))
            model.observe(day,picks,labels)
            print(f"[{len(calendar)}/{sessions}] {day} | regime={regime} | signals={len(picks)} | "
                  + " | ".join(f"{a}: fills={books[a].daily[-1]['trades']}, cash={books[a].daily[-1]['cash']:.2f}"
                               for a in ARMS),flush=True)
    if len(calendar)!=sessions: raise ValueError(f"Need {sessions} sessions; got {len(calendar)}")
    result=dict(version=VERSION,agent=agent,agent_is_proxy=agent=="proxy",data_mode=data_mode,
      model_registry="TradeMind-NSE-HGB",first=calendar[0]["date"],last=calendar[-1]["date"],sessions=sessions,
      initial_inr=capital/100,calendar=calendar,policy_decisions=decisions,
      fit_versions=fit_files, timings_seconds=dict(times),live_eligible=False,
      arms={a:dict(**metrics(books[a],capital),diagnostics=dict(diagnostics[a]),regimes=dict(regimes[a]),
             days_ledger=books[a].daily,trade_ledger=trade_rows(books[a].trades)) for a in ARMS})
    # Persist replay results before tracking so an artifact/registry failure cannot erase evidence.
    (out/"comparison_pre_tracking.json").write_text(json.dumps(result,indent=2,default=str,allow_nan=False))
    # Track all walk-forward fit snapshots and register the last locally trained model.
    with mlflow.start_run(run_name="walk-forward-model") as mr:
        mlflow.log_params(dict(version=VERSION,window=WINDOW,feature_count=len(FEATURES),data_mode=data_mode,
                              fit_count=len(fit_files),agent=agent,first=result["first"],last=result["last"]))
        mlflow.log_dict(fit_files,"model_versions.json")
        mlflow.log_dict(list(FEATURES),"features.json")
        mlflow.log_artifacts(str(out/"models"),"walk_forward_models")
        if final_model is not None:
            reg=mlflow.sklearn.log_model(final_model,name="final_model",registered_model_name="TradeMind-NSE-HGB",
                skops_trusted_types=["sklearn.ensemble._hist_gradient_boosting.predictor.TreePredictor"],
                pip_requirements=[f"scikit-learn=={sklearn.__version__}",f"numpy=={np.__version__}",f"joblib=={joblib.__version__}"])
            result["registered_model_uri"]=reg.model_uri
        result["model_run_id"]=mr.info.run_id
    versions=client.search_model_versions("name='TradeMind-NSE-HGB'") if fit_files else []
    result["registered_versions"]=[dict(version=v.version,run_id=v.run_id,status=v.status) for v in versions]
    for a in ARMS:
        row=result["arms"][a]
        with mlflow.start_run(run_name=a+("-proxy" if agent=="proxy" and a!="B" else "")) as r:
            mlflow.log_params(dict(arm=a,agent=agent if a!="B" else "existing-trademind",data_mode=data_mode,
                                   start=result["first"],end=result["last"],capital_inr=capital/100,
                                   peak_drawdown_limit_pct=6,daily_loss_limit_pct=1.5))
            for k in ("trades","winning_trades","win_rate_pct","return_pct","sharpe_annualized","profit_factor",
                      "max_drawdown_pct","fees","net","final","risk_ledger_checks"):
                if row.get(k) is not None: mlflow.log_metric(k,float(row[k]))
            for step,d in enumerate(row["days_ledger"]): mlflow.log_metric("equity",d["cash"],step=step)
            mlflow.log_dict(row,"portfolio.json")
            mlflow.log_dict(decisions,"policy.json")
            row["mlflow_run_id"]=r.info.run_id
    (out/"comparison.json").write_text(json.dumps(result,indent=2,default=str,allow_nan=False))
    print(json.dumps({a:{k:result["arms"][a][k] for k in ("trades","net","final","max_drawdown_pct","sharpe_annualized")}
                      for a in ARMS},indent=2),flush=True)
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache",type=Path);p.add_argument("--trusted-candidate-cache",type=Path)
    p.add_argument("--news-dir",type=Path);p.add_argument("--sectors",type=Path)
    p.add_argument("--workers",type=int,default=3);p.add_argument("--agent",choices=["proxy","codex"],default="proxy")
    p.add_argument("--data-mode",choices=["news","price-only"],required=True)
    p.add_argument("--tracking-dir",type=Path,help="Reuse this directory for persistent MLflow registry; defaults to output directory")
    p.add_argument("--out",type=Path,required=True);p.add_argument("--sessions",type=int,default=100)
    p.add_argument("--until",type=date.fromisoformat)
    args=p.parse_args()
    if args.trusted_candidate_cache:
        records=read_pickle(args.trusted_candidate_cache)
    elif args.cache:
        if (args.data_mode=="news")!=bool(args.news_dir): p.error("News mode requires --news-dir; price-only must omit it")
        files=dates(args.cache,args.until)
        n=22+WINDOW+args.sessions
        if len(files)<n: p.error(f"Need {n} historical sessions")
        records=batches(files[-n:],industries(args.sectors),[],CAPITAL,args.workers,args.news_dir)
    else: p.error("Supply --cache or --trusted-candidate-cache")
    run(records,args.out,args.agent,sessions=args.sessions,data_mode=args.data_mode,tracking_dir=args.tracking_dir)

if __name__=="__main__": main()
