
import csv, io

def _reader(text):
    text = text.lstrip("\ufeff")
    return csv.DictReader(io.StringIO(text))

def parse_students(text, allowed_classes, existing):
    """Required columns: admission_no,name,class_name. Optional: admission_year,date_of_birth,sex,health_condition,home_town,guardian_name,guardian_contact."""
    from learner import clean_profile
    rows, errors, seen = [], [], set(existing)
    r = _reader(text)
    need = {"admission_no", "name", "class_name"}
    if not r.fieldnames or not need <= {h.strip() for h in r.fieldnames}:
        return [], [{"row": 1, "error": "Header must be: admission_no,name,class_name (optional: admission_year,date_of_birth,sex,health_condition,home_town,guardian_name,guardian_contact)"}]
    for n, row in enumerate(r, start=2):
        row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
        if not any(row.values()): continue
        err = None; clean = {}
        if not row["admission_no"] or not row["name"]: err = "admission_no and name are required"
        elif row["class_name"] not in allowed_classes: err = f"class_name must be one of: {', '.join(allowed_classes)}"
        elif row["admission_no"] in seen: err = "duplicate admission_no"
        else:
            clean, errs = clean_profile(row)
            if errs: err = "; ".join(errs)
        if err: errors.append({"row": n, "error": err})
        else: seen.add(row["admission_no"]); rows.append({"admission_no": row["admission_no"], "name": row["name"], "class_name": row["class_name"], **clean})
    return rows, errors

def parse_teachers(text, existing_emails):
    """assignments column: 'Basic 4' for KG/primary class teachers or 'Basic 7:Mathematics;Basic 8:Mathematics*' for JHS (a trailing * also makes the teacher that JHS class's class teacher)"""
    rows, errors, seen = [], [], {e.lower() for e in existing_emails}
    r = _reader(text)
    if not r.fieldnames or not {"name", "email"} <= {h.strip() for h in r.fieldnames}:
        return [], [{"row": 1, "error": "Header must include: name,email (optional: phone,password,assignments)"}]
    for n, row in enumerate(r, start=2):
        row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
        if not any(row.values()): continue
        email = row.get("email", "").lower()
        if not row.get("name") or "@" not in email: errors.append({"row": n, "error": "valid name and email required"}); continue
        if email in seen: errors.append({"row": n, "error": "duplicate email"}); continue
        if row.get("password") and len(row["password"]) < 8: errors.append({"row": n, "error": "password must be 8+ characters"}); continue
        items = []
        for part in filter(None, (p.strip() for p in row.get("assignments", "").split(";"))):
            ct = part.endswith("*"); part = part.rstrip("*").strip()      # a trailing * makes the teacher the JHS class teacher
            c, _, sj = part.partition(":"); items.append({"class_name": c.strip(), "subject": sj.strip(), "class_teacher": ct})
        seen.add(email); rows.append({**row, "email": email, "items": items})
    return rows, errors
