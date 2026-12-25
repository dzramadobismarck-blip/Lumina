from reportlab.platypus import KeepInFrame

import io
import os
from reportlab.lib.utils import ImageReader
from reportlab.lib.units import mm
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import SimpleDocTemplate, Paragraph, Table, TableStyle, Spacer
from analytics import grade_for, DEFAULT_BOUNDS

from reportlab.graphics.shapes import Drawing, String, Rect
from reportlab.graphics.charts.barcharts import VerticalBarChart

_SHORT = {"Integrated Science": "Int. Science", "Social Studies": "Soc. Studies", "Career Technology": "Career Tech", "Creative Arts and Design": "Creative Arts",
          "English Language": "English", "Our World and Our People (OWOP)": "OWOP", "Religious and Moral Education": "RME", "Physical Education and Health": "PEH",
          "Physical Education": "PE", "Ghanaian Language": "Ghanaian Lang."}
def _short(n): return _SHORT.get(n, n if len(n) <= 14 else n[:13] + ".")

def _brand(h):
    h = (h or "").strip()
    return colors.HexColor(h) if len(h) == 7 and h[0] == "#" and all(x in "0123456789abcdefABCDEF" for x in h[1:]) else colors.HexColor("#1f3a5f")

def _on(bg):
    """White text on dark colours, near-black on light ones."""
    lum = 0.299 * bg.red + 0.587 * bg.green + 0.114 * bg.blue
    return colors.white if lum < 0.6 else colors.HexColor("#111111")

def subject_chart(rows, F="Helvetica", FB="Helvetica-Bold", width=500, height=150, brand=None):
    """Bar graph: the learner's score (%) in each subject, beside the class average when available."""
    if not rows: return None
    me = [r["marks"] / r["max_marks"] * 100 for r in rows]
    avg = [r["class_avg"] / r["max_marks"] * 100 for r in rows] if all(r.get("class_avg") is not None for r in rows) else None
    d = Drawing(width, height); ch = VerticalBarChart(); ch.x, ch.y, ch.width, ch.height = 35, 40, width - 50, height - 62
    ch.data = [me] + ([avg] if avg else []); ch.categoryAxis.categoryNames = [_short(r["subject"]) for r in rows]
    ca = ch.categoryAxis.labels; ca.angle, ca.boxAnchor, ca.dy, ca.fontName, ca.fontSize = 30, "ne", -2, F, 6.5
    ch.valueAxis.valueMin, ch.valueAxis.valueMax, ch.valueAxis.valueStep = 0, 100, 20
    ch.valueAxis.labels.fontName, ch.valueAxis.labels.fontSize = F, 7
    ch.valueAxis.visibleGrid, ch.valueAxis.gridStrokeColor = True, colors.lightgrey
    ch.bars[0].fillColor = brand or colors.HexColor("#1f3a5f")
    if avg: ch.bars[1].fillColor = colors.HexColor("#b0b7c3")
    ch.barLabelFormat = "%.0f"; ch.barLabels.fontName, ch.barLabels.fontSize, ch.barLabels.nudge = F, 6, 4
    ch.groupSpacing, ch.barSpacing = 6, 1
    d.add(ch); d.add(String(width / 2, height - 9, "Performance by subject (%)", textAnchor="middle", fontName=FB, fontSize=9))
    d.add(Rect(width - 150, height - 11, 8, 8, fillColor=brand or colors.HexColor("#1f3a5f"), strokeColor=None)); d.add(String(width - 139, height - 10, "Learner", fontName=F, fontSize=7))
    if avg: d.add(Rect(width - 95, height - 11, 8, 8, fillColor=colors.HexColor("#b0b7c3"), strokeColor=None)); d.add(String(width - 84, height - 10, "Class average", fontName=F, fontSize=7))
    return d

def class_comparison(rows):
    """Learner vs class average, from rows that carry class_avg. Returns None when no class averages are available."""
    rs = [x for x in rows if x.get("class_avg") is not None]
    if not rs: return None
    me = sum(x["marks"] / x["max_marks"] * 100 for x in rs) / len(rs); cls = sum(x["class_avg"] / x["max_marks"] * 100 for x in rs) / len(rs)
    above = sum(x["marks"] > x["class_avg"] for x in rs); below = sum(x["marks"] < x["class_avg"] for x in rs)
    return dict(learner=round(me, 1), class_average=round(cls, 1), difference=round(me - cls, 1), above=above, below=below, level=len(rs) - above - below, subjects=len(rs))

def comparison_text(rows):
    c = class_comparison(rows)
    if not c: return ""
    d = c["difference"]; word = "above" if d > 0 else "below" if d < 0 else "equal to"
    s = f"Overall {c['learner']:.1f}% against a class average of {c['class_average']:.1f}% ({abs(d):.1f} points {word} the class average)." if d else f"Overall {c['learner']:.1f}%, equal to the class average."
    return s + f" Above the class average in {c['above']} of {c['subjects']} subject(s)" + (f", below in {c['below']}" if c["below"] else "") + "."

_LOGO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "markon-digital.jpg")

def powered_by(canvas, doc):
    """Small 'Powered by MarKon Digital' line at the foot of every page."""
    canvas.saveState(); w = doc.pagesize[0]; text = "Powered by MarKon Digital"; canvas.setFont("Helvetica", 6.5); canvas.setFillColor(colors.HexColor("#667788"))
    tw = canvas.stringWidth(text, "Helvetica", 6.5); logo_w = 13 * mm if os.path.exists(_LOGO) else 0; x = (w - tw - logo_w - 2 * mm) / 2
    if logo_w: canvas.drawImage(ImageReader(_LOGO), x, 2.5 * mm, width=logo_w, height=logo_w * 197 / 516, mask="auto")
    canvas.drawString(x + logo_w + 2 * mm, 3.7 * mm, text); canvas.restoreState()

def report_card_pdf(school, student, exam, rows, rank=None, attendance_pct=None, bounds=None, aggregate=None, aggregate_note=None):
    """rows: dicts(subject, marks, max_marks, pass_marks[, grade, sba, exam, sba_max, exam_max])"""
    bounds = bounds or DEFAULT_BOUNDS
    buf = io.BytesIO(); doc = SimpleDocTemplate(buf, pagesize=A4); st = getSampleStyleSheet()
    el = [Paragraph(school, st["Title"]), Paragraph(f"Report Card - {exam}", st["Heading2"]),
          Paragraph(f"Student: {student['name']} | Admission No: {student['admission_no']} | Class: {student['class_name']}", st["Normal"]), Spacer(1, 12)]
    override = any(r.get("grade") for r in rows)
    split = any(r.get("sba") is not None for r in rows)
    head = ["Subject"]
    if split: head += [f"Class score ({rows[0].get('sba_max', 30):g})", f"Exam score ({rows[0].get('exam_max', 70):g})"]
    head += ["Total", "Max", "%", "Stanine (1-9)" if override else "Grade", "Result"]
    data = [head]; tot = mx = 0
    for r in rows:
        pct = r["marks"] / r["max_marks"] * 100; tot += r["marks"]; mx += r["max_marks"]
        line = [r["subject"]]
        if split: line += [f"{r['sba']:.1f}" if r.get("sba") is not None else "-", f"{r['exam']:.1f}" if r.get("exam") is not None else "-"]
        line += [f"{r['marks']:.1f}", f"{r['max_marks']:g}", f"{pct:.1f}", r.get("grade") or grade_for(pct, bounds), "Pass" if r["marks"] >= r["pass_marks"] else "Fail"]
        data.append(line)
    overall = tot / mx * 100 if mx else 0
    total = ["Total"] + (["", ""] if split else []) + [f"{tot:.1f}", f"{mx:g}", f"{overall:.1f}", "" if override else grade_for(overall, bounds), ""]
    data.append(total)
    t = Table(data, repeatRows=1)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey), ("GRID", (0, 0), (-1, -1), 0.5, colors.grey), ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 8)]))
    el += [t, Spacer(1, 12)]
    ch = subject_chart(rows)
    if ch: el += [ch, Paragraph(comparison_text(rows), st["Italic"]), Spacer(1, 8)]
    if rank: el.append(Paragraph(f"Class rank: {rank}", st["Normal"]))
    if attendance_pct is not None: el.append(Paragraph(f"Attendance: {attendance_pct:.1f}%", st["Normal"]))
    if aggregate is not None: el.append(Paragraph(f"Aggregate (4 core + best 2 electives, lower is better): {aggregate}", st["Normal"]))
    if aggregate_note: el.append(Paragraph(aggregate_note, st["Italic"]))
    doc.build([KeepInFrame(doc.width - 12, doc.height - 12, el, mode="shrink")], onFirstPage=powered_by, onLaterPages=powered_by); return buf.getvalue()


# ---------------- Full term report card ----------------
import os
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.lib.utils import ImageReader
from reportlab.platypus import Image, KeepTogether, KeepInFrame
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm

_FONTS = os.path.join(os.path.dirname(__file__), "fonts")
def _fonts():
    try:
        if "DV" not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont("DV", os.path.join(_FONTS, "DejaVuSans.ttf")))
            pdfmetrics.registerFont(TTFont("DV-B", os.path.join(_FONTS, "DejaVuSans-Bold.ttf")))
        return "DV", "DV-B"
    except Exception:
        return "Helvetica", "Helvetica-Bold"

def _img(data, max_w, max_h):
    if not data: return ""
    try:
        w, h = ImageReader(io.BytesIO(data)).getSize(); k = min(max_w / w, max_h / h)
        return Image(io.BytesIO(data), width=w * k, height=h * k)
    except Exception:
        return ""

KG_DEFAULT = [(75, "Exceeds expectations"), (50, "Meets expectations"), (25, "Developing"), (0, "Needs support")]
def kg_descriptor(pct, bounds=None):
    if bounds: return grade_for(pct, bounds)
    return next(t for lo, t in KG_DEFAULT if pct >= lo)

def term_report_card_pdf(c):
    """c keys: school{name,address,head_name,logo}, student{name,admission_no,class_name,photo}, label, rows, kg, rank, class_size,
    attendance, aggregate, aggregate_note, remarks{teacher,head}, reopening, closing, annual{rows,average,decision,note}, bounds"""
    F, FB = _fonts(); bounds = c.get("bounds") or DEFAULT_BOUNDS
    ss = getSampleStyleSheet()
    P = ParagraphStyle("p", parent=ss["Normal"], fontName=F, fontSize=9, leading=12)
    PB = ParagraphStyle("pb", parent=P, fontName=FB)
    T = ParagraphStyle("t", parent=P, fontName=FB, fontSize=15, leading=18, alignment=1)
    S = ParagraphStyle("s", parent=P, alignment=1, fontSize=9)
    buf = io.BytesIO(); doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=11 * mm, rightMargin=11 * mm, topMargin=9 * mm, bottomMargin=9 * mm)
    sch, stu = c["school"], c["student"]; el = []
    brand = _brand(sch.get("brand_color")); fg = _on(brand)
    nm = ParagraphStyle("nm", parent=T, textColor=fg, alignment=0, fontSize=17, leading=20)
    ad = ParagraphStyle("ad", parent=S, textColor=fg, alignment=0)
    ti = ParagraphStyle("ti", parent=S, textColor=fg, alignment=0, fontName=FB, fontSize=10, leading=13)
    logo = _img(sch.get("logo"), 20 * mm, 20 * mm) or Spacer(20 * mm, 20 * mm)
    text = [Paragraph(sch["name"], nm)] + ([Paragraph(sch["address"], ad)] if sch.get("address") else []) + [Spacer(1, 2), Paragraph(f"TERMINAL REPORT &nbsp;|&nbsp; {c['label'].upper()}", ti)]
    banner = Table([[logo, text]], colWidths=[28 * mm, 154 * mm])
    bs = [("BACKGROUND", (0, 0), (-1, -1), brand), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5), ("LEFTPADDING", (0, 0), (-1, -1), 8)]
    bs += [("BACKGROUND", (0, 0), (0, 0), colors.white), ("ALIGN", (0, 0), (0, 0), "CENTER"), ("LINEAFTER", (0, 0), (0, 0), 3, brand), ("LINEBELOW", (0, 0), (0, 0), 3, brand), ("LINEABOVE", (0, 0), (0, 0), 3, brand)]
    banner.setStyle(TableStyle(bs))
    lab = ParagraphStyle("lab", parent=P, textColor=colors.HexColor("#555555"), fontSize=7, leading=9)
    def cell(k, v): return [Paragraph(k.upper(), lab), Paragraph(f"<b>{v}</b>", P)]
    cells = [cell("Name", stu["name"]), cell("Admission no.", stu["admission_no"]), cell("Class", stu["class_name"])]; wts = [2.0, 1.4, 1.0]
    if stu.get("sex"): cells.append(cell("Sex", {"M": "Male", "F": "Female"}.get(stu["sex"], stu["sex"]))); wts.append(0.9)
    if stu.get("age"): cells.append(cell("Age", stu["age"].replace(" years", " yrs").replace(" year", " yr").replace(" months", " mths").replace(" month", " mth"))); wts.append(1.8)
    if c.get("class_size"): cells.append(cell("Class size", c["class_size"])); wts.append(1.0)
    ph = _img(stu.get("photo"), 16 * mm, 19 * mm)
    inner = Table([cells], colWidths=[(150 if ph else 176) * mm * w / sum(wts) for w in wts])
    inner.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    panel = Table([[inner, ph]] if ph else [[inner]], colWidths=[156 * mm, 26 * mm] if ph else [182 * mm])
    panel.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 1, brand), ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f6f8fb")), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                               ("ALIGN", (1, 0), (1, 0), "CENTER"), ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3), ("LEFTPADDING", (0, 0), (-1, -1), 8)]))
    el += [banner, Spacer(1, 4), panel, Spacer(1, 4)]
    rows = c["rows"] or []; grid = [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e6e9ef")), ("GRID", (0, 0), (-1, -1), 0.5, colors.grey), ("FONTNAME", (0, 0), (-1, -1), F), ("FONTSIZE", (0, 0), (-1, -1), 8), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]
    if c.get("kg"):
        small = ParagraphStyle("sm", parent=P, fontSize=8, leading=10)
        data = [["Learning area", "Level of proficiency", "Teacher's observation"]] + [[Paragraph(r["subject"], small), Paragraph((f"<b>{r['level']}</b> - " if r.get("level") else "") + r["label"], small), Paragraph(r.get("note") or "", small)] for r in c["kg_rows"]]
        t = Table(data, colWidths=[55 * mm, 45 * mm, 80 * mm], repeatRows=1)
    else:
        stan = any(r.get("grade") for r in rows)
        h = ["Subject", f"Class ({rows[0].get('sba_max', 30):g})", f"Exam ({rows[0].get('exam_max', 70):g})", "Total", "%", "Class avg", "Highest", "Stanine" if stan else "Grade", "Result"]
        data = [h]; tot = 0
        for r in rows:
            pct = r["marks"] / r["max_marks"] * 100; tot += pct
            data.append([r["subject"], "-" if r.get("sba") is None else f"{r['sba']:.1f}", "-" if r.get("exam") is None else f"{r['exam']:.1f}", f"{r['marks']:.1f}", f"{pct:.1f}",
                         "-" if r.get("class_avg") is None else f"{r['class_avg']:.1f}", "-" if r.get("class_max") is None else f"{r['class_max']:.1f}",
                         r.get("grade") or grade_for(pct, bounds), "Pass" if r["marks"] >= r["pass_marks"] else "Fail"])
        ov = tot / len(rows) if rows else 0
        data.append(["Overall", "", "", "", f"{ov:.1f}", "", "", "" if stan else grade_for(ov, bounds), ""])
        grid.append(("FONTNAME", (0, -1), (-1, -1), FB))
        t = Table(data, colWidths=[44 * mm, 18 * mm, 18 * mm, 16 * mm, 14 * mm, 18 * mm, 16 * mm, 16 * mm, 14 * mm], repeatRows=1)
    t.setStyle(TableStyle(grid)); el += [t, Spacer(1, 6)]
    bits = []
    if c.get("kg"): el.append(Paragraph("<i>Kindergarten learners are assessed through observation, checklists and portfolios, not marks. HP = Highly proficient, P = Proficient, AP = Approaching proficiency, D = Developing.</i>", P))
    if c.get("rank") and not c.get("kg"): bits.append(f"<b>Position in class:</b> {c['rank']}")
    if c.get("attendance") is not None: bits.append(f"<b>Attendance:</b> {c['attendance']:.1f}%" + (f" ({c['attendance_days'][0]} of {c['attendance_days'][1]} days)" if c.get("attendance_days") else ""))
    if c.get("aggregate") is not None: bits.append(f"<b>Aggregate (4 core + best 2):</b> {c['aggregate']}")
    if bits: el.append(Paragraph(" &nbsp; | &nbsp; ".join(bits), P))
    if c.get("aggregate_note"): el.append(Paragraph(f"<i>{c['aggregate_note']}</i>", P))
    if rows and not c.get("kg"):
        ch = subject_chart(rows, F, FB, width=510, height=100, brand=brand)
        el += [Spacer(1, 6), ch, Paragraph(comparison_text(rows), ParagraphStyle("cmp", parent=P, fontSize=8, leading=10))]
    if c.get("legend") and not c.get("kg"): el.append(Paragraph("<i>Levels: HP Highly proficient (80% and above), P Proficient (66-79%), AP Approaching proficiency (50-65%), D Developing (49% and below).</i>", P))
    an = c.get("annual")
    if an:
        el += [Spacer(1, 8), Paragraph("Annual summary", PB)]
        d2 = [["Subject", "Term 1", "Term 2", "Term 3", "Average"]] + [[x["subject"]] + [("-" if v is None else f"{v:.1f}") for v in (x["t1"], x["t2"], x["t3"], x["avg"])] for x in an["rows"]]
        t2 = Table(d2, colWidths=[64 * mm, 25 * mm, 25 * mm, 25 * mm, 25 * mm], repeatRows=1); t2.setStyle(TableStyle(grid[:1] + grid[1:3] + [("FONTNAME", (0, 0), (-1, -1), F), ("FONTSIZE", (0, 0), (-1, -1), 7.5), ("TOPPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (-1, -1), 1)]))
        el += [t2, Spacer(1, 4), Paragraph(f"<b>Annual average:</b> {an['average']:.1f}% &nbsp; <b>Promotion:</b> {an['decision']}", P)]
        if an.get("note"): el.append(Paragraph(f"<i>{an['note']}</i>", P))
    rm = c.get("remarks") or {}
    el += [Spacer(1, 4), Paragraph(f"<b>Class teacher's remarks:</b> {rm.get('teacher') or '______________________________________________'}", P), Spacer(1, 2),
           Paragraph(f"<b>Headteacher's remarks:</b> {rm.get('head') or '______________________________________________'}", P), Spacer(1, 8)]
    sign = [Paragraph("_______________________<br/>Headteacher: " + (sch.get("head_name") or ""), P)]
    dates = []
    if c.get("closing"): dates.append(f"<b>Term ended:</b> {c['closing']}")
    if c.get("reopening"): dates.append(f"<b>Next term begins:</b> {c['reopening']}")
    el.append(Table([[sign, [Paragraph("<br/>".join(dates), P)]]], colWidths=[90 * mm, 90 * mm]))
    doc.build([KeepInFrame(doc.width - 12, doc.height - 12, el, mode="shrink")], onFirstPage=powered_by, onLaterPages=powered_by); return buf.getvalue()
