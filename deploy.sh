#!/usr/bin/env bash
# Deploy the Trend Analysis Builder to Cloud Run (run from Cloud Shell, inside this folder).
set -euo pipefail

PROJECT_ID="${PROJECT_ID:-playground-poc-510005}"
REGION="${REGION:-asia-south1}"
SERVICE="${SERVICE:-trend-analysis-builder}"
BUCKETS="${BUCKETS:-db_health_check_report_store}"      # comma-separated
SA_NAME="${SA_NAME:-trend-analysis-ui}"
SA="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"

[ -f generate_trend_dashboard.py ] || { echo "❌ Copy generate_trend_dashboard.py into this folder first."; exit 1; }

gcloud config set project "$PROJECT_ID" >/dev/null
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com

# Service account the app runs as (reads the report buckets)
gcloud iam service-accounts describe "$SA" >/dev/null 2>&1 || \
  gcloud iam service-accounts create "$SA_NAME" --display-name "Trend Analysis Builder"

IFS=',' read -ra BKTS <<< "$BUCKETS"
for b in "${BKTS[@]}"; do
  # objectViewer to list/read reports. Change to objectAdmin if you set SAVE_OUTPUT_PREFIX.
  gcloud storage buckets add-iam-policy-binding "gs://$b" \
    --member "serviceAccount:$SA" --role roles/storage.objectViewer >/dev/null
done

# Commas inside an env value need a custom delimiter (^|^)
gcloud run deploy "$SERVICE" \
  --source . \
  --region "$REGION" \
  --service-account "$SA" \
  --no-allow-unauthenticated \
  --memory 1Gi --cpu 1 --timeout 300 --concurrency 4 --max-instances 3 \
  --set-env-vars "^|^ALLOWED_BUCKETS=${BUCKETS}"

echo
echo "✅ Deployed. Grant users access with:"
echo "   gcloud run services add-iam-policy-binding $SERVICE --region $REGION \\"
echo "     --member user:someone@searce.com --role roles/run.invoker"
echo "Open it from Cloud Shell with:"
echo "   gcloud run services proxy $SERVICE --region $REGION --port 8080   # then Web Preview → 8080"
