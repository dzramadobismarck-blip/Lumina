"""Smart search for Lumina. Runs on your own server; nothing is sent to any outside service."""
import re
from datetime import date, timedelta

STOP = set("""show me list find search all of in the who are is were was a an for students student pupils pupil learners learner class with and to whose what which
how many did do has have had name names this last their his her please get give on at by number there any""".split())
SEX_F = {"girl", "girls", "female", "females"}
SEX_M = {"boy", "boys", "male", "males"}
ABSENT = {"absent", "absentees", "absence", "absences", "missing"}
LATE = {"late", "lateness", "latecomers"}
GUARD = {"guardian", "guardians", "contact", "contacts", "phone", "parent", "parents", "number"}
HEALTH = {"health", "medical", "condition", "conditions", "sick", "allergy", "allergies", "asthma"}
HOME = {"hometown", "town"}
DOCS = {"document", "documents", "file", "files", "policy", "policies", "circular", "circulars", "minutes"}
TEACH = {"teacher", "teachers", "staff"}
NONE_VALUES = {"", "none", "nil", "n/a", "na", "no", "-"}
CLASS_RE = re.compile(r"\b(kg|basic|class|b)\s*-?\s*(\d{1,2})\b", re.I)


def week_start(d):
    return d - timedelta(days=d.weekday())


def parse_query(q, today=None):
    today = today or date.today()
    text = " ".join((q or "").lower().split())[:200]
    out = dict(raw=q or "", class_name=None, sex=None, status=None, start=None, end=None, window="",
               guardian=False, health=False, home=False, docs=False, teachers=False, words=[])
    m = CLASS_RE.search(text)
    if m:
        kind, n = m.group(1).lower(), int(m.group(2))
        out["class_name"] = f"KG {n}" if kind == "kg" else f"Basic {n}"
        text = text[:m.start()] + " " + text[m.end():]
    if "last week" in text:
        s = week_start(today) - timedelta(days=7); out.update(start=s, end=s + timedelta(days=6), window="last week"); text = text.replace("last week", " ")
    elif "this week" in text:
        out.update(start=week_start(today), end=today, window="this week"); text = text.replace("this week", " ")
    elif "this month" in text:
        out.update(start=today.replace(day=1), end=today, window="this month"); text = text.replace("this month", " ")
    elif "yesterday" in text:
        y = today - timedelta(days=1); out.update(start=y, end=y, window="yesterday"); text = text.replace("yesterday", " ")
    elif "today" in text:
        out.update(start=today, end=today, window="today"); text = text.replace("today", " ")
    words = re.findall(r"[a-z0-9]+(?:'[a-z]+)?", text)
    rest = []
    for w in words:
        if w in SEX_F: out["sex"] = "F"
        elif w in SEX_M: out["sex"] = "M"
        elif w in ABSENT: out["status"] = "A"
        elif w in LATE: out["status"] = "L"
        elif w in GUARD: out["guardian"] = True
        elif w in HEALTH: out["health"] = True
        elif w in HOME: out["home"] = True
        elif w in DOCS: out["docs"] = True
        elif w in TEACH: out["teachers"] = True
        elif w not in STOP: rest.append(w)
    out["words"] = rest
    if out["status"] and not out["start"]:
        out.update(start=today, end=today, window="today")
    return out


def describe(p):
    bits = []
    if p["docs"]: bits.append("documents")
    elif p["teachers"]: bits.append("teachers")
    else:
        bits.append({"F": "girls", "M": "boys"}.get(p["sex"], "learners"))
    if p["class_name"]: bits.append("in " + p["class_name"])
    if p["status"]: bits.append({"A": "absent", "L": "late"}[p["status"]] + " " + p["window"])
    if p["health"]: bits.append("with a health condition")
    if p["words"]: bits.append("matching '" + " ".join(p["words"]) + "'")
    return " ".join(bits)


def install(app, g):
    """Call once at the bottom of app.py: search.install(app, globals())"""
    from fastapi import Depends, Request
    from sqlalchemy import select, or_, func
    from learner import age_text
    Student, Attendance, SchoolDocument = g["Student"], g["Attendance"], g["SchoolDocument"]
    TeacherAssignment, ClassTeacher, User, Subject, School = g["TeacherAssignment"], g["ClassTeacher"], g["User"], g["Subject"], g["School"]
    db, current_user = g["db"], g["current_user"]
    MAX = 50

    def role_of(u): return "admin" if u.role == "headteacher" else u.role

    @app.get("/search")
    def search(q: str, request: Request, u=Depends(current_user), s=Depends(db)):
        p = parse_query(q)
        role = role_of(u)
        try: g["write_audit"](u.id, u.school_id, "SEARCH", "q:" + (q or "")[:150], 200, g["client_ip"](request))
        except Exception: pass
        res = dict(q=q, interpreted=describe(p), notes=[])
        if not (q or "").strip(): return dict(res, kind="none", columns=[], rows=[], notes=["Type what you are looking for."])

        if role in ("admin", "teacher", "parent", "student") and p["docs"]:
            allowed = {"admin": ("head", "staff", "all"), "teacher": ("staff", "all")}.get(role, ("all",))
            qs = s.query(SchoolDocument).filter(SchoolDocument.school_id == u.school_id, SchoolDocument.audience.in_(allowed))
            for w in p["words"]: qs = qs.filter(or_(SchoolDocument.name.ilike(f"%{w}%"), SchoolDocument.category.ilike(f"%{w}%")))
            rows = [dict(id=d.id, name=d.name, category=d.category, uploaded=(d.uploaded_at or "")[:10]) for d in qs.order_by(SchoolDocument.name).limit(MAX)]
            return dict(res, kind="documents", columns=["name", "category", "uploaded"], rows=rows)

        if p["teachers"]:
            if role != "admin": return dict(res, kind="teachers", columns=[], rows=[], notes=["Only the headteacher can search staff."])
            qs = s.query(User).filter_by(school_id=u.school_id, role="teacher")
            for w in p["words"]: qs = qs.filter(or_(User.name.ilike(f"%{w}%"), User.email.ilike(f"%{w}%")))
            subj = {x.id: x.name for x in s.query(Subject).filter_by(school_id=u.school_id)}
            rows = []
            for t in qs.limit(MAX):
                a = s.query(TeacherAssignment).filter_by(user_id=t.id).all()
                rows.append(dict(name=t.name or t.email, email=t.email, teaches="; ".join(f"{x.class_name}: {subj.get(x.subject_id, 'all subjects')}" for x in a)))
            return dict(res, kind="teachers", columns=["name", "email", "teaches"], rows=rows)

        if role not in ("admin", "teacher", "parent", "student"):
            try: schools = g["scope_schools"](s, u)
            except Exception: return dict(res, kind="schools", columns=[], rows=[], notes=["Search is not available for this role."])
            words = p["words"]
            rows = [dict(id=x.id, school=x.name) for x in schools if all(w in (x.name or "").lower() for w in words)][:MAX]
            return dict(res, kind="schools", columns=["school"], rows=rows, notes=["Learner records are not searchable at this level."])

        mine = set(); full = set()
        if role == "teacher":
            for a in s.query(TeacherAssignment).filter_by(user_id=u.id):
                mine.add(a.class_name)
                if a.subject_id is None: full.add(a.class_name)
            for c in s.query(ClassTeacher).filter_by(user_id=u.id): mine.add(c.class_name); full.add(c.class_name)
        sensitive = p["guardian"] or p["health"] or p["home"]
        if role == "teacher":
            scope = full if sensitive else mine
            if sensitive: res["notes"].append("Guardian, health and hometown details are shown for the class you are class teacher of.")
            if p["class_name"] and p["class_name"] not in scope:
                return dict(res, kind="learners", columns=[], rows=[], notes=["You do not have access to that class."])
        if role in ("parent", "student"):
            kids = {x.id: x for x in g["allowed_students"](u, s)}
            studs = list(kids.values())
            if p["class_name"]: studs = [x for x in studs if x.class_name == p["class_name"]]
            if p["sex"]: studs = [x for x in studs if (x.sex or "")[:1].upper() == p["sex"]]
            for w in p["words"]: studs = [x for x in studs if w in (x.name or "").lower() or w in (x.admission_no or "").lower()]
            rows = [dict(id=x.id, name=x.name, admission_no=x.admission_no, class_name=x.class_name) for x in studs[:MAX]]
            return dict(res, kind="learners", columns=["name", "admission_no", "class_name"], rows=rows, notes=["You can only search your own children."])

        qs = s.query(Student).filter(Student.school_id == u.school_id)
        if role == "teacher": qs = qs.filter(Student.class_name.in_(list(scope) or ["-"]))
        if p["class_name"]: qs = qs.filter(Student.class_name == p["class_name"])
        if p["sex"]: qs = qs.filter(func.upper(func.substr(Student.sex, 1, 1)) == p["sex"])
        if p["health"]: qs = qs.filter(Student.health_condition.isnot(None), func.lower(func.trim(Student.health_condition)).notin_(list(NONE_VALUES)))
        for w in p["words"]: qs = qs.filter(or_(Student.name.ilike(f"%{w}%"), Student.admission_no.ilike(f"%{w}%")))
        counts = {}
        if p["status"]:
            sub = select(Attendance.student_id).where(Attendance.status == p["status"], Attendance.day >= p["start"].isoformat(), Attendance.day <= p["end"].isoformat())
            qs = qs.filter(Student.id.in_(sub))
            for sid, n in s.query(Attendance.student_id, func.count(Attendance.id)).filter(Attendance.status == p["status"], Attendance.day >= p["start"].isoformat(), Attendance.day <= p["end"].isoformat()).group_by(Attendance.student_id):
                counts[sid] = n
        total = qs.count()
        cols = ["name", "admission_no", "class_name", "sex", "age"]
        if p["status"]: cols.append("days_" + ("absent" if p["status"] == "A" else "late"))
        if p["guardian"]: cols += ["guardian_name", "guardian_contact"]
        if p["health"]: cols.append("health_condition")
        if p["home"]: cols.append("home_town")
        rows = []
        for x in qs.order_by(Student.class_name, Student.name).limit(MAX):
            r = dict(id=x.id, name=x.name, admission_no=x.admission_no, class_name=x.class_name, sex=x.sex or "", age=age_text(x.date_of_birth) if x.date_of_birth else "")
            if p["status"]: r[cols[5]] = counts.get(x.id, 0)
            if p["guardian"]: r.update(guardian_name=x.guardian_name or "", guardian_contact=x.guardian_contact or "")
            if p["health"]: r["health_condition"] = x.health_condition or ""
            if p["home"]: r["home_town"] = x.home_town or ""
            rows.append(r)
        if total > MAX: res["notes"].append(f"Showing the first {MAX} of {total}. Add more words to narrow the search.")
        res["total"] = total
        return dict(res, kind="learners", columns=cols, rows=rows)
