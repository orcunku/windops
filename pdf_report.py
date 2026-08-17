"""
WindOps — Management PDF Report Generator
=========================================
Produces a WRITTEN management report (PDF) reflecting the overall fleet
situation: executive summary, urgency breakdown, safety interlocks, per-turbine
detail, and the day's route plan. Designed to be generated every 2 hours by n8n
and delivered to management, with per-unit Slack notifications handled separately
by fleet_agent.py.

Consumes the same fleet snapshot the agent assesses, so the PDF and the Slack
alerts always tell the same story. Pure reportlab (free).
"""

import json
import os
from datetime import datetime

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import cm
from reportlab.platypus import (SimpleDocTemplate, Paragraph, Spacer, Table,
                                TableStyle, PageBreak)

import fleet_agent as fa

# --- palette ---
NAVY = colors.HexColor("#1a2b4a")
SLATE = colors.HexColor("#475569")
RED = colors.HexColor("#dc2626")
ORANGE = colors.HexColor("#ea580c")
YELLOW = colors.HexColor("#ca8a04")
GREEN = colors.HexColor("#16a34a")
LIGHT = colors.HexColor("#f1f5f9")

URGENCY_COLOR = {
    fa.Urgency.CRITICAL: RED,
    fa.Urgency.HIGH: ORANGE,
    fa.Urgency.ELEVATED: YELLOW,
    fa.Urgency.ROUTINE: GREEN,
}


def _styles():
    ss = getSampleStyleSheet()
    ss.add(ParagraphStyle("WTitle", parent=ss["Title"], textColor=NAVY,
                          fontSize=20, spaceAfter=4))
    ss.add(ParagraphStyle("WSub", parent=ss["Normal"], textColor=SLATE,
                          fontSize=9, spaceAfter=12))
    ss.add(ParagraphStyle("WH2", parent=ss["Heading2"], textColor=NAVY,
                          fontSize=13, spaceBefore=14, spaceAfter=6))
    ss.add(ParagraphStyle("WBody", parent=ss["Normal"], fontSize=9.5,
                          leading=14, textColor=colors.HexColor("#1e293b")))
    ss.add(ParagraphStyle("WSmall", parent=ss["Normal"], fontSize=8,
                          textColor=SLATE))
    return ss


def _summary_narrative(data, assessments):
    """A short written paragraph — the 'what's going on' a manager reads first."""
    counts = {u: 0 for u in fa.Urgency}
    for a in assessments:
        counts[a.urgency] += 1
    interlocks = [a for a in assessments if a.interlock_tripped]
    site = data.get("site", {}).get("name", "the site")

    parts = []
    if counts[fa.Urgency.CRITICAL]:
        parts.append(
            f"<b>{counts[fa.Urgency.CRITICAL]} turbine(s) are CRITICAL</b> and "
            f"require immediate attention")
        if interlocks:
            ids = ", ".join(a.turbine_id for a in interlocks[:5])
            parts.append(
                f"including {len(interlocks)} safety interlock(s) that cannot be "
                f"suppressed by the triage model ({ids})")
    if counts[fa.Urgency.HIGH]:
        parts.append(f"{counts[fa.Urgency.HIGH]} turbine(s) are HIGH priority for "
                     f"dispatch this shift")
    if counts[fa.Urgency.ELEVATED]:
        parts.append(f"{counts[fa.Urgency.ELEVATED]} are ELEVATED (schedule this "
                     f"week)")
    routine = counts[fa.Urgency.ROUTINE]
    if not parts:
        return (f"As of this report, all {len(assessments)} turbines at {site} are "
                f"operating nominally with no action required.")
    body = "; ".join(parts)
    tail = (f" The remaining {routine} turbine(s) are nominal."
            if routine else "")
    return (f"At {site}, {body}.{tail} Detail and the recommended crew route "
            f"follow below.")


def _kpi_table(assessments):
    counts = {u: 0 for u in fa.Urgency}
    for a in assessments:
        counts[a.urgency] += 1
    rows = [["CRITICAL", "HIGH", "ELEVATED", "ROUTINE"],
            [str(counts[fa.Urgency.CRITICAL]), str(counts[fa.Urgency.HIGH]),
             str(counts[fa.Urgency.ELEVATED]), str(counts[fa.Urgency.ROUTINE])]]
    t = Table(rows, colWidths=[4.2 * cm] * 4, rowHeights=[0.7 * cm, 1.1 * cm])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, 1), RED),
        ("BACKGROUND", (1, 0), (1, 1), ORANGE),
        ("BACKGROUND", (2, 0), (2, 1), YELLOW),
        ("BACKGROUND", (3, 0), (3, 1), GREEN),
        ("TEXTCOLOR", (0, 0), (-1, -1), colors.white),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("FONTSIZE", (0, 0), (-1, 0), 9),
        ("FONTSIZE", (0, 1), (-1, 1), 22),
        ("FONTNAME", (0, 1), (-1, 1), "Helvetica-Bold"),
        ("TOPPADDING", (0, 1), (-1, 1), 2),
    ]))
    return t


def _turbine_table(assessments, styles):
    header = ["Turbine", "Urgency", "Blade", "Active alarms", "Reason"]
    rows = [header]
    style_cmds = [
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT]),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]
    for i, a in enumerate(assessments, start=1):
        reason = "; ".join(a.reasons)[:70]
        rows.append([
            a.turbine_id,
            fa.URGENCY_LABEL[a.urgency],
            f"{a.severity_score:.0%}",
            str(a.active_alarms),
            Paragraph(reason, styles["WSmall"]),
        ])
        style_cmds.append(
            ("TEXTCOLOR", (1, i), (1, i), URGENCY_COLOR[a.urgency]))
        style_cmds.append(
            ("FONTNAME", (1, i), (1, i), "Helvetica-Bold"))
    t = Table(rows, colWidths=[2 * cm, 2 * cm, 1.4 * cm, 2.2 * cm, 8.5 * cm])
    t.setStyle(TableStyle(style_cmds))
    return t


def _route_section(data, assessments, styles):
    """Optimized crew route over dispatch-worthy turbines, on the road graph."""
    flow = []
    dispatch = [a for a in assessments if a.urgency >= fa.Urgency.HIGH]
    if not dispatch:
        flow.append(Paragraph("No dispatch-priority turbines this cycle; no crew "
                              "route required.", styles["WBody"]))
        return flow

    rg = data.get("road_graph")
    if not rg:
        flow.append(Paragraph("Route graph unavailable in this snapshot.",
                              styles["WBody"]))
        return flow

    # simple NN + 2-opt on the road graph (same logic as the dashboard/optimizer)
    idx = {n: i for i, n in enumerate(rg["nodes"])}
    D = rg["distance_km"]
    ids = [idx[a.turbine_id] for a in dispatch if a.turbine_id in idx]

    def tour_km(order):
        if not order:
            return 0
        t = D[0][order[0]]
        for x, y in zip(order, order[1:]):
            t += D[x][y]
        return t + D[order[-1]][0]

    unvis, order, cur = set(ids), [], 0
    while unvis:
        nxt = min(unvis, key=lambda j: D[cur][j])
        order.append(nxt); unvis.remove(nxt); cur = nxt
    # 2-opt
    improved = True
    while improved:
        improved = False
        for i in range(len(order) - 1):
            for k in range(i + 1, len(order)):
                cand = order[:i] + order[i:k + 1][::-1] + order[k + 1:]
                if tour_km(cand) < tour_km(order) - 1e-9:
                    order, improved = cand, True
    seq = " → ".join(["DEPOT"] + [rg["nodes"][i] for i in order] + ["DEPOT"])
    flow.append(Paragraph(
        f"Recommended crew route ({len(order)} stops, "
        f"{tour_km(order):.1f} km): {seq}", styles["WBody"]))
    return flow


def build_pdf(snapshot_path, out_path="fleet_report.pdf"):
    with open(snapshot_path) as f:
        data = json.load(f)
    data.pop("series", None)
    assessments = fa.assess_fleet(data)
    styles = _styles()
    now = datetime.now()

    doc = SimpleDocTemplate(out_path, pagesize=A4,
                            topMargin=1.5 * cm, bottomMargin=1.5 * cm,
                            leftMargin=1.6 * cm, rightMargin=1.6 * cm,
                            title="WindOps Fleet Situation Report")
    story = []
    site = data.get("site", {}).get("name", "Wind Site")
    story.append(Paragraph("WindOps Fleet Situation Report", styles["WTitle"]))
    story.append(Paragraph(
        f"{site} &nbsp;·&nbsp; {len(assessments)} turbines &nbsp;·&nbsp; "
        f"generated {now:%Y-%m-%d %H:%M} &nbsp;·&nbsp; 2-hour cycle",
        styles["WSub"]))

    story.append(_kpi_table(assessments))
    story.append(Spacer(1, 10))

    story.append(Paragraph("Executive summary", styles["WH2"]))
    story.append(Paragraph(_summary_narrative(data, assessments),
                           styles["WBody"]))

    interlocks = [a for a in assessments if a.interlock_tripped]
    if interlocks:
        story.append(Paragraph("Safety interlocks (cannot be ML-suppressed)",
                               styles["WH2"]))
        for a in interlocks:
            story.append(Paragraph(
                f"• <b>{a.turbine_id}</b> — {a.top_alarm}: "
                f"{'; '.join(a.reasons)}", styles["WBody"]))

    story.append(Paragraph("Recommended crew route", styles["WH2"]))
    story.extend(_route_section(data, assessments, styles))

    story.append(Paragraph("Per-turbine assessment", styles["WH2"]))
    story.append(_turbine_table(assessments, styles))

    story.append(Spacer(1, 14))
    story.append(Paragraph(
        "Generated by WindOps. Triage model is a priority engine, not a "
        "suppressor; critical safety codes always escalate regardless of model "
        "output. Data in this demo is synthetic.", styles["WSmall"]))

    doc.build(story)
    return out_path, assessments


if __name__ == "__main__":
    import sys
    snap = sys.argv[1] if len(sys.argv) > 1 else "fleet_snapshot.json"
    path, assessments = build_pdf(snap)
    crit = sum(1 for a in assessments if a.urgency == fa.Urgency.CRITICAL)
    print(f"Wrote {path} — {len(assessments)} turbines, {crit} critical")
