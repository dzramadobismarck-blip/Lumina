"""Forecasting of learners' term scores. Pure numpy/pandas, so it runs anywhere and can be tested without the web app.

How it works (plain language):
  1. For each learner and subject we take the term-by-term final scores (%).
  2. Candidate methods: repeat last score, learner average, smoothed score, class average, and a "shrunk trend"
     (recent weighted trend, damped, and pulled toward the class average when the learner has few terms).
  3. The school's own history is used to test every method (each past term is predicted from the terms before it);
     the method with the smallest average error is used, and that error sets the prediction range.
With little history the system says so (confidence "low") and the range is wide.
"""
import numpy as np, pandas as pd
from analytics import stanine_grades, bece_aggregate

Z80 = 1.2816          # 80% prediction range
PHI = 0.6             # damping of trends
MODELS = ("shrunk_trend", "naive", "mean", "ses", "class_mean")
DEFAULT_SD = 9.0      # points, used until enough history exists to measure real error
MIN_BACKTEST = 30     # past predictions needed before the method is chosen from data

def _damp(h): return sum(PHI ** k for k in range(1, h + 1))

def predict_series(y, h=1, cohort_mean=None, tau=1.5, model="shrunk_trend"):
    y = np.asarray(y, float); n = len(y)
    if n == 0: return cohort_mean
    if model == "naive": p = y[-1]
    elif model == "mean": p = y.mean()
    elif model == "class_mean": p = cohort_mean if cohort_mean is not None else y.mean()
    elif model == "ses":
        lvl = y[0]
        for v in y[1:]: lvl = 0.6 * v + 0.4 * lvl
        p = lvl
    else:
        if n >= 3:
            m = min(n, 4); yy = y[-m:]; x = np.arange(m); wts = 0.7 ** np.arange(m - 1, -1, -1)
            b, a = np.polyfit(x, yy, 1, w=np.sqrt(wts)); base, slope = a + b * (m - 1), b
        elif n == 2: base, slope = 0.65 * y[1] + 0.35 * y[0], 0.0
        else: base, slope = y[0], 0.0
        raw = base + slope * _damp(h)
        w = n / (n + tau)
        p = w * raw + (1 - w) * cohort_mean if cohort_mean is not None else raw
    return float(np.clip(p, 0, 100))

def estimate_tau(series):
    """Empirical-Bayes weight: how much a learner's own history is trusted against the class average."""
    within = [np.diff(s) for s in series if len(s) >= 2]
    if len(series) < 10 or not within: return 1.5
    vw = float(np.mean(np.concatenate(within) ** 2) / 2)
    means = np.array([np.mean(s) for s in series]); nbar = np.mean([len(s) for s in series])
    vb = max(float(means.var()) - vw / nbar, 1e-6)
    return float(np.clip(vw / vb, 0.3, 8.0))

class Forecaster:
    """long: DataFrame with columns sid, class_name, subject, t (integer term index, increasing), pct."""
    def __init__(self, long):
        self.long = long.sort_values("t"); self.series = {}; self.cls = {}; self.by_sid = {}
        for (sid, sub), g in self.long.groupby(["sid", "subject"]):
            self.series[(sid, sub)] = (g.t.to_numpy(), g.pct.to_numpy(float)); self.cls[(sid, sub)] = g.class_name.iloc[-1]; self.by_sid.setdefault(sid, []).append((sid, sub))
        self.cm = self.long.groupby(["class_name", "subject", "t"]).pct.mean().to_dict()
        self.tau = estimate_tau([v[1] for v in self.series.values()])
        self.stats = self._backtest(); self.model = self.stats["chosen"]; self.sd = self.stats["sd"]

    def _cohort(self, key, t): return self.cm.get((self.cls[key], key[1], t))

    def _backtest(self):
        errs = {m: [] for m in MODELS}
        for key, (ts, ys) in self.series.items():
            for k in range(1, len(ys)):
                cm = self.cm.get((self.cls[key], key[1], ts[k - 1]))
                for m in MODELS: errs[m].append(predict_series(ys[:k], 1, cm, self.tau, m) - ys[k])
        n = len(errs["naive"])
        if n == 0: return dict(n=0, chosen="shrunk_trend", sd=DEFAULT_SD, mae={}, measured=False, tau=self.tau)
        mae = {m: float(np.mean(np.abs(e))) for m, e in errs.items()}
        chosen = min(mae, key=mae.get) if n >= MIN_BACKTEST else "shrunk_trend"
        rmse = float(np.sqrt(np.mean(np.square(errs[chosen]))))
        return dict(n=n, chosen=chosen, sd=max(rmse, 4.0) if n >= MIN_BACKTEST else DEFAULT_SD, mae={k: round(v, 2) for k, v in mae.items()}, measured=n >= MIN_BACKTEST, tau=round(self.tau, 2))

    def confidence(self, n_terms):
        return "low" if n_terms <= 1 else "limited" if n_terms == 2 else ("fair" if not self.stats["measured"] or n_terms == 3 else "good")

    def learner(self, sid, h=1):
        """Predicted scores for the next h-th term, per subject, with an 80% range."""
        out = []
        for (s, sub) in sorted(self.by_sid.get(sid, []), key=lambda k: k[1]):
            ts, ys = self.series[(s, sub)]
            cm = self._cohort((s, sub), ts[-1]); p = predict_series(ys, h, cm, self.tau, self.model)
            sd = self.sd * np.sqrt(1 + 0.35 * (h - 1)); lo, hi = max(0.0, p - Z80 * sd), min(100.0, p + Z80 * sd)
            out.append(dict(subject=sub, history=[round(float(v), 1) for v in ys], last=round(float(ys[-1]), 1), predicted=round(p, 1), low=round(lo, 1), high=round(hi, 1),
                            change=round(p - float(ys[-1]), 1), class_average=None if cm is None else round(float(cm), 1), terms_of_data=len(ys), confidence=self.confidence(len(ys))))
        return out

    def overall(self, rows):
        if not rows: return None
        last = float(np.mean([r["last"] for r in rows])); pred = float(np.mean([r["predicted"] for r in rows]))
        lo = float(np.mean([r["low"] for r in rows])); hi = float(np.mean([r["high"] for r in rows]))
        trend = "improving" if pred - last >= 3 else "declining" if pred - last <= -3 else "steady"
        return dict(last=round(last, 1), predicted=round(pred, 1), low=round(lo, 1), high=round(hi, 1), change=round(pred - last, 1), trend=trend)

def risk_flags(rows, pass_mark=40.0):
    flags = []
    for r in rows:
        if r["predicted"] < pass_mark: flags.append(dict(subject=r["subject"], level="high", reason=f"predicted {r['predicted']}% is below the pass mark of {pass_mark:g}%"))
        elif r["low"] < pass_mark and r["change"] < 0: flags.append(dict(subject=r["subject"], level="watch", reason=f"could fall below {pass_mark:g}% (range {r['low']}-{r['high']}%) and is trending down"))
        elif r["change"] <= -8: flags.append(dict(subject=r["subject"], level="watch", reason=f"predicted to drop {abs(r['change'])} points"))
    return flags


def predicted_aggregates(class_pred, target=None, which=None):
    """BECE-style aggregate (4 core + best 2 others, lower is better) from predicted scores, graded relative to the class as in the term analysis.
    class_pred: list of dicts sid, subject, pct, low, high. To get a best or worst case for one learner, pass target=sid and which='high' or 'low'."""
    df = pd.DataFrame(class_pred)
    if target is not None and which: df.loc[df.sid == target, "pct"] = df.loc[df.sid == target, which]
    df["stanine"] = df.groupby("subject").pct.transform(stanine_grades)
    return {sid: bece_aggregate(dict(zip(x.subject, x.stanine))) for sid, x in df.groupby("sid")}
