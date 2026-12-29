from unittest import TestCase
from types import SimpleNamespace as N
from datetime import date,timedelta
from collections import deque
from experiments.compare100 import evidence, proxy, select_arms, SETUPS

class PolicyTests(TestCase):
    def make(self, n, rows):
        return N(days=deque((date(2025,1,1)+timedelta(days=x),rows) for x in range(n)))
    def test_no_trade_without_positive_evidence(self):
        model=self.make(20,[((),SETUPS[0],-5)])
        self.assertEqual(proxy(evidence(model)),[])
    def test_minimum_active_sessions(self):
        model=self.make(9,[((),SETUPS[0],50)])
        self.assertEqual(proxy(evidence(model)),[])
    def test_rank_by_prior_evidence(self):
        model=self.make(20,[((),SETUPS[0],5),((),SETUPS[1],20),((),SETUPS[2],10)])
        self.assertEqual(proxy(evidence(model)),[SETUPS[1],SETUPS[2]])
    def test_hybrid_never_expands_existing_approval(self):
        model=self.make(20,[((),SETUPS[0],5),((),SETUPS[1],20)])
        model.eligible={SETUPS[0]:{}}
        e=evidence(model)
        picks=[N(bar=1,idea=N(setup=s,strength=1,key=s)) for s in SETUPS[:2]]
        arms=select_arms(picks,[2,10],model,[SETUPS[1]],e)
        self.assertEqual(arms["A"],[picks[1]])
        self.assertEqual(arms["B"],[picks[0]])
        self.assertEqual(arms["C"],[])
    def test_proxy_never_changes_risk_or_quantity(self):
        model=self.make(20,[((),SETUPS[0],5)])
        self.assertEqual(proxy(evidence(model)),[SETUPS[0]])
