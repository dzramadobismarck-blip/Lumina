"""School fees: what each learner owes, receipts, and Paystack (Mobile Money and card) helpers. No web framework needed.

Environment: PAYSTACK_SECRET_KEY switches online payment on. APP_BASE_URL (for example https://lumina.onrender.com) is used for the return link.
"""
import os, io, re, hmac, hashlib, json, secrets, datetime as dt, urllib.request
from curriculum import base_class

def applies(item_class, student_class):
    return (not item_class) or item_class == student_class or item_class == base_class(student_class)

def charged(items, student_class, year="", term=0):
    return round(sum(i["amount"] for i in items if applies(i["class_name"], student_class) and (not year or i["academic_year"] == year) and (not term or i["term"] == term)), 2)

def paid(payments, year="", term=0):
    return round(sum(p["amount"] for p in payments if p["status"] == "confirmed" and (not year or p["academic_year"] == year) and (not term or p["term"] == term)), 2)

def to_pesewas(amount): return int(round(float(amount) * 100))

def new_reference(school_id, student_id): return f"LUM-{school_id}-{student_id}-{secrets.token_hex(5)}"

def receipt_no(payment_id): return f"R{int(payment_id):06d}"

def verify_signature(secret, raw, header):
    if not secret or not header: return False
    return hmac.compare_digest(hmac.new(secret.encode(), raw, hashlib.sha512).hexdigest(), header.strip())

def initialize_payload(email, amount, reference, callback_url="", subaccount="", metadata=None):
    p = {"email": email, "amount": str(to_pesewas(amount)), "currency": "GHS", "reference": reference, "channels": ["mobile_money", "card"], "metadata": metadata or {}}
    if callback_url: p["callback_url"] = callback_url
    if subaccount: p["subaccount"] = subaccount
    return p

def _call(path, secret, body=None, opener=None):
    req = urllib.request.Request("https://api.paystack.co" + path, json.dumps(body).encode() if body is not None else None, {"Authorization": "Bearer " + secret, "Content-Type": "application/json"}, method="POST" if body is not None else "GET")
    with (opener or urllib.request.urlopen)(req, timeout=20) as r: return json.loads(r.read().decode("utf-8", "replace"))

def paystack_initialize(secret, payload, opener=None): return _call("/transaction/initialize", secret, payload, opener)
def paystack_verify(secret, reference, opener=None): return _call("/transaction/verify/" + reference, secret, None, opener)

def is_success(event_data, expected_amount):
    """A Paystack transaction counts only if it succeeded, in cedis, for exactly the amount we asked for."""
    return (str(event_data.get("status", "success")).lower() == "success" and event_data.get("currency", "GHS") == "GHS" and int(event_data.get("amount", -1)) == to_pesewas(expected_amount))

def receipt_pdf(school, student, pay, balance_after, assets):
    from reportlab.lib.pagesizes import A5
    from reportlab.lib.units import mm
    from reportlab.lib import colors
    from reportlab.pdfgen import canvas
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    F, FB = "Helvetica", "Helvetica-Bold"
    try:
        pdfmetrics.registerFont(TTFont("LumDV", os.path.join(assets, "DejaVuSans.ttf"))); pdfmetrics.registerFont(TTFont("LumDV-B", os.path.join(assets, "DejaVuSans-Bold.ttf"))); F, FB = "LumDV", "LumDV-B"
    except Exception: pass
    buf = io.BytesIO(); W, H = A5; c = canvas.Canvas(buf, pagesize=A5); c.setTitle("Fee receipt")
    c.setFillColor(colors.HexColor("#0f2540")); c.rect(0, H - 28 * mm, W, 28 * mm, stroke=0, fill=1); c.setFillColor(colors.HexColor("#f59e0b")); c.rect(0, H - 29.5 * mm, W, 1.5 * mm, stroke=0, fill=1)
    c.setFillColor(colors.white); c.setFont(FB, 15); c.drawString(12 * mm, H - 14 * mm, school[:44]); c.setFont(F, 9); c.drawString(12 * mm, H - 21 * mm, "OFFICIAL FEE RECEIPT")
    c.setFont(FB, 11); c.drawRightString(W - 12 * mm, H - 14 * mm, receipt_no(pay["id"]))
    y = H - 42 * mm; c.setFillColor(colors.HexColor("#0f2540"))
    rows = [("Learner", student["name"]), ("Admission no.", student["admission_no"]), ("Class", student["class_name"]), ("Date", pay["paid_on"]), ("Term", f"Term {pay['term']}, {pay['academic_year']}" if pay["term"] else "-"), ("Method", pay["method"].replace("momo", "Mobile Money").title() if pay["method"] != "momo" else "Mobile Money"), ("Reference", pay["reference"] or "-")]
    for k, v in rows:
        c.setFont(F, 8.5); c.setFillColor(colors.HexColor("#64748b")); c.drawString(12 * mm, y, k); c.setFillColor(colors.HexColor("#0f2540")); c.setFont(FB, 9.5); c.drawString(45 * mm, y, str(v)[:48]); y -= 7 * mm
    y -= 3 * mm; c.setFillColor(colors.HexColor("#fff7e0")); c.roundRect(12 * mm, y - 6 * mm, W - 24 * mm, 16 * mm, 3 * mm, stroke=0, fill=1)
    c.setFillColor(colors.HexColor("#0f2540")); c.setFont(F, 9); c.drawString(16 * mm, y + 4 * mm, "Amount received"); c.setFont(FB, 16); c.drawRightString(W - 16 * mm, y + 2 * mm, f"GHS {pay['amount']:,.2f}")
    y -= 14 * mm; c.setFont(F, 9); c.setFillColor(colors.HexColor("#475569")); c.drawString(12 * mm, y, "Balance still owed (all terms)"); c.setFont(FB, 10); c.drawRightString(W - 12 * mm, y, f"GHS {balance_after:,.2f}")
    c.setStrokeColor(colors.HexColor("#94a3b8")); c.line(12 * mm, 26 * mm, 60 * mm, 26 * mm); c.setFont(F, 7.5); c.drawString(12 * mm, 22 * mm, "Received by (signature)")
    c.setFont(F, 7); c.setFillColor(colors.HexColor("#64748b")); c.drawCentredString(W / 2, 9 * mm, "Lumina. Illuminating every learner's progress.  Powered by MarKon Digital")
    c.showPage(); c.save(); return buf.getvalue()
