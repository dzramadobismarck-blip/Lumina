"""Learner profile rules: validation, age and completeness. No web framework needed."""
import re
from datetime import date, datetime

HEALTH_CONDITIONS = ["None", "Asthma", "Allergy", "Sickle cell disease", "Epilepsy", "Diabetes", "Sight problem", "Hearing impairment", "Physical disability", "Learning difficulty", "Heart condition"]
_NO_CONDITION = {"none", "nil", "no", "n/a", "na", "not applicable", "healthy", "none known"}

def canonical_health(v):
    """'asthma' -> 'Asthma', 'nil' -> 'None'. Anything else the school types is kept as written."""
    t = " ".join(str(v).split()); low = t.lower()
    if low in _NO_CONDITION: return "None"
    for c in HEALTH_CONDITIONS:
        if low == c.lower(): return c
    return t

REQUIRED = ("admission_year", "date_of_birth", "sex", "health_condition", "home_town", "guardian_name", "guardian_contact")
LABELS = {"admission_year": "admission year", "date_of_birth": "date of birth", "sex": "sex", "health_condition": "health condition",
          "home_town": "home town", "guardian_name": "name of guardian", "guardian_contact": "contact of guardian"}

def parse_date(v):
    v = str(v).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try: return datetime.strptime(v, fmt).date()
        except ValueError: pass
    return None

def age_on(dob, today=None):
    """(years, months) between an ISO date of birth and today."""
    d = parse_date(dob) if not isinstance(dob, date) else dob
    if not d: return None
    t = today or date.today(); months = (t.year - d.year) * 12 + t.month - d.month - (t.day < d.day)
    return months // 12, months % 12

def age_text(dob, today=None):
    a = age_on(dob, today)
    if a is None: return ""
    y, m = a
    return f"{y} year{'s' if y != 1 else ''}" + (f" {m} month{'s' if m != 1 else ''}" if m else "")

def clean_phone(v):
    p = re.sub(r"[\s\-().]", "", str(v))
    if p.startswith("+233"): p = "0" + p[4:]
    elif p.startswith("233") and len(p) == 12: p = "0" + p[3:]
    return p if re.fullmatch(r"0\d{9}", p) else None

def clean_profile(raw, today=None):
    """Validate whichever profile fields are present (empty ones are skipped). Returns (clean, errors)."""
    t = today or date.today(); out, errs = {}, []
    g = lambda k: ("" if raw.get(k) is None else str(raw.get(k))).strip()
    if g("date_of_birth"):
        d = parse_date(g("date_of_birth"))
        if not d: errs.append("date of birth must look like 2015-03-27 or 27/03/2015")
        elif d > t: errs.append("date of birth cannot be in the future")
        elif not 2 <= age_on(d, t)[0] <= 25: errs.append("date of birth gives an age outside 2 to 25 years")
        else: out["date_of_birth"] = d.isoformat()
    if g("admission_year"):
        try: y = int(float(g("admission_year")))
        except ValueError: y = None
        if y is None or not 1980 <= y <= t.year + 1: errs.append(f"admission year must be between 1980 and {t.year + 1}")
        elif "date_of_birth" in out and y < int(out["date_of_birth"][:4]): errs.append("admission year cannot be before the year of birth")
        else: out["admission_year"] = y
    if g("sex"):
        s = {"m": "M", "male": "M", "boy": "M", "f": "F", "female": "F", "girl": "F"}.get(g("sex").lower())
        if s: out["sex"] = s
        else: errs.append("sex must be Male or Female")
    if g("guardian_contact"):
        p = clean_phone(g("guardian_contact"))
        if p: out["guardian_contact"] = p
        else: errs.append("guardian contact must be a 10-digit phone number such as 0240000000 (or +233240000000)")
    for k, n in (("health_condition", 200), ("home_town", 100), ("guardian_name", 100)):
        if g(k):
            if len(g(k)) > n: errs.append(f"{LABELS[k]} must be {n} characters or fewer")
            else: out[k] = canonical_health(g(k)) if k == "health_condition" else g(k)
    return out, errs

def missing_fields(student, today=None):
    """Names of required profile fields not yet filled in. student: object or dict."""
    get = (lambda k: student.get(k)) if isinstance(student, dict) else (lambda k: getattr(student, k, None))
    return [LABELS[k] for k in REQUIRED if get(k) in (None, "")]

def profile(x, today=None):
    miss = missing_fields(x)
    return dict(id=x.id, admission_no=x.admission_no, name=x.name, class_name=x.class_name, admission_year=x.admission_year, date_of_birth=x.date_of_birth,
                age=(age_on(x.date_of_birth, today) or (None,))[0], age_text=age_text(x.date_of_birth, today), sex=x.sex, health_condition=x.health_condition,
                home_town=x.home_town, guardian_name=x.guardian_name, guardian_contact=x.guardian_contact, complete=not miss, missing=miss)
