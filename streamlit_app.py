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

st.set_page_config(page_title="WindOps Fleet", page_icon="🌿",
                   layout="wide", initial_sidebar_state="expanded")

# ---------------------------------------------------------------------------
# Design system — clean wind / green-energy vibe
# ---------------------------------------------------------------------------
st.markdown("""
<style>
/* ---- palette ----
   deep teal-green + sky, off-white surfaces, warm alert accents */
:root {
  --wind-green:   #1a936f;
  --wind-green-d: #114b5f;
  --wind-sky:     #88d4e3;
  --wind-mist:    #e8f4f0;
  --ink:          #0f2e2a;
  --muted:        #5c7a72;
  --crit:         #d64545;
  --high:         #e08a3c;
  --elev:         #d4b843;
  --ok:           #1a936f;
}

/* page background: soft sky-to-mist wash */
.stApp {
  background: linear-gradient(180deg, #f4faf8 0%, #eaf5f1 100%);
}

/* headings + body */
html, body, [class*="css"] { color: var(--ink); }

/* hero banner */
.wind-hero {
  background: linear-gradient(120deg, #114b5f 0%, #1a936f 60%, #3fae86 100%);
  border-radius: 18px;
  padding: 26px 32px;
  color: #ffffff;
  margin-bottom: 22px;
  box-shadow: 0 6px 22px rgba(17,75,95,0.18);
}
.wind-hero h1 {
  color: #ffffff; font-size: 30px; font-weight: 600; margin: 0 0 4px 0;
  letter-spacing: -0.5px;
}
.wind-hero p { color: #d7f0e8; margin: 0; font-size: 14px; }

/* metric cards */
.metric-card {
  background: #ffffff;
  border-radius: 14px;
  padding: 18px 20px;
  border: 1px solid #e0ece7;
  border-top: 4px solid var(--muted);
  box-shadow: 0 2px 10px rgba(17,75,95,0.06);
  height: 100%;
}
.metric-card .label {
  font-size: 13px; font-weight: 500; color: var(--muted);
  text-transform: uppercase; letter-spacing: 0.6px; margin-bottom: 6px;
}
.metric-card .value { font-size: 38px; font-weight: 700; line-height: 1; color: var(--ink); }
.metric-card.crit { border-top-color: var(--crit); }
.metric-card.high { border-top-color: var(--high); }
.metric-card.elev { border-top-color: var(--elev); }
.metric-card.ok   { border-top-color: var(--ok); }
.metric-card.crit .value { color: var(--crit); }

/* section headers */
.sec-head {
  font-size: 19px; font-weight: 600; color: var(--wind-green-d);
  margin: 26px 0 12px 0; display: flex; align-items: center; gap: 8px;
}
.sec-head::before {
  content: ""; width: 4px; height: 20px; border-radius: 3px;
  background: var(--wind-green); display: inline-block;
}

/* interlock cards */
.interlock {
  background: #fff5f4;
  border: 1px solid #f3d0cd;
  border-left: 4px solid var(--crit);
  border-radius: 10px;
  padding: 12px 16px; margin-bottom: 8px;
  font-size: 14px; color: #7a2320;
}
.interlock b { color: var(--crit); }

/* buttons */
.stButton > button, .stDownloadButton > button {
  background: var(--wind-green); color: #ffffff; border: none;
  border-radius: 10px; font-weight: 600; padding: 10px 18px;
  transition: all 0.15s ease;
}
.stButton > button:hover, .stDownloadButton > button:hover {
  background: var(--wind-green-d); box-shadow: 0 4px 14px rgba(26,147,111,0.3);
  transform: translateY(-1px);
}

/* sidebar */
[data-testid="stSidebar"] {
  background: linear-gradient(180deg, #114b5f 0%, #0f3d4a 100%);
}
[data-testid="stSidebar"] * { color: #e8f4f0 !important; }
[data-testid="stSidebar"] h1, [data-testid="stSidebar"] h2,
[data-testid="stSidebar"] h3 { color: #ffffff !important; }

/* dataframe rounding */
[data-testid="stDataFrame"] { border-radius: 12px; overflow: hidden; }
</style>
""", unsafe_allow_html=True)

# ---------------------------------------------------------------------------
# Sidebar — controls
# ---------------------------------------------------------------------------
st.sidebar.markdown("## 🌿 WindOps")
st.sidebar.caption("Fleet triage & reporting")
st.sidebar.divider()
st.sidebar.markdown("### Fleet")
n_turbines = st.sidebar.slider("Turbines", 5, 50, 10)
days = st.sidebar.slider("Days of history", 1, 14, 7)
seed = st.sidebar.number_input("Random seed", value=1, step=1)
st.sidebar.divider()

st.sidebar.markdown("### Slack alerts")
webhook = st.sidebar.text_input(
    "Incoming webhook URL", type="password",
    help="Leave blank for a safe dry run. Never commit this value.")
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
# Hero header
# ---------------------------------------------------------------------------
site = data.get("site", {}).get("name", "Wind Site")
st.markdown(f"""
<div class="wind-hero">
  <h1>🌿 WindOps Fleet Situation</h1>
  <p>{site} &nbsp;·&nbsp; {len(assessments)} turbines monitored &nbsp;·&nbsp; live triage with safety interlock</p>
</div>
""", unsafe_allow_html=True)

# ---------------------------------------------------------------------------
# KPI cards
# ---------------------------------------------------------------------------
counts = {u: 0 for u in fa.Urgency}
for a in assessments:
    counts[a.urgency] += 1

def metric_card(label, value, cls):
    return (f'<div class="metric-card {cls}">'
            f'<div class="label">{label}</div>'
            f'<div class="value">{value}</div></div>')

c1, c2, c3, c4 = st.columns(4)
c1.markdown(metric_card("Critical", counts[fa.Urgency.CRITICAL], "crit"),
            unsafe_allow_html=True)
c2.markdown(metric_card("High", counts[fa.Urgency.HIGH], "high"),
            unsafe_allow_html=True)
c3.markdown(metric_card("Elevated", counts[fa.Urgency.ELEVATED], "elev"),
            unsafe_allow_html=True)
c4.markdown(metric_card("Routine", counts[fa.Urgency.ROUTINE], "ok"),
            unsafe_allow_html=True)

# ---------------------------------------------------------------------------
# Safety interlocks callout
# ---------------------------------------------------------------------------
interlocks = [a for a in assessments if a.interlock_tripped]
if interlocks:
    st.markdown(f'<div class="sec-head">⚠ Safety interlocks — {len(interlocks)} '
                f'tripped (cannot be ML-suppressed)</div>',
                unsafe_allow_html=True)
    for a in interlocks:
        st.markdown(
            f'<div class="interlock"><b>{a.turbine_id}</b> — {a.top_alarm}: '
            f'{"; ".join(a.reasons)}</div>', unsafe_allow_html=True)

# ---------------------------------------------------------------------------
# Fleet table
# ---------------------------------------------------------------------------
st.markdown('<div class="sec-head">Per-turbine assessment</div>',
            unsafe_allow_html=True)

df = pd.DataFrame([{
    "Turbine": a.turbine_id,
    "Urgency": fa.URGENCY_LABEL[a.urgency],
    "Blade %": round(a.severity_score * 100),
    "Active alarms": a.active_alarms,
    "Interlock": "●" if a.interlock_tripped else "",
    "Reason": "; ".join(a.reasons),
} for a in assessments])

URG_COLORS = {"CRITICAL": "#d64545", "HIGH": "#e08a3c",
              "ELEVATED": "#d4b843", "ROUTINE": "#1a936f"}

def style_urgency(val):
    return f"color: {URG_COLORS.get(val, '#0f2e2a')}; font-weight: 600;"

styled = (df.style
          .map(style_urgency, subset=["Urgency"])
          .background_gradient(subset=["Blade %"], cmap="YlOrRd", vmin=0, vmax=100)
          .set_properties(**{"font-size": "13px"}))
st.dataframe(styled, use_container_width=True, hide_index=True)

# ---------------------------------------------------------------------------
# Actions — PDF + Slack
# ---------------------------------------------------------------------------
st.markdown('<div class="sec-head">Actions</div>', unsafe_allow_html=True)
col_pdf, col_slack = st.columns(2)

with col_pdf:
    if st.button("📄  Generate management PDF", use_container_width=True):
        pdf_path = os.path.join(tempfile.gettempdir(), "windops_report.pdf")
        pdf_report.build_pdf(snap_path, pdf_path)
        with open(pdf_path, "rb") as f:
            st.download_button("⬇  Download report", f.read(),
                               file_name="windops_fleet_report.pdf",
                               mime="application/pdf",
                               use_container_width=True)
        st.success("PDF generated.")

with col_slack:
    escalations = fa.should_notify(assessments, MIN_URGENCY)
    label = f"📣  Send Slack alert ({len(escalations)} unit(s))"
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
