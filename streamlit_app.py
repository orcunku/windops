"""
WindOps — Streamlit Demo
========================
A single-page demo that ties the whole pipeline together:
  generate a fleet snapshot -> assess urgency (with safety interlock) ->
  view the fleet -> download the management PDF -> send Slack alerts.

Run locally:
    pip install streamlit
    streamlit run streamlit_app.py

Slack is opt-in and safe by default: without a webhook the app does a DRY RUN
and shows exactly who *would* be notified. Paste a webhook in the sidebar to
send for real.
"""

import json
import os
import tempfile

import pandas as pd
import streamlit as st

import make_snapshot
import pdf_report
import fleet_agent as fa

st.set_page_config(page_title="WindOps Fleet Demo", page_icon="🌬️",
                   layout="wide")

# ---------------------------------------------------------------------------
# Sidebar — controls
# ---------------------------------------------------------------------------
st.sidebar.title("WindOps controls")
n_turbines = st.sidebar.slider("Turbines", 5, 50, 10)
days = st.sidebar.slider("Days of history", 1, 14, 7)
seed = st.sidebar.number_input("Random seed", value=1, step=1)
st.sidebar.divider()

st.sidebar.subheader("Slack")
webhook = st.sidebar.text_input(
    "Incoming webhook URL", type="password",
    help="Leave blank for a safe dry run. Never commit this value.")
# fall back to env var if the box is empty
webhook = webhook or os.environ.get("WINDOPS_SLACK_WEBHOOK", "")
min_urgency_label = st.sidebar.selectbox(
    "Alert threshold", ["HIGH", "CRITICAL", "ELEVATED"], index=0)
MIN_URGENCY = {"ELEVATED": fa.Urgency.ELEVATED, "HIGH": fa.Urgency.HIGH,
               "CRITICAL": fa.Urgency.CRITICAL}[min_urgency_label]

# ---------------------------------------------------------------------------
# Generate / cache the snapshot
# ---------------------------------------------------------------------------
@st.cache_data(show_spinner="Generating fleet snapshot...")
def get_snapshot(n, d, s):
    tmp = os.path.join(tempfile.gettempdir(), f"windops_snap_{n}_{d}_{s}.json")
    make_snapshot.make_snapshot(n_turbines=n, days=d, seed=int(s), out_path=tmp)
    with open(tmp) as f:
        return tmp, json.load(f)

snap_path, data = get_snapshot(n_turbines, days, seed)
data.pop("series", None)
assessments = fa.assess_fleet(data)

# ---------------------------------------------------------------------------
# Header + KPI row
# ---------------------------------------------------------------------------
site = data.get("site", {}).get("name", "Wind Site")
st.title("🌬️ WindOps Fleet Situation")
st.caption(f"{site} · {len(assessments)} turbines · generated on demand")

counts = {u: 0 for u in fa.Urgency}
for a in assessments:
    counts[a.urgency] += 1

c1, c2, c3, c4 = st.columns(4)
c1.metric("🔴 Critical", counts[fa.Urgency.CRITICAL])
c2.metric("🟠 High", counts[fa.Urgency.HIGH])
c3.metric("🟡 Elevated", counts[fa.Urgency.ELEVATED])
c4.metric("🟢 Routine", counts[fa.Urgency.ROUTINE])

# ---------------------------------------------------------------------------
# Safety interlocks callout
# ---------------------------------------------------------------------------
interlocks = [a for a in assessments if a.interlock_tripped]
if interlocks:
    st.error(f"⚠ {len(interlocks)} safety interlock(s) tripped — these cannot be "
             f"suppressed by the ML model:")
    for a in interlocks:
        st.write(f"- **{a.turbine_id}** — {a.top_alarm}: {'; '.join(a.reasons)}")

# ---------------------------------------------------------------------------
# Fleet table
# ---------------------------------------------------------------------------
st.subheader("Per-turbine assessment")
rows = [{
    "Turbine": a.turbine_id,
    "Urgency": f"{fa.URGENCY_EMOJI[a.urgency]} {fa.URGENCY_LABEL[a.urgency]}",
    "Blade %": round(a.severity_score * 100),
    "Active alarms": a.active_alarms,
    "Interlock": "Yes" if a.interlock_tripped else "",
    "Reason": "; ".join(a.reasons),
} for a in assessments]
st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

# ---------------------------------------------------------------------------
# Actions — PDF + Slack
# ---------------------------------------------------------------------------
st.subheader("Actions")
col_pdf, col_slack = st.columns(2)

with col_pdf:
    if st.button("📄 Generate management PDF", use_container_width=True):
        pdf_path = os.path.join(tempfile.gettempdir(), "windops_report.pdf")
        pdf_report.build_pdf(snap_path, pdf_path)
        with open(pdf_path, "rb") as f:
            st.download_button("⬇ Download report", f.read(),
                               file_name="windops_fleet_report.pdf",
                               mime="application/pdf",
                               use_container_width=True)
        st.success("PDF generated.")

with col_slack:
    escalations = fa.should_notify(assessments, MIN_URGENCY)
    label = f"📣 Send Slack alert ({len(escalations)} unit(s))"
    if st.button(label, use_container_width=True, disabled=not escalations):
        msg = fa.build_slack_message(data, assessments, escalations)
        if webhook:
            ok, detail = fa.send_slack(webhook, msg)
            if ok:
                st.success(f"Sent to Slack ({detail}).")
            else:
                st.error(f"Slack send failed: {detail}")
        else:
            st.info("DRY RUN (no webhook set). Would notify: "
                    + ", ".join(a.turbine_id for a in escalations))
    if not escalations:
        st.caption(f"No turbines at {min_urgency_label}+ — nothing to send.")

st.divider()
st.caption("Demo uses synthetic data. The triage model is a priority engine, not "
           "a suppressor; critical safety codes always escalate.")
