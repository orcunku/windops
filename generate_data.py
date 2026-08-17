"""
Phase 0 — Synthetic Wind Farm Data Engine
==========================================
Generates a believable 10-turbine wind farm for the WindOps observation system:

  1. Turbine fleet  : coordinates, model, road-network graph (travel times)
  2. SCADA series   : wind, power (via power curve), temps, pitch, vibration
  3. Alarm stream   : events LABELLED as TRUE fault vs FALSE alarm (nuisance)
  4. Blade damage   : per-turbine crack severity (stands in for the OpenCV output)

Everything is seeded (reproducible) and written to /output as CSV + JSON so the
dashboard and the ML classifier can consume it. This synthetic layer stays in
the product permanently as a demo / test mode.
"""

import json
import math
import os
import random
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

SEED = 42
random.seed(SEED)
np.random.seed(SEED)

OUT = os.path.join(os.path.dirname(__file__), "..", "output")
os.makedirs(OUT, exist_ok=True)

N_TURBINES = 10
DAYS = 7                       # a week of history
FREQ_MIN = 10                  # one SCADA row every 10 minutes
TURBINE_MODELS = ["Vestas V150-4.2", "Siemens SG 5.0-145", "GE 5.5-158"]

# ---------------------------------------------------------------------------
# 1. TURBINE FLEET + ROAD NETWORK
# ---------------------------------------------------------------------------

def build_fleet():
    """Place turbines on a rough grid around a site, give each a substation road link."""
    base_lat, base_lon = 41.250, -101.500        # fictional plains site
    turbines = []
    for i in range(N_TURBINES):
        row, col = divmod(i, 5)
        lat = base_lat + row * 0.012 + np.random.uniform(-0.002, 0.002)
        lon = base_lon + col * 0.014 + np.random.uniform(-0.002, 0.002)
        turbines.append({
            "turbine_id": f"WTG-{i+1:02d}",
            "model": random.choice(TURBINE_MODELS),
            "rated_kw": {"Vestas V150-4.2": 4200,
                          "Siemens SG 5.0-145": 5000,
                          "GE 5.5-158": 5500}[random.choice(TURBINE_MODELS)],
            "lat": round(lat, 6),
            "lon": round(lon, 6),
            "commissioned_year": random.choice([2018, 2019, 2020, 2021]),
        })
    # fix rated_kw to actually match model
    for t in turbines:
        t["rated_kw"] = {"Vestas V150-4.2": 4200,
                          "Siemens SG 5.0-145": 5000,
                          "GE 5.5-158": 5500}[t["model"]]
    return pd.DataFrame(turbines)


def haversine_km(lat1, lon1, lat2, lon2):
    R = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi/2)**2 + math.cos(p1)*math.cos(p2)*math.sin(dlmb/2)**2
    return 2 * R * math.asin(math.sqrt(a))


def build_road_graph(fleet):
    """Full distance/time matrix between turbines + a depot (index 0 = O&M building)."""
    depot = {"turbine_id": "DEPOT", "lat": 41.240, "lon": -101.510}
    nodes = [depot] + fleet.to_dict("records")
    ids = [n["turbine_id"] for n in nodes]
    n = len(nodes)
    dist = np.zeros((n, n))
    time_min = np.zeros((n, n))
    for i in range(n):
        for j in range(n):
            if i == j:
                continue
            # site roads aren't straight lines: inflate crow-flies by 1.35x
            km = haversine_km(nodes[i]["lat"], nodes[i]["lon"],
                              nodes[j]["lat"], nodes[j]["lon"]) * 1.35
            dist[i, j] = round(km, 3)
            time_min[i, j] = round(km / 30 * 60, 1)   # 30 km/h on gravel roads
    return ids, dist, time_min


# ---------------------------------------------------------------------------
# 2. SCADA TIME-SERIES  (physics-ish power curve)
# ---------------------------------------------------------------------------

def power_curve(wind_ms, rated_kw):
    """Simplified turbine power curve: cut-in 3, rated 12, cut-out 25 m/s."""
    cut_in, rated_ws, cut_out = 3.0, 12.0, 25.0
    if wind_ms < cut_in or wind_ms >= cut_out:
        return 0.0
    if wind_ms >= rated_ws:
        return rated_kw
    # cubic ramp between cut-in and rated
    frac = (wind_ms - cut_in) / (rated_ws - cut_in)
    return rated_kw * frac**3


def generate_scada(fleet):
    start = datetime(2025, 1, 1, 0, 0)
    steps = int(DAYS * 24 * 60 / FREQ_MIN)
    rows = []
    for _, t in fleet.iterrows():
        # each turbine gets a slightly different wind regime (diurnal + noise)
        base_wind = np.random.uniform(6, 9)
        for s in range(steps):
            ts = start + timedelta(minutes=FREQ_MIN * s)
            hour = ts.hour + ts.minute / 60
            diurnal = 2.0 * math.sin((hour - 6) / 24 * 2 * math.pi)
            wind = max(0, base_wind + diurnal + np.random.normal(0, 1.5))
            power = power_curve(wind, t["rated_kw"])
            # add small measurement noise + curtailment occasionally
            power *= np.random.uniform(0.95, 1.0)
            amb_temp = 8 + 6 * math.sin((hour - 9) / 24 * 2 * math.pi) + np.random.normal(0, 1)
            gearbox_temp = amb_temp + 45 + power / t["rated_kw"] * 20 + np.random.normal(0, 2)
            pitch = 0 if wind < 12 else min(25, (wind - 12) * 2.5) + np.random.normal(0, 0.5)
            vibration = 0.8 + power / t["rated_kw"] * 0.6 + np.random.normal(0, 0.1)
            rows.append({
                "turbine_id": t["turbine_id"],
                "timestamp": ts.isoformat(),
                "wind_ms": round(wind, 2),
                "power_kw": round(power, 1),
                "ambient_temp_c": round(amb_temp, 2),
                "gearbox_temp_c": round(gearbox_temp, 2),
                "pitch_deg": round(max(0, pitch), 2),
                "vibration_mm_s": round(max(0, vibration), 3),
            })
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# 3. ALARM STREAM  (LABELLED: true fault vs false alarm)
# ---------------------------------------------------------------------------

ALARM_CATALOG = {
    # code            : (description, base_true_probability)
    "GRID_UV":        ("Grid undervoltage ride-through",      0.05),  # almost always nuisance
    "PITCH_CHATTER":  ("Pitch position sensor fluctuation",   0.15),
    "TEMP_GEARBOX":   ("Gearbox oil temperature high",        0.65),
    "VIB_HIGH":       ("Drivetrain vibration exceedance",     0.75),
    "YAW_MISALIGN":   ("Yaw misalignment warning",            0.30),
    "GEN_OVERTEMP":   ("Generator overtemperature",           0.60),
    "COMMS_LOSS":     ("SCADA communication timeout",         0.10),
    "ICE_DETECT":     ("Blade ice detection",                 0.40),
}

def generate_alarms(fleet, scada):
    """
    Emit alarm events. Each alarm is labelled is_true_fault (ground truth).
    We encode realistic 'tells':
      - chattering (many events in a short window) -> usually FALSE
      - alarm corroborated by sensor exceedance    -> usually TRUE
      - grid/comms codes                           -> usually FALSE (transient)
    """
    scada_by_t = {tid: df.sort_values("timestamp").reset_index(drop=True)
                  for tid, df in scada.groupby("turbine_id")}
    events = []
    aid = 0
    for _, t in fleet.iterrows():
        tid = t["turbine_id"]
        df = scada_by_t[tid]
        # number of alarm episodes for this turbine over the week
        n_alarms = np.random.poisson(18)
        for _ in range(n_alarms):
            code = random.choice(list(ALARM_CATALOG.keys()))
            desc, base_p = ALARM_CATALOG[code]
            idx = np.random.randint(0, len(df))
            row = df.iloc[idx]
            ts = row["timestamp"]

            # ---- decide ground truth with realistic signal ----
            p = base_p
            # corroboration: does a sensor actually back up the alarm?
            if code == "TEMP_GEARBOX" and row["gearbox_temp_c"] > 78:
                p += 0.25
            if code == "VIB_HIGH" and row["vibration_mm_s"] > 1.3:
                p += 0.20
            if code == "GEN_OVERTEMP" and row["gearbox_temp_c"] > 80:
                p += 0.20
            p = min(0.97, p)

            # chattering: sometimes emit a rapid burst -> mark as nuisance
            is_chatter = random.random() < 0.35 and code in (
                "PITCH_CHATTER", "GRID_UV", "COMMS_LOSS", "YAW_MISALIGN")
            if is_chatter:
                p *= 0.2   # chattering strongly implies false

            is_true = random.random() < p
            burst = np.random.randint(4, 9) if is_chatter else 1

            for b in range(burst):
                aid += 1
                events.append({
                    "alarm_id": f"ALM-{aid:05d}",
                    "turbine_id": tid,
                    "timestamp": ts,
                    "code": code,
                    "description": desc,
                    "severity_raw": random.choice(["INFO", "WARNING", "WARNING", "CRITICAL"]),
                    # context features the classifier will use
                    "wind_ms": row["wind_ms"],
                    "power_kw": row["power_kw"],
                    "gearbox_temp_c": row["gearbox_temp_c"],
                    "vibration_mm_s": row["vibration_mm_s"],
                    "pitch_deg": row["pitch_deg"],
                    "burst_count": burst,          # chattering signal
                    "is_chatter": int(is_chatter),
                    # GROUND TRUTH LABEL
                    "is_true_fault": int(is_true),
                })
    df = pd.DataFrame(events).sort_values("timestamp").reset_index(drop=True)
    return df


# ---------------------------------------------------------------------------
# 4. BLADE DAMAGE  (placeholder for the OpenCV module output)
# ---------------------------------------------------------------------------

def generate_blade_damage(fleet):
    rows = []
    for _, t in fleet.iterrows():
        age = 2025 - t["commissioned_year"]
        # older turbines -> more likely to have crack growth
        crack_len = max(0, np.random.normal(age * 8, 12))
        growth = max(0, np.random.normal(age * 0.4, 0.5))   # mm/month
        # Realistic severity: right-skewed (most turbines healthy, a few
        # degraded), gently age-scaled. Avoids the saturation that pinned every
        # turbine near 100% and flooded the HIGH tier.
        severity = float(min(1.0, np.random.beta(2, 6) + age * 0.03))
        rows.append({
            "turbine_id": t["turbine_id"],
            "crack_length_mm": round(crack_len, 1),
            "growth_mm_per_month": round(growth, 2),
            "severity_score": round(severity, 3),   # 0..1, feeds route priority
            "last_inspection": "2025-01-01",
        })
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------

def main():
    print("Generating synthetic wind farm...")
    fleet = build_fleet()
    fleet.to_csv(f"{OUT}/turbines.csv", index=False)
    print(f"  turbines.csv         -> {len(fleet)} turbines")

    ids, dist, time_min = build_road_graph(fleet)
    with open(f"{OUT}/road_graph.json", "w") as f:
        json.dump({"nodes": ids,
                   "distance_km": dist.tolist(),
                   "time_min": time_min.tolist()}, f, indent=2)
    print(f"  road_graph.json      -> {len(ids)}x{len(ids)} matrix (incl. depot)")

    scada = generate_scada(fleet)
    scada.to_csv(f"{OUT}/scada.csv", index=False)
    print(f"  scada.csv            -> {len(scada):,} rows")

    alarms = generate_alarms(fleet, scada)
    alarms.to_csv(f"{OUT}/alarms.csv", index=False)
    tp = alarms["is_true_fault"].mean()
    print(f"  alarms.csv           -> {len(alarms):,} events "
          f"({tp*100:.0f}% true / {(1-tp)*100:.0f}% false)")

    damage = generate_blade_damage(fleet)
    damage.to_csv(f"{OUT}/blade_damage.csv", index=False)
    print(f"  blade_damage.csv     -> {len(damage)} turbines")

    print("\nDone. Synthetic dataset written to /output.")


if __name__ == "__main__":
    main()
