"""
WindOps — Scalable synthetic generator
======================================
Wraps the Phase-0 engine so fleet size and history length are parameters, and
emits the exact Section-07 data contract the optimizer + dashboard consume.
Used by stress_test.py to produce 1x / 10x / 50x / 100x fleets.

Reuses generate_data.py's physics (power curve, alarm tells, blade model) so the
scaled data stays realistic — only the counts grow.
"""
import math
import random
import numpy as np
import pandas as pd
from datetime import datetime, timedelta

import generate_data as g


def build_fleet(n_turbines, seed=42):
    random.seed(seed); np.random.seed(seed)
    base_lat, base_lon = 41.250, -101.500
    cols = max(5, int(round(math.sqrt(n_turbines))))   # keep a roughly square site
    turbines = []
    for i in range(n_turbines):
        row, col = divmod(i, cols)
        lat = base_lat + row * 0.012 + np.random.uniform(-0.002, 0.002)
        lon = base_lon + col * 0.014 + np.random.uniform(-0.002, 0.002)
        model = random.choice(g.TURBINE_MODELS)
        turbines.append({
            "turbine_id": f"WTG-{i+1:03d}",
            "model": model,
            "rated_kw": {"Vestas V150-4.2": 4200, "Siemens SG 5.0-145": 5000,
                         "GE 5.5-158": 5500}[model],
            "lat": round(lat, 6), "lon": round(lon, 6),
            "commissioned_year": random.choice([2018, 2019, 2020, 2021]),
        })
    return pd.DataFrame(turbines)


def generate_dataset(n_turbines, days=7, dispatch_rate=0.15, seed=42):
    """Full pipeline -> dict in the Section-07 contract shape."""
    random.seed(seed); np.random.seed(seed)
    g.N_TURBINES = n_turbines
    g.DAYS = days

    fleet = build_fleet(n_turbines, seed)
    ids, dist, time_min = g.build_road_graph(fleet)
    scada = g.generate_scada(fleet)
    alarms = g.generate_alarms(fleet, scada)
    damage = g.generate_blade_damage(fleet)

    dmg = {d["turbine_id"]: d for d in damage.to_dict("records")}
    # per-turbine dispatch counts: a fraction of the fleet needs a crew today
    n_dispatch = max(1, int(round(n_turbines * dispatch_rate)))
    dispatch_ids = set(random.sample(list(fleet["turbine_id"]), n_dispatch))

    turbines = []
    for _, t in fleet.iterrows():
        tid = t["turbine_id"]
        d = dmg[tid]
        turbines.append({
            "turbine_id": tid, "model": t["model"], "rated_kw": int(t["rated_kw"]),
            "lat": t["lat"], "lon": t["lon"],
            "commissioned_year": int(t["commissioned_year"]),
            "crack_length_mm": d["crack_length_mm"],
            "growth_mm_per_month": d["growth_mm_per_month"],
            "severity_score": d["severity_score"],
            "dispatch": 1 if tid in dispatch_ids else 0,
            "suppress": 0, "review": 0, "total": 0,
        })

    return {
        "site": {"name": f"StressSite-{n_turbines}", "mw": n_turbines * 5,
                 "lat": 41.25, "lon": -101.5},
        "generated": datetime.now().isoformat(),
        "turbines": turbines,
        "road_graph": {"nodes": ids,
                       "distance_km": dist.tolist(),
                       "time_min": time_min.tolist()},
        "_counts": {"scada_rows": len(scada), "alarm_events": len(alarms),
                    "dispatch_stops": n_dispatch},
    }


if __name__ == "__main__":
    import sys
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 100
    d = generate_dataset(n)
    print(f"{n} turbines: {d['_counts']['scada_rows']:,} SCADA rows, "
          f"{d['_counts']['alarm_events']:,} alarms, "
          f"{d['_counts']['dispatch_stops']} dispatch stops")
