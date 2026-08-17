"""
WindOps — 2-Hour Cycle Runner (n8n entrypoint)
==============================================
One command that n8n executes every 2 hours. It:
  1. builds a fresh fleet snapshot,
  2. assesses urgency (with the safety interlock),
  3. generates the management PDF,
  4. prints a JSON summary to stdout for n8n to route to Slack.

n8n reads the JSON from stdout, attaches the PDF to a management channel, and
posts per-unit Slack notifications for HIGH+ turbines. Keeping all the domain
logic here (not in n8n nodes) means the pipeline is testable without n8n and
n8n stays a thin scheduler/router.

Usage:
    python run_cycle.py [--turbines N] [--out DIR]
Exit code is always 0 on success; the JSON 'escalations' list drives Slack.
"""

import argparse
import json
import os
import sys
from datetime import datetime

import make_snapshot
import pdf_report
import fleet_agent as fa


def run(turbines=10, out_dir=".", seed=None):
    os.makedirs(out_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    snap_path = os.path.join(out_dir, f"snapshot_{stamp}.json")
    pdf_path = os.path.join(out_dir, f"fleet_report_{stamp}.pdf")

    # seed=None -> vary each cycle so successive reports differ; pass an int to pin
    s = seed if seed is not None else int(datetime.now().timestamp()) % 100000
    make_snapshot.make_snapshot(n_turbines=turbines, days=7, seed=s,
                                out_path=snap_path)
    _, assessments = pdf_report.build_pdf(snap_path, pdf_path)

    with open(snap_path) as f:
        data = json.load(f)

    counts = {fa.URGENCY_LABEL[u]: 0 for u in fa.Urgency}
    for a in assessments:
        counts[fa.URGENCY_LABEL[a.urgency]] += 1

    escalations = [a for a in assessments if a.urgency >= fa.Urgency.HIGH]
    # per-unit Slack payloads: one message target per escalated turbine
    units = [{
        "turbine_id": a.turbine_id,
        "urgency": fa.URGENCY_LABEL[a.urgency],
        "emoji": fa.URGENCY_EMOJI[a.urgency],
        "blade_pct": round(a.severity_score * 100),
        "active_alarms": a.active_alarms,
        "interlock": a.interlock_tripped,
        "headline": (a.reasons[0] if a.reasons else "needs attention"),
    } for a in escalations]

    # management-channel Block Kit summary (same content as the PDF header)
    mgmt_blocks = fa.build_slack_message(data, assessments, escalations) \
        if escalations else None

    return {
        "generated_at": datetime.now().isoformat(),
        "site": data.get("site", {}).get("name", "site"),
        "turbines": len(assessments),
        "counts": counts,
        "pdf_path": os.path.abspath(pdf_path),
        "snapshot_path": os.path.abspath(snap_path),
        "needs_management_report": True,             # PDF always goes to mgmt
        "needs_unit_alerts": bool(units),
        "units": units,
        "management_slack_blocks": mgmt_blocks,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--turbines", type=int, default=10)
    ap.add_argument("--out", default=".")
    ap.add_argument("--seed", type=int, default=None)
    args = ap.parse_args()
    result = run(args.turbines, args.out, args.seed)
    # ONLY JSON on stdout so n8n can parse it cleanly
    json.dump(result, sys.stdout)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
