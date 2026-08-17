"""
WindOps — Realistic fleet snapshot generator for the reporting agent
====================================================================
Produces a data-contract JSON with a FULL alarm stream (not the curated demo
slice), ML-style triage decisions, and alarm state transitions
(ACTIVE_UNACK / ACTIVE_ACK / RETURN_TO_NORMAL) so the fleet agent assesses
*current* fleet state, the way a real O&M shift handover would.

Low-footprint: builds the week of SCADA to derive alarms, then discards it —
only the compact turbines + feed + road_graph survive into the snapshot.
"""
import json
import random
from datetime import datetime

import numpy as np
import pandas as pd

import generate_data as g
import scale_generate as sg


def make_snapshot(n_turbines=10, days=7, dispatch_rate=0.15, seed=1,
                  now=None, out_path="fleet_snapshot.json"):
    random.seed(seed); np.random.seed(seed)
    data = sg.generate_dataset(n_turbines, days=days,
                               dispatch_rate=dispatch_rate, seed=seed)
    fleet = pd.DataFrame(data["turbines"])
    scada = g.generate_scada(fleet)
    alarms = g.generate_alarms(fleet, scada)

    # "now" = end of the simulated window
    if now is None:
        last = max(datetime.fromisoformat(t) for t in alarms["timestamp"])
        now = last
    feed = []
    for _, a in alarms.iterrows():
        ts = datetime.fromisoformat(a["timestamp"])
        age_h = (now - ts).total_seconds() / 3600
        # emulate the classifier
        p = float(min(0.99, max(0.01,
                  a["is_true_fault"] * 0.7 + np.random.uniform(0, 0.3))))
        dec = "DISPATCH" if p >= 0.6 else ("REVIEW" if p >= 0.35 else "SUPPRESS")
        # alarm state: recent+true -> unacknowledged; recent+dispatched -> ack;
        # older alarms auto-clear to return-to-normal
        if age_h < 12 and a["is_true_fault"] == 1:
            state = "ACTIVE_UNACK"
        elif age_h < 24 and dec == "DISPATCH":
            state = "ACTIVE_ACK"
        elif age_h < 6:
            state = "ACTIVE_UNACK"
        else:
            state = "RETURN_TO_NORMAL"
        feed.append({
            "turbine_id": a["turbine_id"], "code": a["code"],
            "severity_raw": a["severity_raw"], "p_true_fault": round(p, 3),
            "decision": dec, "is_true_fault": int(a["is_true_fault"]),
            "burst_count": int(a["burst_count"]),
            "alarm_state": state, "age_hours": round(age_h, 1),
        })
    data["feed"] = feed
    data.pop("_counts", None)

    with open(out_path, "w") as f:
        json.dump(data, f)
    active = sum(1 for x in feed if x["alarm_state"].startswith("ACTIVE"))
    return out_path, {"alarms": len(feed), "active": active,
                      "turbines": n_turbines}


if __name__ == "__main__":
    path, stats = make_snapshot()
    print(f"Wrote {path}: {stats['alarms']} alarms "
          f"({stats['active']} currently active) across "
          f"{stats['turbines']} turbines")
