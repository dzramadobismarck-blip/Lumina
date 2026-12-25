"""Parent SMS: phone clean-up and sending through a Ghanaian SMS provider (Arkesel), or a dry-run log when none is set up.

Environment: SMS_API_KEY (turns sending on), SMS_PROVIDER (default "arkesel"), SMS_SENDER (sender name, up to 11 letters or digits, default "Lumina").
"""
import os, re, json, urllib.request

MAX_LEN = 320
ARKESEL_URL = "https://sms.arkesel.com/api/v2/sms/send"

def normalize_phone(raw):
    """Ghana numbers as 233XXXXXXXXX, or None when the number cannot be a Ghana mobile number."""
    if re.search(r"[A-Za-z]", raw or ""): return None
    d = re.sub(r"[^\d]", "", raw or "")
    if d.startswith("00"): d = d[2:]
    if d.startswith("233") and len(d) == 12 and d[3] in "25": return d
    if d.startswith("0") and len(d) == 10 and d[1] in "25": return "233" + d[1:]
    if len(d) == 9 and d[0] in "25": return "233" + d
    return None

def provider():
    name = (os.getenv("SMS_PROVIDER") or "").strip().lower()
    if name in ("", "arkesel"): return "arkesel" if os.getenv("SMS_API_KEY") else "log"
    return "log"

def configured(): return provider() != "log"

def sender_id():
    s = re.sub(r"[^A-Za-z0-9]", "", os.getenv("SMS_SENDER", "Lumina"))[:11]
    return s or "Lumina"

def check_message(text):
    text = " ".join((text or "").split())
    if not text: raise ValueError("Type the message first")
    if len(text) > MAX_LEN: raise ValueError(f"The message is {len(text)} characters. Keep it to {MAX_LEN} or fewer")
    return text

def send(numbers, message, opener=None):
    """-> (status, detail). status is 'sent', 'failed' or 'dry_run'."""
    numbers = list(dict.fromkeys(numbers))
    if not numbers: return "failed", "No valid phone numbers"
    if not configured(): return "dry_run", "SMS sending is not switched on, so the message was only recorded"
    opener = opener or urllib.request.urlopen; ok = True; details = []
    for i in range(0, len(numbers), 100):
        body = json.dumps({"sender": sender_id(), "message": message, "recipients": numbers[i:i + 100]}).encode()
        req = urllib.request.Request(ARKESEL_URL, body, {"Content-Type": "application/json", "api-key": os.getenv("SMS_API_KEY", "")})
        try:
            with opener(req, timeout=15) as r: txt = r.read().decode("utf-8", "replace")
            try: good = str(json.loads(txt).get("status", "")).lower() == "success"
            except ValueError: good = False
            ok = ok and good; details.append(txt[:200])
        except Exception as e: ok = False; details.append(str(e)[:200])
    return ("sent" if ok else "failed"), " | ".join(details)

def absence_message(school, student, day):
    return check_message(f"{school}: {student} was absent from school on {day}. Please contact the school if this is unexpected.")
