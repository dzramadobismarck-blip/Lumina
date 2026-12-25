
"""PDF summary for School Management Committee and PTA members: school-wide totals only, no learner names."""
import io, os, datetime as dt
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import BaseDocTemplate, PageTemplate, Frame, Paragraph, Spacer, Table, TableStyle, KeepTogether, Image
from reportlab.graphics.shapes import Drawing, String
from reportlab.graphics.charts.barcharts import VerticalBarChart, HorizontalBarChart
from reportlab.graphics.charts.linecharts import HorizontalLineChart
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

NAVY, GOLD, SLATE = colors.HexColor("#0f2540"), colors.HexColor("#f59e0b"), colors.HexColor("#475569")
STATUS = {"not_started": ("Not started", "#64748b"), "in_progress": ("In progress", "#0369a1"), "done": ("Done", "#15803d"), "delayed": ("Delayed", "#b45309")}

def _fonts(assets):
    reg, bold = os.path.join(assets, "DejaVuSans.ttf"), os.path.join(assets, "DejaVuSans-Bold.ttf")
    if os.path.exists(reg) and os.path.exists(bold):
        try:
            pdfmetrics.registerFont(TTFont("LumDV", reg)); pdfmetrics.registerFont(TTFont("LumDV-B", bold)); return "LumDV", "LumDV-B"
        except Exception: pass
    return "Helvetica", "Helvetica-Bold"

def _pc(v): return "-" if v is None else f"{v}%"

def insights(d):
    out, P, A, pl = [], d.get("performance"), d["attendance"], d["plan"]
    if P:
        if P.get("change") is not None: out.append(f"The average score {'rose' if P['change'] >= 0 else 'fell'} by {abs(P['change'])} points since the previous term.")
        bs = P.get("by_subject") or []
        if len(bs) > 1: out.append(f"Strongest subject: {bs[-1]['subject']} ({bs[-1]['average']}%). Weakest: {bs[0]['subject']} ({bs[0]['average']}%).")
        sx = {x["group"]: x for x in P.get("by_sex") or []}
        if "Boys" in sx and "Girls" in sx: out.append(f"Girls average {sx['Girls']['average']}% and boys average {sx['Boys']['average']}%.")
    H = d.get("history") or []
    if len(H) > 1:
        f, l = H[0], H[-1]
        if f["average"] is not None and l["average"] is not None:
            dd = round(l["average"] - f["average"], 1); out.append(f"Over {len(H)} terms ({f['label']} to {l['label']}) the average score {'rose' if dd >= 0 else 'fell'} by {abs(dd)} points, from {f['average']}% to {l['average']}%.")
        best = max(H, key=lambda x: x["average"] or 0); out.append(f"Best term on record: {best['label']} ({best['average']}%).")
        ch = []
        for s in (d.get("subject_history") or {}).get("series", []):
            v = [x for x in s["values"] if x is not None]
            if len(v) > 1: ch.append((round(v[-1] - v[0], 1), s["subject"]))
        ch.sort(reverse=True)
        if len(ch) > 1:
            if ch[0][0] > 0: out.append(f"Most improved subject since the first term: {ch[0][1]} (+{ch[0][0]} points).")
            if ch[-1][0] < 0: out.append(f"Biggest fall: {ch[-1][1]} ({ch[-1][0]} points).")
    if A.get("learners") is not None and A["learners"] < 85: out.append("Learner attendance is below 85%. The committee may wish to ask what is keeping learners away.")
    if pl.get("delayed"): out.append(f"{pl['delayed']} improvement goal(s) are marked as delayed.")
    return out

def build(d, goals, assets, generated=None):
    F, FB = _fonts(assets); generated = generated or dt.date.today()
    st = lambda n, **k: ParagraphStyle(n, fontName=k.pop("fontName", F), **k)
    body, small, h2 = st("b", fontSize=9.5, leading=13), st("s", fontSize=8, leading=10.5, textColor=SLATE), st("h2", fontName=FB, fontSize=12.5, leading=16, textColor=NAVY, spaceBefore=10, spaceAfter=4)
    cell, cellb = st("c", fontSize=8.5, leading=11), st("cb", fontName=FB, fontSize=8.5, leading=11, textColor=colors.white)
    buf = io.BytesIO(); W, H = A4; M = 16 * mm
    def page(c, doc):
        c.saveState(); c.setFillColor(GOLD); c.rect(0, 0, W, 3 * mm, stroke=0, fill=1)
        c.setFont(F, 7.5); c.setFillColor(SLATE)
        c.drawString(M, 8 * mm, "Lumina. Illuminating every learner's progress.  Powered by MarKon Digital")
        c.drawRightString(W - M, 8 * mm, f"Page {doc.page}"); c.restoreState()
    doc = BaseDocTemplate(buf, pagesize=A4, leftMargin=M, rightMargin=M, topMargin=14 * mm, bottomMargin=16 * mm, title="School summary", author="Lumina by MarKon Digital")
    doc.addPageTemplates([PageTemplate(id="p", frames=[Frame(M, 16 * mm, W - 2 * M, H - 30 * mm, id="f", leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)], onPage=page)])
    wid = W - 2 * M; S = []
    term = d.get("term"); P = d.get("performance")
    logo = os.path.join(assets, "markon-digital.jpg"); head = []
    ttl = Paragraph(f"<font name='{FB}' size='19' color='white'>LUMINA</font><br/><font size='10' color='#fde047'>School summary for the School Management Committee and PTA</font>", st("t", leading=22))
    sub = Paragraph(f"<font name='{FB}' size='13' color='white'>{d['school']}</font><br/><font size='9' color='#cbd5e1'>{('Academic year ' + d['year_filter'] + ' &nbsp;|&nbsp; ') if d.get('year_filter') else ''}{term['label'] if term else 'Term not set'} &nbsp;|&nbsp; Prepared {generated.strftime('%d %B %Y')}</font>", st("t2", leading=16, alignment=2))
    hd = Table([[ttl, sub]], colWidths=[wid * .55, wid * .45]); hd.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), NAVY), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 10), ("RIGHTPADDING", (0, 0), (-1, -1), 10), ("TOPPADDING", (0, 0), (-1, -1), 10), ("BOTTOMPADDING", (0, 0), (-1, -1), 10), ("LINEBELOW", (0, 0), (-1, -1), 3, GOLD)]))
    S += [hd, Spacer(1, 8)]
    L, A, pl = d["learners"], d["attendance"], d["plan"]
    def kp(label, val, sub_, tone="#14304f"):
        return Table([[Paragraph(f"<font size='7' color='#64748b'>{label.upper()}</font>", st("kl", leading=9))], [Paragraph(f"<font name='{FB}' size='15' color='#0f2540'>{val}</font>", st("kv", leading=18))], [Paragraph(f"<font size='7.5' color='#475569'>{sub_}</font>", st("ks", leading=9.5))]], colWidths=[wid / 4 - 4],
                     style=[("LINEBEFORE", (0, 0), (0, -1), 3, colors.HexColor(tone)), ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")), ("BOX", (0, 0), (-1, -1), .5, colors.HexColor("#d6dde6")), ("LEFTPADDING", (0, 0), (-1, -1), 7), ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)])
    good, warn, bad = "#2e7d32", "#ef6c00", "#c62828"
    tw = f"Week {term['week_no']} of {term['weeks']}" if term and term.get("running") else ("Ended" if term else "Not set")
    row1 = [kp("Learners", L["total"], f"{L['boys']} boys, {L['girls']} girls"), kp("Teachers", d["teachers"]["total"], f"{d['classes']} classes"), kp("Term", tw, term["label"] if term else "Set term dates"), kp("Improvement plan", f"{pl['done']} of {pl['total']}", "goals done", warn if pl.get("delayed") else good)]
    la, ta = A.get("learners"), A.get("teachers")
    row2 = [kp("Learner attendance", _pc(la), A["period"], warn if la is not None and la < 85 else good), kp("Teacher attendance", _pc(ta), A["period"], warn if ta is not None and ta < 90 else good),
            kp("Average score", _pc(P["average"]) if P else "None yet", P["label"] if P else "Shown once marks are entered", (bad if P["average"] < 50 else good) if P else warn), kp("Pass rate", _pc(P["pass_rate"]) if P else "-", "subject results at or above the pass mark", good)]
    for r in (row1, row2):
        t = Table([r], colWidths=[wid / 4] * 4); t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)])); S.append(t)
    ins = insights(d)
    if ins:
        S.append(Paragraph("What stands out", h2)); S += [Paragraph("&bull; " + x, body) for x in ins]
    lv = d["learners"].get("by_level") or {}
    if lv:
        S.append(Paragraph("Learners by level", h2)); S.append(Paragraph(" &nbsp;|&nbsp; ".join(f"{k}: <b>{v}</b>" for k, v in lv.items()), body))
    def chart(dr, title):
        return KeepTogether([Paragraph(title, h2), dr])
    if P:
        S.append(Spacer(1, 4))
        tr = d.get("trend") or []
        if len(tr) > 1:
            dr = Drawing(wid, 150); lc = HorizontalLineChart(); lc.x, lc.y, lc.width, lc.height = 35, 25, wid - 60, 110
            lc.data = [[t["average"] or 0 for t in tr], [t["pass_rate"] or 0 for t in tr]]; lc.categoryAxis.categoryNames = [t["label"] for t in tr]
            lc.valueAxis.valueMin, lc.valueAxis.valueMax, lc.valueAxis.valueStep = 0, 100, 25
            lc.lines[0].strokeColor, lc.lines[1].strokeColor = GOLD, NAVY; lc.lines[0].strokeWidth = lc.lines[1].strokeWidth = 2
            for ax in (lc.categoryAxis, lc.valueAxis): ax.labels.fontName, ax.labels.fontSize = F, 7
            dr.add(lc); dr.add(String(40, 140, "Average score (gold) and pass rate (navy), %", fontName=F, fontSize=7.5, fillColor=SLATE)); S.append(chart(dr, "Average score and pass rate by term"))
        bc = P.get("by_class") or []
        if bc:
            dr = Drawing(wid, 150); vb = VerticalBarChart(); vb.x, vb.y, vb.width, vb.height = 35, 25, wid - 60, 110; vb.data = [[c["average"] or 0 for c in bc]]
            vb.categoryAxis.categoryNames = [c["class_name"] for c in bc]; vb.valueAxis.valueMin, vb.valueAxis.valueMax, vb.valueAxis.valueStep = 0, 100, 25
            vb.bars[0].fillColor = NAVY; vb.barLabelFormat = "%.1f"; vb.barLabels.fontName, vb.barLabels.fontSize = F, 7; vb.barLabels.nudge = 6
            for ax in (vb.categoryAxis, vb.valueAxis): ax.labels.fontName, ax.labels.fontSize = F, 7
            dr.add(vb); S.append(chart(dr, f"Average score by class, {P['label']}"))
        bsj = P.get("by_subject") or []
        if bsj:
            hh = 30 + 17 * len(bsj); dr = Drawing(wid, hh); hb = HorizontalBarChart(); hb.x, hb.y, hb.width, hb.height = 130, 18, wid - 160, hh - 28; hb.data = [[c["average"] or 0 for c in bsj]]
            hb.categoryAxis.categoryNames = [c["subject"][:32] for c in bsj]; hb.valueAxis.valueMin, hb.valueAxis.valueMax, hb.valueAxis.valueStep = 0, 100, 25
            hb.bars[0].fillColor = colors.HexColor("#2e7d32"); hb.barLabelFormat = "%.1f"; hb.barLabels.fontName, hb.barLabels.fontSize = F, 7; hb.barLabels.nudge = 8
            for i, c in enumerate(bsj):
                if (c["average"] or 0) < 50: hb.bars[(0, i)].fillColor = colors.HexColor("#c62828")
            for ax in (hb.categoryAxis, hb.valueAxis): ax.labels.fontName, ax.labels.fontSize = F, 7
            dr.add(hb); S.append(chart(dr, "Average score by subject (red = below 50%)"))
        bx = P.get("by_sex") or []
        if bx:
            rows = [["Group", "Average score", "Pass rate"]] + [[x["group"], _pc(x["average"]), _pc(x["pass_rate"])] for x in bx]
            t = Table(rows, colWidths=[wid * .3, wid * .3, wid * .3]); t.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, -1), F), ("FONTNAME", (0, 0), (-1, 0), FB), ("FONTSIZE", (0, 0), (-1, -1), 8.5), ("BACKGROUND", (0, 0), (-1, 0), NAVY), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("GRID", (0, 0), (-1, -1), .4, colors.HexColor("#d6dde6")), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")])]))
            S.append(KeepTogether([Paragraph("Boys and girls", h2), t]))
    H = d.get("history") or []
    if len(H) > 1:
        sel = d.get("selected") or {}
        rows = [["Term", "Average", "Change", "Pass rate", "Learner att.", "Teacher att."]]
        for x in reversed(H): rows.append([x["label"], _pc(x["average"]), "-" if x["change"] is None else f"{x['change']:+}", _pc(x["pass_rate"]), _pc(x["learner_attendance"]), _pc(x["teacher_attendance"])])
        t = Table(rows, colWidths=[wid * .30] + [wid * .14] * 5, repeatRows=1)
        sty = [("FONTNAME", (0, 0), (-1, -1), F), ("FONTNAME", (0, 0), (-1, 0), FB), ("FONTSIZE", (0, 0), (-1, -1), 8), ("BACKGROUND", (0, 0), (-1, 0), NAVY), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("GRID", (0, 0), (-1, -1), .4, colors.HexColor("#d6dde6")), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]), ("ALIGN", (1, 0), (-1, -1), "CENTER")]
        for i, x in enumerate(reversed(H), start=1):
            if (x["year"], x["term"]) == (sel.get("year"), sel.get("term")): sty += [("BACKGROUND", (0, i), (-1, i), colors.HexColor("#fff7e0")), ("FONTNAME", (0, i), (-1, i), FB)]
        t.setStyle(TableStyle(sty)); S.append(KeepTogether([Paragraph("Term-by-term history" + (f" ({d['year_filter']})" if d.get("year_filter") else ""), h2), t, Paragraph("Attendance is shown for terms that have term dates saved.", small)]))
        ser = (d.get("subject_history") or {}).get("series") or []
        if ser:
            labs = [x["short"] for x in H]; n = len(labs); cw = min(wid * .11, (wid * .66) / max(1, n))
            hdr = [Paragraph("Subject", cellb)] + [Paragraph(l, ParagraphStyle("hl", parent=cellb, fontSize=6.5, leading=8)) for l in labs] + [Paragraph("Change", cellb)]
            rows = [hdr]; tint = []
            for ri, s in enumerate(ser, start=1):
                vals = [x for x in s["values"] if x is not None]; dd = round(vals[-1] - vals[0], 1) if len(vals) > 1 else None
                rows.append([Paragraph(s["subject"], cell)] + ["-" if v is None else f"{v}" for v in s["values"]] + ["-" if dd is None else f"{dd:+}"])
                for ci, v in enumerate(s["values"], start=1):
                    if v is not None: tint.append(("BACKGROUND", (ci, ri), (ci, ri), colors.HexColor("#dcfce7" if v >= 60 else "#fee2e2" if v < 50 else "#fef9c3")))
            t2 = Table(rows, colWidths=[wid - cw * n - wid * .09] + [cw] * n + [wid * .09], repeatRows=1)
            t2.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, -1), F), ("FONTSIZE", (0, 0), (-1, -1), 7.5), ("BACKGROUND", (0, 0), (-1, 0), NAVY), ("GRID", (0, 0), (-1, -1), .4, colors.HexColor("#d6dde6")), ("ALIGN", (1, 0), (-1, -1), "CENTER"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")] + tint))
            S.append(KeepTogether([Paragraph("Subject averages by term (%)", h2), t2, Paragraph("Green is 60% or more, red is below 50%.", small)]))
    S.append(Paragraph("School improvement plan", h2))
    if goals:
        rows = [[Paragraph("Goal", cellb), Paragraph("Status", cellb), Paragraph("Progress", cellb), Paragraph("Owner and due date", cellb), Paragraph("Committee review", cellb)]]
        for g in goals:
            lb, col = STATUS.get(g["status"], STATUS["not_started"])
            goal = f"<b>{g['title']}</b>" + (f"<br/><font color='#475569'>Target: {g['target']}</font>" if g.get("target") else "") + (f"<br/><font color='#475569'>{g['notes']}</font>" if g.get("notes") else "")
            rows.append([Paragraph(goal, cell), Paragraph(f"<font color='{col}'><b>{lb}</b></font>", cell), Paragraph(f"{g['progress']}%", cell),
                         Paragraph((g.get("owner") or "-") + (f"<br/>Due {g['due']}" if g.get("due") else ""), cell), Paragraph((g.get("review") or "-") + (f"<br/><font color='#64748b'>{g['reviewed_by']}</font>" if g.get("reviewed_by") else ""), cell)])
        t = Table(rows, colWidths=[wid * .32, wid * .12, wid * .1, wid * .2, wid * .26], repeatRows=1)
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), NAVY), ("VALIGN", (0, 0), (-1, -1), "TOP"), ("GRID", (0, 0), (-1, -1), .4, colors.HexColor("#d6dde6")), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]), ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)])); S.append(t)
    else: S.append(Paragraph("No goals have been added yet.", body))
    S += [Spacer(1, 10), Paragraph(f"This report shows school-wide totals only. It has no learner names or individual marks, and groups with fewer than {d.get('min_group', 5)} learners are left out.", small)]
    doc.build(S); return buf.getvalue()
