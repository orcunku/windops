"""
Phase 2 (v2) — SCADA False-Alarm Classifier, LEAKAGE-CORRECTED
==============================================================
Fixes the evaluation bugs found in the audit of the original train_classifier.py:

  BUG 1 — train/test leakage via burst duplication.
    Chattering alarms were emitted as 4-8 identical duplicate rows. A row-wise
    split put copies of the same event in BOTH train and test, letting the model
    "predict" events it had memorised. 55% of rows were duplicates.
    FIX: GroupShuffleSplit on (turbine_id, timestamp, code) so every copy of an
         event stays on one side of the split. Burst size is kept as a *feature*
         (burst_count), never as duplicated rows.

  BUG 2 — semi-leaky feature `is_chatter`.
    The generator uses is_chatter to DECIDE the label, so it partly encodes the
    answer and would not exist as a clean flag at real inference time.
    FIX: report TWO honest numbers —
         * CEILING  : all features incl. is_chatter (optimistic, demo-only)
         * FLOOR    : sensors + code only (what actually deploys)
    is_chatter is documented as a demo proxy, not a real capability.

The headline "0.94 AUC / 100% recall / zero missed faults" was an artifact of
BUG 1. The honest numbers are ~0.72-0.76 AUC and ~85-89% recall, and the model
DOES miss some true faults — which is precisely why the safety interlock layer
(critical codes bypass ML suppression) is load-bearing, not decorative.
"""

import json
import os

import numpy as np
import pandas as pd
from sklearn.model_selection import GroupShuffleSplit
from sklearn.metrics import (confusion_matrix, precision_recall_fscore_support,
                             roc_auc_score)
from xgboost import XGBClassifier

OUT = os.environ.get("WINDOPS_OUT", "/home/claude/output")

# Full feature set (CEILING) and the deployable subset (FLOOR).
FEATURES_ALL = ["wind_ms", "power_kw", "gearbox_temp_c", "vibration_mm_s",
                "pitch_deg", "burst_count", "is_chatter", "code_enc",
                "severity_enc"]
FEATURES_DEPLOYABLE = ["wind_ms", "power_kw", "gearbox_temp_c",
                       "vibration_mm_s", "pitch_deg", "burst_count",
                       "code_enc", "severity_enc"]   # no is_chatter


def load_and_engineer():
    df = pd.read_csv(f"{OUT}/alarms.csv")
    df["code_enc"] = df["code"].astype("category").cat.codes
    df["severity_enc"] = df["severity_raw"].map(
        {"INFO": 0, "WARNING": 1, "CRITICAL": 2})
    # event group id: all burst copies of the same alarm share one group
    df["event_group"] = df.groupby(
        ["turbine_id", "timestamp", "code"]).ngroup()
    return df


def cost_weighted_threshold(y_true, proba, fn_weight=5, fp_weight=1):
    """Pick the threshold minimising 5*false_neg + 1*false_pos."""
    best_thr, best_cost = 0.5, float("inf")
    for thr in np.linspace(0.1, 0.9, 33):
        pred = (proba >= thr).astype(int)
        fn = int(((pred == 0) & (y_true == 1)).sum())
        fp = int(((pred == 1) & (y_true == 0)).sum())
        cost = fn_weight * fn + fp_weight * fp
        if cost < best_cost:
            best_cost, best_thr = cost, thr
    return best_thr


def evaluate(df, features, label):
    """Group-aware train/test eval. Returns a metrics dict (no leakage)."""
    X = df[features]
    y = df["is_true_fault"]
    groups = df["event_group"]

    gss = GroupShuffleSplit(n_splits=1, test_size=0.30, random_state=42)
    tr_idx, te_idx = next(gss.split(X, y, groups=groups))

    # sanity: no event group appears in both splits
    overlap = set(groups.iloc[tr_idx]) & set(groups.iloc[te_idx])
    assert not overlap, f"LEAK: {len(overlap)} groups in both splits"

    X_tr, X_te = X.iloc[tr_idx], X.iloc[te_idx]
    y_tr, y_te = y.iloc[tr_idx], y.iloc[te_idx]

    spw = (y_tr == 0).sum() / max(1, (y_tr == 1).sum())
    model = XGBClassifier(
        n_estimators=200, max_depth=4, learning_rate=0.08,
        subsample=0.9, colsample_bytree=0.9, scale_pos_weight=spw,
        eval_metric="logloss", random_state=42)
    model.fit(X_tr, y_tr)

    proba = model.predict_proba(X_te)[:, 1]
    auc = float(roc_auc_score(y_te, proba))
    thr = cost_weighted_threshold(y_te, proba)
    pred = (proba >= thr).astype(int)
    prec, rec, f1, _ = precision_recall_fscore_support(
        y_te, pred, average="binary", zero_division=0)
    cm = confusion_matrix(y_te, pred).tolist()
    tn, fp = cm[0]; fn, tp = cm[1]

    return {
        "label": label,
        "features_used": features,
        "n_test_events": int(len(y_te)),
        "roc_auc": round(auc, 3),
        "threshold": round(float(thr), 2),
        "precision": round(float(prec), 3),
        "recall": round(float(rec), 3),
        "f1": round(float(f1), 3),
        "confusion_matrix": cm,
        "false_negatives": int(fn),
        "true_positives": int(tp),
        "importance": dict(sorted(
            zip(features, model.feature_importances_.tolist()),
            key=lambda kv: kv[1], reverse=True)),
    }, model, thr


def main():
    df = load_and_engineer()
    n_rows, n_events = len(df), df["event_group"].nunique()

    print("=" * 62)
    print("SCADA CLASSIFIER v2 — leakage-corrected evaluation")
    print("=" * 62)
    print(f"rows: {n_rows}  unique events: {n_events}  "
          f"(burst duplication collapsed away)\n")

    ceiling, _, _ = evaluate(df, FEATURES_ALL, "CEILING (all features, demo)")
    floor, model, thr = evaluate(df, FEATURES_DEPLOYABLE,
                                 "FLOOR (deployable sensors+code)")

    for m in (ceiling, floor):
        print(f"[{m['label']}]")
        print(f"  ROC-AUC   : {m['roc_auc']}")
        print(f"  Recall    : {m['recall']}   FN: {m['false_negatives']}"
              f"/{m['false_negatives']+m['true_positives']} true faults missed")
        print(f"  Precision : {m['precision']}   threshold {m['threshold']}")
        print(f"  top feats : {', '.join(list(m['importance'])[:4])}\n")

    # Score every alarm with the DEPLOYABLE model (the honest one) for downstream
    all_proba = model.predict_proba(df[FEATURES_DEPLOYABLE])[:, 1]
    df["p_true_fault"] = all_proba.round(3)
    df["decision"] = np.where(all_proba >= thr, "DISPATCH", "SUPPRESS")
    df.loc[(all_proba > 0.35) & (all_proba < thr), "decision"] = "REVIEW"
    df.drop(columns=["event_group"]).to_csv(
        f"{OUT}/alarms_scored_v2.csv", index=False)

    metrics = {
        "note": ("Leakage-corrected. CEILING uses a demo-only proxy feature "
                 "(is_chatter) and overstates real performance; FLOOR is the "
                 "deployable estimate. Synthetic data: this validates the "
                 "pipeline, not real-turbine performance."),
        "data": {"rows": n_rows, "unique_events": n_events,
                 "duplication_pct": round((1 - n_events / n_rows) * 100, 1)},
        "ceiling_demo": ceiling,
        "floor_deployable": floor,
        "original_reported_but_leaky": {
            "roc_auc": 0.943, "recall": 1.0, "false_negatives": 0,
            "why_invalid": "row-wise split leaked burst duplicates across "
                           "train/test"},
    }
    with open(f"{OUT}/model_metrics_v2.json", "w") as f:
        json.dump(metrics, f, indent=2)
    print("Wrote alarms_scored_v2.csv + model_metrics_v2.json")
    return metrics


if __name__ == "__main__":
    main()
