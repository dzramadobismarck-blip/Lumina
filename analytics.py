
import numpy as np, pandas as pd
from datetime import date, timedelta

def grade_for(pct, bounds):
    """Highest band whose minimum the score reaches (so scores between bands, like 79.995, still land in a band)."""
    ok = [b for b in bounds if pct >= b[0]]
    return max(ok, key=lambda b: b[0])[2] if ok else min(bounds, key=lambda b: b[0])[2]

# NaCCA levels of proficiency (National Pre-Tertiary Learning Assessment Framework)
DEFAULT_BOUNDS = [(80, 100, "HP"), (66, 79.99, "P"), (50, 65.99, "AP"), (0, 49.99, "D")]
NACCA_LEVELS = {"HP": "Highly proficient", "P": "Proficient", "AP": "Approaching proficiency", "D": "Developing"}

def subject_stats(df):
    """df columns: student, subject, marks, max_marks, pass_marks"""
    g = df.groupby("subject")
    out = g["marks"].agg(avg="mean", median="median", std="std", highest="max", lowest="min")
    out["pass_pct"] = g.apply(lambda x: (x.marks >= x.pass_marks).mean() * 100)
    return out.round(2)

def rank_students(df, bounds=None):
    t = df.groupby("student").agg(total=("marks","sum"), maxm=("max_marks","sum"))
    t["percentage"] = (t.total / t.maxm * 100).round(2)
    t["grade"] = t.percentage.apply(lambda p: grade_for(p, bounds or DEFAULT_BOUNDS))
    t["rank"] = t.total.rank(ascending=False, method="min").astype(int)
    return t.sort_values("rank")

def trend(df_terms):
    """df_terms columns: student, term, percentage -> change vs previous term"""
    p = df_terms.pivot(index="student", columns="term", values="percentage").sort_index(axis=1)
    p["change"] = p.iloc[:, -1] - p.iloc[:, -2]
    return p

def at_risk(trend_df, attendance_pct, drop=15, min_att=75):
    d = trend_df.join(attendance_pct.rename("attendance"))
    d["at_risk"] = (d.change <= -drop) | (d.attendance < min_att)
    return d

def grade_distribution(df, bounds=None):
    df = df.assign(pct=df.marks / df.max_marks * 100)
    df["grade"] = df.pct.apply(lambda p: grade_for(p, bounds or DEFAULT_BOUNDS))
    return df.pivot_table(index="subject", columns="grade", values="student", aggfunc="count", fill_value=0)

if __name__ == "__main__":
    rng = np.random.default_rng(1)
    rows = [(f"S{i:02d}", s, float(np.clip(rng.normal(65, 15), 0, 100)), 100, 40)
            for i in range(30) for s in ["Math","Science","English"]]
    df = pd.DataFrame(rows, columns=["student","subject","marks","max_marks","pass_marks"])
    print(subject_stats(df)); print(rank_students(df).head()); print(grade_distribution(df))


def attendance_pct(att_df):
    """att_df columns: student, status (P/A/L). Late counts as present."""
    return att_df.assign(p=att_df.status.isin(["P", "L"])).groupby("student").p.mean().mul(100).round(1)

def term_trend(res_df):
    """res_df columns: student, exam_order, marks, max_marks -> percentage per exam and change vs previous"""
    g = res_df.groupby(["student", "exam_order"]).agg(m=("marks", "sum"), x=("max_marks", "sum"))
    g["percentage"] = (g.m / g.x * 100).round(2)
    p = g.percentage.unstack().sort_index(axis=1)
    if p.shape[1] >= 2: p["change"] = (p.iloc[:, -1] - p.iloc[:, -2]).round(2)
    return p


from bisect import bisect_right
CORE_SUBJECTS = ["English Language", "Mathematics", "Integrated Science", "Social Studies"]
STANINE_CUTOFFS = [4, 11, 23, 40, 60, 77, 89, 96]   # cumulative % of candidates from the top: 4,7,12,17,20,17,12,7,4

def stanine_grades(scores):
    """WAEC-style stanine: 1 = top 4% ... 9 = bottom 4%. Ties share a grade (mid-rank)."""
    s = pd.Series(scores, dtype=float); n = s.notna().sum(); out = pd.Series(index=s.index, dtype="float")
    if n == 0: return out
    vals = s.dropna()
    for i, v in vals.items():
        higher = (vals > v).sum(); equal = (vals == v).sum()
        out[i] = bisect_right(STANINE_CUTOFFS, (higher + equal / 2) / n * 100) + 1
    return out

def bece_aggregate(grades, core=CORE_SUBJECTS):
    """grades: {subject: stanine}. Four core subjects + best two others. Range 6 (best) to 54. None if incomplete."""
    if any(c not in grades or pd.isna(grades[c]) for c in core): return None
    electives = sorted(int(v) for k, v in grades.items() if k not in core and not pd.isna(v))
    if len(electives) < 2: return None
    return int(sum(grades[c] for c in core) + sum(electives[:2]))


def combine_term(comp, stored, level_key):
    """comp: one row per (student, subject, kind) with msum and xsum (marks and maximum, summed over that kind's assessments), passp, absent.
    All SBA kinds (exercise, test, project) are pooled: total marks / total maximum, then scaled to the SBA share (default 30).
    The exam is scaled to its share (default 70). With school weights set, the SBA share is the sum of the SBA weights.
    A part with no marks is dropped and the remaining shares are rescaled."""
    keys = ["sid", "student", "class_name", "subject"]; out = []
    for k, g in comp.groupby(keys):
        w = stored.get(level_key(k[2])) or stored.get("all")
        sba = g[g.kind != "exam"]; ex = g[g.kind == "exam"]
        sba_w, exam_w = (sum(float(w.get(kd, 0) or 0) for kd in ("group_work", "class_test", "project")), float(w.get("exam", 0) or 0)) if w else (30.0, 70.0)
        parts = {}
        if len(sba) and sba.xsum.sum() > 0: parts["sba"] = (sba.msum.sum() / sba.xsum.sum() * 100, sba_w, sba.passp.mean())
        if len(ex) and ex.xsum.sum() > 0: parts["exam"] = (ex.msum.sum() / ex.xsum.sum() * 100, exam_w, ex.passp.mean())
        tot = sum(p[1] for p in parts.values())
        if not parts: continue
        if not tot: parts = {n: (p[0], 1.0, p[2]) for n, p in parts.items()}; tot = float(len(parts))
        sh = {n: p[1] / tot for n, p in parts.items()}
        absent_exam = bool(ex["absent"].any()) if "absent" in g.columns and len(ex) else False
        out.append(dict(zip(keys, k), marks=round(sum(parts[n][0] * sh[n] for n in parts), 2), max_marks=100.0,
                        pass_marks=round(sum(parts[n][2] * sh[n] for n in parts), 2),
                        sba_score=round(parts["sba"][0] * sh["sba"], 2) if "sba" in parts else None,
                        exam_score=round(parts["exam"][0] * sh["exam"], 2) if "exam" in parts else None,
                        sba_max=round(sh.get("sba", 0) * 100), exam_max=round(sh.get("exam", 0) * 100), absent_exam=absent_exam))
    return pd.DataFrame(out)


# NaCCA: CAT 1 ends week 4, CAT 2 ends week 8, CAT 3 ends week 11 or 12, CAT 4 is a project over an extended period.
CAT_DUE_WEEKS = [(4, 4), (8, 8), (11, 12), (None, None)]
def cat_due_dates(start):
    """start: first day of term (date). 'End of week n' is the last day of the n-th block of seven days."""
    out = []
    for due, window in CAT_DUE_WEEKS:
        out.append(dict(due=start + timedelta(days=7 * due - 1) if due else None, window_end=start + timedelta(days=7 * window - 1) if window else None))
    return out

def cat_status(due, today, done):
    if done: return "done"
    if due is None: return "ongoing"
    days = (due - today).days
    return "overdue" if days < 0 else "due_soon" if days <= 7 else "upcoming"
