# Trend Analysis Builder (Cloud Run)

A small web UI around `generate_trend_dashboard.py`:
pick a bucket folder → tick the daily health reports → **Generate & download** the trend report HTML.
Your generator script runs unchanged (`--local-dir` mode).

## Files
| File | Purpose |
|---|---|
| `app.py` | Flask app: lists folders/reports, copies the selection to a temp dir, runs the generator, returns the HTML |
| `templates/index.html` | The UI |
| `Dockerfile`, `requirements.txt` | Container build |
| `deploy.sh` | One-shot deploy from Cloud Shell |
| `generate_trend_dashboard.py` | **You add this** (your latest `_kin.py`, renamed) |

## Deploy (Cloud Shell)
```bash
unzip trend-analysis-builder.zip && cd trend-ui
cp ~/Kin_test/generate_trend_dashboard.py .          # your latest generator
PROJECT_ID=playground-poc-510005 REGION=asia-south1 \
BUCKETS=db_health_check_report_store ./deploy.sh
```
`deploy.sh` enables the APIs, creates a `trend-analysis-ui` service account, gives it
`storage.objectViewer` on each bucket, and deploys the service as **private** (no public access).

If your account can't create service accounts or bind bucket IAM, ask the project owner to run those
two steps; the deploy itself needs Cloud Run Developer + Service Account User.

## Access
```bash
# let a teammate open it
gcloud run services add-iam-policy-binding trend-analysis-builder --region asia-south1 \
  --member user:teammate@searce.com --role roles/run.invoker

# open it from Cloud Shell (then Web Preview → port 8080)
gcloud run services proxy trend-analysis-builder --region asia-south1 --port 8080
```
For a browser login URL for the whole team, put Identity-Aware Proxy (IAP) in front of the
service instead of using the proxy.

## Settings (env vars)
| Var | Default | Notes |
|---|---|---|
| `ALLOWED_BUCKETS` | `db_health_check_report_store` | Comma-separated; only these appear in the UI |
| `MAX_REPORTS` | `400` | Per run |
| `GENERATOR_TIMEOUT` | `240` | Seconds |
| `SAVE_OUTPUT_PREFIX` | *(off)* | e.g. `trend_outputs` → also saves each result to `gs://<bucket>/trend_outputs/`. Needs `storage.objectAdmin` instead of viewer |

Change one without rebuilding:
```bash
gcloud run services update trend-analysis-builder --region asia-south1 \
  --update-env-vars "^|^ALLOWED_BUCKETS=db_health_check_report_store,another_bucket"
```

## Updating the generator
Replace `generate_trend_dashboard.py` in this folder and re-run `./deploy.sh`.

## How reports are dated
Same rules as the generator: `Database_Health_Report_DD-MM-YYYY_HH-MM-SS.html` or
`DD-MM-YYYY_Database_Health_Report.html`; otherwise the object's upload time (flagged
"dated by upload" in the UI; the file's mtime is set to it so the generator agrees).
Files with `trend_analysis` in the name are hidden. Days with several runs are flagged;
the generator keeps the latest run.

## Run locally (optional)
```bash
pip install -r requirements.txt
gcloud auth application-default login
python3 app.py      # http://localhost:8080
```
