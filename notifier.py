
import os, smtplib, json, urllib.request
from email.message import EmailMessage

def send_email(to, subject, body):
    host = os.getenv("SMTP_HOST")
    if not host: return False, "SMTP not configured (dry run)"
    m = EmailMessage(); m["From"] = os.getenv("SMTP_FROM", "noreply@school.local"); m["To"] = to; m["Subject"] = subject; m.set_content(body)
    try:
        with smtplib.SMTP(host, int(os.getenv("SMTP_PORT", "587"))) as s:
            s.starttls()
            if os.getenv("SMTP_USER"): s.login(os.getenv("SMTP_USER"), os.getenv("SMTP_PASS", ""))
            s.send_message(m)
        return True, "sent"
    except Exception as e: return False, str(e)

def send_sms(phone, text):
    url = os.getenv("SMS_WEBHOOK_URL")
    if not url: return False, "SMS webhook not configured (dry run)"
    try:
        req = urllib.request.Request(url, json.dumps({"to": phone, "text": text}).encode(), {"Content-Type": "application/json", "Authorization": "Bearer " + os.getenv("SMS_API_KEY", "")})
        urllib.request.urlopen(req, timeout=10); return True, "sent"
    except Exception as e: return False, str(e)
