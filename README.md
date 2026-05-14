# Aarogya AI Module 3

 Python implementation of the Disease Surveillance AI flow with Sarvam AI integration points.

## Files

- `surveillance.py` - core anomaly detection, classification, alert generation, TTS text, and interaction logging.
- `sarvam_gateway.py` - Sarvam AI client for chat briefing, translation, and TTS audio.
- `storage.py` - SQLite persistence for runs, weekly input records, district results, alerts, and audit logs.
- `grounding.py` - local RAG grounding from supplied historical notes, trusted response snippets, and SQLite district alert history.
- `ml_classifier.py` - lightweight Gaussian Naive Bayes outbreak classifier.
- `train_ml_classifier.py` - trains the classifier from synthetic records stored in SQLite.
- `app.py` - CLI entrypoint for running the flow on JSON input.
- `server.py` - no-dependency HTTP API wrapper.
- `streamlit_app.py` - Streamlit DHO dashboard.
- `sample_weekly_data.json` - sample weekly district input.
- `test_surveillance.py` - unit tests using Python's standard library.

## Sarvam Models Used

- `sarvam-105b` - main DHO briefing LLM because it is the strongest fit for high-quality multilingual reasoning and officer-facing summaries.
- `sarvam-30b` - listed for future cost-optimized routine summaries or high-volume workloads.
- `sarvam-translate:v1` - official translation model for Tamil/Kannada/English alert text.
- `bulbul:v3` - current Sarvam TTS model for DHO voice alerts.
- `saaras:v3` - future voice-note ingestion model for ASHA/DHO audio reports.

Risk scoring and alert thresholds remain deterministic in `surveillance.py` so alerts are evidence-based and auditable. Sarvam AI is used around that core for multilingual communication, briefing, and audio.

Set your key before using live Sarvam calls:

```bash
export SARVAM_API_KEY="your_key_here"
```

## Grounding / RAG

Alerts now include local grounding by default. The engine builds a compact context from:

- optional `historical_outbreak_rag` text supplied by the DHO or upstream module,
- built-in trusted public-health response snippets for dengue, diarrhoeal disease, malaria, respiratory outbreaks, and unknown clusters,
- recent matching district alerts stored in SQLite.

This context is returned under each alert result at:

```text
sarvam_ai.grounding
```

When Sarvam is enabled, the same grounded context is passed into the `sarvam-105b` DHO briefing prompt. Grounding does not change the deterministic risk score.

## Anomaly Detection Upgrade

The detector now uses an explainable ensemble instead of only baseline percentage thresholds.

Upgrades made:

- Baseline deviation still compares current symptoms with the 3-year same-week district average.
- Z-score signal estimates how statistically unusual the current count is against baseline variation.
- EWMA trend signal catches sudden week-level spikes while smoothing expected values.
- OPD-normalized rate signal compares symptom burden per 1,000 OPD visits, so high-volume districts are not unfairly flagged just because they see more patients.
- Signal attribution now returns `signal_points`, `z_scores`, `ewma_deviation_%`, and `opd_rate_deviation_%` for auditability.
- The final alert threshold still uses a capped 0-10 risk score, keeping DHO alert levels easy to explain.

Why this upgrade:

- More robust than one percentage rule.
- Still transparent enough for public-health review.
- Better for business scaling because future ML models can be added without changing the API response shape.

## ML Classification

Disease classification now uses a lightweight **Gaussian Naive Bayes** model saved as:

```text
outbreak_classifier.json
```

The model predicts:

- `DENGUE`
- `CHOLERA / DIARRHOEA`
- `MALARIA`
- `RESPIRATORY OUTBREAK`
- `UNKNOWN CLUSTER`

Why this classifier:

- Fast and dependency-free for Streamlit, CLI, and API use.
- Works well with tabular outbreak signals such as symptom deviations, lab counts, seasonality, and ASHA-note keywords.
- Gives probability scores, so the dashboard can show model confidence.
- Falls back to rule-based classification when the model is missing or confidence is low.

Train or retrain from synthetic records stored in SQLite:

```bash
python3 train_ml_classifier.py --db aarogya_surveillance.db --output outbreak_classifier.json
```

Current training source:

```text
4,000 synthetic training records
1,000 synthetic test records
test accuracy: 1.0
```

That accuracy is from synthetic data, so it should not be treated as real-world field accuracy. With real NHM/IDSP data, retrain and evaluate again.

## Run

```bash
python3 app.py --input sample_weekly_data.json --language english --session-id demo-session-001
```

This saves each run to:

```text
aarogya_surveillance.db
```

Skip database persistence when needed:

```bash
python3 app.py --input sample_weekly_data.json --no-persist
```

For Tamil or Kannada DHO voice text:

```bash
python3 app.py --input sample_weekly_data.json --language tamil
python3 app.py --input sample_weekly_data.json --language kannada
```

Run with Sarvam translation and DHO briefing:

```bash
python3 app.py --input sample_weekly_data.json --language tamil --use-sarvam
```

Run with extra historical grounding:

```bash
python3 app.py --input sample_weekly_data.json --historical-rag "Past dengue cluster peaked after monsoon."
```

Disable local grounding:

```bash
python3 app.py --input sample_weekly_data.json --no-grounding
```

Run with Sarvam TTS audio:

```bash
python3 app.py --input sample_weekly_data.json --language kannada --use-sarvam --generate-audio
```

## Run As API

```bash
python3 server.py --host 127.0.0.1 --port 8000
```

Health check:

```bash
curl http://127.0.0.1:8000/health
```

Analyze weekly data:

```bash
curl -X POST http://127.0.0.1:8000/surveillance/analyze \
  -H "Content-Type: application/json" \
  --data @sample_weekly_data.json
```

Wrapped Sarvam-enabled payload:

```json
{
  "session_id": "demo-session-001",
  "dho_language": "tamil",
  "use_sarvam": true,
  "generate_audio": false,
  "use_grounding": true,
  "historical_outbreak_rag": "Past dengue cluster in this district peaked after monsoon.",
  "weekly_health_data": []
}
```

## Run Streamlit UI

```bash
python3 -m streamlit run streamlit_app.py --server.address 127.0.0.1 --server.port 8501
```

The Streamlit UI includes:

- `District Summary` with risk score, likely disease, triggered symptoms, top baseline spike, top z-score, EWMA spike, and OPD-rate spike.
- `District Summary` also shows classification method and ML confidence.
- `Alerts` with signal evidence charts, ML probability charts, DHO TTS text, and generated audio playback for each district.
- `DHO Console` includes credential-gated controls for DHO alerts and CRITICAL-only citizen advisory approval.
- `Database` showing recent runs and alerts.
- `Raw Output` for full JSON inspection.

For speech alerts, paste the Sarvam API key, enable `Use Sarvam AI`, enable `Generate DHO audio`, and click `Analyze`. The DHO TTS text is generated automatically from the alert; the `Historical outbreak RAG context` field is optional and only adds extra context for the Sarvam briefing.

The dashboard alert language selector supports:

- `Auto by state`
- `Tamil`
- `Kannada`
- `Tamil + Kannada`
- `English`

`Auto by state` is the default dashboard behavior:

- Tamil Nadu district alerts use Tamil.
- Karnataka district alerts use Kannada.

When `Tamil + Kannada` is selected, the response includes both language variants in `tts_variants`, and the Alerts tab lets you choose which language to show or play.

## Notification Prototype

The dashboard can simulate notification workflow:

- Open the `DHO Console` tab.
- Enter the DHO access code. For local prototype runs, the default is `demo-dho-104`; set `DHO_ACCESS_CODE` in the environment for a real deployment.
- `Log DHO Alert` stores the DHO alert event.
- `Approve Citizen Alert` stores the citizen advisory approval for CRITICAL alerts only.
- No phone number or OTP is required in this prototype flow.
- No real SMS, WhatsApp, IVR, or mass alert is sent yet.
- Events are stored in the `notification_outbox` table and shown in the Database tab.

Citizen advisories are general precautions only and include `call 104`; they do not diagnose citizens.

## SQLite Tables

- `surveillance_runs` - one row per analysis run.
- `weekly_health_records` - raw district input JSON for each run.
- `district_results` - anomaly/classification result per district.
- `alerts` - generated DHO alerts, TTS text, and audio path when available.
- `audit_logs` - run-completion audit events.

## Generate Synthetic Data

Create and store 5,000 synthetic weekly district records:

```bash
python3 generate_synthetic_data.py --count 5000
```

These records are marked with `synthetic: true` in the stored raw JSON.

## Test

```bash
python3 -m unittest -v
```

## Integration Notes

- Sarvam calls are optional. Without `SARVAM_API_KEY`, the app still runs with deterministic local templates.
- `historical_outbreak_rag` can be supplied to the API/CLI/UI and is passed into the `sarvam-105b` DHO briefing prompt.
- Audio files are written under `audio_alerts/` when `--generate-audio` is enabled.
