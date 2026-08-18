# WindOps v2 — Corrected Model + 2-Hour Reporting Pipeline
[Live demo](https://windops-za4tgceemjxdpsqcdpfeje.streamlit.app/)
[Landing page](https://orcunku.github.io/windops/)
📄 **[Read the case study (PDF)](WindOps_Case_Study.pdf)**

This rebuild fixes the evaluation bug in the classifier and adds an automated
2-hour reporting pipeline: a written PDF to management plus per-unit Slack
alerts, orchestrated by n8n.

## What changed and why

### 1. Classifier corrected (`train_classifier_v2.py`)
The original reported **0.94 AUC / 100% recall / zero missed faults**. An audit
found this was an artifact of **train/test leakage**: chattering alarms were
emitted as 4–8 identical duplicate rows, and a row-wise split put copies of the
same event in both train and test. 55% of rows were duplicates.

Fixed with a **group-aware split** (`GroupShuffleSplit` on
`turbine_id + timestamp + code`) so every copy of an event stays on one side.
The honest numbers:

| Metric | Original (leaky) | Corrected |
|---|---|---|
| ROC-AUC | 0.943 | ~0.77 |
| Recall (true faults) | 1.000 | ~0.89 |
| False negatives | 0 | ~3 of 28 |

The model **does miss some real faults** — which is exactly why the safety
interlock (below) is load-bearing, not decorative. `is_chatter` was also demoted
to a documented demo-only proxy; the deployable "floor" model excludes it.

### 2. Safety interlock (`fleet_agent.py`)
Critical codes (`VIB_HIGH`, `TEMP_GEARBOX`, `GEN_OVERTEMP`, any raw-CRITICAL)
**bypass ML suppression entirely** when they're a confirmed fault or were
suppressed despite meaningful risk. The ML is a *priority triage engine*, not a
suppressor.

### 3. 2-hour PDF reports + Slack (`pdf_report.py`, `run_cycle.py`)
Every 2 hours: build snapshot → assess → generate a written management PDF →
emit JSON that drives a management-channel PDF post and per-unit Slack alerts.

## Files
| File | Role |
|---|---|
| `train_classifier_v2.py` | Leakage-corrected classifier, honest floor/ceiling metrics |
| `fleet_agent.py` | Urgency classification + safety interlock + Slack blocks |
| `make_snapshot.py` | Realistic fleet snapshot (full alarm stream + states) |
| `pdf_report.py` | Written management PDF generator |
| `run_cycle.py` | Single entrypoint n8n runs every 2 hours |
| `windops_n8n_workflow.json` | Importable n8n workflow |
| `generate_data.py`, `scale_generate.py` | Synthetic data engine |

## Local test (no n8n, no Slack needed)
```bash
pip install numpy pandas scikit-learn xgboost reportlab
python train_classifier_v2.py          # see the corrected metrics
python run_cycle.py --out ./cycles      # builds snapshot + PDF, prints JSON
```
The JSON on stdout is exactly what n8n consumes.

## n8n setup
1. **Deploy the code** on the same host as n8n, e.g. `/opt/windops`.
2. **Import** `windops_n8n_workflow.json` (Workflows → Import from File).
3. **Slack credential**: create a Slack app with a bot token
   (`chat:write`, `files:write`), add it to n8n as a Slack credential, and set
   the credential id in the two Slack nodes.
4. **Environment variables** in n8n:
   - `WINDOPS_MGMT_CHANNEL` — channel id for the management PDF
   - `WINDOPS_UNITS_CHANNEL` — channel id for per-unit alerts
5. **Adjust the path** in the "Run WindOps cycle" node if not `/opt/windops`.
6. **Activate** the workflow. It now runs every 2 hours.

The workflow is a thin scheduler/router — all domain logic lives in
`run_cycle.py`, so you can test and change behaviour without touching n8n.

## Architecture
```
generate_data → make_snapshot → classifier v2 ┐
                                 safety interlock ├→ fleet_agent → run_cycle (n8n, 2h)
                                 route_optimizer ┘                   ├→ PDF → management
                                                                     └→ Slack → units
```

## Honest limits (carry these forward)
- **Data is synthetic.** Corrected metrics validate the *pipeline*, not
  real-turbine performance. Wiring `make_snapshot.py` to a real SCADA/CSV feed
  emitting the same fields is the next real step.
- **n8n + Slack run on your infrastructure** with your credentials — the
  workflow and runner are delivered ready-to-import, not live-connected.
- **Not yet built** (scoped for next): IEC 61400-25 SCADA aggregations, the
  DNV-GL blade→AEP module, and wind-lockout/crane route constraints.
