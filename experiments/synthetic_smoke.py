"""Generated fixtures only: MLflow and report plumbing smoke, NOT performance evidence."""
from datetime import date,timedelta
from pathlib import Path
import argparse
import json
import numpy as np
from experiments.compare100 import run
from experiments.full_local import render
from intraday.broad.signals import Pick, SETUPS, FEATURES
from intraday.strategy import Idea


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out",type=Path,required=True)
    args=p.parse_args()
    base=args.out.resolve()
    base.mkdir(parents=True,exist_ok=False)
    first=date(2025,1,1)
    days=[first+timedelta(days=i) for i in range(250) if (first+timedelta(days=i)).weekday()<5][:160]
    fixture=base/"fixture"; fixture.mkdir()
    a=Pick(4,Idea("A",SETUPS[0],2,10000,50),(0.,)*len(FEATURES))
    b=Pick(4,Idea("B",SETUPS[1],1,10000,50),(1.,)*len(FEATURES))
    def records(n):
        for d in days[:60+n]:
            path=fixture/f"{d}.npz"
            np.savez(path,date=str(d),symbols=np.array(["A","B"]),bars=np.tile([10000,10030,9990,10005,1000,5,1],(75,2,1)),
                    idx=np.zeros((75,2,7),dtype=int),eq=np.array(["A","B"]),daily=np.zeros((2,4)))
            info=dict(date=str(d),through=str(d-timedelta(days=1)),universe=2,avg_covered=2,avg_liquid=2,regimes={"synthetic":1})
            yield path,info,[a,b]*10,{},[-50,-10]*10
    first_out=base/"run1"; first_out.mkdir()
    r=run(records(100),first_out/"abc","proxy",sessions=100,data_mode="price-only",tracking_dir=base/"tracking")
    assert r["agent_is_proxy"] and len(r["calendar"])==100 and len(r["fit_versions"])==100
    assert all(r["arms"][x]["risk_ledger_checks"]==100 for x in "ABC")
    assert all(r["arms"][x]["trades"]==0 for x in "ABC")
    render(first_out,[("Synthetic MLflow smoke","PASS","Generated fixtures; no market-performance claims.")],
           "SYNTHETIC DATA / PROXY POLICY — not historical or actual CLI results.")
    second_out=base/"run2"
    v=run(records(1),second_out,"proxy",sessions=1,data_mode="price-only",tracking_dir=base/"tracking")
    assert len(v["registered_versions"])>=2
    print(json.dumps({"synthetic_sessions":100,"daily_model_artifacts":len(r["fit_versions"]),"registry_versions":[i["version"] for i in v["registered_versions"]],"ledger_checks":sum(r["arms"][x]["risk_ledger_checks"] for x in "ABC")}))
if __name__=="__main__":
    main()
