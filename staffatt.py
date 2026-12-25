"""Teacher attendance rules, without the web framework."""
from datetime import date, timedelta

STATUSES = {"P": "Present", "L": "Late", "A": "Absent"}
MAX_WEEKS = 20

def term_end(start, weeks):
    """Last day of the term: the end of the final week counted from the start date."""
    return start + timedelta(days=7 * weeks - 1)

def check_day(day, start, weeks, today):
    """None if the date can be marked, otherwise the reason it cannot."""
    if day.weekday() >= 5: return "That date is a weekend. Mark school days (Monday to Friday) only."
    if day > today: return "You cannot mark attendance for a future date."
    if day < start or day > term_end(start, weeks): return f"That date is outside the term ({start} to {term_end(start, weeks)})."
    return None

def weekdays(start, end):
    """Monday to Friday dates from start to end, inclusive."""
    n = (end - start).days + 1
    return [start + timedelta(days=i) for i in range(max(n, 0)) if (start + timedelta(days=i)).weekday() < 5]

def school_days(start, weeks, closed):
    """Expected school days in a term: weekdays minus holidays and strike days. closed: set of dates."""
    return [d for d in weekdays(start, term_end(start, weeks)) if d not in closed]

def summarize(records, weeks, expected=None):
    """records: iterable of (status, permission). Percentage is out of the days actually marked. expected: school days after holidays and strikes (default weeks x 5)."""
    p = l = ap = au = 0
    for status, perm in records:
        if status == "P": p += 1
        elif status == "L": l += 1
        elif status == "A":
            if perm: ap += 1
            else: au += 1
    marked = p + l + ap + au; expected = weeks * 5 if expected is None else expected
    return dict(expected_days=expected, marked_days=marked, unmarked_days=max(0, expected - marked), present=p, late=l, absent_with_permission=ap, absent_without_permission=au,
                attendance_pct=round((p + l) / marked * 100, 1) if marked else None)

def letter_kind(raw):
    """File type from its first bytes (PDF, PNG or JPEG), or None."""
    if raw.startswith(b"%PDF"): return "application/pdf"
    if raw.startswith(b"\x89PNG"): return "image/png"
    if raw.startswith(b"\xff\xd8"): return "image/jpeg"
    return None
