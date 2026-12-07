"""Survey office PDF due diligence report with before and after satellite thumbnails."""
import io
from datetime import date
from xml.sax.saxutils import escape as xml_escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import HRFlowable, Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

COL = {"HIGH": "#A5402C", "MEDIUM": "#BF8A2A", "LOW": "#4C7A47"}
LVL = {"high": "#A5402C", "medium": "#BF8A2A", "info": "#5F7B57"}
INK = colors.HexColor("#17211C")
MUT = colors.HexColor("#44504A")
RULE = colors.HexColor("#C7BDA5")
PAPER = colors.HexColor("#F3EEE2")
PAPER_2 = colors.HexColor("#EAE3D2")


def _f(v, unit="", nd=0):
    return "n/a" if v is None else f"{v:.{nd}f}{unit}"


def _table(rows, widths=None, size=8.5, mono_last=True):
    t = Table(rows, colWidths=widths)
    styles = [
        ("FONTNAME", (0, 0), (-1, 0), "Courier-Bold"),
        ("FONTSIZE", (0, 0), (-1, 0), 7.5),
        ("TEXTCOLOR", (0, 0), (-1, 0), MUT),
        ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 1), (-1, -1), size),
        ("TEXTCOLOR", (0, 1), (-1, -1), INK),
        ("BACKGROUND", (0, 0), (-1, 0), PAPER_2),
        ("LINEABOVE", (0, 0), (-1, 0), 0.6, RULE),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, RULE),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]
    if mono_last:
        styles.append(("FONTNAME", (-1, 1), (-1, -1), "Courier"))
        styles.append(("ALIGN", (-1, 0), (-1, -1), "RIGHT"))
    t.setStyle(TableStyle(styles))
    return t


def _draw_bg(canvas, doc):
    canvas.saveState()
    canvas.setFillColor(colors.HexColor("#FBF8F1"))
    canvas.rect(0, 0, A4[0], A4[1], stroke=0, fill=1)
    canvas.restoreState()


def make(rep, label="", thumbs=None):
    thumbs = thumbs or {}
    safe_label = xml_escape((label or "").strip()[:80])
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title="LandScan Survey Report",
    )
    ss = getSampleStyleSheet()
    h1 = ParagraphStyle("h1", parent=ss["Title"], fontName="Times-Roman", fontSize=22, leading=26, alignment=0, textColor=INK, spaceAfter=3)
    h2 = ParagraphStyle("h2", parent=ss["Heading2"], fontName="Times-Roman", fontSize=13, leading=16, textColor=INK, spaceBefore=10, spaceAfter=5)
    p = ParagraphStyle("p", parent=ss["BodyText"], fontName="Helvetica", fontSize=9.5, leading=13.5, textColor=INK)
    mono = ParagraphStyle("mono", parent=p, fontName="Courier", fontSize=8, leading=11, textColor=MUT)

    kind = "DRAWN BOUNDARY" if rep.get("polygon") else f"PIN RADIUS {rep.get('radius') or 100:.0f} M"
    s = [
        Paragraph("LANDSCAN SURVEY RECORD", mono),
        Paragraph("Land Due Diligence Report", h1),
        Paragraph(
            f"{safe_label + '  |  ' if safe_label else ''}"
            f"{rep['lat']:.5f} N, {rep['lon']:.5f} E  |  {kind}  |  "
            f"{rep['area_m2']:,.0f} SQ M, {rep['area_acres']:.2f} AC  |  {date.today():%d %b %Y}".upper(),
            mono,
        ),
        Spacer(1, 5),
        HRFlowable(width="100%", thickness=0.6, color=RULE),
        Spacer(1, 7),
    ]
    if rep["demo"]:
        s.append(Paragraph("<font color='#A8432F'><b>SAMPLE MODE, simulated figures only.</b></font>", p))

    vc = COL[rep["verdict"]]
    s += [
        Paragraph(
            f"<font face='Times-Bold' size=22 color='{vc}'>{rep['risk']}</font>"
            f"<font face='Courier' size=9 color='#525E57'>/100</font>&nbsp;&nbsp;&nbsp;"
            f"<font face='Courier-Bold' size=9.5 color='{vc}'>{xml_escape(rep['verdict'])} RISK</font>"
            f"&nbsp;&nbsp;&nbsp;<font face='Courier' size=8.5 color='#525E57'>GROWTH {xml_escape(rep['growth']).upper()}</font>",
            p,
        ),
        Spacer(1, 6),
    ]

    ys = sorted(thumbs)
    if ys:
        cells, caps = [], []
        for y in ys:
            cells.append(Image(io.BytesIO(thumbs[y]), width=82 * mm, height=82 * mm))
            caps.append(Paragraph(f"{y} SATELLITE FRAME, PLOT OUTLINED IN OCHRE", mono))
        t = Table([cells, caps], colWidths=[87 * mm] * len(ys))
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 1), (-1, 1), 4)]))
        s += [Paragraph("Then and now", h2), t]

    s.append(Paragraph("Findings", h2))
    for f in rep["flags"]:
        s.append(
            KeepTogether([
                Paragraph(
                    f"<font face='Courier-Bold' size=8 color='{LVL[f['level']]}'>{xml_escape(f['level'].upper())}</font> "
                    f"<b>{xml_escape(f['title'])}</b><br/><font color='#525E57'>{xml_escape(f['detail'])}</font>",
                    p,
                ),
                Spacer(1, 4),
            ])
        )

    ev = rep.get("evidence") or {}
    w = ev.get("water") or {}
    sar = ev.get("sar") or {}
    water_rows = [
        ["WATER AND DRAINAGE", "READING"],
        ["Surface water on plot", _f(w.get("on"), "%")],
        ["Within 30 m buffer", _f(w.get("m30"), "%")],
        ["Within 300 m ring", _f(w.get("m300"), "%")],
        ["Height above nearest drainage", _f(ev.get("hand"), " m", 1)],
        ["Radar wet share, monsoon vs dry",
         f"{_f(sar.get('mon') and sar['mon'] * 100, '%')} / {_f(sar.get('dry') and sar['dry'] * 100, '%')}" if sar else "n/a"],
    ]
    terrain_rows = [
        ["TERRAIN AND SCALE", "READING"],
        ["Plot size", f"{rep['area_m2']:,.0f} sq m, {rep['area_acres']:.2f} ac"],
        ["Satellite pixels at 10 m", str(ev.get("pixels", 0))],
        ["Ground slope", _f(ev.get("slope"), " deg", 1)],
        ["Below 1 km surrounding average", _f(ev.get("below_surroundings_m"), " m", 1)],
    ]
    s.append(KeepTogether([Paragraph("Water", h2), _table(water_rows, [110 * mm, 64 * mm])]))
    s.append(KeepTogether([Paragraph("Terrain", h2), _table(terrain_rows, [110 * mm, 64 * mm])]))

    hyd = rep.get("hyderabad")
    if hyd and hyd.get("in_hmda") and hyd.get("available"):
        lakes = hyd.get("lakes") or []
        dis = hyd.get("disappeared") or []
        streams = hyd.get("streams") or []
        is_live = "TGRAC HMDA GIS" in str(hyd.get("source") or "")
        top_lake = f"{xml_escape(lakes[0]['name'])}, {lakes[0]['dist_m']:.0f} m" if lakes else "None within 350 m"
        buf_rule = f"{lakes[0]['buffer_m']} m GO 168 buffer" if lakes else "n/a"
        lake_st = xml_escape(lakes[0]["status_2023"]) if lakes else "n/a"
        dis_txt = f"{dis[0]['dist_m']:.0f} m away, {dis[0]['area_acres']:.1f} ac" if dis else ("None within 150 m" if is_live else "TGRAC offline")
        str_txt = f"{xml_escape(str(streams[0].get('category') or 'Nala'))}, {streams[0]['dist_m']:.0f} m away" if streams else "None mapped within 120 m"
        hyd_rows = [
            ["HYDERABAD WATER RECORD", "VALUE"],
            ["Jurisdiction", xml_escape(str(hyd.get("jurisdiction") or "HMDA"))],
            ["Ward or village", xml_escape(", ".join(x for x in (hyd.get("village"), hyd.get("mandal")) if x) or "n/a")],
            ["Nearest water body", top_lake],
            ["Buffer rule and status", f"{buf_rule}, {lake_st}"],
            ["Historical disappeared tank", dis_txt],
            ["Nearby stream or nala", str_txt],
        ]
        s.append(KeepTogether([Paragraph("Hyderabad HMDA water record", h2), _table(hyd_rows, [85 * mm, 89 * mm])]))

    s.append(KeepTogether([
        Paragraph("Land use history, 2017 to 2024", h2),
        _table(
            [["YEAR"] + [str(t["year"]) for t in rep["timeline"]],
             ["Cover"] + [xml_escape(str(t["cover"])) for t in rep["timeline"]]],
            size=8,
            mono_last=False,
        ),
    ]))

    s.append(KeepTogether([
        Paragraph("Year over year embedding shift", h2),
        _table(
            [["PERIOD"] + [f"{x['from']} to {str(x['to'])[2:]}" for x in rep["steps"]],
             ["Shift"] + [("n/a" if x["change"] is None else f"{x['change']:.2f}") + ("*" if x["big"] else "") for x in rep["steps"]]],
            size=8,
            mono_last=False,
        ),
        Spacer(1, 3),
        Paragraph("* UNUSUALLY LARGE CHANGE COMPARED TO THIS PLOT'S NORMAL YEARLY DRIFT", mono),
    ]))

    look = rep.get("lookalike")
    if look:
        s += [
            Paragraph("Pattern match", h2),
            Paragraph(
                ", ".join(f"{xml_escape(str(k))}: {v:.2f}" for k, v in look["scores"].items())
                + f"  |  THRESHOLD {look['thresholds']['sim']:.2f}, "
                + ("CALIBRATED" if look["thresholds"]["calibrated"] else "DEFAULT"),
                mono,
            ),
        ]

    s += [
        Spacer(1, 10),
        HRFlowable(width="100%", thickness=0.6, color=RULE),
        Spacer(1, 6),
        Paragraph(
            "Screening evidence built on 10 m satellite datasets including Google DeepMind AlphaEarth Foundations, "
            "Dynamic World, JRC Global Surface Water, Sentinel 1, MERIT Hydro, SRTM, and Sentinel 2. "
            "Does not replace a title search, revenue survey, legal verification, or site inspection.",
            mono,
        ),
    ]
    doc.build(s, onFirstPage=_draw_bg, onLaterPages=_draw_bg)
    return buf.getvalue()
