#!/bin/bash
set -e

# ==============================================================================
# Yaar Deployment Script (Triggers Cloud Build)
# ==============================================================================

PROJECT_ID=$(gcloud config get-value project 2>/dev/null || echo "yaar-498914")
REGION="${YAAR_REGION:-asia-south1}"
ENVIRONMENT="${YAAR_ENV:-staging}"
if [ "$ENVIRONMENT" = "production" ]; then
  DEFAULT_SERVICE="yaar-backend"
else
  DEFAULT_SERVICE="yaar-backend-staging"
fi
SERVICE="${YAAR_SERVICE:-${DEFAULT_SERVICE}}"
BASE_URL="${YAAR_BASE_URL:-}"
STAGING_WEBHOOK_URL="${YAAR_STAGING_WEBHOOK_URL:-https://yaar-backend-staging-1760994582.asia-south1.run.app}"
EMAIL_CAMPAIGNS_ENABLED="${YAAR_EMAIL_CAMPAIGNS_ENABLED:-false}"

# Allow environment or parameter overrides
if [ -n "$1" ]; then
  PROJECT_ID="$1"
fi

if [ "$ENVIRONMENT" != "staging" ] && [ "$ENVIRONMENT" != "production" ]; then
  echo "Error: YAAR_ENV must be staging or production."
  exit 1
fi

if [ -z "$BASE_URL" ]; then
  BASE_URL=$(gcloud run services describe "${SERVICE}" \
    --project="${PROJECT_ID}" \
    --region="${REGION}" \
    --format='value(status.url)' 2>/dev/null || true)
fi
if [ -z "$BASE_URL" ]; then
  echo "Error: set YAAR_BASE_URL for the first deployment of ${SERVICE}."
  exit 1
fi

echo "Deploying Yaar Backend to GCP project: ${PROJECT_ID} in region: ${REGION}..."

# Check if gcloud is authenticated
if ! gcloud config get-value project >/dev/null 2>&1; then
  echo "Error: gcloud CLI is not authenticated or not installed. Please run 'gcloud auth login' first."
  exit 1
fi

echo "Submitting build and deployment pipeline to Google Cloud Build..."
gcloud builds submit \
  --project="${PROJECT_ID}" \
  --service-account="projects/${PROJECT_ID}/serviceAccounts/yaar-cloudbuild-deployer@${PROJECT_ID}.iam.gserviceaccount.com" \
  --config=cloudbuild.yaml \
  --substitutions=_REGION="${REGION}",_ENV="${ENVIRONMENT}",_SERVICE="${SERVICE}",_BASE_URL="${BASE_URL}",_STAGING_WEBHOOK_URL="${STAGING_WEBHOOK_URL}",_EMAIL_CAMPAIGNS_ENABLED="${EMAIL_CAMPAIGNS_ENABLED}"

echo "Deployment pipeline completed!"
echo "Check your Cloud Run dashboard for the live URL of ${SERVICE}."
