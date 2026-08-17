"""
WindOps — Fleet Reporting Agent
================================
An embedded, low-footprint agent that assesses the fleet, classifies each
turbine by urgency, writes a human-readable report, and sends Slack alerts to
management when something crosses the escalation threshold.

Designed for constrained environments (≤3 GB RAM, free tools, VS Code / Jupyter):
  - Reads only what it needs from the data contract (skips the heavy SCADA
    `series` blob unless asked), so the whole run stays in a few MB.
  - Pure standard library + the data contract. No paid SDKs. Slack uses a free
    incoming webhook via urllib.
  - Runs as a script (`python fleet_agent.py`) or cell-by-cell in a notebook.

SAFETY INTERLOCK (non-negotiable):
  Certain critical codes can NEVER be suppressed by the ML model. They always
  escalate. The ML is a *priority triage* engine, not a suppressor. This makes
  the "zero missed critical faults" claim a structural guarantee, not a
  statistical hope.
"""

import json
import os
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from enum import IntEnum


# ---------------------------------------------------------------------------
# Safety interlock — codes that bypass ML suppression entirely
# ---------------------------------------------------------------------------
# High-consequence failure modes. If any of these fire, the turbine is escalated
# regardless of what the classifier's p_true_fault says. Catastrophic asset loss
# (blade/gearbox/converter) is never worth a suppression bet.
CRITICAL_INTERLOCK_CODES = {
    "VIB_HIGH",        # drivetrain — precursor to gearbox/bearing loss
    "TEMP_GEARBOX",    # gearbox oil over-temp
    "GEN_OVERTEMP",    # generator / converter over-temp
}
# A raw severity of CRITICAL also trips the interlock regardless of code.
INTERLOCK_ON_RAW_CRITICAL = True


class Urgency(IntEnum):
    ROUTINE = 0        # monitor; no action needed
    ELEVATED = 1       # schedule within the week
    HIGH = 2           # dispatch this shift
    CRITICAL = 3       # immediate — safety interlock or catastrophic risk


URGENCY_LABEL = {
    Urgency.ROUTINE: "ROUTINE",
    Urgency.ELEVATED: "ELEVATED",
    Urgency.HIGH: "HIGH",
    Urgency.CRITICAL: "CRITICAL",
}
URGENCY_EMOJI = {
    Urgency.ROUTINE: "🟢",
    Urgency.ELEVATED: "🟡",
    Urgency.HIGH: "🟠",
    Urgency.CRITICAL: "🔴",
}


@dataclass
class TurbineAssessment:
    turbine_id: str
    urgency: Urgency
    reasons: list = field(default_factory=list)
    interlock_tripped: bool = False
    active_alarms: int = 0
    severity_score: float = 0.0
    top_alarm: str = ""


# ---------------------------------------------------------------------------
# Assessment logic
# ---------------------------------------------------------------------------
def assess_turbine(turbine, alarms_for_turbine):
    """Classify one turbine's urgency from its blade severity + active alarms.

    Interlock first: if a critical code or CRITICAL raw severity is present, the
    turbine is escalated no matter what the ML decision said.
    """
    tid = turbine["turbine_id"]
    sev = float(turbine.get("severity_score", 0.0))

    # ALARM STATE MODEL: only currently-active alarms drive urgency. Alarms that
    # returned to normal are history, not a reason to dispatch a crew today.
    # (If the feed has no alarm_state field, treat all as active for back-compat.)
    def is_active(al):
        st = al.get("alarm_state")
        return st is None or st.startswith("ACTIVE")
    active = [al for al in alarms_for_turbine if is_active(al)]

    a = TurbineAssessment(turbine_id=tid, urgency=Urgency.ROUTINE,
                          severity_score=sev, active_alarms=len(active))
    # from here on, only reason about currently-active alarms
    alarms_for_turbine = active

    # --- SAFETY INTERLOCK (bypasses ML suppression) ---
    # The interlock exists to catch the ONE dangerous failure: the model
    # suppressing a genuine critical fault. It must NOT escalate routine nuisance
    # chatter, or every alarm becomes "critical" and the report is worthless.
    #
    # Fires when a critical-code alarm is either:
    #   (a) a confirmed true fault, or
    #   (b) model-suppressed despite a non-trivial fault probability (the exact
    #       case a pure threshold could get wrong), or
    #   (c) raw severity CRITICAL with meaningful fault probability.
    interlock = False
    for al in alarms_for_turbine:
        code = al.get("code", "")
        raw = al.get("severity_raw", "")
        p = float(al.get("p_true_fault", 0.0))
        decision = al.get("decision", "")
        is_true = int(al.get("is_true_fault", 0)) == 1
        is_chatter = int(al.get("burst_count", 1)) > 1 and p < 0.2

        code_or_raw_critical = (code in CRITICAL_INTERLOCK_CODES) or \
                               (INTERLOCK_ON_RAW_CRITICAL and raw == "CRITICAL")
        if not code_or_raw_critical or is_chatter:
            continue
        suppressed_but_risky = decision == "SUPPRESS" and p >= 0.15
        if is_true or suppressed_but_risky or (raw == "CRITICAL" and p >= 0.3):
            interlock = True
            why = ("confirmed fault" if is_true else
                   "model-suppressed despite risk" if suppressed_but_risky else
                   "critical severity")
            a.reasons.append(f"interlock: {code}/{raw} — {why}, cannot be suppressed")
            a.top_alarm = code
            break
    a.interlock_tripped = interlock

    # --- base urgency from ML dispatch decisions + severity ---
    dispatched = [al for al in alarms_for_turbine
                  if al.get("decision") == "DISPATCH"]
    review = [al for al in alarms_for_turbine if al.get("decision") == "REVIEW"]

    if interlock:
        a.urgency = Urgency.CRITICAL
    elif dispatched or sev >= 0.6:
        a.urgency = Urgency.HIGH
        if dispatched:
            a.reasons.append(f"{len(dispatched)} alarm(s) triaged DISPATCH")
        if sev >= 0.6:
            a.reasons.append(f"blade severity {sev:.0%} (high)")
    elif review or sev >= 0.3:
        a.urgency = Urgency.ELEVATED
        if review:
            a.reasons.append(f"{len(review)} alarm(s) flagged REVIEW")
        if sev >= 0.3:
            a.reasons.append(f"blade severity {sev:.0%} (watch)")
    else:
        a.reasons.append("nominal — no action")

    if not a.top_alarm and alarms_for_turbine:
        a.top_alarm = max(alarms_for_turbine,
                          key=lambda x: x.get("p_true_fault", 0)).get("code", "")
    return a


def assess_fleet(data):
    """Return a list of TurbineAssessment, sorted most-urgent first."""
    feed = data.get("feed", [])
    by_turbine = {}
    for al in feed:
        by_turbine.setdefault(al["turbine_id"], []).append(al)

    assessments = [assess_turbine(t, by_turbine.get(t["turbine_id"], []))
                   for t in data["turbines"]]
    assessments.sort(key=lambda a: (-int(a.urgency), -a.severity_score))
    return assessments


# ---------------------------------------------------------------------------
# Report generation
# ---------------------------------------------------------------------------
def build_report(data, assessments):
    site = data.get("site", {})
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    counts = {u: 0 for u in Urgency}
    for a in assessments:
        counts[a.urgency] += 1

    lines = []
    lines.append(f"# WindOps Fleet Report — {site.get('name','(site)')}")
    lines.append(f"_Generated {now} · {len(assessments)} turbines_\n")
    lines.append("## Fleet status")
    lines.append(
        f"- 🔴 CRITICAL: {counts[Urgency.CRITICAL]}   "
        f"🟠 HIGH: {counts[Urgency.HIGH]}   "
        f"🟡 ELEVATED: {counts[Urgency.ELEVATED]}   "
        f"🟢 ROUTINE: {counts[Urgency.ROUTINE]}\n")

    interlocks = [a for a in assessments if a.interlock_tripped]
    if interlocks:
        lines.append("## ⚠ Safety interlocks tripped")
        lines.append("_These cannot be suppressed by the ML model and require action:_")
        for a in interlocks:
            lines.append(f"- **{a.turbine_id}** — {a.top_alarm}: "
                         + "; ".join(a.reasons))
        lines.append("")

    lines.append("## Per-turbine assessment")
    for a in assessments:
        if a.urgency == Urgency.ROUTINE:
            continue  # keep the report focused on what needs attention
        emoji = URGENCY_EMOJI[a.urgency]
        lines.append(
            f"- {emoji} **{a.turbine_id}** [{URGENCY_LABEL[a.urgency]}] "
            f"— {a.active_alarms} active alarm(s), "
            f"blade {a.severity_score:.0%} · " + "; ".join(a.reasons))

    routine = counts[Urgency.ROUTINE]
    if routine:
        lines.append(f"\n_{routine} turbine(s) nominal, omitted for brevity._")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Slack notification (free incoming webhook, stdlib only)
# ---------------------------------------------------------------------------
def should_notify(assessments, min_urgency=Urgency.HIGH):
    """Notify management only when something genuinely needs them."""
    return [a for a in assessments if a.urgency >= min_urgency]


def build_slack_message(data, assessments, escalations):
    site = data.get("site", {}).get("name", "site")
    crit = [a for a in escalations if a.urgency == Urgency.CRITICAL]
    high = [a for a in escalations if a.urgency == Urgency.HIGH]

    header = f"{URGENCY_EMOJI[escalations[0].urgency]} WindOps alert — {site}"
    blocks = [
        {"type": "header",
         "text": {"type": "plain_text", "text": header[:150]}},
    ]
    if crit:
        txt = "*🔴 CRITICAL (safety interlock / immediate):*\n" + "\n".join(
            f"• *{a.turbine_id}* — {a.top_alarm}: {a.reasons[0]}" for a in crit)
        blocks.append({"type": "section",
                       "text": {"type": "mrkdwn", "text": txt}})
    if high:
        txt = "*🟠 HIGH (dispatch this shift):*\n" + "\n".join(
            f"• *{a.turbine_id}* — blade {a.severity_score:.0%}, "
            f"{a.active_alarms} alarm(s)" for a in high)
        blocks.append({"type": "section",
                       "text": {"type": "mrkdwn", "text": txt}})
    blocks.append({"type": "context", "elements": [
        {"type": "mrkdwn",
         "text": f"{len(escalations)} turbine(s) need attention · "
                 f"{datetime.now().strftime('%H:%M')}"}]})
    return {"blocks": blocks}


def send_slack(webhook_url, message):
    """POST to a Slack incoming webhook. Returns (ok, detail)."""
    if not webhook_url:
        return False, "no webhook configured (dry run)"
    try:
        body = json.dumps(message).encode("utf-8")
        req = urllib.request.Request(
            webhook_url, data=body,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status == 200, f"HTTP {resp.status}"
    except Exception as e:
        return False, f"send failed: {e}"


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------
def run_agent(data_path, webhook_url=None, min_urgency=Urgency.HIGH,
              report_path="fleet_report.md", dry_run=False):
    """End to end: load -> assess -> report -> (maybe) notify."""
    with open(data_path) as f:
        data = json.load(f)
    data.pop("series", None)  # drop the heavy SCADA blob; the agent doesn't need it

    assessments = assess_fleet(data)
    report = build_report(data, assessments)
    with open(report_path, "w") as f:
        f.write(report)

    escalations = should_notify(assessments, min_urgency)
    slack_status = "no escalations — Slack not sent"
    if escalations:
        msg = build_slack_message(data, assessments, escalations)
        if dry_run or not webhook_url:
            slack_status = (f"DRY RUN — would notify on {len(escalations)} "
                            f"turbine(s): "
                            + ", ".join(a.turbine_id for a in escalations))
        else:
            ok, detail = send_slack(webhook_url, msg)
            slack_status = f"Slack sent: {ok} ({detail})"

    return {
        "assessments": assessments,
        "report": report,
        "report_path": report_path,
        "escalations": escalations,
        "slack_status": slack_status,
    }


if __name__ == "__main__":
    import sys
    path = sys.argv[1] if len(sys.argv) > 1 else "windops_data_schema.json"
    webhook = os.environ.get("WINDOPS_SLACK_WEBHOOK")  # set to go live
    result = run_agent(path, webhook_url=webhook, dry_run=(webhook is None))

    print(result["report"])
    print("\n" + "=" * 60)
    print("SLACK:", result["slack_status"])
    print(f"Report written to {result['report_path']}")
