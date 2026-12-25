"""Register totals: days each learner attended, and attendances by boys and girls, for a week, a month or a term. No web framework needed."""
from collections import OrderedDict
from datetime import date, timedelta

def attended(status): return status in ("P", "L")      # present or late counts as having come to school

def week_start(d): return d - timedelta(days=d.weekday())

def group_weeks(days):
    out = OrderedDict()
    for d in days: out.setdefault(week_start(d), []).append(d)
    return out

def group_months(days):
    out = OrderedDict()
    for d in days: out.setdefault(d.strftime("%Y-%m"), []).append(d)
    return out

def missing_sex(learners): return [x["name"] for x in learners if x.get("sex") not in ("M", "F")]

def totals(learners, marks, days):
    """learners: dicts id, name, sex ('M'/'F'/None). marks: {(learner_id, 'YYYY-MM-DD'): 'P'|'L'|'A'}. days: school days (dates) in the period.
    Returns each learner's days attended, the boys' and girls' totals, and attendance on each day."""
    keys = [d.isoformat() for d in days]; rows = []
    for x in learners:
        st = [marks.get((x["id"], k)) for k in keys]
        p, l, a = st.count("P"), st.count("L"), st.count("A")
        rows.append(dict(student_id=x["id"], name=x["name"], sex=x.get("sex"), present=p, late=l, absent=a, unmarked=st.count(None), days_attended=p + l,
                         pct=round((p + l) / len(keys) * 100, 1) if keys else None, marks=st))
    def group(sex):
        g = [r for r in rows if r["sex"] == sex]
        return dict(on_roll=len(g), days_attended=sum(r["days_attended"] for r in g))
    boys, girls = group("M"), group("F"); n = len(rows); unknown = [r["name"] for r in rows if r["sex"] not in ("M", "F")]
    per_day = []
    for i, k in enumerate(keys):
        b = sum(1 for r in rows if r["sex"] == "M" and r["marks"][i] in ("P", "L")); g = sum(1 for r in rows if r["sex"] == "F" and r["marks"][i] in ("P", "L"))
        per_day.append(dict(day=k, boys=b, girls=g, total=b + g))
    total = boys["days_attended"] + girls["days_attended"]
    return dict(school_days=len(keys), days=keys, learners=rows, boys=boys, girls=girls, total_days_attended=total, on_roll=n, sex_not_recorded=unknown,
                average_daily_attendance=round(total / len(keys), 1) if keys else None, per_day=per_day)
