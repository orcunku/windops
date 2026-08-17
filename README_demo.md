# WindOps Demo — Streamlit + Slack + PDF

A one-page interactive demo of the whole pipeline.

## Run it
```bash
pip install -r requirements.txt
streamlit run streamlit_app.py
```
A browser tab opens automatically at `http://localhost:8501`.

## What you can do on the page
- **Adjust the fleet** (turbines, days, seed) in the sidebar — the assessment
  updates live.
- **See urgency tiers** and any tripped safety interlocks at the top.
- **Generate management PDF** → downloads the written 2-hour-style report.
- **Send Slack alert** → notifies units at your chosen threshold.

## Slack: safe by default
Without a webhook, the Slack button does a **DRY RUN** and shows who *would* be
notified — nothing is sent. To send for real:

1. In Slack: **Apps → Incoming Webhooks → Add to workspace**, pick a channel,
   copy the webhook URL.
2. Paste it into the **Slack webhook** box in the sidebar (it's a password field,
   not saved anywhere).

Or set it once as an environment variable so you don't paste it each time:
```bash
export WINDOPS_SLACK_WEBHOOK="https://hooks.slack.com/services/..."
streamlit run streamlit_app.py
```

**Never commit your webhook.** The `.gitignore` already blocks `.env`; if you
hardcode a webhook in a file, don't push it.

## Note
Demo data is synthetic. This shows the pipeline working end to end, not
real-turbine performance.
