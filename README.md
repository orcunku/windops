# WindOps

A wind-farm observation system: synthetic SCADA data → false-alarm triage →
route optimization → fleet reporting with a safety interlock, delivered as a
written PDF to management and per-unit Slack alerts on a 2-hour cycle.

> **Status:** working prototype on synthetic data. This validates the pipeline
> end to end, not real-turbine performance. See "Honest limits" below.

## Quickstart
```bash
git clone https://github.com/<you>/windops.git
cd windops
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt

python train_classifier_v2.py     # corrected, leakage-free model metrics
python run_cycle.py --out ./cycles # builds a snapshot + PDF, prints JSON
```

## What's here
| File | Role |
|---|---|
| `generate_data.py` | Synthetic SCADA / alarm / blade data engine |
| `scale_generate.py` | Parameterized fleet generator (any size) |
| `make_snapshot.py` | Realistic fleet snapshot (full alarm stream + states) |
| `train_classifier_v2.py` | Leakage-corrected false-alarm classifier |
| `fleet_agent.py` | Urgency triage + safety interlock + Slack messages |
| `route_optimizer.py` | OR-Tools CVRPTW + NN/GA/SA route benchmarks |
| `pdf_report.py` | Written management PDF generator |
| `run_cycle.py` | Single entrypoint n8n runs every 2 hours |
| `windops_n8n_workflow.json` | Importable n8n workflow |
| `windops_app.html` | Dashboard |
| `README_v2.md` | Details on the model correction + reporting pipeline |

## Slack setup
Secrets are read from environment variables — never hardcoded. Copy the
template and fill in real values:
```bash
cp .env.example .env      # .env is git-ignored; never commit it
```
1. Create a Slack app → enable **Incoming Webhooks** → add to workspace → copy
   the webhook URL into `WINDOPS_SLACK_WEBHOOK` in `.env`.
2. For the n8n workflow, set `WINDOPS_MGMT_CHANNEL` and `WINDOPS_UNITS_CHANNEL`
   to your Slack channel IDs.
3. Test locally without Slack first — the agent does a **dry run** and prints who
   *would* be notified when no webhook is set.

Full n8n import steps are in `README_v2.md`.

## Honest limits
- Data is **synthetic**; metrics validate the pipeline, not real turbines.
- Model recall is ~89% (misses some faults) — the **safety interlock** exists
  precisely because the ML can't catch everything.
- n8n + Slack run on **your** infrastructure with **your** credentials.

## Roadmap
- Real SCADA/CSV ingestion adapter
- DNV-GL blade damage → AEP loss module
- IEC 61400-25 SCADA aggregations + alarm state transitions
- Wind-lockout / crane-crew route constraints
