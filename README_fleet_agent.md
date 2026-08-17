# WindOps Fleet Reporting Agent

An embedded agent that assesses a wind fleet, classifies each turbine by
urgency, writes a report, and sends Slack alerts to management when action is
needed. Built for constrained setups: **≤3 GB RAM, free tools, VS Code /
Jupyter.** Standard library only for the agent; Slack via a free incoming
webhook (no paid SDK).

## Files
| File | What it does |
|------|--------------|
| `fleet_agent.py` | The agent: urgency classification + **safety interlock** + report + Slack |
| `make_snapshot.py` | Builds a realistic fleet snapshot (full alarm stream, ML decisions, alarm states) |
| `generate_data.py` | Phase-0 synthetic engine (fixed blade-severity distribution) |
| `scale_generate.py` | Parameterizable fleet generator (any size) |
| `WindOps_Fleet_Agent.ipynb` | Notebook workflow, cell by cell |
| `fleet_report.md` | Example generated report |

## Quick start
```bash
pip install numpy pandas          # agent itself needs no extra deps
python make_snapshot.py           # -> fleet_snapshot.json (realistic 10-turbine fleet)
python fleet_agent.py fleet_snapshot.json
```
Or open `WindOps_Fleet_Agent.ipynb` in Jupyter and run the cells.

## Urgency tiers
- 🔴 **CRITICAL** — safety interlock tripped; immediate action
- 🟠 **HIGH** — dispatch this shift
- 🟡 **ELEVATED** — schedule within the week
- 🟢 **ROUTINE** — monitor only

## Safety interlock (the important part)
Certain critical codes (`VIB_HIGH`, `TEMP_GEARBOX`, `GEN_OVERTEMP`, plus any
raw-CRITICAL alarm) **bypass ML suppression entirely.** The interlock fires only
on genuinely dangerous cases — a confirmed fault, or an alarm the model
suppressed despite meaningful fault probability — so it catches the one failure
that matters (hiding a real critical fault) without escalating nuisance chatter.

This reframes the ML as a **priority triage engine, not a suppressor**, which
makes the "zero missed critical faults" claim structural rather than statistical.

## Alarm state model
Only **currently active** alarms (`ACTIVE_UNACK`, `ACTIVE_ACK`) drive urgency.
Alarms that returned to normal are history. Without this, a week of accumulated
faults makes every turbine look perpetually critical.

## Going live with Slack
1. Create a Slack incoming webhook (free): Slack → Apps → Incoming Webhooks.
2. `export WINDOPS_SLACK_WEBHOOK=https://hooks.slack.com/services/...`
3. Run the agent. It notifies only on HIGH+ urgency.

Without the webhook set, the agent does a **dry run** and prints who *would* be
notified — safe for testing.

## Scheduling
```
# every shift handover (06:00, 14:00, 22:00)
0 6,14,22 * * *  cd /path/to/windops && python make_snapshot.py && python fleet_agent.py fleet_snapshot.json
```

## Notes / honest limits
- The snapshot is **synthetic**. Wiring `make_snapshot.py` to a real SCADA/CSV
  feed emitting the same fields is the next step (Phase 1 backend).
- Interlock code list and thresholds are configurable at the top of
  `fleet_agent.py` — tune per site during onboarding.
- Memory stays in a few MB at 10 turbines; the agent drops the heavy SCADA
  `series` blob it doesn't need, so it scales to larger fleets on the same box.
