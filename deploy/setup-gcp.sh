#!/bin/bash
set -e

# ==============================================================================
# Google Cloud Platform Provisioning Script for Yaar (Cost-Optimized)
# ==============================================================================

# ── Variables ──
PROJECT_ID=$(gcloud config get-value project 2>/dev/null || echo "yaar-498914")
ENVIRONMENT="${YAAR_ENV:-staging}"
REGION="${YAAR_REGION:-asia-south1}"
SERVICE="${YAAR_SERVICE:-yaar-backend-${ENVIRONMENT}}"
SA_NAME="yaar-runtime"
SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"

if [ "$ENVIRONMENT" != "staging" ] && [ "$ENVIRONMENT" != "production" ]; then
  echo "Error: YAAR_ENV must be staging or production."
  exit 1
fi

echo "Initializing GCP setup for project ${PROJECT_ID}..."

# 1. Set default project
gcloud config set project "${PROJECT_ID}"

# 2. Enable Required APIs
echo "Enabling GCP APIs..."
gcloud services enable \
  run.googleapis.com \
  pubsub.googleapis.com \
  cloudtasks.googleapis.com \
  secretmanager.googleapis.com \
  artifactregistry.googleapis.com \
  cloudbuild.googleapis.com \
  aiplatform.googleapis.com

# 3. Create Service Account for Cloud Run Runtime
echo "Creating runtime service account..."
if ! gcloud iam service-accounts describe "${SA_EMAIL}" >/dev/null 2>&1; then
  gcloud iam service-accounts create "${SA_NAME}" \
    --description="Runtime service account for Yaar Cloud Run backend" \
    --display-name="Yaar Runtime Service Account"
else
  echo "Service account ${SA_EMAIL} already exists."
fi

# 4. Grant IAM Roles to Service Account
echo "Granting roles to service account..."
ROLES=(
  "roles/pubsub.publisher"
  "roles/pubsub.subscriber"
  "roles/cloudtasks.enqueuer"
  "roles/secretmanager.secretAccessor"
  "roles/aiplatform.user"
)

for role in "${ROLES[@]}"; do
  gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="serviceAccount:${SA_EMAIL}" \
    --role="${role}" >/dev/null
done

# 5. Create Artifact Registry Repository for Docker images
echo "Creating Artifact Registry..."
gcloud artifacts repositories create yaar \
  --repository-format=docker \
  --location="${REGION}" \
  --description="Yaar container images" \
  --quiet || true

# 6. Create environment-scoped Pub/Sub topics
echo "Creating Pub/Sub Topics..."
for topic in inbound-events agent-workflow-events supplier-reply-events; do
  gcloud pubsub topics create "${ENVIRONMENT}-whatsapp-${topic}" || true
done

# 7. Create Cloud Tasks Queues
echo "Creating Cloud Tasks Queues..."
gcloud tasks queues create "${ENVIRONMENT}-supplier-followup-queue" --location="${REGION}" || true
gcloud tasks queues create "${ENVIRONMENT}-inquiry-expiry-queue" --location="${REGION}" || true

# 8. Create Secret Manager placeholders
echo "Creating Secret placeholders in Secret Manager..."
SECRETS=(
  "WHATSAPP_ACCESS_TOKEN"
  "WHATSAPP_VERIFY_TOKEN"
  "WHATSAPP_APP_SECRET"
  "WHATSAPP_PHONE_NUMBER_ID"
  "DATABASE_URL"
  "SYNC_DATABASE_URL"
  "ADMIN_USERNAME"
  "ADMIN_PASSWORD"
  "SECRET_KEY"
  "GEMINI_API_KEY"
)

for secret in "${SECRETS[@]}"; do
  secret_name="${ENVIRONMENT}-${secret}"
  if ! gcloud secrets describe "${secret_name}" >/dev/null 2>&1; then
    gcloud secrets create "${secret_name}" --replication-policy=automatic
  else
    echo "Secret ${secret_name} already exists."
  fi
done

echo "GCP Resources successfully provisioned!"
echo "--------------------------------------------------------"
echo "IMPORTANT STEPS TO RUN NEXT:"
echo "1. Add Supabase connection strings to ${ENVIRONMENT}-DATABASE_URL and ${ENVIRONMENT}-SYNC_DATABASE_URL."
echo "2. Set the remaining values of the created secrets in Secret Manager."
echo "3. Add the Pub/Sub push subscription after deploying the Cloud Run service,"
echo "   since you need the Cloud Run live URL for the push endpoint."
echo "   Command example:"
echo "   gcloud pubsub subscriptions create whatsapp-inbound-push \\"
echo "     --topic=${ENVIRONMENT}-whatsapp-inbound-events \\"
echo "     --push-endpoint=https://YOUR_RUN_URL/api/v1/pubsub/inbound-message \\"
echo "     --ack-deadline=60"
echo "--------------------------------------------------------"
