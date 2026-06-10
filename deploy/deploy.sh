#!/bin/bash
set -e

# ==============================================================================
# Yaar Deployment Script (Triggers Cloud Build)
# ==============================================================================

PROJECT_ID=$(gcloud config get-value project 2>/dev/null || echo "yaar-498914")
REGION="asia-south1"
SERVICE="yaar-backend"

# Allow environment or parameter overrides
if [ -n "$1" ]; then
  PROJECT_ID="$1"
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
  --substitutions=_REGION="${REGION}",_SERVICE="${SERVICE}"

echo "Deployment pipeline completed!"
echo "Check your Cloud Run dashboard for the live URL of ${SERVICE}."
