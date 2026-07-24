#!/bin/bash
set -e

# ==============================================================================
# Yaar Deployment Script (Triggers Cloud Build)
# ==============================================================================

PROJECT_ID=$(gcloud config get-value project 2>/dev/null || echo "yaar-498914")
REGION="${YAAR_REGION:-asia-south1}"
ENVIRONMENT="${YAAR_ENV:-staging}"
SERVICE="${YAAR_SERVICE:-yaar-backend-${ENVIRONMENT}}"
BASE_URL="${YAAR_BASE_URL:-}"
SECRET_PREFIX="${YAAR_SECRET_PREFIX:-${ENVIRONMENT}-}"

# Allow environment or parameter overrides
if [ -n "$1" ]; then
  PROJECT_ID="$1"
fi

if [ "$ENVIRONMENT" != "staging" ] && [ "$ENVIRONMENT" != "production" ]; then
  echo "Error: YAAR_ENV must be staging or production."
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
  --config=cloudbuild.yaml \
  --substitutions=_REGION="${REGION}",_ENV="${ENVIRONMENT}",_SERVICE="${SERVICE}",_BASE_URL="${BASE_URL}",_SECRET_PREFIX="${SECRET_PREFIX}"

echo "Deployment pipeline completed!"
echo "Check your Cloud Run dashboard for the live URL of ${SERVICE}."
