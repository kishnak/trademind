"""Re-fit using only completed sessions. All model scores are expected net basis points."""
from collections import defaultdict, deque
from statistics import fmean

import numpy as np

from ..research import estimate
from .signals import FEATURES

WINDOW = 60
MIN_LABELS = 500
MIN_DAYS = 20


class RollingModel:
    def __init__(self):
        self.days = deque(maxlen=WINDOW)
        self.when = self.model = None
        self.eligible = {}

    def observe(self, day, picks, outcomes):
        if self.days and self.days[-1][0] >= day:
            raise ValueError("Training dates must be increasing")
        rows = [(p.features, p.idea.setup, y) for p, y in zip(picks, outcomes, strict=True)
                if y is not None]
        if rows and (not np.isfinite([r[2] for r in rows]).all() or
                     not np.isfinite([r[0] for r in rows]).all()):
            raise ValueError("Non-finite observations")
        self.days.append((day, rows))
        self.when = None

    def fit_before(self, day):
        if self.days and self.days[-1][0] >= day:
            raise ValueError("Training data must end before prediction day")
        x, y, samples = [], [], defaultdict(list)
        for _, rows in self.days:
            within = defaultdict(list)
            for features, name, outcome in rows:
                x.append(features)
                y.append(outcome)
                within[name].append(outcome)
            for name, values in within.items():
                samples[name].append(fmean(values))
        active = sum(bool(rows) for _, rows in self.days)
        self.prior = fmean(y) if y else None
        self.eligible = estimate(samples)
        self.trained_through = self.days[-1][0] if self.days else None
        self.when, self.model = day, None
        if len(y) >= MIN_LABELS and active >= MIN_DAYS:
            from sklearn.ensemble import HistGradientBoostingRegressor
            from threadpoolctl import threadpool_limits
            with threadpool_limits(limits=1):
                self.model = HistGradientBoostingRegressor(
                    max_iter=35, learning_rate=.06, max_leaf_nodes=7, min_samples_leaf=90,
                    l2_regularization=20, early_stopping=False, random_state=17).fit(x, y)
        return dict(trained_through=str(self.trained_through), training_examples=len(y),
                    active_days=active, fitted=self.model is not None, eligible=sorted(self.eligible))

    def predict(self, day, picks):
        if day != self.when or (self.days and self.days[-1][0] >= day):
            raise ValueError("Refit with prior sessions before scoring")
        if self.model is None or not picks:
            return [None] * len(picks)
        from threadpoolctl import threadpool_limits
        data = np.asarray([p.features for p in picks])
        if data.shape[1] != len(FEATURES) or not np.isfinite(data).all():
            raise ValueError("Bad model inputs")
        with threadpool_limits(limits=1):
            values = self.model.predict(data)
        if not np.isfinite(values).all():
            raise ValueError("Bad predictions")
        return values.tolist()


def ranked(picks, predictions, eligible, mode):
    """Fully separate diagnostic routes from model-approved simulated entries."""
    pairs = list(zip(picks, predictions, strict=True))
    if mode in ("approved", "positive"):
        pairs = [(p, y) for p, y in pairs if y is not None and y > 0 and
                 (mode == "positive" or p.idea.setup in eligible)]
    if mode == "rules-approved":
        pairs = [(p, y) for p, y in pairs if p.idea.setup in eligible]
    if mode in ("rules", "rules-approved"):
        key = lambda pair: (pair[0].bar, -pair[0].idea.strength, pair[0].idea.key)
    elif mode in ("ml", "approved", "positive"):
        pairs = [(p, y) for p, y in pairs if y is not None]
        key = lambda pair: (pair[0].bar, -pair[1], -pair[0].idea.strength, pair[0].idea.key)
    else:
        raise ValueError("Unknown ranking rule")
    return [p for p, _ in sorted(pairs, key=key)]
